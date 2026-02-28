import argparse
import os
import shutil
import stat
import subprocess
import sys
import time
import tomllib as toml

PACKSY_TOML = "packsy.toml"

def on_rm_error( func, path, exc_info):
    os.chmod( path, stat.S_IWRITE )
    os.unlink( path )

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

if __name__ == "__main__":
    main()