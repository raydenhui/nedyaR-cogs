# nedyaR-cogs

A collection of cogs for [Red-DiscordBot](https://github.com/Cog-Creators/Red-DiscordBot) v3.

## Cogs

### Hermes

Link a [Hermes agent](https://hermes-agent.nousresearch.com/) API server to a Discord text channel and chat with the agent through your Red bot.

- **One channel per guild** — an admin assigns a text channel; the agent responds to messages there
- **Two trigger modes** — respond to every message (`all`) or only to mentions/replies (`mention`)
- **Server-side conversation state** — conversations are managed by the Hermes gateway through named `/v1/responses` conversations; nothing is stored client-side beyond a conversation identifier
- **Robust delivery** — per-channel request locking, typing indicators, paginated replies, and friendly error messages

See [hermes/SPEC.md](hermes/SPEC.md) for the full specification.

#### Installation

```
[p]repo add nedyaR-cogs https://github.com/nedyaR/nedyaR-cogs
[p]cog install nedyaR-cogs hermes
[p]load hermes
```

#### Requirements

- Red-DiscordBot 3.5+ (Python 3.11)
- A running Hermes agent gateway with the API server enabled ([docs](https://hermes-agent.nousresearch.com/docs/user-guide/features/api-server))

#### Setup

1. **Bot owner** — point the cog at your gateway:

   ```
   [p]hermes api url http://127.0.0.1:8642
   [p]hermes api key <your-bearer-key>
   [p]hermes api test
   ```

   `[p]hermes api test` calls the gateway's `/health` endpoint and reports success or the exact failure.

2. **Guild admin** — assign a channel and enable:

   ```
   [p]hermes channel #ai-chat
   [p]hermes mode all
   [p]hermes toggle
   ```

   The conversation starts fresh whenever the channel is reassigned, or on demand with `[p]hermes reset`.

#### Commands

| Command | Level | Description |
| --- | --- | --- |
| `[p]hermes api url <url>` | Owner | Set the API server URL |
| `[p]hermes api key <key>` | Owner | Set the bearer key (the command message is deleted) |
| `[p]hermes api test` | Owner | Test the connection via `/health` |
| `[p]hermes channel [#channel]` | Admin | Assign/unassign the agent's channel |
| `[p]hermes toggle` | Admin | Enable/disable the agent in this server |
| `[p]hermes mode [all\|mention]` | Admin | Set or view the trigger mode |
| `[p]hermes reset` | Admin | Start a fresh conversation |
| `[p]hermes view` | Admin | Show current settings |

#### Behavior notes

- The bot never responds to other bots, DMs, or command invocations.
- In `mention` mode the bot answers direct mentions (`<@id>` and `<@!id>`, stripped before sending) and replies to its own messages.
- Replies longer than 2000 characters are automatically paginated.
- If the gateway returns an error, times out, or is unreachable, the bot posts a human-readable message in the channel instead of failing silently.

#### Development

Run the test suite (requires Red-DiscordBot, which needs Python 3.11):

```
py -3.11 -m pytest hermes/tests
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
