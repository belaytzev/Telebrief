# Contributing to Telebrief

Thanks for your interest in Telebrief. Bug reports, features, documentation fixes and questions are all welcome.

## Ways to contribute

- Report a bug: open a [bug report](https://github.com/belaytzev/Telebrief/issues/new?template=bug_report.yml).
- Suggest a feature: open a [feature request](https://github.com/belaytzev/Telebrief/issues/new?template=feature_request.yml).
- Improve the documentation. Typo fixes and clarifications make a good first contribution.
- Send code: bug fixes, new filters, AI providers or storage backends (see [Extensibility](README.md#extensibility)).
- Add a translation. UI strings are in `src/ui_strings.py`, and a new language doesn't touch anything else.

## Development setup

Telebrief needs **Python 3.14+** and uses [uv](https://docs.astral.sh/uv/) to manage the environment.

```bash
# Clone your fork
git clone https://github.com/<your-username>/Telebrief.git
cd Telebrief

# Create a virtual environment with the locked dependencies
uv sync --frozen --extra dev

# Install pre-commit hooks
uv run pre-commit install

# Copy and fill in configuration
cp config.yaml.example config.yaml
cp .env.example .env
```

Dependencies are declared in `pyproject.toml` and pinned in `uv.lock`; the Docker image and CI install exactly the locked versions. To add or bump a dependency, run `uv add <package>` (or `uv lock --upgrade-package <package>`) and commit both files.

> **macOS:** the `markdownlint` pre-commit hook needs Ruby 3.1 or newer, and macOS ships 2.6. Skip the hook locally and let CI run it:
>
> ```bash
> SKIP=markdownlint uv run --frozen --extra dev pre-commit run --all-files
> ```

## Tests and checks

The targets for tests, linters, formatting and pre-commit run their tools through `uv run --frozen --extra dev`, and `make run` uses `uv run --frozen`. You only need uv. `make install-dev` does the uv and pre-commit steps above in one step. You still copy `config.yaml` and `.env` yourself.

Run the full check before you push:

```bash
make check
```

`make check` runs `make lint` and `make test`:

- `make lint` runs black (check only), isort (check only), flake8, mypy, pylint and vulture with the versions from `uv.lock`.
- `make test` runs pytest with coverage. The coverage threshold in `pytest.ini` must still pass.

Other targets:

- `make format` formats the code with black and isort. CI pins black 24.10.0, so run it before you push.
- `make test-fast` runs all tests without coverage.
- `make test-unit` and `make test-integration` run only the tests marked `unit` or `integration`, without coverage.

CI runs the pre-commit hooks with the versions pinned in `.pre-commit-config.yaml`, and they can differ from `uv.lock`. To run the hooks locally, use `uv run --frozen --extra dev pre-commit run --all-files`.

### Testing conventions

- Fixtures are in `tests/conftest.py` (`sample_config`, `mock_logger`).
- Async tests use `@pytest.mark.asyncio`.
- New code comes with tests, and a bug fix comes with a regression test.

## Code style

- Formatting: black 24.10.0, the version pinned in `.pre-commit-config.yaml`.
- Import order: isort.
- Linting: flake8 with `max-complexity=10`.
- Types: mypy. New code should be fully typed.
- black turns Protocol method stubs into one-liners, which flake8 rejects, so suppress the warning on each such line:

  ```python
  class MyProtocol(Protocol):
      async def save(self, items: list) -> int: ...  # noqa: E704
  ```

- Markdown files in `docs/` need a blank line before and after every fenced code block (markdownlint MD031).

## Commit messages

The project uses [Conventional Commits](https://www.conventionalcommits.org/):

```text
feat(grouper): deterministic QUALITY GATE filter
fix(collector): handle empty channel history
docs: clarify per-channel lookback configuration
```

The usual types are `feat`, `fix`, `docs`, `refactor`, `test` and `chore`.

## Pull requests

1. Fork the repository and branch off `main`.
2. Make your changes. Keep each PR about one thing.
3. Run all the checks locally: `make check`.
4. Open a PR against `main` and describe what you changed and why.
5. CI has to pass before review. A maintainer then reviews and merges.

For bigger changes, such as a new module or a change in architecture, please open an issue first so we can agree on the approach before you write the code.

## Reporting bugs

Please include:

- Telebrief version or commit hash
- Python version and OS
- AI provider (OpenAI, Ollama or Anthropic)
- The relevant `config.yaml` settings, with **API keys, phone numbers and session data removed**
- Steps to reproduce, what you expected and what happened
- Log output, if you have it (the `logs/` directory)

**Never post Telegram session files, API credentials or the contents of `.env` in an issue.**

## Questions

Ask in a [discussion or an issue](https://github.com/belaytzev/Telebrief/issues).

## Code of conduct

By taking part in this project you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md).
