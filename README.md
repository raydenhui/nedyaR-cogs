# nedyaR-cogs

[![CI](https://github.com/raydenhui/nedyaR-cogs/actions/workflows/ci.yml/badge.svg)](https://github.com/raydenhui/nedyaR-cogs/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-3776ab.svg)](https://www.python.org/)
[![Red-DiscordBot](https://img.shields.io/badge/Red--DiscordBot-v3.5%2B-red.svg)](https://github.com/Cog-Creators/Red-DiscordBot)

A collection of cogs for [Red-DiscordBot](https://github.com/Cog-Creators/Red-DiscordBot) v3.5+.

## Installing Cogs

Make sure Red's `downloader` cog is loaded, then add this repository and install any cog listed below:

```
[p]load downloader
[p]repo add nedyaR-cogs https://github.com/raydenhui/nedyaR-cogs
[p]cog install nedyaR-cogs <cog>
[p]load <cog>
```

Replace `[p]` with your bot's command prefix (for example `!`) and `<cog>` with a name from the table below. Each cog has its own README with setup instructions and commands.

## Cogs

| Cog | Description | Requirements | Docs |
| --- | --- | --- | --- |
| `hermes` | Native [Hermes Agent](https://hermes-agent.nousresearch.com/) Discord integration (Relay WebSocket/HTTP, embedded MCP cog control, multi-profile routing, and Economy usage billing) | None | [README](hermes/README.md) · [SPEC](hermes/SPEC.md) |
| `fcfinance` | FFXIV Free Company treasury ledger cog backed by self-hosted [CompanyLedger-Server](https://github.com/raydenhui/CompanyLedger-Server) | None | [README](fcfinance/README.md) · [SPEC](fcfinance/SPEC.md) |

## Development

Run the full test suite (uses Docker `redbot-redbot` Python 3.11 if needed; see [docs/testing.md](docs/testing.md)):

```sh
./scripts/test.sh
```

## License

Apache-2.0
