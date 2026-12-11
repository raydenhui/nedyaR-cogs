## Summary

<!-- What changed and why. Link related issues (e.g. Closes #123 or Refs #123). -->

## Verification

- [ ] `./scripts/test.sh` passes
- [ ] Cross-repo wire tests pass (if Relay or MCP protocol changed: `./scripts/test.sh --cog hermes --hermes-repo <path>`)
- [ ] Live Discord check done (or not needed for this change; see `docs/testing.md`)

## Checklist (check what applies)

- [ ] Added or updated unit/integration tests for new pure logic and protocol paths
- [ ] Kept `hermes/info.json` `"requirements": []` and pure modules free of `discord`/`redbot` imports
- [ ] Updated `<cog>/README.md`, `<cog>/SPEC.md`, root `README.md`, and/or `AGENTS.md` (if behavior, setup, or invariants changed)
- [ ] Confirmed no tokens, secrets, `.env` files, or service account JSONs are included
