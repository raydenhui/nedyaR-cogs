# FCFinance

Manage and monitor an FFXIV Free Company treasury ledger directly from Discord — works with self-hosted **[CompanyLedger-Server](https://github.com/raydenhui/CompanyLedger-Server)** or temporarily with **Google Sheets** (`Astrovalian Finance Report` schema).

- **Dual backend per server:** Choose `server` (`CompanyLedger-Server` REST API + scoped `discord_bot` API key) or `sheets` (Google Service Account + Sheets v4).
- **Treasury & ROI queries** — check Chest Gil, Member Deposit shares, Active Compound-Interest Loans, and Submersible ROI/MRM stock with `[p]fcf status`, `members`, `subs`, and `recent`.
- **In-game Chest Audits** — run `[p]fcf audit 24.8m` to record Chest Gil and immediately check ledger variance.
- **Direct transaction logging** — append Deposits, Income, Expenses, Loans, and Repayments straight to your backend (`[p]fcf log ...`).
- **Automatic Ledger notifications** — optionally poll the Ledger and post color-coded embeds when new entries arrive.

See [SPEC.md](SPEC.md) for the full specification and setup instructions for both backends.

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

### Option A: Self-Hosted `CompanyLedger-Server` (Recommended)

1. In `CompanyLedger-Server` **Settings**, create an API key with scope `discord_bot`.
2. In your Discord server (as admin):
   ```
   [p]fcfinance config server https://ledger.example.com <api_key>
   [p]fcfinance setup test
   [p]fcfinance config channel #fc-finance
   [p]fcfinance config poll 5
   ```

### Option B: Temporary Google Sheets Backend

1. Share your Google Sheet as **Editor** with a Google Service Account email.
2. **Bot owner** (recommended in DMs):
   ```
   [p]fcfinance setup serviceaccount
   ```
   Attach your Service Account `.json` key or paste it inline.
3. **Guild admin**:
   ```
   [p]fcfinance config backend sheets
   [p]fcfinance config sheet <spreadsheet_id_or_url>
   [p]fcfinance setup test
   ```

## Development

Run the FCFinance test suite (uses Docker `redbot-redbot` Python 3.11 if needed):

```sh
./scripts/test.sh --cog fcfinance
```
