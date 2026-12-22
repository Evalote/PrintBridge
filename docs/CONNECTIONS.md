# Suggested connections for Claude Code

| Connection | Why | Setup |
|---|---|---|
| **GitHub** (`gh` CLI or GitHub MCP in `.mcp.json`) | watch Actions, read failures, open PRs, manage the GHCR package | `gh auth login` (preferred) — or export `GITHUB_PAT` with repo+packages scope. Never paste tokens into chat or commit them. |
| **Playwright MCP** | real-browser UI testing (`/ui-check`); closes the biggest untested area | `.mcp.json` already includes it; needs Node + `npx playwright install chromium` |
| **Docker** | `make docker-test`, local compose runs | Docker Desktop/Engine on the dev machine |
| **Multipass or Windows Sandbox** | disposable client VMs | see docs/TESTING.md |
| **SSH to TrueNAS** (optional) | pull container logs (`docker logs`/app_lifecycle.log) without screenshots | prefer a read-only API key |
| **TrueNAS API / MCP** (optional, later) | trigger app upgrades, snapshots | create a scoped API key in TrueNAS; store in env, not repo |
| Google Workspace / Entra test tenants (later) | the only way to verify real SSO | free Entra dev tenant; Google Cloud OAuth client in test mode |

`.claude/settings.json` pre-approves safe commands (`make`, pytest, read-only git/gh) and denies reading local data dirs.
