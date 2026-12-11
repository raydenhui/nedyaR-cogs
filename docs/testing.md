# Testing Workflow

`nedyaR-cogs` uses a three-tier testing workflow designed for Red-DiscordBot v3 cogs running on Python 3.11.

## Tier 1: Unit Tests (Offline)

Every pure module (`auth`, `protocol`, `media_store`, `policy`, `mcp_policy`, `mcp_protocol`, and `fcfinance` modules) is tested offline with `pytest` without a Discord connection or running Hermes gateway.

- Put tests under `<cog>/tests/` named `test_<area>.py`.
- Each test file checks one behavior per test with explicit value assertions.
- Tests must work even when `redbot` is not installed directly on the host. Each `<cog>/tests/conftest.py` provides minimal `redbot` module stubs when `redbot` is missing from `sys.modules`.
- `./scripts/test.sh` runs Tier 1 inside the `redbot-redbot` Docker container when Python 3.11 + `redbot` are not present on the host, caching `pytest`, `pytest-asyncio`, and `cryptography` under `.cache/py311-test-deps/`.

Run all tests:

```sh
./scripts/test.sh
```

Run tests for one cog or one filter:

```sh
./scripts/test.sh --cog hermes
./scripts/test.sh --cog fcfinance
./scripts/test.sh --cog hermes -- -k TestVerifyBearer
```

## Tier 2: Protocol & Cross-Repo Integration Tests

### Localhost Relay Server, MCP & Bridge Tests

`hermes/tests/test_relay_server.py` starts a real `RelayServer` bound to `127.0.0.1:0` and tests real WebSocket + HTTP frames (`hello` -> `descriptor`, `4401` expired/unauthorized close codes, concurrent `outbound`/`outbound_result`, `going_idle` buffering + replay ACK, `/relay/media` upload/download limits, `/relay/policy`, `/mcp` Streamable HTTP JSON-RPC + Bearer auth, and `/health`).

`hermes/tests/test_discord_bridge.py` tests `DiscordBridge` against fake `discord.py` channels, threads, messages, and interactions for message splitting, eager auto-threading, button prompts, no-clobber thread renames, and slash command forwarding.

`hermes/tests/test_mcp_bridge.py` tests `RedbotMCPBridge` and `CapturedContext` for command alias/subcommand resolution, cog inspection, allowlist/hard-block enforcement, secret scrubbing, silent vs channel delivery, interactive view handling, timeouts, and fail-closed Discord writes.

### Cross-Repo Hermes Wire Compatibility (Optional)

When a local `hermes-agent` checkout is available, pass `--hermes-repo <path>` to run `hermes/tests/test_hermes_integration.py` (against `WebSocketRelayTransport`, `RelayAdapter`, and `RelayMediaClient`) and `hermes/tests/test_hermes_mcp_integration.py` (against Hermes's Streamable HTTP MCP transport, preflight probe, and `mcp.ClientSession`):

```sh
./scripts/test.sh --cog hermes --hermes-repo /path/to/hermes-agent
```

Both cross-repo test files skip cleanly when `HERMES_AGENT_PATH` is unset, so standard CI and contributors without a local `hermes-agent` checkout stay green.

## Continuous Integration

GitHub Actions (`.github/workflows/ci.yml`) runs on every push to `main` and every pull request on `ubuntu-latest` with Python 3.11 and `Red-DiscordBot`:

1. Validates root `info.json` and every `<cog>/info.json` manifest (including `hermes/info.json` `"requirements": []`).
2. Verifies pure `hermes` modules import cleanly with `discord` and `redbot` imports blocked.
3. Runs `pytest --import-mode=importlib */tests -v --junitxml=test-results/junit.xml`.
4. Enforces the `MINIMUM_VALIDATION_TESTS` executed-test floor against `test-results/junit.xml` and uploads the JUnit XML artifact for 14 days.

## Tier 3: Live Discord Test Checklist

Changes that touch Discord listeners, slash commands, Relay framing, or `DiscordBridge` behavior require live verification in a test Discord channel before merging.

Deploy the cog to a running Redbot container:

```sh
./scripts/deploy-dev.sh --cog hermes --container redbot
```

Then reload the cog in Discord (`[p]reload hermes`) and run through this checklist in the PR body:

```markdown
### Live Discord test

**Setup**
- Cog deployed and loaded (`[p]load hermes` or `[p]reload hermes`).
- Relay server running on configured port and `hermes gateway run` connected (`/health` reports `"connected": true`).
- Guild enabled (`[p]hermes toggle`), test channel assigned, and tester user/role authorized.

**Steps & Expected**
1. Send a plain chat message in the test channel (or `@mention` when `require_mention` is on):
   - Bot adds 👀 while working, shows typing, streams edits/replies cleanly, and swaps reaction to ✅.
2. Send a message that produces a >2000 character reply (e.g., long code block):
   - Reply splits cleanly at <= 2000 chars per message without broken markdown fences.
3. Run a typed Hermes command (`/status`, `/model`, `/new`, `/help`) and a `/hermes` slash command (`/hermes status`):
   - Both execute on the Hermes gateway and reply in the channel/interaction.
4. Test threading (`/hermes thread` or auto-thread on `@mention`):
   - Thread is created, reply lands inside it, and follow-up messages continue the isolated thread session.
5. Test interactive prompt buttons (`clarify` or approval prompt):
   - Discord button components render; clicking a button sends the choice back and resolves the agent turn.
6. Test attachment round-trip (send an image or ask the agent to send a generated image/file):
   - Attachment is transferred via `/relay/media` and rendered in Discord / read by the agent.
7. Test embedded MCP cog control (if `mcp_servers.redbot` is configured):
   - Verify `/health` shows `"mcp_enabled": true` and enable MCP in the test server (`[p]hermes mcp toggle`, `allowcog`, etc.).
   - Ask Hermes to list cogs/guilds and run an allowlisted cog command (e.g., `Audio` or `FCFinance`), and verify other servers remain hidden/blocked until explicitly enabled.
8. Test multi-profile routing (if >1 Hermes profile exists on the host):
   - Configure `[p]hermes profile owner default` and `[p]hermes profile guilddefault sandbox`.
   - Confirm owner DM runs in the `default` session/environment and test guild channel messages run in the `sandbox` profile (`terminal.backend: docker`, without host MCP tools).
9. Test Economy billing (with Redbot `Economy` loaded and `hooks.outbound` active):
   - Enable billing in the test server (`[p]hermes economy toggle`) and set `[p]hermes economy exemptowners off` (if testing with an owner account) or test with a non-exempt user.
   - Verify a user below `minbalance` is rejected cleanly before auto-thread creation, then deposit credits and confirm a turn deducts usage credits accurately and updates `[p]hermes economy usage`.

**If it fails**
- No response: check `[p]hermes view`, `[p]hermes relay status`, and `curl http://127.0.0.1:<port>/health`.
- `4401` disconnect loop in `gateway.log`: verify `GATEWAY_RELAY_ID`, `GATEWAY_RELAY_SECRET`, and `GATEWAY_RELAY_BOT_IDS` match Redbot's config.
- Slash commands missing: run `[p]slash enablecog hermes` and `[p]slash sync` as bot owner.
```
