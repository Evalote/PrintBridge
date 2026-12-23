# Running PrintBridge on TrueNAS SCALE

This lets you host the server on your TrueNAS box and test from your desktop
(or any other machine on your network) as a real client, instead of
everything running on one machine via `127.0.0.1`.

## Recommended: GitHub + published image (no build on TrueNAS at all)

This sidesteps the two biggest headaches with running it directly on
TrueNAS: not knowing whether your SCALE version's shell has a working
`docker` command, and having to copy source files onto the NAS at all. A
GitHub Actions workflow (already included, at
`.github/workflows/docker-publish.yml`) builds the image automatically every
time you push and publishes it to GitHub Container Registry (GHCR). TrueNAS
then just pulls a ready-made image — no build step, no source code on the NAS.

**One-time setup (I can't do this part — it needs your GitHub account):**

1. Create a new repository on github.com (public or private, either works).
2. From your machine, in the `printbridge` folder:
   ```bash
   git init
   git add .
   git commit -m "Initial commit"
   git branch -M main
   git remote add origin https://github.com/<your-username>/<your-repo-name>.git
   git push -u origin main
   ```
3. Go to your repo's **Actions** tab on GitHub — you should see "Build and
   publish Docker image" running (it triggers automatically on that push).
   Wait for it to finish (a minute or two).
4. Go to your repo's main page → the **Packages** section in the right
   sidebar. You should see a new package — that's your built image, at
   `ghcr.io/<your-username>/<your-repo-name>:latest`.
5. **If your repo is public but the package shows as private**: click into
   the package → Package settings → change visibility to Public. Otherwise
   TrueNAS won't be able to pull it without you also setting up a registry
   login on TrueNAS, which is extra complexity worth avoiding for this.

**On TrueNAS**, in the web UI: Apps → Discover Apps → Custom App, then:
- **Application Name**: `printbridge`
- **Image Repository**: `ghcr.io/<your-username>/<your-repo-name>`
- **Image Tag**: `latest`
- **Container Port**: `8000`, **Node Port**: `8000` (or your choice)
- **Storage**: Host Path Volume — Host Path: a dataset like
  `/mnt/<pool>/printbridge/data`, Mount Path: `/data`

Save/deploy. From now on, any time you push a code change to GitHub, the
image rebuilds automatically — you'd just need to tell TrueNAS's Apps UI to
redeploy/pull the new `latest` tag (there's a "redeploy" or "pull" action in
the app's menu, or delete and re-add it pointing at the same image).

**I couldn't test this end-to-end** — I have no way to create a real GitHub
repo or watch an Actions run from this sandbox. The workflow YAML is a
standard, well-established pattern, but you'll be the first to actually run
it. If step 3 fails, copy me the error from the Actions log and I'll fix it.

## Alternative: build directly on TrueNAS or another machine

If you'd rather skip GitHub entirely, the previous approach still works —
copy the folder onto TrueNAS via SMB and either SSH in and run
`docker compose up -d --build` directly, or build+push the image manually
from any machine with Docker. Both are covered below.

## Get the files onto TrueNAS (only needed for the alternative above)

Easiest way: TrueNAS is a NAS, so use its existing SMB/NFS share. Copy the
whole `printbridge` folder onto any dataset (e.g. create one at
`/mnt/<pool>/printbridge`) using Finder/Explorer like any network drive.

## Alternative A: SSH in and use Docker Compose directly

1. Enable SSH on TrueNAS (System Settings → Services → SSH → start it, and
   make sure it's allowed for your user), then:
   ```bash
   ssh your-username@<truenas-ip>
   cd /mnt/<pool>/printbridge
   docker compose up -d --build
   ```
2. Check it started: `docker compose logs -f` (Ctrl+C to stop watching, this
   doesn't stop the server).
3. From your desktop, open `http://<truenas-ip>:8000/` — that's your real
   cross-machine test.

If step 1 says `docker: command not found`, your SCALE version doesn't
expose it — use Alternative B instead.

## Alternative B: TrueNAS Apps UI with a Docker Hub image

This works regardless of SCALE version, but needs the image built and
published somewhere TrueNAS can pull it from (a Docker Hub account is the
easiest free option).

1. **Build and push the image** — from any machine with Docker installed
   (your desktop, most likely):
   ```bash
   cd printbridge
   docker build -t <your-dockerhub-username>/printbridge:latest .
   docker login
   docker push <your-dockerhub-username>/printbridge:latest
   ```
2. **In the TrueNAS web UI**: Apps → Discover Apps → Custom App (top right).
3. Fill in:
   - **Application Name**: `printbridge`
   - **Image Repository**: `<your-dockerhub-username>/printbridge`
   - **Image Tag**: `latest`
   - **Container Port**: `8000`, **Node Port**: `8000` (or whatever port
     you'd like it reachable on)
   - **Storage**: add a Host Path Volume — Host Path: a dataset like
     `/mnt/<pool>/printbridge/data`, Mount Path: `/data`
   - **Environment Variables**: not required — `PRINTBRIDGE_DATA_DIR` is
     already set to `/data` inside the image
4. Save/deploy. TrueNAS will pull the image and start it.
5. From your desktop: `http://<truenas-ip>:<node-port>/`

## Testing from your desktop once it's running

- **Admin console**: `http://<truenas-ip>:8000/` — add a printer with a real
  address, copy its code.
- **Agent**: on your desktop, from an Administrator PowerShell:
  ```powershell
  python agent\printbridge_agent.py --server http://<truenas-ip>:8000 --code <CODE>
  ```
  This is the real test this setup is for — the agent now has to reach the
  server over your actual LAN instead of talking to itself.

## Things worth checking if it doesn't connect

- **TrueNAS firewall / network**: make sure port 8000 (or whatever you
  chose) isn't blocked. TrueNAS SCALE doesn't enable a firewall by default,
  but your router or a security appliance on the network might still block
  it.
- **Correct IP**: use TrueNAS's actual LAN IP (System Settings → General, or
  `ip addr` via SSH), not `127.0.0.1` or a Tailscale/VPN address unless
  your desktop is on that same network.
- **Turn login on**: the console is open until an auth method exists. Create the
  first account (it becomes the admin) in the setup guide right after deploying, and
  don't expose port 8000 to the open internet.
