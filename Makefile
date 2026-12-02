.PHONY: lab test lint format shell build

lab:
	docker compose run --rm app uv run --no-sync python playground.py

test:
	docker compose run --rm app uv run --no-sync pytest

lint:
	docker compose run --rm app uv run --no-sync ruff check .
	docker compose run --rm app uv run --no-sync ruff format --check .

format:
	docker compose run --rm app uv run --no-sync ruff format .

shell:
	docker compose run --rm app uv run --no-sync python

build:
	docker compose build
