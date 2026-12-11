# Hermes

Native [Hermes Agent](https://hermes-agent.nousresearch.com/) Discord integration embedded inside your Red bot. Instead of running a second standalone Discord bot token for Hermes, the cog hosts a local authenticated WebSocket + HTTP Relay server that Hermes Gateway connects into.

- **One bot, full Discord integration** — uses your Red bot as Hermes's native Discord adapter across guild channels, threads, and DMs
- **Flexible routing & auto-threading** — configure mention-only or free-response channels, ignored or no-thread channels, and history backfill
- **General Redbot cog control via MCP** — hosts a Streamable HTTP `/mcp` server inside Redbot so Hermes can inspect Discord servers, channels, voice state, and history, discover commands from any loaded cog (`Audio`, `Mod`, `Admin`, `FCFinance`, etc.), and run allowlisted commands directly, with independent fail-closed policies per Discord server
- **Multi-profile isolation** — route owner DMs, specific users, servers, and channels to separate Hermes profiles (`source.profile`), such as keeping your owner DM on `default` while isolating guild users in a Docker-sandboxed `sandbox` profile
- **Fail-closed access control** — guild chat requires explicit user/role allowlisting (or `allow all true`), DMs enforce owner DM policy, and MCP execution defaults to `allowlist` + read-only Discord writes unless enabled by the owner
- **Interactive Discord UX** — typing indicators, status/progress reactions, fence-safe 2000-character splitting, interactive clarify/approval buttons, media uploads, typed `/cmd` commands, and `/hermes` slash commands

See [SPEC.md](SPEC.md) for the full specification.

## Installation

```
[p]repo add nedyaR-cogs https://github.com/raydenhui/nedyaR-cogs
[p]cog install nedyaR-cogs hermes
[p]load hermes
```

## Requirements

- Red-DiscordBot 3.5+ (Python 3.11; no extra pip packages required)
- Hermes Agent (`hermes-agent` gateway with `gateway/relay` support)

## Setup

1. **Bot owner** — configure and start the local Relay server:

   ```
   [p]hermes relay secret
   [p]hermes relay status
   ```

   Running `[p]hermes relay secret` with no argument generates a 256-bit shared secret, starts the Relay server if needed, and DMs you the exact `GATEWAY_RELAY_*` variables for `~/.hermes/.env` (or prints `[p]hermes relay env` in DM on demand).

   **Docker note:** If Redbot runs inside a Docker container (for example with port mapping `42356:42356`) and Hermes Gateway runs on the Docker host, set Redbot's bind host to `0.0.0.0`:

   ```
   [p]hermes relay host 0.0.0.0
   ```

   Hermes Gateway on the host still dials `GATEWAY_RELAY_URL=ws://127.0.0.1:42356/relay`. Set `GATEWAY_RELAY_PLATFORMS=discord` and `GATEWAY_RELAY_BOT_IDS={"discord":{"botId":"<your_bot_user_id>"}}`, then start `hermes gateway`.

2. **Guild channels or DM-only mode** — choose where Hermes responds:

   - **DM-only mode:** Bot owners can DM Hermes immediately without enabling any server channel. Control other users' DM access with `[p]hermes dm policy <allowlist|optin|all|disabled>`, `[p]hermes dm allowuser`, `[p]hermes dm allowrole`, and `[p]hermesdm toggle`.
   - **Guild channels:** Enable channels, user/role permissions, and toggle Hermes on for that server:

     ```
     [p]hermes channel add #ai-chat
     [p]hermes freeresponse add #ai-chat
     [p]hermes allow user @YourUser
     [p]hermes toggle
     ```

     By default `allow_all_users` is disabled (bot owners and allowlisted users/roles can chat). To open enabled channels to everyone in the server, run `[p]hermes allow all true`.

3. **Optional slash commands** — enable Redbot's `/hermes` group (24 subcommands, safe alongside Redbot's built-in `/stop` and `/queue`):

   ```
   [p]slash enablecog hermes
   [p]slash sync
   ```

4. **Optional MCP cog control & Discord management** — connect Hermes's MCP client to Redbot's embedded `/mcp` endpoint:

   ```yaml
   # ~/.hermes/config.yaml (or ~/.hermes/profiles/<name>/config.yaml for secondary profiles)
   mcp_servers:
     redbot:
       url: "http://127.0.0.1:42356/mcp"
       headers:
         Authorization: "Bearer ${GATEWAY_RELAY_SECRET}"
       timeout: 120
   ```

   MCP permissions are **per Discord server** (fail-closed by default: every server starts disabled until enabled by the bot owner inside that server). Run `[p]hermes mcp` commands inside a server to configure that server's policy, or in a DM to configure the global `/mcp` endpoint and DM policy:

   ```
   [p]hermes mcp toggle                 # enable MCP for the current server
   [p]hermes mcp allowcog Audio         # control music only in this server
   [p]hermes mcp mode all_safe          # or allow all non-blocked cogs in this server
   [p]hermes mcp discordwrites on       # optional: allow direct send/role/channel tools
   [p]hermes mcp view
   ```

   **What `discordwrites` does:** When `off` (default), Hermes can read server info/history, discover cogs, and run allowlisted cog commands (`Audio`, etc.), while normal conversation replies still go through Relay as usual. Turning `discordwrites on` additionally unlocks direct Discord modification tools (`redbot_send_message`, `redbot_manage_role`, and `redbot_manage_channel` — creating/editing/deleting roles or channels, pinning messages, and posting to arbitrary channels).

5. **Optional multi-profile isolation (owner DM vs Docker sandbox)** — route untrusted chats to an isolated Hermes profile with a Docker terminal sandbox and no host MCP access:

   On the Hermes host, create the secondary profile and set its terminal backend to `docker`:

   ```sh
   hermes profile create sandbox
   hermes -p sandbox config set terminal.backend docker
   ```

   Leave `mcp_servers.redbot` out of `~/.hermes/profiles/sandbox/config.yaml` and do not copy `GATEWAY_RELAY_SECRET` into `~/.hermes/profiles/sandbox/.env`. Restart `hermes-gateway` so multiplex mode activates across both `default` and `sandbox` (Hermes ignores `source.profile` when only one profile exists on the host).

   Then, as bot owner in Discord, configure routing:

   ```
   [p]hermes profile owner default
   [p]hermes profile dm sandbox
   [p]hermes profile guilddefault sandbox
   [p]hermes profile view
   ```

   Precedence order:
   - **DMs:** per-user override > owner DM profile > default DM profile > unpinned (`default`).
   - **Guilds:** channel or parent-channel override > guild override > global guild default > unpinned (`default`). Guild routing is strictly location-scoped so even bot owners stay sandboxed inside shared guild channels.

   Only the bot owner can change `[p]hermes profile` rules, and `hermes profile` is hard-blocked from MCP `redbot_run_command`.

6. **Optional Economy billing (Redbot Bank usage charging)** — charge users from their official Redbot Economy / Bank balance when talking to Hermes:

   Economy billing is **disabled by default** in every server and in DMs. Enable it per server (or globally for DMs when `[p]bankset toggleglobal` is enabled):

   ```
   [p]hermes economy toggle
   [p]hermes economy rates 1 4 0.1      # credits per 1k input, output, cached-read tokens
   [p]hermes economy minbalance 5        # minimum balance required before calling Hermes
   [p]hermes economy notify reply        # off | reply | reaction | dm | button
   [p]hermes economy view
   [p]hermes economy usage
   ```

   - **Exemptions & free commands:** Bot owners are exempt by default (`[p]hermes economy exemptowners on|off`), alongside configurable exempt users (`exemptuser`) and roles (`exemptrole`). Non-LLM control commands (`/status`, `/usage`, `/new`, `/reset`, `/stop`, `/help`, `/model`, etc.) are free by default (`[p]hermes economy freecommands on|off`).
   - **Private receipts & balances (`dm` and `button`):** `[p]hermes economy notify dm` sends each charge receipt privately to the user's DM with a jump link (falling back to a `🪙` reaction if DMs are closed). `[p]hermes economy notify button` posts a compact **View receipt** button that reveals an "Only you can see this" ephemeral receipt locked to the charged user. In both private modes, insufficient-balance warnings are also DM'd first and never leak the user's balance in public channels.
   - **Metering modes (`[p]hermes economy mode auto|webhook_only|estimate_only`):** By default (`auto`), billing automatically estimates token usage from Relay message lengths (~4 chars/token) unless exact provider token telemetry arrives via Hermes outbound webhooks (`POST /relay/usage`). Run `[p]hermes economy guide` for the `hooks.outbound` snippet to add to Hermes `config.yaml`.
   - **Red Bank global vs local:** When Red Bank is local (`per-server`), guild admins (`manage_guild` / bot admins) or bot owners can manage server Economy billing; DMs do not have server bank accounts so DM billing only runs when Red Bank is set to global (managed by bot owners only).

## Commands

| Command | Level | Description |
| --- | --- | --- |
| `[p]hermes relay host <ip>` | Owner | Set Relay bind IP (`127.0.0.1` default, `0.0.0.0` for Docker) |
| `[p]hermes relay port <port>` | Owner | Set Relay port (`42356` default) |
| `[p]hermes relay gatewayid <id>` | Owner | Set expected Hermes gateway ID (`gw-redbot` default) |
| `[p]hermes relay secret [secret]` | Owner | Generate or set Relay HMAC secret (DMs snippet) |
| `[p]hermes relay autostart <on\|off>` | Owner | Auto-start Relay server when cog loads (`on` default) |
| `[p]hermes relay start \| stop \| restart` | Owner | Start, stop, or restart the Relay server |
| `[p]hermes relay status \| env` | Owner | Show connection status, or DM `.env` snippet |
| `[p]hermes dm policy <mode>` | Owner | Set DM mode: `allowlist`, `optin`, `all`, or `disabled` |
| `[p]hermes dm allowuser \| denyuser <user>` | Owner | Add/remove user from global DM allowlist |
| `[p]hermes dm allowrole \| denyrole <role>` | Owner | Add/remove role from global DM allowlist |
| `[p]hermes dm ignoreprefix <on\|off>` | Owner | Ignore DM messages starting with Redbot's command prefix (`on` default) |
| `[p]hermes dm view` | Owner | View global DM access settings |
| `[p]hermes mcp view \| toggle \| config` | Owner | View MCP policy, toggle current server MCP (or global in DM), or print YAML |
| `[p]hermes mcp endpoint <on\|off>` | Owner | Enable or disable the global `/mcp` HTTP endpoint across all scopes |
| `[p]hermes mcp mode <disabled\|allowlist\|all_safe>` | Owner | Set MCP cog command execution mode for current server (or DM default) |
| `[p]hermes mcp allowcog \| denycog \| removecog <cog>` | Owner | Allow, deny, or clear a cog for MCP execution in current scope |
| `[p]hermes mcp allowcmd \| denycmd \| removecmd <cmd>` | Owner | Allow, deny, or clear a command for MCP execution in current scope |
| `[p]hermes mcp discordwrites \| deliver <on\|off>` | Owner | Toggle direct Discord write tools (send/roles/channels) or default delivery |
| `[p]hermes mcp allowactor \| denyactor <user>` | Owner | Manage non-owner users allowed as MCP command actors in current scope |
| `[p]hermes mcp timeout <seconds>` | Owner | Set MCP command timeout (`1`-`60` seconds) for current scope |
| `[p]hermes profile view \| guide` | Owner | Show all profile routing rules, or print sandbox setup steps |
| `[p]hermes profile owner <profile\|reset>` | Owner | Route bot-owner DMs to a Hermes profile |
| `[p]hermes profile dm <profile\|reset>` | Owner | Set default profile for non-owner DMs |
| `[p]hermes profile user <user> <profile\|reset>` | Owner | Override DM profile for a specific Discord user |
| `[p]hermes profile guilddefault <profile\|reset>` | Owner | Set fallback profile for all guilds without an override |
| `[p]hermes profile guild <profile\|reset> [guild_id]` | Owner | Route current or specified guild to a profile |
| `[p]hermes profile channel <profile\|reset> [channel]` | Owner | Route a channel or thread (and child threads) to a profile |
| `[p]hermes economy view \| toggle` | All / Manager | Show Economy billing settings, or enable/disable billing |
| `[p]hermes economy rates <in> <out> [cache]` | Manager | Set credits per 1k input, output, and cached-read tokens |
| `[p]hermes economy base \| mincharge \| maxcharge \| minbalance <n>` | Manager | Set flat base fee, charge clamp, and required balance |
| `[p]hermes economy notify <off\|reply\|reaction\|dm\|button>` | Manager | Configure post-turn charge receipt notification style |
| `[p]hermes economy mode <auto\|webhook_only\|estimate_only>` | Manager | Configure exact webhook vs char-estimate metering |
| `[p]hermes economy rounding <ceil\|round\|floor>` | Manager | Configure credit rounding mode |
| `[p]hermes economy exemptowners \| freecommands <on\|off>` | Manager | Toggle bot-owner exemption and free control commands |
| `[p]hermes economy exemptuser \| unexemptuser <user>` | Manager | Exempt or unexempt a Discord user from billing |
| `[p]hermes economy exemptrole \| unexemptrole <role>` | Manager | Exempt or unexempt a guild role from billing |
| `[p]hermes economy usage [member]` | User / Manager | Show billed turns, token totals, spend, and Bank balance |
| `[p]hermes economy resetstats [member]` | Manager | Reset member or server Economy usage statistics |
| `[p]hermes economy guide` | Owner | Print Hermes `hooks.outbound` YAML for exact token metering |
| `[p]hermes toggle` | Admin | Enable/disable Hermes in this guild |
| `[p]hermes channel add \| remove \| list` | Admin | Manage enabled text channels |
| `[p]hermes freeresponse add \| remove \| list` | Admin | Channels where Hermes replies without `@mention` |
| `[p]hermes ignore add \| remove \| list` | Admin | Ignored channels (also suppresses thread creation) |
| `[p]hermes nothread add \| remove \| list` | Admin | Channels where Hermes replies inline without auto-threading |
| `[p]hermes setting <key> <value>` | Admin | Configure `mention`, `threadmention`, `autothread`, `freeautothread`, `backfill`, `backfilllimit`, `reactions`, `ignoreothermentions`, `replymode`, `allowbots`, `ignoreprefix` |
| `[p]hermes allow user \| role \| all` | Admin | Allow users/roles or toggle open guild access (`all true\|false`) |
| `[p]hermes deny user \| role` | Admin | Remove user or role from guild allowlist |
| `[p]hermes view` | Admin | Show current guild configuration |
| `[p]hermesdm toggle \| view` | User | Opt in/out of Hermes DMs (`optin` mode) or view status |
| `/hermes <subcommand>` | Discord Slash | Access `new`, `reset`, `model`, `reasoning`, `personality`, `status`, `stop`, `steer`, `queue`, `retry`, `undo`, `compress`, `title`, `resume`, `usage`, `btw`, `bg`, `branch`, `thread`, `sethome`, `approve`, `deny`, `help`, and `cmd` |

Typed Hermes slash commands (such as `/new`, `/stop`, `/model`, `/status`, `/approve`, `/branch`) sent as plain messages in authorized channels or DMs are also forwarded to Hermes.

## Development

Run the Hermes test suite (uses Docker `redbot-redbot` Python 3.11 if needed) or cross-repo wire compatibility tests:

```sh
./scripts/test.sh --cog hermes
./scripts/test.sh --cog hermes --hermes-repo /path/to/hermes-agent
./scripts/deploy-dev.sh --cog hermes --container redbot
```
