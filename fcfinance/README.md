# FCFinance

Manage and monitor an FFXIV Free Company treasury & workshop directly from Discord, backed by self-hosted **[CompanyLedger-Server](https://github.com/raydenhui/CompanyLedger-Server)**.

- **Native `/fc` Slash Commands & Prefix Commands** — run `/fc overview`, `ledger`, `log` (with category autocomplete), `audit`, `subs`, `sub-dispatch`, `sub-return`, `stock`, `resources`, `pending`, `loans`, and `members`, plus prefix commands `[p]fcf stock`, `resources`, and `pending`.
- **Zero-Plugin Workshop Support** — dispatch 1–4 submarine slots, log voyage returns (with optional income posting and re-dispatch), and adjust MRM / Ceruleum stock straight from Discord.
- **Interactive Submissions Queue** — inspect pending member reports and approve or reject them with 1-click interactive buttons (`/fc pending` and automated channel alerts).
- **Automatic Notifications** — poll `CompanyLedger-Server` to announce new ledger entries, returning submarines, and newly proposed member submissions.

See [SPEC.md](SPEC.md) for the full specification and setup instructions.

## Installation

```
[p]repo add nedyaR-cogs https://github.com/raydenhui/nedyaR-cogs
[p]cog install nedyaR-cogs fcfinance
[p]load fcfinance
```

## Requirements

- Red-DiscordBot 3.5+ (Python 3.11)
- A running `CompanyLedger-Server` instance and scoped `discord_bot` API key
- No external pip dependencies (`"requirements": []`)

## Quick Setup

1. In `CompanyLedger-Server` **Settings**, create an API key with scope `discord_bot`.
2. In your Discord server (as admin):
   ```
   [p]fcfinance config server https://ledger.example.com <api_key>
   [p]fcfinance setup test
   [p]fcfinance config channel #fc-finance
   [p]fcfinance config poll 5
   ```

## Development

Run the FCFinance test suite (uses Docker `redbot-redbot` Python 3.11 if needed):

```sh
./scripts/test.sh --cog fcfinance
```
