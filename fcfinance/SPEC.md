# FCFinance Cog Specification

Version 2.0.0 — for Red-DiscordBot 3.5+ (Python 3.11+)

## 1. Overview

`fcfinance` integrates Red-DiscordBot v3 with a self-hosted **CompanyLedger-Server** instance so Free Company members and officers can check balances, monitor submarines, audit the in-game Company Chest, log transactions, and receive Discord channel notifications when new Ledger rows appear.

### Architecture

- `models.py`: Dataclasses, Gil parser (`1.5m`, `450k`, `12,500,000`), category aliases, ISO date normalization, loan tail parsing, and ledger deduplication keys.
- `server_api.py`: Async `aiohttp` client for `CompanyLedger-Server` (`/api/v1/` with Bearer `discord_bot` API keys).
- `formatting.py` & `embeds.py`: Pure embed spec builders and thin `discord.Embed` adapter.
- `poller.py` & `fcfinance.py`: Background Ledger diff tracker polling `CompanyLedger-Server`.
- `commands/`: Server URL/API key configuration, connectivity test, query commands, Chest audit, and transaction logging.

## 2. Server Setup

1. Deploy `CompanyLedger-Server` and create an API key with scope `discord_bot` in Web UI **Settings**.
2. In your Discord server (as admin), run:
   ```
   [p]fcfinance config server https://ledger.example.com <api_key>
   [p]fcfinance setup test
   ```
   (`fcfinance` deletes invoking messages containing an API key when Discord permits.)

## 3. Commands

Multi-word FFXIV names (for example `"Tataru Taru"`) must be quoted when passed as the first positional argument.

| Command | Permission | Description |
| --- | --- | --- |
| `[p]fcfinance setup test` | Admin | Verify CompanyLedger-Server health, API key auth, and overview access |
| `[p]fcfinance config server <url> [api_key]` | Admin | Set CompanyLedger-Server URL & API key (deletes key message in guilds) |
| `[p]fcfinance config clearserver` | Admin | Clear saved server URL and API key |
| `[p]fcfinance config channel [#ch]` | Admin | Set or clear Ledger notification channel |
| `[p]fcfinance config poll [min\|off]` | Admin | Configure polling interval (1–60 minutes) or disable |
| `[p]fcfinance config logrole [@role]` | Admin | Grant `audit` and `log` access to a role (omit for admin-only) |
| `[p]fcfinance config view` | Admin | Display current server settings |
| `[p]fcfinance status` (or `overview`) | Everyone | Treasury KPIs and latest Chest audit summary |
| `[p]fcfinance members` | Everyone | Member deposit shares and active compound-interest loans |
| `[p]fcfinance subs` | Everyone | Submersible ROI, 4-sub roster, MRM & Ceruleum stock |
| `[p]fcfinance recent [count]` | Everyone | Latest `1..25` Ledger transactions (default 10) |
| `[p]fcfinance web` | Everyone | Direct link to the configured CompanyLedger-Server Web UI |
| `[p]fcfinance audit <gil> [notes]` | Logger / Admin | Record an in-game Company Chest Gil audit and check variance |
| `[p]fcfinance log deposit "<member>" <gil> [details]` | Logger / Admin | Post a Member Deposit |
| `[p]fcfinance log income <category> <gil> [details]` | Logger / Admin | Post Company Income (`sub`, `mb`, `others`) |
| `[p]fcfinance log expense <category> <gil> [details]` | Logger / Admin | Post Company Expense (`sub`, `housing`, `consumables`, `fund`, `others`) |
| `[p]fcfinance log loan "<member>" <gil> [days] [details]` | Logger / Admin | Post a Member Loan with optional no-interest period |
| `[p]fcfinance log repay "<member>" <gil> [details]` | Logger / Admin | Post a Loan Repayment |

## 4. Testing

Pure-Python modules (`models`, `server_api`, `formatting`, `poller`) are tested standalone with `pytest`:

```sh
./scripts/test.sh --cog fcfinance
```
