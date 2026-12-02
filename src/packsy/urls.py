"""Repository URL handling."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from packsy.errors import ConfigError

_SCP = re.compile(r"^(?:[\w.-]+@)?(?P<host>[\w.-]{2,}):(?P<path>[^/\\].*)$")
_SCHEMES = {"http", "https", "ssh", "git", "file"}
_FULL_SHA = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
_UNSAFE = re.compile(r"[^\w.+@~-]")


def cache_key(url: str) -> str:
    """Map a URL to `<host>/<repository-path>`. SSH and HTTPS URLs of one repository share a key."""
    if not url or url.startswith("-") or any(c.isspace() for c in url):
        raise ConfigError(f"invalid url '{redact(url)}'")
    scp = _SCP.match(url) if "://" not in url else None
    if scp:
        host, path = scp["host"], scp["path"]
    else:
        try:
            parts = urlsplit(url)
            port = parts.port
        except ValueError as e:
            raise ConfigError(f"invalid url '{redact(url)}'") from e
        if parts.scheme not in _SCHEMES:
            raise ConfigError(f"unsupported url '{redact(url)}' (expected https, ssh, git@host:path or file)")
        host, path = parts.hostname or "", parts.path
        if parts.scheme == "file":
            host = host or "localhost"
        elif port:
            host = f"{host}_{port}"
    segments = [s for s in path.removesuffix("/").removesuffix(".git").split("/") if s]
    if not host or not segments or any(s in (".", "..") for s in segments):
        raise ConfigError(f"invalid url '{redact(url)}'")
    return "/".join([host.lower(), *(_UNSAFE.sub("_", s) for s in segments)])


def is_sha(text: str) -> bool:
    return bool(_FULL_SHA.fullmatch(text))


def redact(text: str) -> str:
    """Remove credentials embedded in URLs before text is logged or displayed."""
    return re.sub(r"(https?://)[^/\s@]+@", r"\1***@", text)
