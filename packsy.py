import argparse
from datetime import datetime, timezone
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path
import tomllib as toml
from typing import List

PACKSY_TOML = "packsy.toml"
PACKSY_LOCK_TOML = "packsy.lock.toml"
GITIGNORE = ".gitignore"

GITIGNORE_START_SENTINEL = "# packsy start (auto-generated, do not edit)"
GITIGNORE_END_SENTINEL = "# packsy end (auto-generated, do not edit)"

CACHE_DIR = Path.home() / ".packsy" / "git_cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

def on_rm_error(func, path, exc_info):
    os.chmod(path, stat.S_IWRITE)
    os.unlink(path)

def write_lockfile(installed_packages, path):
    path_w = max(len(pkg["path"]) for pkg in installed_packages)
    url_w = max(len(pkg["url"]) for pkg in installed_packages)
    ref_w = max(len(pkg["ref"]) for pkg in installed_packages)
    resolved_w = max(len(pkg["resolved_ref"]) for pkg in installed_packages)
    sha_w = max(len(pkg["sha"]) for pkg in installed_packages)

    with open(path, "w") as f:
        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S %Z")
        f.write("# Packsy lock-file (auto-generated, do not edit)\n")
        f.write(f"# Generated at: {timestamp}\n\n")
        f.write("[packages]\n")

        for pkg in sorted(installed_packages, key=lambda p: p["path"]):
            path_string = f'"{pkg["path"]}"'
            url = f'"{pkg["url"]}"'
            ref = f'"{pkg["ref"]}"'
            resolved_ref = f'"{pkg["resolved_ref"]}"'
            sha = f'"{pkg["sha"]}"'
            line = (
                f'{path_string:<{path_w+2}} = {{ '
                f'url = {url:<{url_w+2}}, '
                f'ref = {ref:<{ref_w+2}}, '
                f'resolved_ref = {resolved_ref:<{resolved_w+2}}, '
                f'sha = {sha:<{sha_w+2}} '
                f'}}\n'
            )
            f.write(line)

def update_gitignore(packages):
    paths = [pkg["path"].rstrip("/") for pkg in packages]
    new_block = "\n".join([GITIGNORE_START_SENTINEL, *paths, GITIGNORE_END_SENTINEL]) + "\n"

    if not os.path.exists(GITIGNORE):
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

def parse_ls_remote(output):
    output = output.decode("utf-8", errors="replace")
    index = {"ref": {}, "tag": {}, "head": {}, "sha": {}, "short_sha_7": {}, "short_sha_8": {}}
    for line in output.splitlines():
        sha, ref = line.strip().split("\t", 1)
        if ref == "HEAD":
            continue
        entry = {"sha": sha, "ref": ref}
        index["ref"][ref] = entry
        if ref.startswith("refs/tags/"):
            index["tag"][ref.removeprefix("refs/tags/")] = entry
        if ref.startswith("refs/heads/"):
            index["head"][ref.removeprefix("refs/heads/")] = entry
        index["sha"][sha] = entry
        index["short_sha_7"][sha[:7]] = entry
        index["short_sha_8"][sha[:8]] = entry
    return index

def resolve_ref(index, name):
    for key in ["ref", "tag", "head", "sha", "short_sha_7", "short_sha_8"]:
        if ref := index[key].get(name):
            return ref
    return None

def url_to_cache_folder(url: str) -> Path:
    # Replace scheme separator and all illegal characters with underscore
    safe_name = re.sub(r'[^0-9A-Za-z._-]', '_', url)
    return CACHE_DIR / safe_name

def ensure_cache_repo(url: str) -> Path:
    cache_path = url_to_cache_folder(url)
    if not cache_path.exists():
        print(f"Cloning cache for {url} ...")
        subprocess.run(["git", "clone", "--bare", url, str(cache_path)], check=True)
    else:
        subprocess.run(["git", "-C", str(cache_path), "fetch", "--prune", "origin"], check=True)
    return cache_path

def is_dirty(path: Path) -> bool:
    result = subprocess.run(["git", "status", "--porcelain"], cwd=path,
                            capture_output=True, text=True)
    return bool(result.stdout.strip())

def materialize_package(path: Path, sha: str, cache_repo: Path, use_symlink=True):
    if path.exists():
        if path.is_symlink() or path.is_dir():
            shutil.rmtree(path, ignore_errors=False, onerror=on_rm_error)

    if use_symlink:
        store_path = cache_repo / sha
        if not store_path.exists():
            subprocess.run([
                "git", "-C", str(cache_repo),
                "-c", "advice.detachedHead=false",
                "worktree", "add", str(store_path), sha
            ], check=True)
        path.symlink_to(store_path, target_is_directory=True)
    else:
        subprocess.run([
            "git", "clone", "--progress", str(cache_repo), str(path)
        ], check=True)
        subprocess.run([
            "git", "-C", str(path), "-c", "advice.detachedHead=false", "checkout", sha
        ], check=True)

def load_lockfile():
    if os.path.exists(PACKSY_LOCK_TOML):
        with open(PACKSY_LOCK_TOML, "rb") as f:
            return toml.load(f).get("packages", {})
    return {}

def install(fresh=False):
    with open(PACKSY_TOML, "rb") as f:
        data = toml.load(f)
    packages = data["packages"]
    lock_data = load_lockfile() if not fresh else {}
    installed_packages = []

    total = len(packages)
    for i, (path, pkg) in enumerate(packages.items(), start=1):
        url = pkg["url"]
        ref = pkg["ref"]
        use_symlink = pkg.get("symlink", True)
        print(f"\n[{i}/{total}] Installing '{path}' from {url}@{ref} ...")

        path_obj = Path(path)

        cache_repo = ensure_cache_repo(url)
        index = parse_ls_remote(subprocess.run(["git", "ls-remote", url], stdout=subprocess.PIPE).stdout)
        resolved_ref = resolve_ref(index, ref)
        if not resolved_ref:
            raise ValueError(f"Reference '{ref}' not found in repository '{url}'")
        sha = resolved_ref["sha"]

        lock_sha = lock_data.get(path, {}).get("sha")
        skip = (lock_sha == sha and path_obj.exists() and not is_dirty(path_obj))
        if skip:
            print(f"Skipping '{path}' (already up to date)")
        else:
            materialize_package(path_obj, sha, cache_repo, use_symlink)
            print(f"Installed '{path}' at SHA {sha}")

        installed_packages.append({
            "path": path,
            "url": url,
            "ref": ref,
            "resolved_ref": resolved_ref["ref"],
            "sha": sha,
        })

    # Only write lockfile if changed
    current_paths = set(pkg["path"] for pkg in installed_packages)
    lock_paths = set(lock_data.keys())
    if installed_packages != list(lock_data.values()) or current_paths != lock_paths:
        write_lockfile(installed_packages, PACKSY_LOCK_TOML)
        update_gitignore(installed_packages)

    print(f"\nAll packages processed")

def update_packages():
    # behaves like install() but updates packages if a newer SHA exists
    print("Updating packages...")
    install(fresh=False)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["install", "update"])
    args = parser.parse_args()
    try:
        if args.command == "install":
            fresh = not os.path.exists(PACKSY_LOCK_TOML)
            install(fresh=fresh)
        elif args.command == "update":
            update_packages()
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    sys.exit(0)

if __name__ == "__main__":
    main()
