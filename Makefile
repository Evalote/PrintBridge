# One-word entry points. `make help` lists them.
PY ?= python3
VENV ?= .venv
BIN = $(VENV)/bin

help:        ## list targets
	@grep -E '^[a-z-]+:.*##' Makefile | sed 's/:.*##/ -/'

setup:       ## create venv + install runtime and dev deps
	$(PY) -m venv $(VENV) && $(BIN)/pip install -q -r requirements.txt -r requirements-dev.txt
	$(PY) scripts/get_7zip.py

test:        ## run the automated suite (~10s, no network needed)
	$(BIN)/python -m pytest -q

run:         ## start the server on :8000 with a throwaway data dir
	PRINTBRIDGE_DATA_DIR=./.devdata $(BIN)/uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

e2e-cups:    ## real agent -> real CUPS queue (needs cups installed; see docs/TESTING.md)
	bash scripts/e2e_cups.sh

docker-test: ## build the image and smoke-test it
	docker build -t printbridge:test . && docker run --rm -d -p 8010:8000 --name pb-smoke printbridge:test && sleep 3 && curl -fsS localhost:8010/api/printers && docker rm -f pb-smoke

.PHONY: help setup test run e2e-cups docker-test
