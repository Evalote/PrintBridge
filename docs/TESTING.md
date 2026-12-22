# Test & iterate workflow

## Loop (everyday)
`make test` → edit → `make test` → push a branch → `pb-update <branch>` on the test VM → pull request.
Layers, fastest first:
1. **Unit/API** — `make test`, offline, ~10 s. Fake OIDC provider covers SSO without Google/Microsoft.
2. **Browser** — `tests/test_admin_ui.py` checks in Chromium that crafted names can't run script; it is skipped unless you run `pip install playwright && playwright install chromium` in the venv (or set `CHROMIUM_PATH`).
3. **Real CUPS** — `make e2e-cups` on the test VM or another Linux machine: the real agent installs a virtual IPP printer, prints a page and reports the job.
4. **Test VM** — [`TEST_VM.md`](TEST_VM.md): the Docker build of any branch, plus virtual printers other computers can print to.
5. **Windows** — a Windows PC against the test VM, in an Administrator prompt: `python agent\printbridge_agent.py --server http://<vm-ip>:8000 --code CODE`.
6. **Downloadable programs** — the **Downloads** workflow builds them and tests them on Windows and eight Linux distributions; see [`RELEASING.md`](RELEASING.md).

Merging to `main` publishes the `:latest` Docker image, so test the branch on the VM first.
Every published image is also tagged with its full commit hash.
Before upgrading a server people rely on, back up its `/data` volume.

## Do you need a Windows VM?
Not to begin with; any Windows PC on the same network will do. A Windows VM or Windows Sandbox (Pro/Enterprise) helps for printer *driver* experiments you want to throw away.

## Not yet proven
The Windows agent has no automated test, and no CI workflow runs the tests yet.
