"""Plain data types shared by all modules."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class RefKind(Enum):
    TAG = "tag"
    BRANCH = "branch"
    COMMIT = "commit"


@dataclass(frozen=True)
class PackageSpec:
    """One package as requested by the manifest."""

    path: str  # POSIX path relative to the project root
    url: str
    ref: str
    symlink: bool = False

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]


@dataclass(frozen=True)
class Resolved:
    """A reference resolved to an exact commit."""

    kind: RefKind
    ref: str  # full name such as refs/tags/v1, or the commit SHA for RefKind.COMMIT
    sha: str

    @property
    def branch(self) -> str | None:
        return self.ref.removeprefix("refs/heads/") if self.kind is RefKind.BRANCH else None


@dataclass(frozen=True)
class LockedPackage:
    spec: PackageSpec
    resolved: Resolved
    timestamp: str

    def same_state(self, other: LockedPackage | None) -> bool:
        return other is not None and (self.spec, self.resolved) == (other.spec, other.resolved)

    def satisfies(self, spec: PackageSpec) -> bool:
        """True if the locked commit is still valid for `spec` (`symlink` does not influence the commit)."""
        return (self.spec.url, self.spec.ref) == (spec.url, spec.ref)
