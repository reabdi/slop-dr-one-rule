.PHONY: lint typecheck test ratchet check format

lint:
	ruff check src tests
	ruff format --check src tests
	PYTHONPATH=src lint-imports

typecheck:
	mypy

test:
	pytest

ratchet:
	python3 .slop-dr/bin/check.py check

check: lint typecheck test ratchet

format:
	ruff format src tests
	ruff check --fix src tests
