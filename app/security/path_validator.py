"""Path validation: every file operation on generated projects goes through here.

Guarantees a resolved path stays inside its project workspace (no `..` traversal,
no absolute paths, no symlink escapes, no NUL bytes, no reserved names).
"""
from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

from app.utils.exceptions import SecurityViolation

_WINDOWS_RESERVED = {"con", "prn", "aux", "nul", *{f"com{i}" for i in range(1, 10)}, *{f"lpt{i}" for i in range(1, 10)}}
_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9._\-@+ ]+$")
_BLOCKED_SEGMENTS = {".git", ".env.local", ".ssh"}
MAX_PATH_LENGTH = 400


def validate_relative_path(relative: str) -> PurePosixPath:
    """Check a project-relative path string before it touches the filesystem."""
    if not isinstance(relative, str) or not relative.strip():
        raise SecurityViolation("Empty path")
    if "\x00" in relative:
        raise SecurityViolation("NUL byte in path")
    if len(relative) > MAX_PATH_LENGTH:
        raise SecurityViolation("Path too long")
    normalized = relative.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized) or normalized.startswith("~"):
        raise SecurityViolation(f"Absolute paths are not allowed: {relative!r}")

    parts = [p for p in normalized.split("/") if p not in ("", ".")]
    if not parts:
        raise SecurityViolation("Path resolves to workspace root")
    for part in parts:
        if part == "..":
            raise SecurityViolation(f"Path traversal is not allowed: {relative!r}")
        if not _SAFE_SEGMENT.match(part):
            raise SecurityViolation(f"Illegal characters in path segment {part!r}")
        if part.lower().split(".")[0] in _WINDOWS_RESERVED:
            raise SecurityViolation(f"Reserved file name {part!r}")
        if part in _BLOCKED_SEGMENTS:
            raise SecurityViolation(f"Writing to {part!r} is not allowed")
    return PurePosixPath(*parts)


def resolve_in_workspace(workspace: Path, relative: str) -> Path:
    """Return the absolute path for `relative` inside `workspace`, or raise SecurityViolation."""
    rel = validate_relative_path(relative)
    root = Path(workspace).resolve()
    target = (root / Path(*rel.parts)).resolve()  # resolve() follows symlinks -> catches symlink escapes
    if target != root and root not in target.parents:
        raise SecurityViolation(f"Path escapes project workspace: {relative!r}")
    return target
