# Packsy

Packsy is a lightweight, Git-based package manager for embedded software projects. Packages are plain Git repositories.
Packsy checks them out into your project at reproducible revisions, shares downloads between projects, and makes sure
that it never destroys local work.

Requirements: Python 3.10 or newer, Git, and Git LFS for packages that use it. Windows and Linux are supported.

## Installation

With [uv](https://docs.astral.sh/uv/), on any platform:

```sh
uv tool install git+https://gitlab.com/tools1451249/packsy.git
```

Windows, directly from a checkout: add the checkout directory (it contains `packsy.cmd`) to `PATH`. `packsy.cmd` lets uv
create a private environment on first use. Without uv it uses `python`, which then needs the dependencies:
`python -m pip install semver` (on Python 3.10 also `tomli`).

## Quick start

Create `packsy.toml` in the root directory of your project and run `packsy` there:

```toml
[packages]
"src/bsw/util" = { url = "git@github.com:0xemgy/util.git",        ref = "v0.0.1" }
"tools/cmake"  = { url = "https://github.com/0xemgy/cmake.git",   ref = "main", symlink = true }
```

```sh
packsy install
```

| Key | Meaning |
|---|---|
| table key | Installation path relative to the project, with `/` as separator |
| `url` | `https://`, `ssh://`, `git@host:path` or `file://` |
| `ref` | Tag, branch or commit hash, in this order of precedence |
| `symlink` | `false` (default): a real Git working copy. `true`: a link to a read-only snapshot in the shared cache, suited to large tools |

Commit `packsy.toml` and `packsy_lock.toml`. Packsy maintains a block in `.gitignore` for the package directories.

## Commands

| Command | Purpose |
|---|---|
| `packsy install` | Install what the lock file records; resolve only new or changed entries |
| `packsy update` | Move to the newest revision of each reference and remove packages dropped from the manifest |
| `packsy check` | Verify manifest, lock file, installed packages and dependencies without network access |
| `packsy unprotect <pattern>` | Make packages writable for development |
| `packsy protect <pattern>` | Make them read-only again |
| `packsy gc` | Remove installed packages which are no longer in the manifest |
| `packsy gc --cache` | Remove cached revisions which no project uses |

All commands accept patterns. `tools/cm*` matches paths, `tools` matches everything below a directory, and `cmake` or
`cm*` match package names. Quote wildcards in Unix shells.

| Option | Commands | Meaning |
|---|---|---|
| `--force` | install, update, gc | Discard uncommitted changes (see below) |
| `-n`, `--dry-run` | install, update, gc | Only show what would be done |
| `--locked` | install | Fail if the lock file does not match the manifest |
| `--remote` | check | Also report outdated packages (needs the network) |
| `-j`, `--jobs N` | all | Parallel jobs, default 4 |
| `--static` | all | Plain log lines; automatic without a terminal or if `CI` is set |
| `-v`, `-vv` | all | More messages, every Git command |

| Exit code | Meaning |
|---|---|
| 0 | Success; skipped packages with intended local work count as success |
| 1 | A package failed, or `check` found errors |
| 2 | Invalid command line, manifest, lock file or environment |
| 3 | Internal error |
| 130 | Interrupted |

## Developing a package

Packages with `symlink = false` are genuine Git repositories with the real remote as `origin`. Their files are read-only
to prevent accidental changes. This is a safeguard, not a security boundary.

```sh
packsy unprotect util          # files become writable
cd src/bsw/util             # edit, commit and push as usual
git commit -am "Fix" && git push
cd -
packsy update util          # records the pushed commit in the lock file
packsy protect util         # read-only again
```

A package on a branch has this branch checked out. Tags and commits are detached; create a branch before committing.

What `install` and `update` do with an existing working copy:

| State | Behavior |
|---|---|
| Clean | Updated, protection is kept as it was |
| Unprotected with modified files or unpushed commits | Skipped |
| Protected, but modified or with unpushed commits | Refused |
| Diverged from the remote, unexpected branch or detached HEAD, unfinished merge or rebase | Refused |
| Unknown directory, file or link, worktree, damaged repository | Refused, even with `--force` |

- Untracked and ignored files do not block an update, and are never overwritten.
- `--force` discards modified tracked files. Unpushed commits are first saved in a `packsy-backup/...` branch.
- Deleting a package with unpushed commits or stashes is always refused, even with `--force`.

## Dependencies

A package can describe its version and dependencies in `<name>.toml`, where `<name>` is the last part of its path:

```toml
version = "0.1.0"

[dependencies]
c_naming_checker = ">=0.1.0, <1.0.0"
```

Requirements are comma-separated [semantic version](https://semver.org) comparisons; a plain version must match exactly.
`packsy check` reports dependencies which are missing from the project or have an incompatible version.
Dependencies are never downloaded automatically: add them to `packsy.toml`.

## Continuous integration

`packsy install --locked` reproduces the lock file, and `packsy check` fails on inconsistencies. Cache the directory named
by `PACKSY_CACHE`.

GitLab CI:

```yaml
build:
  image: ghcr.io/astral-sh/uv:python3.14-bookworm
  variables:
    PACKSY_CACHE: "$CI_PROJECT_DIR/.packsy-cache"
  cache:
    key: { files: [packsy_lock.toml] }
    paths: [.packsy-cache]
  script:
    - apt-get update -qq && apt-get install -y -qq git git-lfs
    - uv tool install git+https://gitlab.com/tools1451249/packsy.git
    - export PATH="$HOME/.local/bin:$PATH"
    - packsy install --locked
    - packsy check
```

GitHub Actions (problems are shown as annotations):

```yaml
jobs:
  build:
    runs-on: ubuntu-latest
    env:
      PACKSY_CACHE: ${{ github.workspace }}/.packsy-cache
    steps:
      - uses: actions/checkout@v4
      - uses: actions/cache@v4
        with:
          path: .packsy-cache
          key: packsy-${{ hashFiles('packsy_lock.toml') }}
      - uses: astral-sh/setup-uv@v6
      - run: uv tool install git+https://gitlab.com/tools1451249/packsy.git
      - run: packsy install --locked
      - run: packsy check
```

Packsy never asks for credentials. Configure SSH keys or a Git credential helper.

## Shared cache

The cache is located in `~/.packsy/cache` or the directory named by `PACKSY_CACHE`:

```text
<host>/<repository-path>/repo.git      bare repository with all branches, tags and LFS objects
<host>/<repository-path>/<sha>         read-only snapshot, the target of project symlinks
<host>/<repository-path>/<sha>.index   Git index used to detect modifications of the snapshot
.locks/  .projects/  logs/
```

- Network access happens only if a revision is missing, or to look up a new branch or an update.
- Any number of processes and projects can use the cache at the same time. Each repository has a lock which the operating
  system releases if its owner dies. New content appears by renaming, never partially.
- Working copies are independent clones (objects are hardlinked where possible). Deleting the cache does not affect them.
  Symlinked packages need the cache; `packsy install` restores them.
- `logs/` contains one JSON-lines file per run, including every Git command.

## Development

```sh
uv sync
uv run pytest -n 4 --cov
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

Design: [docs/architecture.md](docs/architecture.md). Reasons: [docs/decisions.md](docs/decisions.md).
