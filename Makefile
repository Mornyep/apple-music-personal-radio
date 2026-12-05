PY ?= .venv/bin/python

.PHONY: help test coverage test-all preflight preflight-ui

help:
	@echo "make test         - fast suite (mocked logic, no account access); what GitHub CI runs"
	@echo "make coverage     - fast suite with coverage; fails below fail_under (90%) in pyproject.toml"
	@echo "make test-all     - fast + live API suite (needs a signed-in account; CHANGES it)"
	@echo "make preflight    - upstream MCP server live gate: versions, fast suite, live env, live API"
	@echo "make preflight-ui - upstream MCP server live gate for Music.app UI automation (unlocked Mac)"

# Fast, deterministic, no account needed. Mirrors CI (-m 'not slow and not ui and not ui_live').
test:
	$(PY) -m pytest -q

# Fast suite with coverage. The floor is fail_under in pyproject.toml (90%); external
# network is blocked in non-live tests, so this never touches a real account.
coverage:
	$(PY) -m pytest -q --cov=applemusic_mcp --cov-report=term-missing

# Everything, including the live API mutation tests of the upstream MCP server.
# Requires a developer token (generated or harvested) and a media-user-token
# (`applemusic-mcp login`) for an account with an active subscription. It changes that
# account (test playlists, folders, ratings, a library add) and cleans up afterwards.
test-all:
	TEST_API=1 $(PY) -m pytest -o addopts="" -v

# Live checks of the upstream MCP server (src/applemusic_mcp/*.py), for changes to
# that code. They change the signed-in account; the radio's own tests do not need them.
# preflight: version surfaces, fast suite, live environment, live API suite.
preflight:
	PYTHON=$(PY) ./scripts/preflight.sh

# preflight-ui: native Music.app playback paths. Needs an unlocked console session,
# signed in, with Accessibility granted to the terminal. Plays muted.
preflight-ui:
	PYTHON=$(PY) ./scripts/preflight-ui.sh
