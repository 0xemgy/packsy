import argparse
import os
import shutil
import stat
import subprocess
import sys
import time
import tomllib as toml
from typing import List

PACKSY_TOML = "packsy.toml"
GITIGNORE = ".gitignore"

GITIGNORE_START_SENTINEL = "# packsy start (auto-generated, do not edit)"
GITIGNORE_END_SENTINEL = "# packsy end (auto-generated, do not edit)"

def on_rm_error( func, path, exc_info):
    os.chmod(path, stat.S_IWRITE)
    os.unlink(path)

# Update .gitignore in the same directory as PACKSY_TOML
# def update_gitignore(paths: List[str]):
#     # Prepare block lines
#     unique_sorted = sorted(dict.fromkeys(paths))
#     block_lines = [start_marker + "\n"]
#     for p in unique_sorted:
#         block_lines.append(p.rstrip() + "\n")
#     block_lines.append(end_marker + "\n")

#     if not os.path.exists(gitignore):
#         # Create new .gitignore with the block
#         with open(gitignore, "w", newline="\n") as gf:
#             gf.writelines(block_lines)
#         return

#     # Read existing file
#     with open(gitignore, "r", encoding="utf-8", errors="surrogateescape") as gf:
#         lines = gf.readlines()

#     # Find markers
#     start_idx = end_idx = None
#     for i, ln in enumerate(lines):
#         if start_marker in ln:
#             start_idx = i
#             break
#     for i, ln in enumerate(lines):
#         if end_marker in ln:
#             end_idx = i
#             break

#     if start_idx is not None and end_idx is not None and start_idx <= end_idx:
#         # Replace inclusive range
#         new_lines = lines[:start_idx] + block_lines + lines[end_idx+1:]
#     else:
#         # Append at end (ensure file ends with newline)
#         if len(lines) == 0 or not lines[-1].endswith("\n"):
#             lines[-1] = lines[-1] + "\n"
#         new_lines = lines + ["\n"] + block_lines

#     with open(gitignore, "w", encoding="utf-8", newline="\n") as gf:
#         gf.writelines(new_lines)
# pkg_paths = [pkg.get("path", "") for pkg in packages]
# _update_gitignore(pkg_paths, gitignore_path)




def main():
    parser = argparse.ArgumentParser()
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

    # Install packages
    tic_all = time.perf_counter()

    for i, pkg in enumerate(packages, start=1):
        path = pkg["path"]
        url = pkg["url"]
        ref = pkg["ref"]

        tic = time.perf_counter()
        print(f"\n[{i}/{total}] Installing '{path}' from {url}@{ref} ...")

        if os.path.exists(path):
            if os.path.islink(path):
                os.rmdir(path)
            else:
                shutil.rmtree(path, ignore_errors=False, onexc=on_rm_error)

        subprocess.run(
            ["git", "clone", "--branch", ref, "--progress", url, path],
            check=True,
            stderr=sys.stderr
        )

        toc = time.perf_counter()
        print(f"Installed '{path}' in {toc - tic:.2f} seconds")

    toc_all = time.perf_counter()
    print(f"\nAll packages installed in {toc_all - tic_all:.2f} seconds")

    # Update .gitignore
    pkg_paths = [pkg.get("path", "") for pkg in packages]
    pkg_paths = sorted(dict.fromkeys(pkg_paths))
    new_block = "\n".join([GITIGNORE_START_SENTINEL, *pkg_paths, GITIGNORE_END_SENTINEL]) + "\n"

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

if __name__ == "__main__":
    main()
