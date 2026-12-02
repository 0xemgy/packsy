# Architecture Decision Records

Format: each ADR has a status, the decision, the reasons and, where useful, alternatives and consequences.
Statuses:
- **Accepted**: agreed and binding.
- **Proposed**: implemented, waiting for the user's review.
- **Superseded**: replaced by a later ADR. Superseded ADRs are kept, never deleted.

| ADR | Title | Status |
|---|---|---|
| 001 | Rewrite without backward compatibility | Accepted |
| 002 | Two installation types: working copy and link | Accepted |
| 003 | Packages start protected | Accepted |
| 004 | Independent clones instead of worktrees | Accepted |
| 005 | Snapshots are plain files with a separate index | Proposed |
| 006 | Bare repository and commit pins | Proposed |
| 007 | OS file locks and rename | Accepted |
| 008 | Project registrations for garbage collection | Proposed |
| 009 | Branches are resolved remotely on first install | Proposed |
| 010 | What `--force` may destroy | Accepted |
| 011 | Skip or refuse | Accepted |
| 012 | Dependencies are checked, never downloaded | Accepted |
| 013 | semver and tomli as the only runtime dependencies | Accepted |
| 014 | uv, with plain Python as fallback | Accepted |
| 015 | Linux is verified in CI | Superseded by 016 |
| 016 | GitHub hosts packsy and runs its CI | Accepted |

## Deviations from the spec

| Spec | Deviation | ADR |
|---|---|---|
| §3 packages are not symlinks into the cache | Only for `symlink = false` | 002 |
| §4 never replace existing symlinks | Links into the cache are packsy's own and are replaced; all others never | 002 |
| §3 "developer modifies the package directly" | Needs `packsy unprotect` first, because of §4 | 003 |
| §2 a directory per commit | Only for linked packages; plus one bare repository | 005, 006 |
| §7 four commands | Two more: `unprotect` and `protect`, required by §4 | 003 |
| §9 no unnecessary dependencies | semver, and tomli on Python 3.10 | 013 |

---

## ADR-001: Rewrite without backward compatibility
**Status:** Accepted, 2026-12-02.

**Decision**
- Replace the single `packsy.py` with the package `src/packsy`. Old lock files and the old cache layout are not supported.

**Why**
- Faults in the main path: a fresh `symlink = false` install copied nothing, the lock stored `"false"` as a string, which
  counts as true, manifest changes were ignored by `install`, locks held tag-object SHAs, and `origin` pointed to the cache.

## ADR-002: Two installation types: working copy and link
**Status:** Accepted, 2026-12-02.

**Decision**
- `symlink = false` (default) creates a genuine Git working copy. `symlink = true` links to a read-only snapshot.
- On Windows without symlink privilege a junction is used.

**Why**
- Toolchains need gigabytes; a clone per project is not reasonable. Packages under development need Git.

## ADR-003: Packages start protected
**Status:** Accepted, 2026-12-02.

**Decision**
- Tracked files of every working copy are read-only until `packsy unprotect`. `packsy protect` reverts that and refuses if
  there is local work.

**Why**
- The spec wants both protection and direct development; an explicit step separates them.
- The commands are a pair, `unprotect` and `protect` (user's choice). `lock` would be confused with the lock file.
- Git can replace read-only files (probed on Windows with Git 2.52) and does not record the write bit.

## ADR-004: Independent clones instead of worktrees
**Status:** Accepted, 2026-12-02.

**Decision**
- A working copy is a clone of the cached repository, with hardlinked objects and the real remote as `origin`.

**Why**
- A worktree would break when the cache is cleaned, and a branch can be checked out in only one worktree.
- Git's `--shared` has the same problem with deleted objects. Hardlinks cost no space and have no dependency.

## ADR-005: Snapshots are plain files with a separate index
**Status:** Proposed, 2026-12-02.

**Decision**
- A snapshot has no `.git`. Its Git index is stored next to it and serves to verify it.

**Why**
- The old cache stored every object twice. The index makes verification a stat comparison: 19 packages in under 2 s.
- Running tools modify the cache: `.pyc` files of two packages had changed. Such files are tolerated.

## ADR-006: Bare repository and commit pins
**Status:** Proposed, 2026-12-02.

**Decision**
- One bare repository per remote with all branches and tags, automatic maintenance off, pins for used commits.

**Why**
- One fetch serves all revisions. A locked commit stays installable after a force push.

**Consequences**
- The full history is downloaded, also for large tools.

## ADR-007: OS file locks and rename
**Status:** Accepted, 2026-12-02.

**Decision**
- One lock file per repository and one per project, with `flock` or `msvcrt.locking`. No lock library.

**Why**
- The OS releases the lock when a process dies, so stale locks cannot occur.

## ADR-008: Project registrations for garbage collection
**Status:** Proposed, 2026-12-02.

**Decision**
- Every project has its own registration file in the cache. `gc --cache` keeps what is registered and what the current
  lock files of registered projects need. Projects on unavailable drives keep their revisions.

**Alternatives**
- One common bookkeeping file (old implementation): a point of contention and of loss.

## ADR-009: Branches are resolved remotely on first install
**Status:** Proposed, 2026-12-02.

**Decision**
- `install` resolves new tags and commits from the cache, but asks the remote for branches.

**Why**
- The spec wants little network access. A branch from the cache would make the result depend on the age of the cache.

## ADR-010: What `--force` may destroy
**Status:** Accepted, 2026-12-02.

**Decision**
- Only uncommitted changes. Unpushed commits are saved in `packsy-backup/*`. Packages with unpushed commits or stashes are
  never deleted. Unknown links, files and directories are never touched.

## ADR-011: Skip or refuse
**Status:** Accepted, 2026-12-02.

**Decision**
- Local work in an unprotected package is skipped with exit code 0; in a protected package it is an error.

**Why**
- Intended work must not fail a daily `update`; unintended modifications must not pass CI.

## ADR-012: Dependencies are checked, never downloaded
**Status:** Accepted, 2026-12-02.

**Decision**
- `check` compares `<name>.toml` of the packages with the project. The manifest stays the only source of packages.

## ADR-013: semver and tomli as the only runtime dependencies
**Status:** Accepted, 2026-12-02.

**Decision**
- Versions are compared with semver. The first plan was an own matcher; the user decided to keep semver.
- Progress display and locks are implemented without libraries.

## ADR-014: uv, with plain Python as fallback
**Status:** Accepted, 2026-12-02.

**Decision**
- Development, CI and `packsy.cmd` use uv; `uv.lock` is committed. `packsy.cmd` falls back to `python`.
- The launcher replaces `sys.path[0]`, so that files in a project cannot shadow modules.

## ADR-015: Linux is verified in CI
**Status:** Superseded by ADR-016, 2026-12-02.

**Decision**
- The development PC has neither WSL nor Docker. The Linux jobs of GitLab CI and GitHub Actions run the tests.

**Consequences**
- Nothing was run on Linux yet. The code is type-checked for both platforms.

## ADR-016: GitHub hosts packsy and runs its CI
**Status:** Accepted, 2026-12-02.

**Decision**
- The repository is `0xemgy/packsy` on GitHub. GitHub Actions test Linux and Windows. packsy's own GitLab CI file is removed.

**Why**
- The user could not run pipelines on GitLab. The packages and the other projects are on GitHub already.

**Consequences**
- Using packsy *in* GitLab CI stays supported, as the spec requires; the README has an example.
