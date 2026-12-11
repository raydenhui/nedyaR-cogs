# nedyaR-cogs

A collection of cogs for [Red-DiscordBot](https://github.com/Cog-Creators/Red-DiscordBot) v3.

## Cogs

### Hermes

Native [Hermes Agent](https://hermes-agent.nousresearch.com/) Discord integration embedded inside your Red bot. Instead of running a second standalone Discord bot token for Hermes, the cog hosts a local authenticated WebSocket + HTTP Relay server that Hermes Gateway connects into.

- **One bot, full Discord integration** — uses your Red bot as Hermes's native Discord adapter across guild channels, threads, and DMs
- **Flexible routing & auto-threading** — configure mention-only or free-response channels, ignored or no-thread channels, and history backfill
- **General Redbot cog control via MCP** — hosts a Streamable HTTP `/mcp` server inside Redbot so Hermes can inspect Discord servers, channels, voice state, and history, discover commands from any loaded cog (`Audio`, `Mod`, `Admin`, `FCFinance`, etc.), and run allowlisted commands directly
- **Fail-closed access control** — guild chat requires explicit user/role allowlisting (or `allow all true`), DMs enforce owner DM policy, and MCP execution defaults to `allowlist` + read-only Discord writes unless enabled by the owner
- **Interactive Discord UX** — typing indicators, status/progress reactions, fence-safe 2000-character splitting, interactive clarify/approval buttons, media uploads, typed `/cmd` commands, and `/hermes` slash commands

See [hermes/SPEC.md](hermes/SPEC.md) for the full specification.

#### Installation

```
[p]repo add nedyaR-cogs https://github.com/raydenhui/nedyaR-cogs
[p]cog install nedyaR-cogs hermes
[p]load hermes
```

#### Requirements

- Red-DiscordBot 3.5+ (Python 3.11; no extra pip packages required)
- Hermes Agent (`hermes-agent` gateway with `gateway/relay` support)

#### Setup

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

2. **Guild admin** — enable channels, permissions, and toggle Hermes on:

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

4. **Optional MCP Cog Control & Discord management** — connect Hermes's MCP client to Redbot's embedded `/mcp` endpoint:

   ```yaml
   # ~/.hermes/config.yaml (run [p]hermes mcp config to print)
   mcp_servers:
     redbot:
       url: "http://127.0.0.1:42356/mcp"
       headers:
         Authorization: "Bearer ${GATEWAY_RELAY_SECRET}"
       timeout: 120
   ```

   MCP defaults to fail-closed (`command_mode: allowlist`, empty allowlists, `discordwrites: off`). As bot owner, grant access selectively:

   ```
   [p]hermes mcp allowcog Audio          # control music only
   [p]hermes mcp mode all_safe           # or allow all non-blocked cogs
   [p]hermes mcp discordwrites on        # optional: allow direct send/role/channel tools
   [p]hermes mcp view
   ```

#### Commands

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
| `[p]hermes dm view` | Owner | View global DM access settings |
| `[p]hermes mcp view \| toggle \| config` | Owner | View MCP policy, toggle `/mcp`, or print YAML config |
| `[p]hermes mcp mode <disabled\|allowlist\|all_safe>` | Owner | Set MCP cog command execution mode |
| `[p]hermes mcp allowcog \| denycog \| removecog <cog>` | Owner | Allow, deny, or clear a cog for MCP execution |
| `[p]hermes mcp allowcmd \| denycmd \| removecmd <cmd>` | Owner | Allow, deny, or clear a command for MCP execution |
| `[p]hermes mcp discordwrites \| deliver <on\|off>` | Owner | Toggle direct Discord writes or default channel delivery |
| `[p]hermes mcp allowactor \| denyactor <user>` | Owner | Manage non-owner users allowed as MCP command actors |
| `[p]hermes mcp timeout <seconds>` | Owner | Set MCP command timeout (`1`-`60` seconds) |
| `[p]hermes toggle` | Admin | Enable/disable Hermes in this guild |
| `[p]hermes channel add \| remove \| list` | Admin | Manage enabled text channels |
| `[p]hermes freeresponse add \| remove \| list` | Admin | Channels where Hermes replies without `@mention` |
| `[p]hermes ignore add \| remove \| list` | Admin | Ignored channels (also suppresses thread creation) |
| `[p]hermes nothread add \| remove \| list` | Admin | Channels where Hermes replies inline without auto-threading |
| `[p]hermes setting <key> <value>` | Admin | Configure `mention`, `threadmention`, `autothread`, `freeautothread`, `backfill`, `backfilllimit`, `reactions`, `ignoreothermentions`, `replymode`, `allowbots` |
| `[p]hermes allow user \| role \| all` | Admin | Allow users/roles or toggle open guild access (`all true\|false`) |
| `[p]hermes deny user \| role` | Admin | Remove user or role from guild allowlist |
| `[p]hermes view` | Admin | Show current guild configuration |
| `[p]hermesdm toggle \| view` | User | Opt in/out of Hermes DMs (`optin` mode) or view status |
| `/hermes <subcommand>` | Discord Slash | Access `new`, `reset`, `model`, `reasoning`, `personality`, `status`, `stop`, `steer`, `queue`, `retry`, `undo`, `compress`, `title`, `resume`, `usage`, `btw`, `bg`, `branch`, `thread`, `sethome`, `approve`, `deny`, `help`, and `cmd` |

Typed Hermes slash commands (such as `/new`, `/stop`, `/model`, `/status`, `/approve`, `/branch`) sent as plain messages in authorized channels or DMs are also forwarded to Hermes.

#### Development

Run all automated tests (uses Docker `redbot-redbot` Python 3.11 if needed) or cross-repo wire compatibility tests:

```
./scripts/test.sh
./scripts/test.sh --cog hermes
./scripts/test.sh --cog hermes --hermes-repo /path/to/hermes-agent
./scripts/deploy-dev.sh --cog hermes --container redbot
```

### FCFinance

Manage and monitor an FFXIV Free Company Google Sheet ledger (designed for the **Astrovalian Finance Report** schema) directly from Discord.

- **Treasury & ROI queries** — check Chest Gil, Member Deposit shares, Active Compound-Interest Loans, and Submersible ROI/MRM stock with `[p]fcf status`, `members`, `subs`, and `recent`
- **In-game Chest Audits** — run `[p]fcf audit 24.8m` to update manual audit cells (`Overview!B58:D58, H58`) and immediately check formula variance
- **Direct transaction logging** — append Deposits, Income, Expenses, Loans, and Repayments straight into `FormRecord(Current)` (`[p]fcf log ...`)
- **Automatic Ledger notifications** — optionally poll the `Ledger` tab and post color-coded embeds when new entries arrive

See [fcfinance/SPEC.md](fcfinance/SPEC.md) for the full specification and Google Service Account setup steps.

#### Installation

```
[p]repo add nedyaR-cogs https://github.com/raydenhui/nedyaR-cogs
[p]cog install nedyaR-cogs fcfinance
[p]load fcfinance
```

#### Quick Setup

1. Share your Google Sheet as **Editor** with a Google Service Account email.
2. **Bot owner** (recommended in DMs):
   ```
   [p]fcfinance setup serviceaccount
   ```
   Attach your Service Account `.json` key or paste it inline.
3. **Guild admin**:
   ```
   [p]fcfinance config sheet <spreadsheet_id_or_url>
   [p]fcfinance setup test
   [p]fcfinance config channel #fc-finance
   [p]fcfinance config poll 5
   ```

#### Development

```
pytest fcfinance/tests -v
```

## License

Apache-2.0
