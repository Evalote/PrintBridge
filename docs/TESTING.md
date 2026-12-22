# Test & iterate workflow

## Loop (everyday)
`make test` → edit → `make test` → `/ship` (commit, push, Action builds image, update TrueNAS).
Layers, fastest first:
1. **Unit/API** — `make test`, offline, ~10 s. Fake OIDC provider covers SSO without Google/Microsoft.
2. **Browser** — `tests/test_admin_ui.py` checks in Chromium that crafted names can't run script; it is skipped unless you run `pip install playwright && playwright install chromium` in the venv (or set `CHROMIUM_PATH`). Also Playwright MCP: `/ui-check` slash command drives the real admin UI.
3. **Real CUPS** — `make e2e-cups` (Linux/VM/CI): agent → server → `lpadmin` queue.
4. **Windows** — GitHub Actions `windows-latest` job (PowerShell path). Last resort: the owner's PC with `python agent\printbridge_agent.py --server http://<truenas-ip>:8000 --code CODE` in an Administrator prompt.
5. **Staging on TrueNAS** — run a second Custom App `printbridge-staging` (port 8001, its own dataset) pulling `:sha-<commit>` before touching production data.

## Do you need a new VM?
- **Linux client VM — yes, cheap and worth it.** `vm/cloud-init.yaml` (Multipass) gives a disposable box with CUPS to run layer 3 locally; delete it after. (On TrueNAS you can also create a VM under Virtualization.)
- **Windows VM — optional.** CI's Windows runner covers most of it; a local Windows VM/Sandbox only helps for printer *driver* experiments. Windows Sandbox is built into Pro/Enterprise.
- Don't test on the production TrueNAS volume; back up the `/data` dataset (snapshot) before upgrades.

## Not yet proven
`scripts/e2e_cups.sh`, the `e2e-cups` and `agent-windows` CI jobs, and the VM file were written without CUPS/Windows/Multipass available. Expect to debug them once.
