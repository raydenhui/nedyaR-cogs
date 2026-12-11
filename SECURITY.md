# Security Policy

## Supported Versions

Security fixes are applied to the latest commit on the `main` branch.

| Version | Supported |
| --- | --- |
| `main` (latest) | Yes |
| Older commits | No |

## Reporting a Vulnerability

Do not open public GitHub issues for security vulnerabilities, authorization bypasses, or leaked credentials.

Use GitHub Private Vulnerability Reporting to submit a report confidentially:

https://github.com/raydenhui/nedyaR-cogs/security/advisories/new

Include:

- The affected cog (`hermes`, `fcfinance`, or repository tooling).
- Clear steps to reproduce the issue and impact assessment.
- Any suggested fix or mitigation if known.

## Credential and Secret Hygiene

Cogs in this repository handle sensitive tokens and signing secrets. Never commit them to Git or paste them into issues, pull requests, or logs:

- **`hermes`**: Discord bot token, Relay HMAC secret (`GATEWAY_RELAY_SECRET`), embedded MCP bearer secret (`REDBOT_MCP_SECRET`), and Economy webhook HMAC secret.
- **`fcfinance`**: Google Cloud Service Account JSON private keys.

If a secret is exposed, rotate it right away:

- Regenerate Relay, MCP, or Economy secrets with `[p]hermes relay secret`, `[p]hermes mcp secret`, or `[p]hermes economy secret`.
- Revoke and recreate the compromised Google Service Account key in Google Cloud IAM.
- Reset your Discord bot token in the Discord Developer Portal if exposed.
