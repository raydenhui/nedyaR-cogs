# nedyaR-cogs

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
| `hermes` | Native [Hermes Agent](https://hermes-agent.nousresearch.com/) Discord integration (Relay WebSocket/HTTP + embedded MCP server for Redbot cog control) | None | [README](hermes/README.md) · [SPEC](hermes/SPEC.md) |
| `fcfinance` | FFXIV Free Company treasury ledger sync with Google Sheets (`Astrovalian Finance Report` schema) | `cryptography` | [README](fcfinance/README.md) · [SPEC](fcfinance/SPEC.md) |

## Development

Run the full test suite (uses Docker `redbot-redbot` Python 3.11 if needed; see [docs/testing.md](docs/testing.md)):

```sh
./scripts/test.sh
```

## License

Apache-2.0
