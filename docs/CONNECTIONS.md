# Suggested connections for Claude Code

| Connection | Why | Setup |
|---|---|---|
| **GitHub** (`gh` CLI) | watch Actions, read failures, open PRs, manage the GHCR package | `gh auth login`. Never paste tokens into chat or commit them. |
| **Playwright MCP** | real-browser UI testing; closes the biggest untested area | not configured in this repository; add it to your own setup (needs Node + `npx playwright install chromium`) |
| **Docker** | `make docker-test`, local compose runs | Docker Desktop/Engine on the dev machine |
| **Multipass or Windows Sandbox** | disposable client VMs | see docs/TESTING.md |
| **SSH to TrueNAS** (optional) | pull container logs (`docker logs`/app_lifecycle.log) without screenshots | prefer a read-only API key |
| **TrueNAS API / MCP** (optional, later) | trigger app upgrades, snapshots | create a scoped API key in TrueNAS; store in env, not repo |
| Google Workspace / Entra test tenants (later) | the only way to verify real SSO | free Entra dev tenant; Google Cloud OAuth client in test mode |

This repository ships no `.mcp.json` or `.claude/` settings. Everything above is optional.
