# FCFinance Cog Specification

Version 2.0.0 — for Red-DiscordBot 3.5+ (Python 3.11+)

## 1. Overview

`fcfinance` integrates Red-DiscordBot v3 with a self-hosted **CompanyLedger-Server** instance so Free Company members and officers can check balances, monitor submarines, audit the in-game Company Chest, log transactions, and receive Discord channel notifications when new Ledger rows appear.

### Architecture

- `models.py`: Dataclasses, Gil parser (`1.5m`, `450k`, `12,500,000`), category aliases, ISO date normalization, and ledger deduplication keys.
- `server_api.py`: Async `aiohttp` client for `CompanyLedger-Server` (`/api/v1/` with Bearer `discord_bot` API keys).
- `formatting.py` & `embeds.py`: Pure embed spec builders and thin `discord.Embed` adapter.
- `poller.py` & `fcfinance.py`: Background Ledger diff tracker polling `CompanyLedger-Server`. Returning submarines whose voyage completion times fall within 10 minutes (`600` seconds) of the previous unseen submarine are grouped and posted as one combined Discord embed after the last submarine in the group completes.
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
| `[p]fcfinance config fc [id_or_slug\|default]` | Admin | View, list, set, or reset the Free Company workspace (`X-FC-ID`) |
| `[p]fcfinance config clearserver` | Admin | Clear saved server URL, API key, and FC workspace |
| `[p]fcfinance config channel [#ch]` | Admin | Set or clear Ledger notification channel |
| `[p]fcfinance config poll [min\|off]` | Admin | Configure polling interval (1–60 minutes) or disable |
| `[p]fcfinance config logrole [@role]` | Admin | Grant logger permissions to a role (omit for admin-only) |
| `[p]fcfinance config view` | Admin | Display current server settings |
| `[p]fcfinance status` / `/fc overview` | Everyone | Treasury KPIs, FC savings goal bar, pending badge & latest Chest audit |
| `[p]fcfinance members` / `/fc members` | Everyone | Member deposit balances, withdrawals, and shares |
| `[p]fcfinance subs` / `/fc subs` | Everyone | Submersible ROI, 4-sub roster, MRM & Ceruleum stock |
| `[p]fcfinance recent [count]` / `/fc ledger` | Everyone | Latest `1..25` Ledger transactions (default 10) |
| `[p]fcfinance stock [mrm_delta] [cer_delta] [expense]` / `/fc stock` | Everyone / Logger | View or adjust MRM, Ceruleum Tanks, and FC Credits |
| `[p]fcfinance resources` / `/fc resources` | Everyone / Logger | View or update FC Chest resource watchlist items |
| `[p]fcfinance pending` / `/fc pending` | Everyone / Logger | List pending submissions with Approve / Reject interactive buttons |
| `/fc sub-dispatch <slot> <name> [duration] ...` | Logger / Admin | Configure or manually dispatch submarine slot `1..4` |
| `/fc sub-return <slot> [salvage] [loot] [next_duration]` | Logger / Admin | Record returned voyage with optional income entry & re-dispatch |
| `[p]fcfinance web` | Everyone | Direct link to the configured CompanyLedger-Server Web UI |
| `[p]fcfinance link <code>` / `/fc link <code>` | Everyone | Bind your Discord user to your Web UI account via 10-minute one-time code |
| `[p]fcfinance unlink` / `/fc unlink` | Everyone | Unbind your Discord user from `CompanyLedger-Server` |
| `[p]fcfinance me` / `/fc me` | Everyone | Show your bound character summary, deposits, and pending proposals |
| `[p]fcfinance submit <kind> <amount> ...` / `/fc submit` | Linked Member | Submit a pending ledger proposal (`deposit`, `withdraw`, `income`, `expense`) |
| `[p]fcfinance audit <gil> [notes]` / `/fc audit` | Logger / Admin | Record an in-game Company Chest Gil audit and check variance |
| `[p]fcfinance log ...` / `/fc log` | Logger / Admin | Post Deposit, Withdrawal, Income, or Expense (`450k`, `1.5m`) |

Active server `admin` and `officer` profiles linked via `/fc link` are also recognized as authorized Discord loggers by `can_log_member`, and audits, stock updates, direct transactions, and submission reviews automatically attribute to the caller's bound character name.

## 4. Testing

Pure-Python modules (`models`, `server_api`, `formatting`, `poller`) are tested standalone with `pytest`:

```sh
./scripts/test.sh --cog fcfinance
```
