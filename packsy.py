import argparse
from datetime import datetime, timezone
import os
import shutil
import stat
import subprocess
import sys
import time
import tomllib as toml
from typing import List

PACKSY_TOML = "packsy.toml"
PACKSY_LOCK_TOML = "packsy.lock.toml"
GITIGNORE = ".gitignore"

GITIGNORE_START_SENTINEL = "# packsy start (auto-generated, do not edit)"
GITIGNORE_END_SENTINEL = "# packsy end (auto-generated, do not edit)"

def on_rm_error( func, path, exc_info):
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

        for pkg in installed_packages:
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
    paths = [pkg["path"] for pkg in packages]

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

            if before.strip():
                before = before.rstrip("\n") + "\n\n"
            else:
                before = ""

            if after.strip():
                after = "\n" + after.lstrip("\n")
            else:
                after = ""

            content = before + new_block + after
        else:
            if content.strip():
                content = content.rstrip("\n") + "\n\n" + new_block
            else:
                content = new_block

        with open(GITIGNORE, "w") as f:
            f.write(content)

def parse_ls_remote(output):
    output = output.decode("utf-8", errors="replace")

    index = {
        "ref": {},
        "tag": {},
        "head": {},
        "sha": {},
        "short_sha_7": {},
        "short_sha_8": {},
    }

    for line in output.splitlines():
        sha, ref = line.strip().split("\t", 1)

        if ref == "HEAD" or ref.endswith("^{}"):
            continue

        entry = {"sha": sha, "ref": ref}

        index["ref"][ref] = entry

        if ref.startswith("refs/tags/"):
            ref = ref.removeprefix("refs/tags/")
            index["tag"][ref] = entry

        if ref.startswith("refs/heads/"):
            ref = ref.removeprefix("refs/heads/")
            index["head"][ref] = entry

        index["sha"][sha] = entry
        index["short_sha_7"][sha[:7]] = entry
        index["short_sha_8"][sha[:8]] = entry

    return index

def resolve_ref(index, name):
    for key in ["ref", "tag", "head", "sha", "short_sha_7", "short_sha_8"]:
        if ref := index[key].get(name):
            return ref

    return None

def main():
    parser = argparse.ArgumentParser()
    # TODO add update command that only updates if ref has changed and does not delete if dirty and warns instead
    # TODO add check command that checks if all package semver dependencies are satisfied
    # TODO add optional wildcard for path filtering
    parser.add_argument("command", choices=["install"])
    args = parser.parse_args()

    try:
        if args.command == "install":
            install()
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    sys.exit(0)

def install():
    with open(PACKSY_TOML, "rb") as f:
        data = toml.load(f)

    packages = data["packages"]
    total = len(packages)

    # TODO Get lock data from packsy.lock.toml and skip installation if already up to date
    installed_packages = []

    # Install packages
    tic_all = time.perf_counter()

    # TODO run installations in parallel if possible and show progress bar for each and overall progress bar for all installations
    for i, (path, pkg) in enumerate(data["packages"].items(), start=1):
        url = pkg["url"]
        ref = pkg["ref"]

        # TODO get cache flag and cache and use symlink if cache hit and flag is set

        tic = time.perf_counter()
        print(f"\n[{i}/{total}] Installing '{path}' from {url}@{ref} ...")

        # TODO do not delete if already up to date
        # TODO do not delete if dirty and warn instead
        # TODO do not delete if not empty but different git repo or no git repo and warn instead
        if os.path.exists(path):
            if os.path.islink(path):
                os.rmdir(path)
            else:
                shutil.rmtree(path, ignore_errors=False, onexc=on_rm_error)

        index = parse_ls_remote(subprocess.run(["git", "ls-remote", url], stdout=subprocess.PIPE).stdout)

        if not (resolved_ref := resolve_ref(index, ref)):
            raise ValueError(f"Reference '{ref}' not found in repository '{url}'")

        full_ref = resolved_ref["ref"]
        sha = resolved_ref["sha"]

        # TODO use some nice progress bar instead of git's built in progress and hide git output
        subprocess.run(["git", "clone", "--revision", sha, "--progress", url, path])

        toc = time.perf_counter()
        print(f"Installed '{path}' in {toc - tic:.2f} seconds")

        installed_packages.append({
            "path": path,
            "url": url,
            "ref": ref,
            "resolved_ref": full_ref,
            "sha": sha,
        })

    toc_all = time.perf_counter()
    print(f"\nAll packages installed in {toc_all - tic_all:.2f} seconds")

    installed_packages_sorted = sorted(installed_packages, key=lambda p: p["path"])

    write_lockfile(installed_packages_sorted, PACKSY_LOCK_TOML)
    update_gitignore(installed_packages_sorted)

if __name__ == "__main__":
    main()
