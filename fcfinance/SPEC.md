# FCFinance Cog Specification

Version 1.0.0 — for Red-DiscordBot 3.5+ (Python 3.11+)

## 1. Overview

`fcfinance` integrates Red-DiscordBot v3 with the **Astrovalian Finance Report** Google Sheets workbook so Free Company members and officers can check balances, monitor submarines, audit the in-game Company Chest, log transactions, and receive Discord channel notifications when new Ledger rows appear.

### Architecture

- `models.py`: Dataclasses, Gil parser (`1.5m`, `450k`, `24,814,682`), sheet parsers, and exact 27-column `FormRecord(Current)` row builder.
- `auth.py`: Pure-Python RS256 Service Account JWT signer (`cryptography`) and cached OAuth2 bearer token provider.
- `api.py`: Async `aiohttp` client for Google Sheets API v4 (`values:batchGet`, `values:batchUpdate`, `values:append`).
- `server_api.py`: Async `aiohttp` client for `CompanyLedger-Server` (`/api/v1/` with `Bearer` API keys).
- `formatting.py` & `embeds.py`: Pure embed spec builders and thin `discord.Embed` adapter.
- `poller.py` & `fcfinance.py`: Background Ledger diff tracker supporting both backends (`sheets` and `server`).
- `commands/`: Owner credential setup, guild configuration, query commands, Chest audit, and transaction logging.

## 2. Google Cloud Service Account Setup

1. In [Google Cloud Console](https://console.cloud.google.com/), create or select a project and enable the **Google Sheets API**.
2. Go to **IAM & Admin → Service Accounts**, create a service account, and download a JSON key.
3. Open your Google Sheet and click **Share** → add the service account email (`client_email` in the JSON) as **Editor**.
4. In Discord DMs with your bot, run:
   ```
   [p]fcfinance setup serviceaccount
   ```
   and attach the JSON key file (or paste the JSON contents).
5. In your Discord server:
   ```
   [p]fcfinance config sheet <spreadsheet_id_or_url>
   [p]fcfinance setup test
   ```

## 3. Sheet Contract

The cog reads from `Overview`, `Members`, `Submarines`, and `Ledger` and writes strictly to editable ranges so sheet formulas remain intact:

- **Company Chest Audit**: writes only `Overview!B58:D58` (`Audit Date`, `Audited By`, `Actual In-Game Chest`) and `Overview!H58` (`Audit Notes`), then reads back formula-computed `Overview!E58:G58` (`Ledger Expected`, `Variance`, `Audit Status`).
- **Transactions**: appends a 27-column row (`A:AA`) to `FormRecord(Current)` with legacy columns `P:S` left blank.
- **Submarines**: helper `update_submarines` writes only `Submarines!B11:H14` and consumables `A19, C19:F19`, leaving formulas `B19`, `G19`, and row 15 intact.

## 4. Commands

Multi-word FFXIV names (for example `"nedyaR Sol"`) must be quoted when passed as the first positional argument.

| Command | Permission | Description |
| --- | --- | --- |
| `[p]fcfinance setup serviceaccount [json]` | Owner | Store Google Service Account credentials (deletes message in guilds) |
| `[p]fcfinance setup clearaccount` | Owner | Remove stored credentials |
| `[p]fcfinance setup test` | Owner | Verify OAuth2 token & sheet tab access |
| `[p]fcfinance config backend [sheets\|server]` | Admin | Select or view the guild ledger backend |
| `[p]fcfinance config server <url> [api_key]` | Admin | Set CompanyLedger-Server URL & API key (deletes key message in guilds) |
| `[p]fcfinance config clearserver` | Admin | Clear server URL/API key and revert to `sheets` |
| `[p]fcfinance config sheet <id_or_url>` | Admin | Link server Google Sheet ID or URL |
| `[p]fcfinance config form [url]` | Admin | Set or clear submission Google Form URL |
| `[p]fcfinance config channel [#ch]` | Admin | Set or clear Ledger notification channel |
| `[p]fcfinance config poll [min\|off]` | Admin | Configure polling interval (1–60 minutes) or disable |
| `[p]fcfinance config logrole [@role]` | Admin | Grant `audit` and `log` access to a role (omit for admin-only) |
| `[p]fcfinance config view` | Admin | Display current server settings |
| `[p]fcfinance status` (or `overview`) | Everyone | Treasury KPIs and latest Chest audit summary |
| `[p]fcfinance members` | Everyone | Member deposit shares and active compound-interest loans |
| `[p]fcfinance subs` | Everyone | Submersible ROI, 4-sub roster, MRM & Ceruleum stock |
| `[p]fcfinance recent [count]` | Everyone | Latest `1..25` Ledger transactions (default 10) |
| `[p]fcfinance form` | Everyone | Direct links to Submission Form & Sheet |
| `[p]fcfinance audit <gil> [notes]` | Logger / Admin | Record an in-game Company Chest Gil audit and check variance |
| `[p]fcfinance log deposit "<member>" <gil> [details]` | Logger / Admin | Append a Member Deposit |
| `[p]fcfinance log income <category> <gil> [details]` | Logger / Admin | Append Company Income (`sub`, `mb`, `others`) |
| `[p]fcfinance log expense <category> <gil> [details]` | Logger / Admin | Append Company Expense (`sub`, `housing`, `consumables`, `fund`, `others`) |
| `[p]fcfinance log loan "<member>" <gil> [days] [details]` | Logger / Admin | Append a Member Loan with optional no-interest period |
| `[p]fcfinance log repay "<member>" <gil> [details]` | Logger / Admin | Append a Loan Repayment |

## 5. Testing

Pure-Python modules (`models`, `auth`, `api`, `formatting`, `poller`) are tested standalone with `pytest`:

```sh
python3 -m pytest fcfinance/tests -v
```
