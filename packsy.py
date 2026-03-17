import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import fnmatch
import json
import logging
import os
from pathlib import Path
import re
import semver
import shutil
import stat
import subprocess
import sys
import time
import tomllib as toml
import queue
import threading

PACKSY_CACHE_ENV_VAR = "PACKSY_CACHE"
PACKSY_CACHE_DEFAULT_DIR = Path.home() / ".packsy" / "cache"
BOOKKEEPING_FILE = "bookkeeping.json"
PACKSY_TOML = "packsy.toml"
PACKSY_LOCK_TOML = "packsy_lock.toml"
GITIGNORE = ".gitignore"
GITIGNORE_START_SENTINEL = "# packsy start (auto-generated, do not edit)"
GITIGNORE_END_SENTINEL = "# packsy end (auto-generated, do not edit)"

status_queue = queue.Queue()
logger = logging.getLogger("packsy")


def printer_thread(packages, max_path_len):
    N = len(packages)
    states = ["pending"] * N

    for i, pkg in enumerate(packages):
        pkg_fmt = f"{pkg:<{max_path_len}}"
        sys.stdout.write(f"[{i + 1:0{len(str(N))}d}/{N}] {pkg_fmt}: pending\r\n")

    sys.stdout.flush()

    while True:
        i, text = status_queue.get()

        if states[i] == text:
            continue

        states[i] = text

        pkg = packages[i]
        pkg_fmt = f"{pkg:<{max_path_len}}"

        move_up = N - i
        sys.stdout.write(f"\033[{move_up}A")
        sys.stdout.write("\r")
        sys.stdout.write("\033[2K")
        sys.stdout.write(f"[{i + 1:0{len(str(N))}d}/{N}] {pkg_fmt}: {text}\n")
        sys.stdout.write(f"\033[{move_up - 1}B")
        sys.stdout.flush()


def on_rmtree_exc(func, path, exc_info):
    os.chmod(path, stat.S_IWRITE)
    os.unlink(path)


def git_run(cmd, retries=5):
    for i in range(retries + 1):
        try:
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT, check=True)
            return
        except subprocess.CalledProcessError:
            if i == retries:
                raise
            time.sleep(1)


def git_clone_with_progress(cmd, pkg_index):
    p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, bufsize=1)

    for line in p.stderr:
        line = line.strip()

        stages = [
            "Receiving objects",
            "Resolving deltas",
            "Updating files",
            "Filtering content",
        ]

        max_stage_len = max(len(stage) for stage in stages)

        for stage in stages:
            if line.startswith(stage):
                pattern = re.compile(
                    r"""
                    ^(?P<action>[^:]+):\s*          
                    (?P<pct>\d+%)\s*                
                    \((?P<count>\d+/\d+)\)          
                    (?:,\s*(?P<size>[\d.]+\s+\w+)\s*\|\s*(?P<speed>[\d.]+\s+\w+/s))?
                    (?:,\s*done)?$                  
                """,
                    re.VERBOSE,
                )

                m = pattern.match(line)
                if m:
                    action = m.group("action")
                    pct = m.group("pct")
                    count = m.group("count")
                    size = m.group("size") or ""
                    speed = m.group("speed") or ""

                text = f"cloning - {action.lower():<{max_stage_len + 1}} {pct:>4} {count:>13} {size:>13} {speed:>13}"
                status_queue.put((pkg_index, text))
                break

    rc = p.wait()

    if rc != 0:
        raise subprocess.CalledProcessError(rc, cmd)


def git_util_clone(url: str, dest: Path, pkg_index=None) -> None:
    cmd = ["git", "clone", "--progress", str(url), str(dest)]

    if pkg_index is None:
        git_run(cmd)
    else:
        git_clone_with_progress(cmd, pkg_index)


def git_util_fetch(repo_dir: Path, url: str) -> None:
    git_run(["git", "-C", str(repo_dir), "fetch", "--prune", url])


def git_util_checkout(repo_dir: Path, sha: str, pkg_index=None) -> bool:
    cmd = [
        "git",
        "-C",
        str(repo_dir),
        "-c",
        "advice.detachedHead=false",
        "checkout",
        sha,
    ]
    if pkg_index is None:
        git_run(cmd)
    else:
        return git_clone_with_progress(cmd, pkg_index)


def git_util_lfs_pull(repo_dir: Path, pkg_index=None):
    cmd = ["git", "-C", str(repo_dir), "lfs", "pull"]
    if pkg_index is None:
        git_run(cmd)
        return True
    else:
        git_clone_with_progress(cmd, pkg_index)


def git_util_get_head_sha(repo_dir):
    return subprocess.check_output(["git", "-C", str(repo_dir), "rev-parse", "HEAD"], text=True).strip()


def git_util_get_commit_sha(repo_dir, ref):
    return subprocess.check_output(["git", "-C", str(repo_dir), "rev-parse", f"{ref}^{{commit}}"], text=True).strip()


def git_util_is_dirty(repo_dir):
    return subprocess.check_output(["git", "-C", str(repo_dir), "status", "--porcelain"], text=True)

def git_util_is_detached(repo_dir):
    try:
        subprocess.check_output(
            ["git", "-C", str(repo_dir), "symbolic-ref", "--quiet", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
        )
        return False  # on a branch
    except subprocess.CalledProcessError:
        return True  # detached HEAD

def git_util_resolve_ref_local(repo_dir, ref):
    candidates = [f"refs/tags/{ref}", f"refs/heads/{ref}", ref]

    for r in candidates:
        try:
            sha = subprocess.check_output(
                ["git", "-C", str(repo_dir), "rev-parse", r],
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
            return {"ref": r, "sha": sha}
        except subprocess.CalledProcessError:
            continue

    return None


def git_repo_is_valid(repo_dir: Path):
    try:
        subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "--git-dir"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )
        return True
    except subprocess.CalledProcessError:
        return False


def git_checkout_is_valid(repo_dir: Path):
    try:
        subprocess.check_output(["git", "-C", str(repo_dir), "rev-parse", "HEAD"], stderr=subprocess.DEVNULL)
        return True
    except subprocess.CalledProcessError:
        return False


def determine_cache_dir():
    env = os.getenv(PACKSY_CACHE_ENV_VAR)

    if env:
        return Path(env)
    else:
        return PACKSY_CACHE_DEFAULT_DIR


def determine_repo_cache_dir_name(url: str) -> Path:
    url = url.replace(".git", "")

    if url.startswith("git@"):
        url = url.replace("git@", "")
        host, path = url.split(":", 1)
    else:
        host, path = url.split("://", 1)[1].split("/", 1)

    host = host.split(".", 1)[0]
    path = path.replace("/", "_")

    name = host + "_" + path

    return name


def write_lockfile(packages: dict, lockfile_path: Path):
    path_w = max(len(path) for (path, _) in packages.items())
    url_w = max(len(pkg["url"]) for (_, pkg) in packages.items())
    ref_w = max(len(pkg["ref"]) for (_, pkg) in packages.items())
    symlink_w = len("false")
    resolved_w = max(len(pkg["resolved_ref"]) for (_, pkg) in packages.items())
    sha_w = max(len(pkg["sha"]) for (_, pkg) in packages.items())

    with open(lockfile_path, "w") as f:
        f.write("# Packsy lock-file (auto-generated, do not edit)\n")
        f.write("[packages]\n")

        for path, pkg in packages.items():
            path_string = f'"{path}"'
            url = f'"{pkg["url"]}"'
            ref = f'"{pkg["ref"]}"'
            symlink = f'"{pkg["symlink"].__str__().lower()}"'
            resolved_ref = f'"{pkg["resolved_ref"]}"'
            sha = f'"{pkg["sha"]}"'
            line = (
                f"{path_string:<{path_w + 2}} = {{ "
                f"url = {url:<{url_w + 2}}, "
                f"ref = {ref:<{ref_w + 2}}, "
                f"symlink = {symlink:<{symlink_w + 2}}, "
                f"resolved_ref = {resolved_ref:<{resolved_w + 2}}, "
                f"sha = {sha:<{sha_w + 2}} "
                f"}}\n"
            )
            f.write(line)


def update_gitignore(packages):
    paths = [path.rstrip("/") for (path, _) in packages.items()]
    new_block = "\n".join([GITIGNORE_START_SENTINEL, *paths, GITIGNORE_END_SENTINEL]) + "\n"

    if not Path.exists(GITIGNORE):
        with open(GITIGNORE, "w") as f:
            f.write(new_block)
    else:
        with open(GITIGNORE, "r") as f:
            content = f.read()

        if GITIGNORE_START_SENTINEL in content and GITIGNORE_END_SENTINEL in content:
            before, _, rest = content.partition(GITIGNORE_START_SENTINEL)
            _, _, after = rest.partition(GITIGNORE_END_SENTINEL)
            before = (before.rstrip("\n") + "\n\n") if before.strip() else ""
            after = ("\n" + after.lstrip("\n")) if after.strip() else ""
            content = before + new_block + after
        else:
            content = (content.rstrip("\n") + "\n\n" + new_block) if content.strip() else new_block

        with open(GITIGNORE, "w") as f:
            f.write(content)


def remove_path_forced(path):
    if os.path.lexists(path):
        if Path(path).is_symlink():
            logger.debug(f"Removing existing symlink {path}")
            Path(path).unlink()
        elif Path(path).is_dir():
            logger.debug(f"Removing existing dir {path}")
            shutil.rmtree(path, onexc=on_rmtree_exc)
        else:
            logger.debug(f"Removing existing file {path}")
            Path(path).unlink()


def process_package(package_path, package_config, cache_dir, i, force=False):
    tic = time.perf_counter()

    dirty = False

    if package_config.get("to_delete"):
        status_queue.put((i, "deleting"))
        if os.path.lexists(package_path) or Path(package_path).is_symlink():
            remove_path_forced(package_path)
        toc = time.perf_counter()
        status_queue.put((i, f"deleted ({toc - tic:0.2f}s)"))
        return package_path, None  # None indicates it's gone from installed_packages

    status_queue.put((i, "processing"))

    repo_cache_dir_name = determine_repo_cache_dir_name(package_config["url"])
    repo_cache_dir = cache_dir / "repos" / repo_cache_dir_name

    if force and repo_cache_dir.exists():
        logger.debug(f"--force removing cache repo {repo_cache_dir}")
        remove_path_forced(repo_cache_dir)

    logger.debug(f"Checking cache for {package_path} at {repo_cache_dir}")

    if repo_cache_dir.exists() and not git_repo_is_valid(repo_cache_dir):
        logger.debug(f"Cached bare repo invalid, removing {repo_cache_dir}")
        remove_path_forced(repo_cache_dir)

    if not repo_cache_dir.exists():
        status_queue.put((i, "cloning"))
        logger.debug(f"Cache directory for {package_path} does not exist: {repo_cache_dir}")
        logger.debug(f"Cloning {package_path} from {package_config['url']} into cache")

        tmp = repo_cache_dir.parent / (repo_cache_dir.name + ".tmp")

        if tmp.exists():
            logger.debug(f"Removing existing temporary directory {tmp}")
            remove_path_forced(tmp)
        git_util_clone(package_config["url"], tmp, i)

        if repo_cache_dir.exists():
            logger.debug(f"Removing existing cache directory {repo_cache_dir}")
            remove_path_forced(repo_cache_dir)

        tmp.rename(repo_cache_dir)

    if package_config["sha"] is None:
        status_queue.put((i, "fetching"))
        logger.debug(f"Fetching updates for {package_path} from {package_config['url']} into cache")

        git_util_fetch(repo_cache_dir, package_config["url"])

        resolved_ref = git_util_resolve_ref_local(repo_cache_dir, package_config["ref"])

        if not resolved_ref:
            raise Exception(f"Could not resolve ref {package_config['ref']} for {package_path} in {repo_cache_dir}")

        package_config["resolved_ref"] = resolved_ref["ref"]
        package_config["sha"] = resolved_ref["sha"]
    else:
        resolved_ref = {
            "ref": package_config["resolved_ref"],
            "sha": package_config["sha"],
        }

    logger.debug(f"Resolved ref {package_config['ref']} to {resolved_ref['sha']} for {package_path}")

    checkout_cache_dir = cache_dir / "checkouts" / repo_cache_dir_name / resolved_ref["sha"][:8]

    if force and checkout_cache_dir.exists():
        logger.debug(f"--force removing checkout cache {checkout_cache_dir}")
        remove_path_forced(checkout_cache_dir)

    if checkout_cache_dir.exists() and not git_checkout_is_valid(checkout_cache_dir):
        logger.debug(f"Cached checkout invalid, removing {checkout_cache_dir}")
        remove_path_forced(checkout_cache_dir)

    if not checkout_cache_dir.exists():
        status_queue.put((i, "checkout"))
        logger.debug(f"Checkout cache directory for {package_path} does not exist: {checkout_cache_dir}")
        logger.debug(f"Checking out {package_path} at {resolved_ref['sha']} into cache")

        tmp = checkout_cache_dir.parent / (checkout_cache_dir.name + ".tmp")
        if tmp.exists():
            logger.debug(f"Removing existing temporary directory {tmp}")
            remove_path_forced(tmp)

        git_util_clone(repo_cache_dir, tmp, i)
        git_util_checkout(tmp, resolved_ref["sha"])
        git_util_lfs_pull(tmp, i)

        if checkout_cache_dir.exists():
            logger.debug(f"Removing existing checkout cache directory {checkout_cache_dir}")
            remove_path_forced(checkout_cache_dir)

        tmp.rename(checkout_cache_dir)
    else:
        logger.debug(f"Checkout cache directory for {package_path} already exists: {checkout_cache_dir}")

    if package_config["symlink"]:
        status_queue.put((i, "symlink"))
        if (
            os.path.lexists(package_path)
            and Path(package_path).is_symlink()
            and Path(package_path).resolve() == checkout_cache_dir.resolve()
        ):
            logger.debug(f"Symlink for {package_path} already exists and is correct, skipping")
        else:
            if os.path.lexists(package_path):
                remove_path_forced(package_path)

            logger.debug(f"Creating symlink for {package_path} to {checkout_cache_dir}")
            Path(package_path).parent.mkdir(parents=True, exist_ok=True)
            Path(package_path).symlink_to(checkout_cache_dir, target_is_directory=True)
    else:
        status_queue.put((i, "copying"))
        logger.debug("Copying")
        if os.path.lexists(package_path):
            remove = False
            if git_util_is_dirty(Path(package_path)):
                logger.debug(f"{package_path} is dirty. Skipping.")
                dirty = True
                status_queue.put((i, "dirty. Skipping"))
            elif Path(package_path).is_symlink():
                logger.debug(f"{package_path} is simlink. Removing")
                remove = True
            elif git_util_get_head_sha(Path(package_path)) != resolved_ref["sha"]:
                logger.debug(f"{package_path} is not correct sha. Removing")
                remove = True
            elif not git_util_is_detached(Path(package_path)):
                logger.debug(f"{package_path} is not detached. Removing")
                remove = True 
            else:
                logger.debug(f"{package_path} already exists and is correct (detached, not dirty, no symlink, correct sha)")

            if remove:
                remove_path_forced(package_path)
                logger.debug(f"Copying {checkout_cache_dir} to {package_path}")
                shutil.copytree(str(checkout_cache_dir), str(package_path))

    installed_package = {
        **package_config,
        "resolved_ref": resolved_ref["ref"],
        "sha": resolved_ref["sha"],
    }

    toc = time.perf_counter()

    if not dirty:
        status_queue.put((i, f"done ({toc - tic:0.2f}s)"))

    return package_path, installed_package


def load_lockfile():
    if Path.exists(PACKSY_LOCK_TOML):
        with open(PACKSY_LOCK_TOML, "rb") as f:
            return toml.load(f).get("packages", {})
    return {}


def filter_manifest_packages(manifest_packages: dict, patterns: list[str]) -> dict:
    if not patterns:
        return manifest_packages

    filtered = {}
    for pattern in patterns:
        for pkg_key in manifest_packages.keys():
            if fnmatch.fnmatch(pkg_key, pattern):
                filtered[pkg_key] = manifest_packages[pkg_key]
    return filtered


def load_manifest():
    logger.debug(f"Project manifest {Path(PACKSY_TOML).resolve()}")

    with open(PACKSY_TOML, "rb") as f:
        data = toml.load(f)

    return data["packages"]


def resolve_packages(manifest, lockfile, filters, is_update):
    if is_update:
        merged = dict(manifest)
    else:
        merged = {**lockfile, **manifest}

    merged = filter_manifest_packages(merged, filters)

    plan = {}

    for path, cfg in merged.items():
        prev = lockfile.get(path)

        if prev and not is_update:
            plan[path] = dict(prev)
        else:
            plan[path] = {
                "url": cfg["url"],
                "ref": cfg["ref"],
                "symlink": cfg["symlink"],
                "resolved_ref": None,
                "sha": None,
            }

    return plan


def run_package_installers(packages, installed_packages, cache_dir, n_workers, force):
    max_path_len = max(len(p) for p in packages)
    package_list = list(packages)

    printer = threading.Thread(target=printer_thread, args=(package_list, max_path_len), daemon=True)
    printer.start()

    with ThreadPoolExecutor(max_workers=n_workers) as executor:
        futures = [
            executor.submit(process_package, path, config, cache_dir, i, force)
            for i, (path, config) in enumerate(packages.items())
        ]

        for f in as_completed(futures):
            path, config = f.result()
            if config is not None:
                installed_packages[path] = config
            else:
                # Deleted packages should not be in the lockfile
                installed_packages.pop(path, None)


def finalize_install(installed_packages):
    logger.debug(f"Lockfile: {Path(PACKSY_LOCK_TOML).resolve()}")

    installed_packages = dict(sorted(installed_packages.items()))

    write_lockfile(installed_packages, PACKSY_LOCK_TOML)

    logger.debug(f"gitignore: {Path(GITIGNORE).resolve()}")
    update_gitignore(installed_packages)


def check_package_dependencies_semver(packages: dict):
    """
    GCC/Clang style dependency check.
    Prints warnings in the format:
        <file>:<line>:<col>: <type>: <message>
    """

    name_to_path = {Path(p).name: Path(p) for p in packages}
    warnings_found = False

    for pkg_path_str, pkg_config in packages.items():
        if pkg_config.get("to_delete", False):
            continue

        pkg_path = Path(pkg_path_str)
        pkg_name = pkg_path.name
        manifest_path = pkg_path / f"{pkg_name}.toml"

        if not manifest_path.exists():
            logger.info(f"\\{manifest_path}:1:1: warning: missing package toml, skipping dependency check")
            warnings_found = True
            continue

        try:
            with open(manifest_path, "rb") as f:
                pkg_data = toml.load(f)
        except Exception as e:
            logger.info(f"\\{manifest_path}:1:1: warning: failed to read package toml: {e}")
            warnings_found = True
            continue

        dependencies = pkg_data.get("dependencies", {})

        for dep_name, dep_spec in dependencies.items():
            dep_path = name_to_path.get(dep_name)
            if not dep_path:
                logger.info(f"\\{manifest_path}:1:1: warning: dependency missing: {dep_name} (requires {dep_spec})")
                warnings_found = True
                continue

            dep_manifest = dep_path / f"{dep_name}.toml"
            if not dep_manifest.exists():
                logger.info(
                    f"\\{manifest_path}:1:1: warning: dependency toml missing: {dep_name} (requires {dep_spec})"
                )
                warnings_found = True
                continue

            try:
                with open(dep_manifest, "rb") as f:
                    dep_data = toml.load(f)
                    dep_version = dep_data.get("version")
            except Exception as e:
                logger.info(f"\\{manifest_path}:1:1: warning: could not read version for dependency {dep_name}: {e}")
                warnings_found = True
                continue

            if not dep_version:
                logger.info(f"\\{manifest_path}:1:1: warning: dependency version unknown: {dep_name}")
                warnings_found = True
                continue

            try:
                if not semver.VersionInfo.parse(dep_version).match(dep_spec):
                    logger.info(
                        f"\\{manifest_path}:1:1: warning: dependency version mismatch: {dep_name} requires {dep_spec}, installed {dep_version}"
                    )
                    warnings_found = True
            except Exception as e:
                logger.info(f"\\{manifest_path}:1:1: warning: dependency check error for {dep_name}: {e}")
                warnings_found = True

    if not warnings_found:
        logger.info("All dependencies satisfied.")


def install(is_update: bool, is_force: bool, n_workers: int, package_filters: list[str]) -> None:
    tic_total = time.perf_counter()

    manifest_packages = load_manifest()
    cache_dir = determine_cache_dir()
    installed_packages = load_lockfile()

    packages = resolve_packages(manifest_packages, installed_packages, package_filters, is_update)

    if is_update:
        deleted_packages = [k for k in installed_packages.keys() if k not in manifest_packages]

        for pkg_path in deleted_packages:
            packages[pkg_path] = {
                "to_delete": True  # special flag
            }

    if packages:
        run_package_installers(packages, installed_packages, cache_dir, n_workers, is_force)
    else:
        logger.debug("No packages to install/update")

    finalize_install(installed_packages)

    save_bookkeeping(installed_packages, cache_dir)

    logger.debug(f"Total time: {time.perf_counter() - tic_total:0.2f} seconds")


def save_bookkeeping(installed_packages, cache_dir: Path):
    bookkeeping_path = cache_dir / BOOKKEEPING_FILE

    # Load existing bookkeeping if it exists
    if bookkeeping_path.exists():
        try:
            with open(bookkeeping_path, "r", encoding="utf-8") as f:
                bookkeeping = json.load(f)
        except Exception:
            bookkeeping = {}
    else:
        bookkeeping = {}

    for path_str, pkg_config in installed_packages.items():
        repo_name = determine_repo_cache_dir_name(pkg_config["url"])
        sha_short = pkg_config["sha"][:8]

        # Always store the absolute project path, regardless of symlink or copy
        abs_path = os.path.abspath(path_str).replace("\\", "/")

        if repo_name not in bookkeeping:
            bookkeeping[repo_name] = {}

        if sha_short not in bookkeeping[repo_name]:
            bookkeeping[repo_name][sha_short] = []

        if abs_path not in bookkeeping[repo_name][sha_short]:
            bookkeeping[repo_name][sha_short].append(abs_path)

    # Save updated bookkeeping
    with open(bookkeeping_path, "w", encoding="utf-8") as f:
        json.dump(bookkeeping, f, indent=4)

    logger.debug(f"Bookkeeping file updated: {bookkeeping_path.resolve()}")


def gc_cache(cache_dir: Path, dry_run: bool = True):
    """
    Garbage-collect unused checkouts in the cache based on bookkeeping.
    If dry_run=True, just prints what would be deleted.
    """
    bookkeeping_path = cache_dir / BOOKKEEPING_FILE
    checkouts_dir = cache_dir / "checkouts"

    if not bookkeeping_path.exists():
        logger.debug(f"No bookkeeping file found at {bookkeeping_path}")
        return

    with open(bookkeeping_path, "r", encoding="utf-8") as f:
        bookkeeping = json.load(f)

    removed_any = False

    for repo_name, shas in bookkeeping.items():
        for sha, project_paths in list(shas.items()):
            # Check if any project path still exists
            still_used = any(
                Path(p).exists()
                and (
                    git_util_get_head_sha(Path(p)) == sha
                    or git_util_get_head_sha(Path(p)) == git_util_get_commit_sha(Path(p), sha)
                )
                for p in project_paths
            )
            checkout_path = checkouts_dir / repo_name / sha

            if not still_used:
                if checkout_path.exists():
                    removed_any = True
                    if dry_run:
                        logger.debug(f"[DRY RUN] Would remove checkout: {checkout_path}")
                    else:
                        logger.debug(f"Removing unused checkout: {checkout_path}")
                        remove_path_forced(checkout_path)
                else:
                    # Cleanup bookkeeping if the checkout folder is gone
                    if not dry_run:
                        del bookkeeping[repo_name][sha]

    # Save bookkeeping after cleanup if not dry_run
    if not dry_run:
        # Remove empty repos
        bookkeeping = {r: s for r, s in bookkeeping.items() if s}
        with open(bookkeeping_path, "w", encoding="utf-8") as f:
            json.dump(bookkeeping, f, indent=4)

    if not removed_any:
        logger.debug("No unused checkouts to remove.")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["install", "update", "check", "gc"], help="Command to execute")
    parser.add_argument("package_filters", nargs="*", help="Optional package paths (supports wildcards)")
    parser.add_argument("--workers", type=int, default=os.cpu_count(), help="Number of worker threads")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force cache reset and reinstallation of packages",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Dry run for gc, does not delete anything",
    )
    args = parser.parse_args()

    # Ensure the cache directory exists
    cache_dir = determine_cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)

    # Path for log file
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_dir = cache_dir / "logs"

    if not log_dir.exists():
        Path.mkdir(log_dir)

    log_file = log_dir / "packsy.log"
    log_file_timestamp = log_dir / f"packsy_{timestamp}.log"

    # Configure the global logger
    logger = logging.getLogger("packsy")
    logger.setLevel(logging.DEBUG)  # or INFO

    # Console handler (optional)
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_formatter = logging.Formatter("%(message)s")
    console_handler.setFormatter(console_formatter)
    logger.addHandler(console_handler)

    # File handler
    file_handler = logging.FileHandler(log_file, mode="w", encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)  # log everything to file
    file_formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    file_handler.setFormatter(file_formatter)
    logger.addHandler(file_handler)
    shutil.copyfile(log_file, log_file_timestamp)

    try:
        if args.command == "gc":
            gc_cache(cache_dir, dry_run=args.dry_run)
            return
        elif args.command == "install":
            logger.info("Running packsy install")
            install(False, args.force, args.workers, args.package_filters)
        elif args.command == "update":
            logger.info("Running packsy update")
            install(True, args.force, args.workers, args.package_filters)
        elif args.command == "check":
            logger.info("Checking dependencies for installed packages...")
            installed_packages = load_lockfile()
            check_package_dependencies_semver(filter_manifest_packages(installed_packages, args.package_filters))    

    except Exception as e:
        logger.debug(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
