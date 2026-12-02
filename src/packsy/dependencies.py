"""Package manifests (`<name>.toml`) and the dependency check.

Dependencies are only checked against the packages of the project; they are never downloaded automatically.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import semver

from packsy.errors import ConfigError
from packsy.model import PackageSpec
from packsy.tomlio import load_toml


@dataclass(frozen=True)
class PackageManifest:
    path: Path
    version: str | None
    dependencies: dict[str, str]


@dataclass(frozen=True)
class DependencyProblem:
    package: str
    manifest: Path
    message: str


def load_package_manifest(directory: Path, name: str) -> PackageManifest | None:
    """The manifest of an installed package, or None if it has none (dependencies are optional)."""
    path = directory / f"{name}.toml"
    if not path.is_file():
        return None
    data = load_toml(path)
    version, dependencies = data.get("version"), data.get("dependencies", {})
    if version is not None and not isinstance(version, str):
        raise ConfigError(f"{path}: 'version' must be a string")
    if not isinstance(dependencies, dict) or not all(isinstance(v, str) for v in dependencies.values()):
        raise ConfigError(f"{path}: 'dependencies' must map package names to version requirements")
    return PackageManifest(path, version, dependencies)


def satisfies(version: str, requirement: str) -> bool:
    """Comma-separated semver comparisons, e.g. '>=1.2.0, <2.0.0'. A plain version must match exactly."""
    parsed = semver.Version.parse(version)
    return all(parsed.match(part.strip()) for part in requirement.split(","))


def check_dependencies(root: Path, packages: dict[str, PackageSpec], selected: list[str]) -> list[DependencyProblem]:
    """Check the dependencies of the selected packages against all packages of the project."""
    by_name: dict[str, list[PackageSpec]] = {}
    for spec in packages.values():
        by_name.setdefault(spec.name, []).append(spec)

    manifests: dict[str, PackageManifest | None] = {}
    problems: list[DependencyProblem] = []
    for path, spec in sorted(packages.items()):
        directory = root.joinpath(*path.split("/"))
        try:
            manifests[path] = load_package_manifest(directory, spec.name)
        except ConfigError as e:
            manifests[path] = None
            if path in selected:
                problems.append(DependencyProblem(path, directory / f"{spec.name}.toml", str(e)))

    for path in selected:
        manifest = manifests.get(path)
        if manifest is None:
            continue
        for name, requirement in sorted(manifest.dependencies.items()):
            message = _check_one(name, requirement, by_name.get(name, []), manifests)
            if message:
                problems.append(DependencyProblem(path, manifest.path, message))
    return problems


def _check_one(
    name: str, requirement: str, candidates: list[PackageSpec], manifests: dict[str, PackageManifest | None]
) -> str | None:
    wanted = f"dependency '{name}' ({requirement})"
    if not candidates:
        return f"{wanted} is missing: no such package in packsy.toml"
    if len(candidates) > 1:
        return f"{wanted} is ambiguous: {', '.join(sorted(c.path for c in candidates))}"
    path = candidates[0].path
    found = manifests.get(path)
    if found is None or found.version is None:
        return f"{wanted} has an unknown version: '{path}/{name}.toml' with a version is missing"
    try:
        compatible = satisfies(found.version, requirement)
    except ValueError as e:
        return f"{wanted} cannot be compared with version '{found.version}': {e}"
    return None if compatible else f"{wanted} is incompatible: version {found.version} is installed in '{path}'"
