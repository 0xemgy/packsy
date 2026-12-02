# Task: Evolve Packsy into a Robust Cross-Platform Git Package Manager

Act as a senior Python software architect and developer. Your task is to analyze, design and implement the next evolution of **Packsy**, a lightweight Git-based package manager for embedded software projects.

Do not blindly start implementing individual features. First inspect the existing codebase, understand its architecture, identify existing functionality and gaps, and develop a coherent implementation plan.

The result should be a reliable, maintainable package manager suitable for daily development and automated CI pipelines.

## 1. Core Requirements

### Package management
- Install and update Git-based packages.
- TOML project manifest.
- Support branches, lightweight tags, annotated tags and commit hashes.
- Reference precedence: tag > branch > commit hash.
- Resolve annotated tags to their underlying commit SHA.
- Git LFS support.
- No Git submodule support.
- Support arbitrary package installation paths, e.g. `src/`, `tools/`, `drv/`, `lib/`.
- write package paths to .gitignore

### Dependency management
- Detect missing packages.
- Detect outdated packages.
- Detect unexpected or conflicting package installations.
- Validate installed packages against the manifest and lock file.
- Provide an explicit dependency-check command.
- Make dependency checks useful in CI.
- avoid remote accesses as much as possible (i.e. rev-parse on install first)

### Lock file
- Deterministic and path-sorted lock file.
- Record manifest settings, resolved commit SHA, checked-out reference and timestamp.
- Only update timestamps when package state actually changes.
- Ensure reproducible installations.
- Never rely exclusively on branch or tag names for reproducibility.

## 2. Shared Package Cache

Use a shared cache across projects.

Layout sth like:

`PACKSY_CACHE/<host>/<repository-path>/<git-hash>`

Requirements:
- Reuse already cached Git revisions.
- Avoid fetching when the required revision is already available.
- Support multiple Packsy processes and multiple projects accessing the same cache.
- Safely handle concurrent access to identical cache entries.
- Implement appropriate locking and atomic filesystem operations.
- Detect incomplete or corrupted cache entries.
- Never expose partially initialized cache entries to other processes.
- If not symlinked, efficiently checkout or copy from cache to project
- consider worktrees if sensible rather than an explicit checkout per sha

### Cache garbage collection
- Identify unused cached revisions.
- Preserve revisions referenced by active projects and lock files.
- Remove obsolete entries safely.
- Provide dry-run functionality.
- Avoid deleting entries currently being used by another process.

## 3. Project Checkout and Development Workflow

This is a particularly important requirement.

Packages are checked out directly into the project repository. They are real Git working copies, not read-only copies or symlinks into the shared cache.

Expected workflow:

1. Run `packsy install`.
2. Packsy checks out the required package into its configured project directory.
3. Developer modifies the package directly in that directory.
4. Developer commits and pushes changes using normal Git operations.
5. Later, `packsy update` detects the new remote revision and updates the package.

Requirements:
- The project checkout must remain a genuine Git repository.
- Git operations inside package directories must work normally.
- Local changes must never be silently overwritten.
- Detect dirty working trees before updating.
- Detect detached HEAD states.
- Clearly distinguish locally modified packages from managed, unchanged packages.
- Support development branches as well as pinned tags and commits.
- Keep the shared cache separate from project working copies.
- Define clear behavior for switching references and updating locally modified packages.

## 4. Filesystem Integrity and Package Protection

Prevent accidental modifications to installed packages.

- Never modify, replace or follow existing symlinks when performing package installation, updates or garbage collection.
- Detect unexpected symlinks and filesystem inconsistencies.
- Protect package files against accidental modification.
- Prefer read-only filesystem permissions for installed package files where supported.
- Preserve the ability to perform normal Git operations when explicitly entering development mode.
- Provide an intentional way to unlock a package for development.
- Clearly indicate when a package is protected, unlocked or modified.
- Restore protection after package updates where appropriate.

Consider platform-specific permission behavior on Windows and Linux.

Do not assume read-only permissions provide a security boundary. They are an accidental-modification safeguard.

Be especially careful with `.git` metadata, Git LFS files and filesystem permission changes.

## 5. Parallel Execution

Parallel package processing is essential.

- Configurable maximum number of concurrent jobs.
- Default: 4 workers or whatever makes sense.
- Support concurrent operations against the same shared cache.
- Avoid redundant downloads and Git operations.
- Synchronize access to shared resources.
- Ensure failures in one package do not corrupt other package operations.
- Provide deterministic final results regardless of execution order.

The implementation must be safe when multiple Packsy processes operate on the same cache simultaneously.

## 6. Progress Visualization and Output

A clear and recognizable parallel execution visualization is an important usability requirement.

### Interactive terminal output
- Overall progress indicator.
- Individual progress and status for every package.
- Clearly distinguish:
  - Queued
  - Running
  - Completed
  - Skipped
  - Failed
- Show which packages are processed concurrently.
- Show individual job progress where meaningful.
- Display concise status messages and useful error information.
- Avoid overwhelming the terminal with Git output.

The parallel execution state should be immediately recognizable, not just a collection of generic progress messages.

### Static output / CI mode
Provide a non-dynamic output mode.

- No ANSI escape sequences.
- No terminal cursor manipulation.
- No repeatedly overwritten terminal lines.
- No reliance on interactive terminal features.
- Emit stable, readable log lines.
- Clearly report package start, completion, skip and failure events.
- Preserve useful progress information.
- Support GitLab CI and GitHub Actions.

Interactive and CI output should share the same underlying execution and status model.

## 7. CLI

Provide a coherent CLI with at least:

- `packsy install`
- `packsy update`
- `packsy check`
- `packsy gc`

Consider whether project-level and cache-level garbage collection should be separate commands or explicit options.

Additional requirements:
- Verbosity levels (`-v`, `-vv`, etc.).
- Structured logging.
- Non-interactive operation.
- Appropriate exit codes.
- Clear error messages.
- Dry-run support where applicable.
- Centralized exception handling in `main`.
- force to overwrite dirty repos

Do not unnecessarily expand the CLI.

## 8. Platform Support

Support both:

- Windows
- Linux

Linux support is particularly important for CI.

Ensure:
- Cross-platform filesystem handling.
- Correct path handling.
- Platform-aware symlink handling.
- Platform-aware file permissions.
- Consistent CLI behavior.
- Compatible Git and Git LFS execution.
- No Windows-only assumptions in the architecture.

## 9. Architecture and Implementation

Existing project context:
- Python 3.10+.
- Modular implementation.
- Existing files include:
  - `src/__main__.py`
  - `src/cli_argument_parser.py`
  - `src/project_manifest_parser.py`
  - `src/git_wrapper.py`
  - `src/package_updater.py`
- TOML manifest.
- Pytest and coverage.
- Windows was originally the primary platform.

Do not hesitate to throw the whole implenentation away. Make it a professional state of the art python project.

Prefer:
- Clear separation of responsibilities.
- Explicit types and well-defined interfaces.
- Small, testable functions.
- Context managers for resource management.
- Robust subprocess handling.
- Atomic filesystem operations.
- Explicit concurrency control.
- No unnecessary dependencies.
- No dynamic allocation concerns (Python implementation).

Avoid:
- Overengineering.
- Duplicated Git logic.
- Hidden filesystem side effects.
- Broad exception swallowing.
- Unnecessary abstractions.
- Silent recovery from inconsistent states.

## 10. Testing and Quality

Ensure all errors cases you can think of are handled, and prefer high availability (e.g. one aborted download should not crash the whole run).

Build comprehensive automated tests.

Cover at least:
- Manifest parsing and validation.
- Lock file generation and reproducibility.
- Annotated tag resolution.
- Git LFS behavior.
- Install and update workflows.
- Development workflow with local commits and pushes.
- Dirty working tree protection.
- Symlink safety.
- Read-only permission handling.
- Concurrent access to identical cache entries.
- Concurrent access from multiple Packsy processes.
- Cache garbage collection.
- Project garbage collection.
- Interrupted operations and recovery.
- Windows and Linux compatibility.
- Interactive and static output modes.
- Correct exit codes for CI.

Use temporary local Git repositories for integration tests. Avoid relying on external Git servers or network connectivity in unit tests.

## 11. Implementation Process

Follow these steps:

1. Inspect the complete existing project.
2. Summarize the current architecture and implemented functionality.
3. Identify gaps, architectural problems and potential conflicts between requirements.
4. Design the target architecture and state transitions.
5. Pay particular attention to cache concurrency, symlink safety, package protection and the development workflow.
6. Present a concise implementation plan.
7. Implement the changes in coherent stages.
8. Add or adapt automated tests alongside implementation.
9. Run the full test suite on Windows and Linux where possible.
10. Update documentation and usage examples.

Do not merely produce a design document or recommendations. Implement the agreed functionality.

If a requirement is ambiguous or conflicts with existing behavior, explain the issue and propose a technically sound solution before making potentially destructive architectural decisions.

## Definition of Done

Packsy should provide a reliable workflow where developers can:

- Install reproducible Git-based dependencies.
- Work directly inside package checkouts.
- Commit and push package changes normally.
- Update packages without losing local work.
- Share a cache safely across projects and concurrent processes.
- Detect dependency inconsistencies.
- Clean up unused project installations and cache revisions.
- Prevent accidental package modifications.
- Run everything on Windows and Linux.
- Get clear parallel progress visualization locally.
- Get deterministic, static and readable output in CI.

**Most importantly:** Treat package lifecycle management, cache consistency, filesystem safety and concurrent execution as one coherent architecture. Do not implement them as unrelated features.


The existing packsy is in this folder. You can throw it away. Important is to ensure this PC can just type

packsy install

etc from the powershell and it runs, i.e. sth the packsy.cmd solution is needed, also a smooth integration into ci would be nice,
keep in mind if you change the folder struture (you probably add a src folder i guess).

I added an examples folder with a manifest that should be in the root folder where packsy install is called. 
and one example package 'util'. I would also like to have some dependency check, i.e. if there is a dependency in the package manifest that is not yet in the project or with an incompatible version it should be detected. But no automatic recursive dependency resolution where all the dependencies are downloaded although not in the packsy.toml.