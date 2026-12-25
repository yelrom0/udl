# Everything runs through `uv run` against the locked environment. UV_LOCKED makes every uv
# command fail if uv.lock is out of date with pyproject.toml. `uv run` syncs inexactly, so extras
# installed with `uv sync --all-extras` (e.g. playwright) are kept between runs.
export UV_LOCKED := 1

# pytest's workers (pytest-xdist, the user's call on 23 Nov 2026): four, not `auto`, here and on CI.
# Locally up to three suites run at once and each worker starts its own database containers; GitHub's
# runners have four cores. `make check PYTEST_WORKERS=0` runs one process.
PYTEST_WORKERS ?= 4

.PHONY: check check-static check-lint check-py check-openapi check-web test-part check-coverage fmt test smoke web e2e openapi image-check

check: check-py check-openapi check-web

# The four static checks, shared by `make check` and CI's `lint` job.
check-static:
	uv lock --check
	uv run ruff format --check .
	uv run ruff check .
	uv run pyright

# The lint and web gates, without the Python tests (CI's `lint` job).
check-lint: check-static check-openapi check-web

check-py: check-static
	uv run pytest --cov -n $(PYTEST_WORKERS)

# The API's schema, and the web client's types and fixtures, which are made from it: committed,
# and regenerated with `make openapi` after any change to the API's routes.
check-openapi:
	uv run python -m udl.interfaces.api.openapi --check web/packages/api/openapi.json

openapi:
	uv run python -m udl.interfaces.api.openapi web/packages/api/openapi.json
	pnpm -C web --filter @udl/api run generate

# The web checks (Biome, TypeScript, Vitest with 90 % coverage, and the generated files, which
# the API's schema is).
check-web:
	pnpm -C web install --frozen-lockfile
	pnpm -C web check

fmt:
	uv run ruff format .
	uv run ruff check --fix .

test:
	uv run pytest

# One part of the Python tests, N/M (CI's `tests` matrix; 63.12).
test-part:
	@test -n "$(PART)" || (echo "PART=N/M is required" >&2; exit 2)
	uv run pytest --cov -n $(PYTEST_WORKERS) --shard $(PART) --cov-report= --cov-fail-under=0

# Combine the parts' coverage files and hold the 90 % gate (CI's `check` job).
COVERAGE_PATHS ?=
check-coverage:
	@if [ -n "$(COVERAGE_PATHS)" ]; then n=$$(ls $(COVERAGE_PATHS) 2>/dev/null | wc -l); if [ $$n -lt 4 ]; then echo "fewer than four coverage files: $$n" >&2; exit 1; fi; fi
	uv run coverage combine $(COVERAGE_PATHS)
	uv run coverage report

# The web UI: the shell (and later the built-in UI plugins), into src/udl/…/web/dist.
web:
	pnpm -C web build

# The end-to-end tests, against a real `udl serve` (Playwright starts it).
e2e: web
	pnpm -C web e2e

# udl against real sites (tests/smoke): they need the internet, so they are never part of check.
smoke:
	uv run pytest -m network

# The image and its compose deployment (39.1): builds and runs the image on a free port under
# its own compose project, then removes only what it made. Not part of check.
image-check:
	bash scripts/image-check.sh
