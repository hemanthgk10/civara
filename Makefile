.PHONY: setup serve test live coverage lint typecheck check clean lock

setup:                     ## install python 3.14, deps and a chromium
	uv python install 3.14
	uv sync
	# Stagehand drives Chromium over CDP and resolves the binary itself
	uvx playwright install chromium
	@test -f .env || cp .env.example .env

serve:                     ## run the service; open http://127.0.0.1:8000
	@uv run uvicorn api.app:app --host 127.0.0.1 --port 8000 --reload

test:                      ## offline suite -- a real browser, no API key, no network
	@uv run pytest -q

lint:                      ## ruff
	@uv run ruff check .

typecheck:                 ## mypy over src/
	@uv run mypy

check: lint typecheck test  ## everything CI would run

coverage:                  ## offline suite, with a coverage report
	@uv run pytest -q --cov --cov-report=term-missing --cov-report=html
	@echo "html report: htmlcov/index.html"

lock:                      ## refresh the lockfile
	uv lock --upgrade

clean:                     ## delete caches and the saved screenshots
	rm -rf .civara .pytest_cache .ruff_cache .mypy_cache .coverage htmlcov
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
