.PHONY: lab test cov lint format shell build radar list-repos check stats ui

lab:
	docker compose run --rm app uv run --no-sync python playground.py

test:
	docker compose run --rm app uv run --no-sync pytest

cov:
	docker compose run --rm app uv run --no-sync pytest --cov=patch_radar --cov-report=term-missing --cov-fail-under=90

lint:
	docker compose run --rm app uv run --no-sync ruff check .
	docker compose run --rm app uv run --no-sync ruff format --check .

format:
	docker compose run --rm app uv run --no-sync ruff format .

shell:
	docker compose run --rm app uv run --no-sync python

build:
	docker compose build

radar:
	docker compose run --rm app patch-radar $(ARGS)

list-repos:
	docker compose run --rm app patch-radar list-repos $(ARGS)

check:
	docker compose run --rm app patch-radar check $(ARGS)

stats:
	docker compose run --rm app patch-radar stats

ui:
	docker compose --profile ui up ui
