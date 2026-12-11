# FCFinance

Manage and monitor an FFXIV Free Company treasury ledger directly from Discord, backed by self-hosted **[CompanyLedger-Server](https://github.com/raydenhui/CompanyLedger-Server)**.

- **Treasury & ROI queries** — check Chest Gil, Member Deposit shares, Active Compound-Interest Loans, and Submersible ROI/MRM stock with `[p]fcf status`, `members`, `subs`, and `recent`.
- **In-game Chest Audits** — run `[p]fcf audit 12.5m` to record Chest Gil and immediately check ledger variance.
- **Direct transaction logging** — post Deposits, Income, Expenses, Loans, and Repayments straight to `CompanyLedger-Server` (`[p]fcf log ...`).
- **Automatic Ledger notifications** — optionally poll the Ledger and post color-coded embeds when new entries arrive.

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
