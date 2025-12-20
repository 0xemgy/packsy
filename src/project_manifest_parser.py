import os
import subprocess
import tomllib
import urllib.parse

REQUIRED_KEYS = set(["path", "url", "ref", "cached"])

class ProjectManifestParser:
    def __init__(self, logger, manifest_dir: str, manifest_name: str = "packsy.toml") -> None:
        self.logger = logger
        self.manifest_dir = manifest_dir
        self.manifest_name = manifest_name
        self.manifest_path = f"{manifest_dir}/{manifest_name}"
        self.packages = None
        self.success = True

    def run(self) -> None:
        # Check if manifest file exists
        if not os.path.exists(self.manifest_path):
            self.logger.error(f'Manifest file "{self.manifest_path}" does not exist.', self.manifest_path)
            self.success = False

        # Load and parse the manifest file
        if self.success:
            try:
                with open(self.manifest_path, "rb") as f:
                    manifest_data = tomllib.load(f)
            except tomllib.TOMLDecodeError as e:
                self.logger.error(f'TOML syntax error: "{e.msg}."', self.manifest_path, e.lineno, e.colno)
                self.success = False

        # Validate the manifest structure
        # Check that the manifest contains only the "packages" array of tables
        if self.success:
            if set(manifest_data.keys()) != {"packages"}:
                self.logger.error(f"Manifest must contain only 'packages' array of tables.", self.manifest_path)
                self.success = False

        # Check that "packages" is an array
        if self.success:
            packages = manifest_data["packages"]
            if not isinstance(packages, list):
                self.logger.error(f"'packages' must be an array of tables.", self.manifest_path)
                self.success = False

        # Validate each package entry
        if self.success:
            for i, package in enumerate(packages):
                # Check that each package is a table
                if not isinstance(package, dict):
                    self.logger.error(f"packages[{i}] is not a table.", self.manifest_path)
                    self.success = False
                # Check keys for various issues
                else:
                    if not self._validate_keys(package, i):
                        self.success = False

        if self.success:
            if not self._validate_duplicates(packages):
                self.success = False

        if self.success:
            self.packages = packages

    def get_success(self) -> bool:
        return self.success

    def get_packages(self) -> list:
        return self.packages

    def _validate_keys(self, package: dict, i: int) -> bool:
        success = True
        keys = set(package.keys())

        # Check that each package contains the required keys
        if keys != REQUIRED_KEYS:
            self.logger.error(
                f"packages[{i}] must contain {REQUIRED_KEYS}.",
                self.manifest_path,
            )
            success = False
        # Check that each key has the correct type
        else:
            if not isinstance(package["path"], str):
                self.logger.error(
                    f'packages[{i}].path must be a string. "{package["path"]}" is not.',
                    self.manifest_path,
                )
                success = False
            else:
                # Check that path string is path-like
                if not self._validate_path(package["path"]):
                    self.logger.error(
                        f'"packages[{i}].path must be a relative POSIX path (e.g. "dir/subdir"). "{package["path"]}" is not.',
                        self.manifest_path,
                    )
                    success = False
            if not isinstance(package["url"], str):
                self.logger.error(
                    f'packages[{i}].url must be a string. "{package["url"]}" is not.',
                    self.manifest_path,
                )
                success = False
            else:
                # Check that url string is url-like
                if not self._validate_url(package["url"]):
                    self.logger.error(
                        f'packages[{i}].url must be a valid url. "{package["url"]}" is not.',
                        self.manifest_path,
                    )
                    success = False
            if not isinstance(package["ref"], str):
                self.logger.error(
                    f'packages[{i}].ref must be a string. "{package["ref"]}" is not.',
                    self.manifest_path,
                )
                success = False
            else:
                # Check that ref string is a name or a hash
                if not self._validate_ref(package["ref"]):
                    self.logger.error(
                        f'"packages[{i}].ref must be a name or a hash. "{package["ref"]}" is not.',
                        self.manifest_path,
                    )
                    success = False
            if not isinstance(package["cached"], bool):
                self.logger.error(
                    f'packages[{i}].cached must be a boolean. "{package["cached"]}" is not.',
                    self.manifest_path,
                )
                success = False

        return success

    def _validate_path(self, path: str) -> bool:
        if not path:
            return False

        if "\\" in path:
            return False

        if "//" in path:
            return False

        if path.startswith("./"):
            return False

        if path.startswith("../") or "/../" in path or path.endswith("/.."):
            return False

        if path.startswith("/"):
            return False

        if os.path.isabs(path):
            return False

        return True

    def _validate_url(self, url: str) -> bool:
        if not url:
            return False

        parsed = urllib.parse.urlparse(url)

        if parsed.scheme not in ("http", "https"):
            return False

        if not parsed.netloc:
            return False

        if not parsed.path.endswith(".git"):
            return False

        return True

    def _validate_ref(self, ref: str) -> bool:
        if not ref:
            return False

        try:
            subprocess.run(
                ["git", "check-ref-format", "--branch", ref],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
            )
            return True
        except subprocess.CalledProcessError:
            return False

    def _validate_duplicates(self, packages: list) -> bool:
        success = True
        paths = set()
        urls = set()

        for i, package in enumerate(packages):
            path = package["path"].rstrip("/")
            url = package["url"]

            if path in paths:
                self.logger.error(
                    f'"packages[{i}].path must be unique. "{path}" is not.',
                    self.manifest_path,
                )
                success = False
            else:
                paths.add(path)

            if url in urls:
                self.logger.error(
                    f'"packages[{i}].url must be unique. "{url}" is not.',
                    self.manifest_path,
                )
                success = False
            else:
                urls.add(url)

        return success

