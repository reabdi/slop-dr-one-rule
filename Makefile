.PHONY: lint typecheck test check format

lint:
	ruff check src tests
	ruff format --check src tests

typecheck:
	mypy

test:
	pytest

check: lint typecheck test

format:
	ruff format src tests
	ruff check --fix src tests
