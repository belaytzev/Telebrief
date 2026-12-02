# Makefile for Telebrief

.PHONY: help install install-dev test test-fast test-unit test-integration lint format clean run pre-commit check

help:
	@echo "Available commands:"
	@echo "  make install          - Install production dependencies"
	@echo "  make install-dev      - Install development dependencies"
	@echo "  make test             - Run tests with coverage"
	@echo "  make test-fast        - Run tests without coverage"
	@echo "  make test-unit        - Run unit tests without coverage"
	@echo "  make test-integration - Run integration tests without coverage"
	@echo "  make lint             - Run all linters"
	@echo "  make format           - Format code with black and isort"
	@echo "  make check            - Run lint and test"
	@echo "  make clean            - Remove build artifacts"
	@echo "  make run              - Run the application"
	@echo "  make pre-commit       - Install pre-commit hooks"

install:
	uv sync --frozen

install-dev:
	uv sync --frozen --extra dev
	uv run pre-commit install

test:
	uv run --frozen pytest --cov=src --cov-report=html --cov-report=term-missing -v

test-fast:
	uv run --frozen pytest -v --no-cov

test-unit:
	uv run --frozen pytest -v --no-cov -m unit

test-integration:
	uv run --frozen pytest -v --no-cov -m integration

lint:
	@echo "Running Black..."
	uv run --frozen black --check src tests
	@echo "\nRunning isort..."
	uv run --frozen isort --check-only src tests
	@echo "\nRunning Flake8..."
	uv run --frozen flake8 src tests
	@echo "\nRunning MyPy..."
	uv run --frozen mypy src
	@echo "\nRunning Pylint..."
	uv run --frozen pylint src tests --fail-under=8.0
	@echo "\nRunning Vulture (unused code detection)..."
	uv run --frozen vulture src vulture_whitelist.py --min-confidence 80

format:
	uv run --frozen black src tests
	uv run --frozen isort src tests

clean:
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name .pytest_cache -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name .mypy_cache -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name htmlcov -exec rm -rf {} + 2>/dev/null || true
	find . -type f -name '*.pyc' -delete
	find . -type f -name '*.pyo' -delete
	find . -type f -name coverage.xml -delete
	find . -type f -name .coverage -delete
	rm -rf dist build *.egg-info

run:
	uv run --frozen python main.py

pre-commit:
	uv run --frozen pre-commit install
	@echo "Pre-commit hooks installed!"

check: lint test
	@echo "All checks passed!"
