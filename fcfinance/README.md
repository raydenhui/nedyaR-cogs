# FCFinance

Manage and monitor an FFXIV Free Company Google Sheet ledger (designed for the **Astrovalian Finance Report** schema) directly from Discord.

- **Treasury & ROI queries** — check Chest Gil, Member Deposit shares, Active Compound-Interest Loans, and Submersible ROI/MRM stock with `[p]fcf status`, `members`, `subs`, and `recent`
- **In-game Chest Audits** — run `[p]fcf audit 24.8m` to update manual audit cells (`Overview!B58:D58, H58`) and immediately check formula variance
- **Direct transaction logging** — append Deposits, Income, Expenses, Loans, and Repayments straight into `FormRecord(Current)` (`[p]fcf log ...`)
- **Automatic Ledger notifications** — optionally poll the `Ledger` tab and post color-coded embeds when new entries arrive

See [SPEC.md](SPEC.md) for the full specification and Google Service Account setup steps.

## Installation

```
[p]repo add nedyaR-cogs https://github.com/raydenhui/nedyaR-cogs
[p]cog install nedyaR-cogs fcfinance
[p]load fcfinance
```

## Requirements

- Red-DiscordBot 3.5+ (Python 3.11)
- `cryptography` (declared in `info.json` and installed automatically by Redbot Downloader)

## Quick Setup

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

## Development

Run the FCFinance test suite (uses Docker `redbot-redbot` Python 3.11 if needed):

```sh
./scripts/test.sh --cog fcfinance
```
