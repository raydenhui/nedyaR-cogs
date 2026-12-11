# Hermes Red-DiscordBot Cog Specification

Version: 2.3.0

## 1. Overview

The `hermes` cog embeds a native Hermes Agent Relay connector (`gateway/relay/` protocol v1) and a local Streamable HTTP MCP server (`/mcp`) inside a Red-DiscordBot v3.5+ instance. Instead of running a second standalone Discord bot token for Hermes, Redbot hosts an authenticated local WebSocket and HTTP server (`RelayServer`) that Hermes Gateway dials into, exposing the Red bot as Hermes's native `Platform.DISCORD` adapter and giving Hermes guarded MCP access to inspect Discord and control other loaded Redbot cogs.

### Non-goals

- Legacy OpenAI `/v1/responses` HTTP client polling (removed in v2.0.0).
- Voice channel (VC) audio streaming.
- Adding third-party pip dependencies to `hermes/info.json` (`"requirements": []`; uses Redbot's built-in `aiohttp`, `discord.py`, and Python 3.11 standard library).

## 2. Architecture

`hermes/` separates pure logic from Redbot and Discord API wiring using Red's `CompositeMetaClass` (`CogMeta + ABCMeta`):

- `hermes/__init__.py` — Async `setup(bot)` entrypoint (lazy-imports `.hermes.Hermes`) and `end_user_data_statement`.
- `hermes/abc.py` — `CompositeMetaClass` and `MixinMeta` typing contract.
- `hermes/auth.py` — HMAC-SHA256 bearer token signer and verifier matching Hermes `gateway/relay/auth.py`.
- `hermes/protocol.py` — Relay v1 `CapabilityDescriptor`, NDJSON frame encode/parse helpers, `hp1:<prompt_id>:<option_id>` button token codec, attachment kind classifier, typed `/cmd` parser, and Discord 2000-character fence-safe splitter.
- `hermes/media_store.py` — Bounded in-memory media buffer (`MediaStore`) and `/relay/media/{id}` path helper.
- `hermes/policy.py` — Pure dataclasses (`GuildPolicy`, `DMPolicy`, `ProfileRoutingPolicy`) and pure message admission, mention stripping, auto-threading, backfill, and multi-profile routing decision logic (`resolve_target_profile`).
- `hermes/mcp_policy.py` — Pure `MCPPolicy`, `HARD_BLOCKED_COMMANDS`, fail-closed cog/command evaluation, actor authorization, and recursive secret scrubbing (`scrub_obj`).
- `hermes/mcp_protocol.py` — Pure JSON-RPC 2.0 Streamable HTTP MCP protocol handler (`MCPServerHandler`) and the 10 Redbot tool schemas (`MCP_TOOLS`).
- `hermes/mcp_bridge.py` — Redbot live bridge (`RedbotMCPBridge`, `CapturedContext`, `_SyntheticMessage`) providing Discord inspection, command-tree discovery, captured cog command invocation, and guarded Discord write tools.
- `hermes/economy.py` — Pure `EconomyPolicy`, `TokenUsage`, `CostCalculation`, webhook HMAC verification (`verify_webhook_signature`), cost math (`calculate_usage_cost`), and turn usage correlation (`TurnUsageCorrelator`).
- `hermes/economy_bridge.py` — Live Redbot `bank` billing bridge (`EconomyBridge`) performing balance pre-checks, per-account locked withdrawals, stat persistence, fallback timers, and user receipts.
- `hermes/relay_server.py` — Embedded `aiohttp.web` server implementing `/relay`, `/relay/media`, `/relay/media/{id}`, `/relay/policy`, `/relay/usage`, `/mcp`, and `/health`.
- `hermes/discord_bridge.py` — Translates Discord messages, button/slash interactions, attachments, and history backfill to Relay events and executes Relay outbound ops on Discord channels and threads.
- `hermes/listener.py` — Discord `on_message` and `on_interaction` listeners driving policy evaluation, Economy pre-checks, eager auto-threading, backfill, and Relay dispatch.
- `hermes/hermes.py` — Core `Hermes` cog class, Red `Config` schema, policy cache, and Relay lifecycle (`cog_load`, `cog_unload`, `start_relay`, `stop_relay`, `restart_relay`).
- `hermes/commands/` — Owner Relay & DM configuration (`relay_cmds.py`), owner MCP policy commands (`mcp_cmds.py`), owner multi-profile routing commands (`profile_cmds.py`), Economy billing commands (`economy_cmds.py`), admin guild & user DM commands (`guild_cmds.py`), and the `/hermes` `app_commands.Group` (`slash_cmds.py`).

## 3. Relay Wire Contract & Server

`RelayServer` binds `relay_host:relay_port` (defaults `127.0.0.1:42356`) with `client_max_size >= 26 * 1024 * 1024` (26 MiB) so `aiohttp` accepts uploads up to the `MediaStore` cap.

### Endpoints

- `GET /health` — Unauthenticated JSON status (`ok`, `listening`, `connected`, `platform`, `bot_id`, `gateway_id`, `buffered_count`, `buffered_only`, `manifest_commands`, `advertised_ops`, `mcp_enabled`, `usage_webhook_events`).
- `GET /relay` — Authenticated WebSocket upgrade receiving `outbound` and `ping` frames and sending `hello`, `inbound`, `prompt_response`, `outbound_ack`, `outbound_error`, `pong`, and `shutting_down` newline-delimited JSON frames.
- `POST /relay/media` — Authenticated HTTP upload storing bytes in `MediaStore` and returning local `url` (`/relay/media/{id}`), `media_id`, and byte size.
- `GET /relay/media/{id}` — Authenticated HTTP download for stored media items.
- `POST /relay/policy` — Authenticated HTTP endpoint where Hermes posts gateway-side policy declarations (`requireAddress`, `freeResponseScopes`, etc.).
- `POST /relay/usage` — Authenticated HTTP webhook endpoint receiving Hermes `hooks.outbound` events (`post_gateway_admission`, `pre_llm_call`, `post_api_request`, `post_llm_call`) signed via `X-Hermes-Signature-256: sha256=<hex>` or `Authorization: Bearer`.
- `POST /mcp` — Authenticated Streamable HTTP JSON-RPC 2.0 endpoint (`200` JSON response for requests, `202` empty body for notifications, `404` when MCP is disabled).
- `GET / HEAD /mcp` — Returns `405` with `Allow: POST, DELETE` when enabled (`404` when disabled) so MCP Streamable HTTP preflight checks pass without opening a separate GET SSE stream.
- `DELETE /mcp` — Authenticated session teardown acknowledgment (`200`).

### Authentication & `4401` Close Semantics

Relay bearer tokens follow `base64url(payload_json:exp_unix:hmac_sha256_hex)` where `payload_json` binds `gateway_id`.

- Base64url padding is computed from `len(token_b64)`, never the full `Authorization` header length.
- On WebSocket upgrade auth failure, `RelayServer` calls `await ws.prepare(request)` before `await ws.close(code=4401, message=...)`.
- Close message is `b"expired"` when the HMAC signature is valid and `exp < now`, and `b"unauthorized"` otherwise.
- `/mcp` accepts `Authorization: Bearer <token>` matching either the configured static secret (`mcp_secret` or `relay_secret`) or a valid HMAC-signed bearer token.

### Framing & Concurrency Invariants

- Every WebSocket frame sent or parsed is a single-line JSON object ending with `\n`.
- `RelayServer` dispatches each `outbound` frame in `asyncio.create_task` and serializes `ws.send_str` with an `asyncio.Lock`. Discord REST calls never block the WebSocket read loop.
- Inbound events and responses generated while the gateway WebSocket is temporarily disconnected or reconnecting are bounded-queued and replayed after reconnect handshake.

### CapabilityDescriptor (`CONTRACT_VERSION = 1`)

The `hello` frame advertises `platform: "discord"` and supported `outbound` operations:
`send`, `edit`, `delete`, `typing`, `react`, `prompt`, `send_media`, `thread_create`, `thread_rename`, `get_chat_info`, and `follow_up`.

### MediaStore Limits

- Max single item size: `25 MiB`
- Total buffer cap: `100 MiB` (FIFO eviction when exceeded)
- Item TTL: `3600` seconds (1 hour)

### Prompt Buttons & Errors

- Interactive clarify and command-approval buttons use custom ID `hp1:<prompt_id>:<option_id>`.
- Outbound `edit` requests longer than 2000 characters fail with error `"Message exceeds Discord 2000-character limit"`. Ordinary Discord errors never include the substring `"egress declined:"`, which Hermes classifies as a connector authorization refusal.

## 4. Embedded MCP Server & Cog Control

`MCPServerHandler` serves Streamable HTTP JSON-RPC 2.0 on `POST /mcp`, negotiating protocol versions `2025-11-25`, `2025-06-18` (default), `2025-03-26`, and `2024-11-05`.

### Exposed Tools (10)

- **Discord inspection (read-only):** `redbot_list_guilds` (filters to MCP-enabled guilds when per-guild policy is active), `redbot_get_guild_info` (channels, categories, active threads, voice channels + connected members, roles, filtered members), `redbot_get_channel_history`.
- **Cog & command discovery (read-only):** `redbot_list_cogs`, `redbot_list_commands`, `redbot_get_command_help` (all accept optional `guild_id` to evaluate against that server's policy).
- **General cog execution:** `redbot_run_command` resolves any loaded cog's command (including subcommands and aliases) and invokes it in Redbot's live runtime through `CapturedContext`.
- **Guarded Discord writes:** `redbot_send_message`, `redbot_manage_role` (`add`/`remove`/`create`/`delete`), `redbot_manage_channel` (`create_text`/`create_voice`/`edit`/`delete`/`pin`/`unpin`) — gated by `allow_discord_writes`.

### `CapturedContext` Execution Model

- Subclasses `redbot.core.commands.Context` so Redbot checks (`embed_requested`, `embed_colour`, `maybe_send_embed`, `permission_state`, voice state on `ctx.author.voice`) behave identically to real invocations while preserving real `guild`, `channel`, and `author` objects.
- Defaults to silent capture (`deliver_to_channel=False`): returns sent text, serialized embeds, attachment filenames, captured `SimpleMenu` pages, and reactions directly to Hermes without posting into Discord channels, and stops interactive `discord.ui.View` menus so waiting commands do not hang.
- Setting `deliver_to_channel=True` (per call or via `[p]hermes mcp deliver on`) sends via `self.channel.send(...)` in addition to capturing output.
- Cancels runaway tasks cleanly after `timeout` seconds (`1`-`60`, default `15`) via `asyncio.wait` + `task.cancel()`, returning partial captured output with `timed_out: true`.

### MCP Security Policy (Fail-Closed, Per Server)

- **Global kill switch + per-guild isolation:** Global `mcp_enabled` defaults to `True` (controls `/mcp` HTTP availability and non-guild DM calls via `[p]hermes mcp endpoint`). Every guild's `mcp_enabled` defaults to **`False`** so servers expose no inspection, cog commands, or Discord writes via MCP until explicitly enabled by the bot owner inside that server.
- **`command_mode` defaults to `"allowlist"`** with empty `allowed_cogs` and `allowed_commands`. Modes: `"disabled"`, `"allowlist"`, `"all_safe"`.
- **`allow_discord_writes` defaults to `False`.** `redbot_send_message`, `redbot_manage_role`, and `redbot_manage_channel` reject calls for that server until `[p]hermes mcp discordwrites on` is enabled there. Relay chat replies and allowlisted cog commands do not require `discordwrites`.
- **`HARD_BLOCKED_COMMANDS` are always rejected**, even under `all_safe` mode or explicit allowlists (matched by exact name or prefix):
  `eval`, `debug`, `py`, `repl`, `mock`, `mockmsg`, `su`, `sudo`, `shutdown`, `restart`, `set token`, `set api`, `set owner`, `set addowner`, `set removeowner`, `hermes relay secret`, `hermes relay env`, `hermes mcp`, `hermes profile`, `hermes economy`.
- **Actor authorization:** Defaults to Redbot owners only; additional user IDs require `[p]hermes mcp allowactor`.
- **Secret scrubbing:** `RedbotMCPBridge` scrubs `relay_secret`, `mcp_secret`, and `bot.http.token` from all tool outputs before serialization.

## 5. Discord Behavior

### Eager Auto-Threading

When an accepted guild channel message qualifies for auto-threading (`auto_thread=True`, or `free_response_auto_thread=True` in a free-response channel, and the channel is not in `no_thread_channels`), the listener creates the Discord thread before emitting the `inbound` frame. This matches Hermes's native Discord adapter so the opening prompt, follow-up turns, slash commands, `/branch`, and thread renames share the same `agent:main:discord:thread:<thread_id>:<thread_id>` session key.

### Message Splitting, History Backfill, Reactions & Replies

- Outbound messages over 2000 characters split on paragraph/line/word boundaries while closing and re-opening open Markdown code fences (`split_discord_message`).
- When a new thread or channel turn starts and `history_backfill=True`, up to `history_backfill_limit` recent channel/thread messages (default `20`) are included as context.
- `reply_to_mode` controls Discord reply threading (`off`, `first`, `all`; default `first`).
- `reactions` controls tool/status reaction feedback on user messages (`True` by default).
- Bot messages are ignored when `allow_bots="none"` (default), allowed in mention-gated channels with `"mentions"`, or allowed everywhere enabled with `"all"`.

### Access Control (Fail-Closed)

- Bot owners (`bot.is_owner`) are always authorized in guilds, DMs, and `/hermes` slash interactions.
- In guilds, `allow_all_users` defaults to `False`. Non-owners must appear in `allowed_users` or hold a role in `allowed_roles` unless `allow_all_users=True`.
- In DMs, global `dm_policy` defaults to `"allowlist"`:
  - `"allowlist"` — owners plus users in `dm_allowed_users` or sharing a role in `dm_allowed_roles`.
  - `"optin"` — any user who has opted in with `[p]hermesdm toggle`.
  - `"all"` — all non-bot DM users.
  - `"disabled"` — rejects all non-owner DMs.
- Guild messages ignore Redbot command invocations (`bot.valid_group`/`get_context`) and respect `ignored_channels`. Hermes typed commands (`/new`, `/stop`, `/model`, `/status`, `/approve`, etc.) typed as plain messages in authorized channels/DMs are parsed and forwarded to Hermes.
- Messages whose first characters match any non-mention Redbot command prefix (such as `!unknowncmd` when `!` is the bot prefix) are also ignored by default in both guilds (`ignore_command_prefix=True`) and DMs (`dm_ignore_command_prefix=True`) so mistyped Redbot commands are not sent as Hermes chat messages.

### Multi-Profile Routing

`ProfileRoutingPolicy` stamps `source["profile"]` on inbound `MessageEvent`, `/hermes` slash command, thread creation, and `hp1:` button prompt payloads when a matching rule applies (omitted when `None` so single-profile payloads stay unchanged):

- **Valid profile IDs:** normalized lowercase slugs matching `^[a-z0-9][a-z0-9_-]{0,63}$`.
- **DM precedence:** per-user DM override (`profile_dm_users`) > owner DM profile (`profile_dm_owner` when `is_owner=True`) > default DM profile (`profile_dm_default`) > `None`.
- **Guild precedence:** channel or thread override (`profile_channels[channel_id]`) > parent channel override (`profile_channels[parent_channel_id]`) > guild override (`profile_guilds[guild_id]`) > global guild default (`profile_guild_default`) > `None`. Guild routing ignores `is_owner` so owners stay in the channel's configured profile inside shared servers.
- **Authorization boundary:** All routing maps live in global Config and are editable only by Redbot owners (`@commands.is_owner()`), never guild admins; `hermes profile` is in `HARD_BLOCKED_COMMANDS` for MCP.
- **Host prerequisite:** Hermes Gateway only enforces `source.profile` when multiplex mode is active (more than one profile created on the Hermes host). When multiplexing is off, Hermes clears `source.profile` and executes on the default profile.

### Slash Command Coexistence

The cog registers a single `/hermes` `app_commands.Group` with 24 subcommands (`<= 25` Discord group cap) so it never collides with Redbot built-in commands (`/stop`, `/queue`, Audio commands) or overwrites Redbot's global command tree:

`new`, `reset`, `model`, `reasoning`, `personality`, `status`, `stop`, `steer`, `queue`, `retry`, `undo`, `compress`, `title`, `resume`, `usage`, `btw`, `bg`, `branch`, `thread`, `sethome`, `approve`, `deny`, `help`, `cmd`.

### Economy Billing (Official Redbot Bank)

- **Fail-closed defaults:** Per-guild (`economy_enabled=False`) and global DM (`dm_economy_enabled=False`) billing start disabled. Bot owners are exempt by default (`exempt_owners=True`), plus configurable exempt users and guild roles. Non-LLM control commands (`/new`, `/reset`, `/status`, `/usage`, `/stop`, `/help`, `/model`, etc.) are free unless `charge_free_commands=True`, while `/btw`, `/bg`, `/queue`, `/steer`, `/retry`, and `/compress` are billed.
- **Pre-flight balance check:** `EconomyBridge.precheck_turn()` checks `required_balance_for_turn(policy)` (`max(min_balance, base_cost)`) before auto-thread creation and before forwarding the inbound Relay event, rejecting insufficient balances without spawning empty threads.
- **Usage metering (`auto` | `webhook_only` | `estimate_only`):**
  - **Primary (exact):** Hermes `hooks.outbound` posts `post_gateway_admission`, `pre_llm_call`, `post_api_request`, and `post_llm_call` to `/relay/usage`. `TurnUsageCorrelator` deduplicates delivery IDs and API request IDs, accumulates multi-step tool-loop token counts, bills `(input_tokens + cache_write_tokens)` at `credits_per_1k_input`, `cache_read_tokens` at `credits_per_1k_cache_read`, and `output_tokens` (which in `CanonicalUsage` already includes `reasoning_tokens`) at `credits_per_1k_output`, and settles cleanly at `post_llm_call`.
  - **Fallback (estimate):** When webhook telemetry is absent (and `usage_mode != "webhook_only"`), `DiscordBridge` delivery hooks update `sent_message_lengths[message_id]` (replacing rather than summing streaming edits) and settle after a short debounce timer using `ceil(chars / chars_per_token)`.
- **Bank withdrawal & stats:** Withdrawals are serialized per `(guild_id, user_id)` under an `asyncio.Lock` and clamped to `min(calculated_credits, current_balance)` so balances never go negative. DM billing operates only when `await bank.is_global()` is `True`, and when Bank is global, mutating `[p]hermes economy` commands require bot ownership.

## 6. Configuration Schema (`Config` ID `8941276531`)

### Global

- `relay_host`: `"127.0.0.1"` (set `"0.0.0.0"` when Redbot is inside Docker and Hermes runs on the host)
- `relay_port`: `42356`
- `relay_gateway_id`: `"gw-redbot"`
- `relay_secret`: `None` (generated HMAC secret string once initialized)
- `relay_autostart`: `True`
- `dm_policy`: `"allowlist"` (`allowlist` | `optin` | `all` | `disabled`)
- `dm_allowed_users`: `[]`
- `dm_allowed_roles`: `[]`
- `dm_ignore_command_prefix`: `True` (ignore DM messages starting with Redbot's command prefix)
- `mcp_enabled`: `True`
- `mcp_command_mode`: `"allowlist"` (`disabled` | `allowlist` | `all_safe`)
- `mcp_allowed_cogs`: `[]`
- `mcp_denied_cogs`: `[]`
- `mcp_allowed_commands`: `[]`
- `mcp_denied_commands`: `[]`
- `mcp_allow_discord_writes`: `False`
- `mcp_default_deliver_to_channel`: `False`
- `mcp_allowed_actors`: `[]`
- `mcp_command_timeout`: `15.0`
- `profile_dm_owner`: `None` (Hermes profile for bot-owner DMs)
- `profile_dm_default`: `None` (fallback Hermes profile for non-owner DMs)
- `profile_dm_users`: `{}` (map of `user_id` string -> profile name)
- `profile_guild_default`: `None` (fallback Hermes profile for guilds without an override)
- `profile_guilds`: `{}` (map of `guild_id` string -> profile name)
- `profile_channels`: `{}` (map of `channel_id`/`thread_id` string -> profile name)
- `dm_economy_enabled`: `False` (requires global Red Bank)
- `dm_economy_base_cost`: `0`
- `dm_economy_credits_per_1k_input`: `1.0`
- `dm_economy_credits_per_1k_output`: `4.0`
- `dm_economy_credits_per_1k_cache_read`: `0.1`
- `dm_economy_min_charge`: `1`
- `dm_economy_max_charge`: `0`
- `dm_economy_min_balance`: `1`
- `dm_economy_exempt_owners`: `True`
- `dm_economy_exempt_users`: `[]`
- `dm_economy_charge_free_commands`: `False`
- `dm_economy_notify_mode`: `"reply"` (`off` | `reply` | `reaction` | `dm` | `button`)
- `dm_economy_rounding`: `"ceil"` (`ceil` | `round` | `floor`)
- `dm_economy_usage_mode`: `"auto"` (`auto` | `webhook_only` | `estimate_only`)
- `dm_economy_chars_per_token`: `4.0`

### Guild

- `enabled`: `False`
- `require_mention`: `True`
- `thread_require_mention`: `False`
- `ignore_other_mentions`: `True`
- `allowed_channels`: `[]`
- `free_response_channels`: `[]`
- `ignored_channels`: `[]`
- `auto_thread`: `True`
- `free_response_auto_thread`: `False`
- `no_thread_channels`: `[]`
- `history_backfill`: `True`
- `history_backfill_limit`: `20`
- `reactions`: `True`
- `reply_to_mode`: `"first"` (`off` | `first` | `all`)
- `allow_bots`: `"none"` (`none` | `mentions` | `all`)
- `allow_all_users`: `False`
- `allowed_users`: `[]`
- `allowed_roles`: `[]`
- `allow_mention_everyone`: `False`
- `allow_mention_roles`: `False`
- `allow_mention_users`: `True`
- `allow_mention_replied_user`: `True`
- `ignore_command_prefix`: `True` (ignore messages starting with Redbot's command prefix)
- `mcp_enabled`: `False` (per-server MCP fail-closed default)
- `mcp_command_mode`: `"allowlist"` (`disabled` | `allowlist` | `all_safe`)
- `mcp_allowed_cogs`: `[]`
- `mcp_denied_cogs`: `[]`
- `mcp_allowed_commands`: `[]`
- `mcp_denied_commands`: `[]`
- `mcp_allow_discord_writes`: `False`
- `mcp_default_deliver_to_channel`: `False`
- `mcp_allowed_actors`: `[]`
- `mcp_command_timeout`: `15.0`
- `economy_enabled`: `False`
- `economy_base_cost`: `0`
- `economy_credits_per_1k_input`: `1.0`
- `economy_credits_per_1k_output`: `4.0`
- `economy_credits_per_1k_cache_read`: `0.1`
- `economy_min_charge`: `1`
- `economy_max_charge`: `0`
- `economy_min_balance`: `1`
- `economy_exempt_owners`: `True`
- `economy_exempt_users`: `[]`
- `economy_exempt_roles`: `[]`
- `economy_charge_free_commands`: `False`
- `economy_notify_mode`: `"reply"` (`off` | `reply` | `reaction` | `dm` | `button`)
- `economy_rounding`: `"ceil"` (`ceil` | `round` | `floor`)
- `economy_usage_mode`: `"auto"` (`auto` | `webhook_only` | `estimate_only`)
- `economy_chars_per_token`: `4.0`
- `economy_total_turns`, `economy_total_credits`, `economy_total_input_tokens`, `economy_total_output_tokens`, `economy_total_cache_read_tokens`, `economy_total_api_calls`: aggregate guild counters

### Member

- `turns`, `credits_spent`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `api_calls`, `last_charged_at`

### User

- `dm_enabled`: `False`
- `dm_turns`, `dm_credits_spent`, `dm_input_tokens`, `dm_output_tokens`, `dm_cache_read_tokens`, `dm_api_calls`, `dm_last_charged_at`

## 7. Commands

### Owner (`[p]hermes relay`, `[p]hermes dm`, `[p]hermes mcp`)

- `[p]hermes relay host <ip>`
- `[p]hermes relay port <port>`
- `[p]hermes relay gatewayid <id>`
- `[p]hermes relay secret [secret]` (generates 64-hex secret when omitted; deletes public secret command message if sent in a guild and DMs the `.env` snippet)
- `[p]hermes relay autostart <on|off>`
- `[p]hermes relay start | stop | restart`
- `[p]hermes relay status | env`
- `[p]hermes dm policy <allowlist|optin|all|disabled>`
- `[p]hermes dm allowuser | denyuser <user>`
- `[p]hermes dm allowrole | denyrole <role>`
- `[p]hermes dm ignoreprefix <on|off>`
- `[p]hermes dm view`
- `[p]hermes mcp view`
- `[p]hermes mcp toggle` (toggles current server MCP, or global `/mcp` when run in DM)
- `[p]hermes mcp endpoint <on|off>` (global `/mcp` HTTP endpoint master switch)
- `[p]hermes mcp mode <disabled|allowlist|all_safe>` (scoped to current server or DM global default)
- `[p]hermes mcp allowcog <cog_name>` / `denycog <cog_name>` / `removecog <cog_name>`
- `[p]hermes mcp allowcmd <command>` / `denycmd <command>` / `removecmd <command>`
- `[p]hermes mcp discordwrites <on|off>`
- `[p]hermes mcp deliver <on|off>`
- `[p]hermes mcp allowactor | denyactor <user>`
- `[p]hermes mcp timeout <seconds>` (`1`-`60`)
- `[p]hermes mcp config`
- `[p]hermes profile view | guide`
- `[p]hermes profile owner <profile|reset>`
- `[p]hermes profile dm <profile|reset>`
- `[p]hermes profile user <user> <profile|reset>`
- `[p]hermes profile guilddefault <profile|reset>`
- `[p]hermes profile guild <profile|reset> [guild_id]`
- `[p]hermes profile channel <profile|reset> [channel]`

### Guild Admin (`[p]hermes`)

- `[p]hermes toggle`
- `[p]hermes channel add|remove|list [#channel]`
- `[p]hermes freeresponse add|remove|list [#channel]` (alias `[p]hermes free`)
- `[p]hermes ignore add|remove|list [#channel]`
- `[p]hermes nothread add|remove|list [#channel]`
- `[p]hermes setting mention <bool>`
- `[p]hermes setting threadmention <bool>`
- `[p]hermes setting autothread <bool>`
- `[p]hermes setting freeautothread <bool>`
- `[p]hermes setting backfill <bool>`
- `[p]hermes setting backfilllimit <int>`
- `[p]hermes setting reactions <bool>`
- `[p]hermes setting ignoreothermentions <bool>`
- `[p]hermes setting replymode <off|first|all>`
- `[p]hermes setting allowbots <none|mentions|all>`
- `[p]hermes setting ignoreprefix <bool>`
- `[p]hermes allow user <member>` / `role <role>` / `all <bool>`
- `[p]hermes deny user <member>` / `role <role>`
- `[p]hermes view`

### User DM (`[p]hermesdm`)

- `[p]hermesdm toggle`
- `[p]hermesdm view`

### Economy Billing (`[p]hermes economy`)

- `[p]hermes economy view | status` (guild view open to members; DM settings view owner-only)
- `[p]hermes economy toggle` (owner, or guild admin when Bank is local; DM requires global Bank)
- `[p]hermes economy rates <input_per_1k> <output_per_1k> [cache_read_per_1k]`
- `[p]hermes economy base <credits>` / `mincharge <credits>` / `maxcharge <credits>` / `minbalance <credits>`
- `[p]hermes economy notify <off|reply|reaction|dm|button>`
- `[p]hermes economy mode <auto|webhook_only|estimate_only>`
- `[p]hermes economy rounding <ceil|round|floor>`
- `[p]hermes economy exemptowners <on|off>` / `freecommands <on|off>`
- `[p]hermes economy exemptuser | unexemptuser <user>` / `exemptrole | unexemptrole <role>`
- `[p]hermes economy usage [member]`
- `[p]hermes economy resetstats [member]`
- `[p]hermes economy guide` (owner-only)

## 8. Security & Privacy

- Secrets (`relay_secret`, bearer tokens, `.env` snippets) are never logged or echoed into public guild channels. Running `[p]hermes relay secret <value>` in a guild deletes the invoking message when permissions allow and sends instructions by DM. `[p]hermes mcp config` references `${GATEWAY_RELAY_SECRET}` rather than printing the secret.
- Allowed mentions on outgoing Discord messages default to restricting `@everyone` and role pings (`allow_mention_everyone=False`, `allow_mention_roles=False`).
- Messages and media stay in memory and are relayed only to the authenticated gateway.
