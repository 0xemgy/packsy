# packsy — Architecture

How packsy works and which rules its code relies on. Requirements are in [../spec.md](../spec.md), reasons in
[decisions.md](decisions.md), usage in [../README.md](../README.md).

## 1. Overview

```text
packsy.toml ──► installer ──► workcopy.decide() ──► action per package, 4 in parallel
packsy_lock.toml ─┘   │
                      ▼
            cache (shared by projects and processes)
            repo.git ──► snapshot <sha> ◄── symlink in the project
                └──────► clone, hardlinked ──► working copy in the project
```

A package is either a **working copy** (`symlink = false`: an independent Git clone, protected by read-only files) or a
**link** to an immutable **snapshot** in the cache (`symlink = true`).

## 2. Modules

| Module | Responsibility | Uses |
|---|---|---|
| `cli` | Arguments, logging, exit codes, summary | everything below |
| `installer`, `check`, `gc`, `protection` | Commands | `project`, `workcopy`, `cache` |
| `project` | Context, project lock, parallel execution | `cache`, `progress` |
| `workcopy` | Inspects one package path, decides and performs Git changes there | `git`, `fsutil` |
| `cache` | Shared cache, reference resolution, project registrations | `git`, `fsutil` |
| `progress` | Status model (`Board`), interactive and static renderer | – |
| `manifest`, `lockfile`, `gitignore`, `dependencies`, `patterns`, `urls`, `tomlio` | Formats | `model`, `errors` |
| `git` | The only module that starts Git | – |
| `fsutil` | Links, atomic writes, deletion, protection, `FileLock` | – |

## 3. Package state

`WorkCopy.inspect()` produces a `State`; `decide()` maps it to an `Action` without side effects. Dry runs use the same
function.

| Found at the path | Action |
|---|---|
| Nothing, or an empty directory | Create |
| Link into the cache, of this or another package | Keep, or replace |
| Other link, file, directory without `.git`, worktree or submodule, unreadable repository | Refuse, even with `--force` |
| Repository which packsy does not manage | Adopt if it has the same URL and no local work, otherwise refuse |
| Managed, at the target | Keep |
| Managed, clean | Check out the target |
| Unprotected with changes or unpushed commits | Skip (exit code 0) |
| Protected with changes or unpushed commits | Refuse |
| Diverged, unexpected branch or detached HEAD | Refuse |
| Unfinished merge, rebase, ... | Refuse, even with `--force` |
| Other repository or installation type wanted | Remove and recreate, if nothing can be lost |

`check` tells these states apart by name, in this order: what is there at all, the repository, the installation type,
the revision, the content. `tests/test_states.py` lists every case with its report and what `install` does.

"Unpushed" means reachable from HEAD, but not from a remote-tracking branch or the last revision packsy checked out.
State of a working copy is kept in its local Git configuration: `packsy.sha`, `packsy.branch`, `packsy.unprotected`.

## 4. Cache

```text
PACKSY_CACHE/
  <host>/<repository-path>/repo.git       bare repository, all branches and tags, LFS objects
  <host>/<repository-path>/<sha>          snapshot: plain files, read-only
  <host>/<repository-path>/<sha>.index    Git index of the snapshot
  .locks/<hash>.lock                      one per repository
  .projects/<hash>.json                   revisions used by a project
  logs/
```

Rules:
1. `repo.git` and snapshots change only under the lock of the repository (`CacheEntry`: "Locked" methods).
2. New content is built in `.tmp-*` and renamed when complete. The index is in place before its snapshot appears.
3. Leftover `.tmp-*` and `.trash-*` are deleted by the next lock owner; nobody else can be using them.
4. A project registers a revision **before** it releases the lock, and garbage collection reads the registrations
   **after** it took the lock. So it never removes what another process is about to use.
5. Deletion starts with a rename. On Windows the rename fails as a whole if a file is in use.
6. Snapshots are compared with their index on every install and check. Added files and changed `.pyc` files are
   tolerated. Damaged snapshots are rebuilt; a corrupted `repo.git` (confirmed by `git fsck`) is downloaded again.
7. `repo.git` never runs automatic garbage collection; `refs/packsy/pins/*` keep commits outside of branches and tags.

Lock order: project lock, then at most one repository lock per thread. Locks are OS file locks (`flock`, `msvcrt`),
which end with their process.

## 5. Reference resolution

Tag, then branch, then commit. Annotated tags are peeled.

- `install`: the lock file entry if URL and ref are unchanged; otherwise tags and commits from the cache; branches from
  the remote, because they move.
- `update`: always the remote, with one `ls-remote` per repository and run. Objects are fetched only if missing.
- An installed working copy at the wanted commit needs neither cache nor network.

## 6. Filesystem safety

- Links are never followed: `fsutil.is_link` recognizes symlinks and junctions, parents of package paths are checked, and
  the recursive functions do not descend into links.
- Git always gets an explicit repository. Otherwise it would find the enclosing project repository.
- Checkouts use `--no-overwrite-ignore`; Git itself refuses to overwrite untracked files.
- Protection changes the write bits of tracked files only. Directories and `.git` stay writable, so Git works normally.
- Files are replaced atomically (`write_atomic`). Working copies are built in `.packsy/tmp` and renamed into place.

## 7. Execution and output

`run_parallel` runs one task per package. An exception becomes the outcome `FAILED` of its package; results are ordered
by name. Ctrl+C stops the Git processes; finished packages are still recorded.

Every status change goes through `Board`. `InteractiveRenderer` redraws a table, `StaticRenderer` appends lines. Both
see the same events. Log messages are printed through the renderer.

## 8. Limits

- On Linux a snapshot in use cannot be detected by renaming; registrations protect it.
- Keep `PACKSY_CACHE` short on Windows. With cache paths of over 200 characters Git LFS failed in tests; the cause was
  not investigated.
- `gc --cache` removes snapshots and repositories, but does not repack `repo.git`.
- File locks need a file system with working locks; network shares are untested.
