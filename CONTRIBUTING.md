# Contributing to PrintBridge

Thanks for helping. PrintBridge is an early prototype, so bug reports from real
printers and real networks are as useful as code.

## Report a bug

Open an [issue](https://github.com/Evalote/PrintBridge/issues) with:

- what you did, what you expected and what happened
- the operating system of the server and of the device running the agent
- the printer model and the type of address (`ipp://` or `socket://`)
- the agent's output or the server log

Remove quick codes, passwords, client secrets, email addresses and public IP
addresses before you post.

## Report a security problem

Don't put the details in a public issue. If the repository's **Security** tab
offers "Report a vulnerability", use that. If it doesn't, open an issue that
says only that you have a security report and would like a private contact.

The limitations listed in the [README](README.md#what-to-know-before-you-start) and
the [server guide](docs/SERVER.md#security-limits) are already known.

## Set up for development

You need Python 3.10 or newer, and `make` on Linux or macOS.

```bash
git clone https://github.com/Evalote/PrintBridge.git
cd PrintBridge
make setup    # creates .venv and installs everything
make test     # runs the tests; no internet needed
make run      # starts the server on http://127.0.0.1:8000
```

`make run` keeps its data in `.devdata/`. Delete that folder to start fresh.

On Windows, without `make`:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt -r requirements-dev.txt
.venv\Scripts\python scripts\get_7zip.py
.venv\Scripts\python -m pytest -q
$env:PRINTBRIDGE_DATA_DIR = ".devdata"
.venv\Scripts\python -m uvicorn app.main:app --reload
```

## Send a change

1. For anything larger than a small fix, open an issue first so we can agree on
   the approach. [`docs/ROADMAP.md`](docs/ROADMAP.md) lists what's planned.
2. Fork the repository and make a branch from `main`.
3. Keep each pull request to one subject.
4. Add a test for every bug fix and new behavior.
5. Run `make test`. Pull requests don't run the tests automatically yet, so say
   in the description that they passed.
6. Say what you tested by hand and what you couldn't. "Not tested on Windows"
   is a helpful sentence.
7. Update the docs when behavior changes.

Merging to `main` publishes a new `:latest` Docker image straight away, so
`main` must always work.

## Rules the code depends on

- **Permissions:** API routes that read data use `require_login`, and routes
  that change data use `require_admin`. The exceptions are the pairing and
  job-report endpoints, which the agent calls without signing in.
- **Admins:** the first account is always an admin, and the last admin can't be
  removed or demoted.
- **Untrusted input:** uploaded filenames, zip contents and anything the server
  sends to the agent must be checked before use. The agent runs with
  administrator rights.
- **Secrets:** read them from environment variables. Never commit, log or
  return them, including password hashes.
- **Database:** a schema change must work on an existing database. New columns
  are added automatically by `_add_missing_columns` in `app/database.py`, which
  can't rename or remove columns.
- **Agent:** `agent/printbridge_agent.py` uses only the Python standard
  library, so it runs without installing anything.

## Licensing of contributions

PrintBridge is licensed under the [Apache License 2.0](LICENSE). Contributions
you submit are licensed under the same terms, as section 5 of the license
describes. Only submit work you have the right to share, and don't include
vendor driver files.
