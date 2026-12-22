.PHONY: install seed dev test lint eval
install:; uv sync
seed:; uv run twiggy-seed
dev:; uv run twiggy-serve --reload
test:; uv run pytest -q
lint:; uv run ruff check src tests evals && uv run ruff format --check src tests evals && uv run mypy src
eval:; uv run python -m evals.run_evals
