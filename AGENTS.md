# packsy – Project Instructions

packsy is a Git-based package manager for embedded projects. Python 3.10+, Windows and Linux.

## Key documents
- `spec.md`: the user's requirements. Edit it only when the user asks. Deviations are recorded in `docs/decisions.md`.
- `docs/architecture.md`: modules, package states, cache rules, locking. Read it before changing `cache`, `workcopy`,
  `installer` or `fsutil`.
- `docs/decisions.md`: ADRs. Change an accepted decision only by adding a superseding ADR.
- `README.md`: usage. Update it when commands, options or behavior change.

## Commands
- `uv sync`: set up or refresh the environment.
- `uv run pytest -n 4`: all tests, about 5 minutes on Windows. During work, run single files or `-k`.
- `uv run ruff check .`, `uv run ruff format .`, `uv run mypy`, `uv run mypy --platform linux`: all must be clean.
- Before finishing, also run the tests on the newest Python, in an environment of its own (`UV_PROJECT_ENVIRONMENT`):
  `uv run --locked --python 3.14 pytest -n 4`.

## Rules
- Local work is never lost. Every new way to modify or delete something needs a test that tries to destroy work.
- Links are never followed, replaced or removed, except links into the cache.
- The cache changes only under the lock of its repository, and new content appears by renaming.
- `decide()` stays free of side effects; dry runs and real runs share it.
- Only `git.py` starts Git, always with an explicit repository.
- A failure of one package never affects another. Errors name the package, what is wrong and what to do.
- A new package state needs an entry in `CASES` of `tests/test_states.py`.
- Runtime dependencies are semver and tomli only.
- Tests use local repositories and never the network.

## Pitfalls
- `packsy.cmd` on `PATH` runs this checkout: broken code here breaks packsy in all projects on this PC.
- Never test with the real cache; set `PACKSY_CACHE`. `motor_control_ecu` uses the real one.
- Git limits the length of `--git-dir` on Windows and drops `-c` options on the serving side of a local fetch.
- Large heredocs fail in Git Bash on this PC. Write files with the editing tools.
- Nothing was run on Linux locally; say so instead of claiming it.
