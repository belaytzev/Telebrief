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
	uv run --frozen --extra dev pytest --cov=src --cov-report=html --cov-report=term-missing -v

test-fast:
	uv run --frozen --extra dev pytest -v --no-cov

test-unit:
	uv run --frozen --extra dev pytest -v --no-cov -m unit

test-integration:
	uv run --frozen --extra dev pytest -v --no-cov -m integration

lint:
	@echo "Running Black..."
	uv run --frozen --extra dev black --check src tests
	@printf '\nRunning isort...\n'
	uv run --frozen --extra dev isort --check-only src tests
	@printf '\nRunning Flake8...\n'
	uv run --frozen --extra dev flake8 src tests
	@printf '\nRunning MyPy...\n'
	uv run --frozen --extra dev mypy src
	@printf '\nRunning Pylint...\n'
	uv run --frozen --extra dev pylint src tests --fail-under=8.0
	@printf '\nRunning Vulture (unused code detection)...\n'
	uv run --frozen --extra dev vulture src vulture_whitelist.py --min-confidence 80

format:
	uv run --frozen --extra dev black src tests
	uv run --frozen --extra dev isort src tests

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
	uv run --frozen --extra dev pre-commit install
	@echo "Pre-commit hooks installed!"

check: lint test
	@echo "All checks passed!"
