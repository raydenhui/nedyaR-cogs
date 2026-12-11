# AGENTS.md

Guidance for coding agents working on `nedyaR-cogs`. Read this before changing code.

## Project

`nedyaR-cogs` is a collection of cogs for Red-DiscordBot v3.5+ (Python 3.11+).

It currently hosts two cogs:

1. **`hermes`** — Native Hermes Agent Relay connector embedded inside a Redbot cog. Instead of running a second standalone Discord bot token for Hermes, the cog hosts a local authenticated WebSocket + HTTP Relay server (`RelayServer`) that Hermes Gateway (`gateway/relay/`) dials into, exposing the Red bot as Hermes's native `Platform.DISCORD` adapter.
2. **`fcfinance`** — FFXIV Free Company ledger cog supporting both self-hosted [CompanyLedger-Server](https://github.com/raydenhui/CompanyLedger-Server) (`/api/v1/` with Bearer API keys) and temporary Google Sheets (`Astrovalian Finance Report` schema with RS256 Service Account JWT auth).

Keep zero unapproved external pip dependencies in `hermes/info.json` (`"requirements": []`): Redbot already ships `aiohttp`, `discord.py`, and Python 3.11's standard library. `fcfinance` declares `cryptography` in `fcfinance/info.json`.

## Architecture

### `hermes` cog layout

`hermes/` separates pure logic from Redbot/Discord wiring using the mixin composition pattern (`CompositeMetaClass = CogMeta + ABCMeta`):

- `hermes/__init__.py` — Redbot `setup()` entrypoint and end-user data statement.
- `hermes/abc.py` — `CompositeMetaClass` and `MixinMeta` typing contract.
- `hermes/auth.py` — HMAC-SHA256 bearer signer and verifier matching Hermes `gateway/relay/auth.py` (`base64url(payload:exp:sig)`).
- `hermes/protocol.py` — Relay v1 `CapabilityDescriptor`, NDJSON frame framing/parsing, `hp1:<prompt_id>:<option_id>` button token codec, attachment kind classifier, Discord 2000-char code-fence-safe message splitter, and typed slash-command parser.
- `hermes/media_store.py` — Bounded in-memory media store (`25 MiB` max item, `100 MiB` total cap with FIFO eviction and 1-hour TTL) for `/relay/media`.
- `hermes/policy.py` — Pure dataclasses (`GuildPolicy`, `DMPolicy`, `ProfileRoutingPolicy`) and pure admission/mention/threading/backfill/profile-routing decision functions (`evaluate_guild_message`, `evaluate_dm_message`, `resolve_target_profile`).
- `hermes/mcp_policy.py` — Pure fail-closed `MCPPolicy`, `HARD_BLOCKED_COMMANDS` (including `"hermes profile"` and `"hermes economy"`), cog/command evaluation, actor authorization, and recursive secret scrubbing (`scrub_obj`).
- `hermes/mcp_protocol.py` — Pure Streamable HTTP JSON-RPC 2.0 handler (`MCPServerHandler`) and 10 Redbot tool schemas (`MCP_TOOLS`).
- `hermes/mcp_bridge.py` — Live Redbot bridge (`RedbotMCPBridge`, `CapturedContext`, `_SyntheticMessage`) for Discord inspection, command-tree discovery, captured cog execution, and guarded Discord writes.
- `hermes/economy.py` — Pure `EconomyPolicy`, token cost math (`calculate_usage_cost`), HMAC webhook verification (`verify_webhook_signature`), and `TurnUsageCorrelator`.
- `hermes/economy_bridge.py` — Official Redbot `bank` billing bridge (`EconomyBridge`) handling balance pre-checks, per-account locked withdrawals, stats, fallback timers, and user receipts.
- `hermes/relay_server.py` — Embedded `aiohttp.web` server (`GET /relay` WS, `POST /relay/media`, `GET /relay/media/{id}`, `POST /relay/policy`, `POST /relay/usage`, `POST / GET / HEAD / DELETE /mcp`, `GET /health`).
- `hermes/discord_bridge.py` — Translates Discord messages, interactions, attachments, and history backfill to `MessageEvent` payloads, and executes Relay outbound ops (`send`, `edit`, `delete`, `typing`, `react`, `prompt`, `send_media`, `thread_create`, `thread_rename`, `get_chat_info`, `follow_up`).
- `hermes/listener.py` — `on_message` and `on_interaction` listeners driving policy checks, Economy pre-checks, and Relay dispatch.
- `hermes/hermes.py` — Core `Hermes` cog class, Red `Config` schema (`identifier=8941276531`), and lifecycle hooks (`cog_load`, `cog_unload`).
- `hermes/commands/` — `relay_cmds.py` (owner `[p]hermes relay` and `[p]hermes dm`), `mcp_cmds.py` (owner `[p]hermes mcp`), `profile_cmds.py` (owner `[p]hermes profile`), `economy_cmds.py` (`[p]hermes economy`), `guild_cmds.py` (admin `[p]hermes` and user `[p]hermesdm`), and `slash_cmds.py` (`/hermes` `app_commands.Group`).

### `hermes` invariants

Keep these invariants intact when changing `hermes/`:

- **Newline-delimited JSON frames.** Every Relay WebSocket frame sent or parsed must be a JSON object terminated by `\n`.
- **Non-blocking WebSocket reader.** `RelayServer` dispatches each `outbound` frame via `asyncio.create_task` and serializes `ws.send_str` under an `asyncio.Lock`. Never await Discord REST calls inline in the WebSocket read loop.
- **`4401` close semantics.** On WS upgrade auth failure, call `await ws.prepare(request)` before `await ws.close(code=4401, message=...)`. Use `"expired"` when HMAC passes but `exp < now`, and `"unauthorized"` otherwise. Compute base64url padding from `len(token_b64)`, never `len(header)`.
- **`aiohttp` upload limit.** `aiohttp.web.Application` defaults to `1 MiB` `client_max_size`. Keep `client_max_size >= 26 * 1024 * 1024` so `POST /relay/media` accepts 25 MiB payloads.
- **Fail-closed authorization.** Guild `allow_all_users` defaults to `False`, DM `mode` defaults to `"allowlist"`, per-guild `mcp_enabled` defaults to `False`, MCP `command_mode` defaults to `"allowlist"`, MCP `allow_discord_writes` defaults to `False`, and Economy billing (`economy_enabled` / `dm_economy_enabled`) defaults to `False`. Global `mcp_enabled` acts as the `/mcp` HTTP master kill switch. `HARD_BLOCKED_COMMANDS` are always rejected from MCP execution even in `all_safe` mode. Multi-profile routing (`[p]hermes profile`) is strictly bot-owner-only, location-scoped in guilds, and hard-blocked from MCP (`"hermes profile"`), alongside `"hermes economy"`. Redbot owners (`bot.is_owner`) are always authorized for chat/commands. Never log secrets, bearer tokens, or bot tokens.
- **MCP and policy runtime boundaries.** Keep `hermes/policy.py`, `hermes/economy.py`, `hermes/mcp_policy.py`, `hermes/mcp_protocol.py`, and `hermes/relay_server.py` free of `discord`/`redbot` imports so Python 3.14 cross-repo wire tests import them cleanly. Keep `CapturedContext` subclassing `redbot.core.commands.Context` with real guild/channel/author objects and scrub all MCP tool responses with `scrub_obj`.
- **Edit overflow error wording.** Never include `"egress declined:"` in ordinary Discord errors (Hermes classifies that substring as a connector authorization refusal). Return `"Message exceeds Discord 2000-character limit"` on `edit` > 2000 chars.
- **Slash command coexistence.** Discord caps `app_commands.Group` at 25 subcommands (keep `/hermes` at <= 24). Never overwrite Redbot's global command tree or collide with Redbot built-ins (`/stop`, `/queue`).

### `fcfinance` cog layout

- `fcfinance/models.py` — Gil parsing, workbook parsers, and 27-column `FormRecord(Current)` builder.
- `fcfinance/auth.py` — RS256 Service Account JWT signer and token cache.
- `fcfinance/api.py` — Async `aiohttp` Sheets v4 client.
- `fcfinance/server_api.py` — Async `aiohttp` client for `CompanyLedger-Server` `/api/v1/`.
- `fcfinance/formatting.py` & `fcfinance/embeds.py` — Pure embed spec builders and `discord.Embed` adapter.
- `fcfinance/poller.py` & `fcfinance/fcfinance.py` — Background Ledger poller and core cog.
- `fcfinance/commands/` — Owner setup, guild config (`sheets` / `server`), queries, audit, and logging commands.

Keep `fcfinance`'s pure modules (`models.py`, `auth.py`, `api.py`, `server_api.py`, `formatting.py`, `poller.py`) free of `discord` and `redbot` imports so offline tests and CI boundary checks run cleanly.

## Commands

Run tests and local container deployment with the scripts in `scripts/`:

```sh
# Run all unit and local integration tests (uses local Python 3.11 or redbot-redbot Docker image)
./scripts/test.sh

# Run tests for one cog only
./scripts/test.sh --cog hermes
./scripts/test.sh --cog fcfinance

# Pass extra pytest filters
./scripts/test.sh --cog hermes -- -k TestSplitDiscordMessage

# Run cross-repo Relay wire compatibility test against a local hermes-agent checkout
./scripts/test.sh --cog hermes --hermes-repo /path/to/hermes-agent

# Deploy a cog into a running Redbot Docker container (copies without __pycache__ or tests)
./scripts/deploy-dev.sh --cog hermes --container redbot

# Preview deployment without writing files
./scripts/deploy-dev.sh --cog hermes --container redbot --what-if
```

## Scripts

Any repeatable dev, test, or deploy workflow belongs in `scripts/` as a POSIX shell / bash script (`#!/usr/bin/env bash` with `set -euo pipefail`).

Rules for scripts:

- Accept paths, container names, and image names as flags; never hardcode user home paths or credentials.
- Check inputs early and fail with a clear error message.
- Keep scripts idempotent (safe to run twice) and support `--what-if` / `--dry-run` on scripts that copy or write deployment files.
- Keep each script concise (under about 120 lines).

## Git workflow

`main` is the only long-lived branch and must always pass all tests.

1. **Branch per feature.** Create a branch from an up-to-date `main` before the first edit. Use a prefix: `feat/`, `fix/`, `docs/`, `chore/`, `test/`, `refactor/`.
2. **Commit at milestones.** One commit per working stage, not per file and not one giant commit at the end.
3. **Push when a stage is done.** Do not sit on unpushed work across sessions.
4. **Open one pull request when the feature is complete.** Not per stage. The PR body says what changed, why, and how it was tested (including the live Discord test checklist when behavior changes).
5. **Squash merge, then delete the branch.** The squash commit message follows the same rules as a normal commit.

Commit messages use Conventional Commits:

```
<type>(<scope>): <short summary>

<optional body: what changed and why>
```

Types in use: `feat`, `fix`, `docs`, `test`, `refactor`, `chore`, `perf`. Scope is the cog or area (`hermes`, `fcfinance`, `repo`, `ci`).

Never force-push to `main`. Never commit to `main` directly.

## Testing

Run `./scripts/test.sh` before opening a pull request. See [docs/testing.md](docs/testing.md) for the three-tier testing workflow:

1. **Unit tests** — pure helpers, auth, protocol framing, media store, policy decisions, and `fcfinance` models/API/formatting with no live bot or network.
2. **Integration tests** — real localhost WebSocket + HTTP tests against `RelayServer`, `DiscordBridge` tests with fake Discord objects, and optional cross-repo wire verification against `hermes-agent`'s real `WebSocketRelayTransport` and `RelayAdapter`.
3. **Live Discord checklist** — end-to-end verification in a live Discord test channel after deploying with `scripts/deploy-dev.sh`.

When adding a new pure function or decision rule, add unit tests in `<cog>/tests/` alongside the change.

## Writing

Write plain text. Use short sentences and common words.

- Say "use" not "utilize". Say "start" not "initialize". Say "check" not "ascertain".
- Explain what the reader needs to know. Do not pad.
- Comments explain why, not what.

Update `<cog>/README.md`, `<cog>/SPEC.md`, and root `README.md` (when adding or changing a cog summary) in the same pull request whenever behavior, configuration, or commands change.

## Boundaries

**Always**

- Run `./scripts/test.sh` before opening a pull request.
- Add unit tests for new pure logic and protocol paths.
- Update `<cog>/README.md`, `<cog>/SPEC.md`, root `README.md` (if cog summaries change), and this file when architecture, setup, or invariants change.
- Redact tokens and secrets in logs, errors, and command output.

**Never**

- Commit tokens, `.env` files, service account JSONs, or Redbot data directories.
- Commit to `main` or force-push.
- Add external pip packages to `info.json` without confirming with the maintainer.
- Send `"egress declined:"` in non-authorization Relay error responses.
- Block the `RelayServer` WebSocket read loop on Discord HTTP calls.

## Small changes

Make the smallest change that reaches the goal. Do not rename symbols, reformat unrelated files, or add abstractions for speculative future requirements.
