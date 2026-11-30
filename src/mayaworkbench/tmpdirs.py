"""Choose a temporary directory SQLite can safely live on.

MayaWorkbench refuses to put a WAL database on a shared filesystem. Several
features create a throwaway home in a temporary directory (the benchmark
harness, the API bundle download). Using ``tempfile.gettempdir()`` blindly is a
bug on hosts where ``/tmp`` is NFS or a 9p mount: the feature then fails for a
reason that has nothing to do with the feature.

This module resolves a work root in a fixed order and verifies it:

1. an explicit ``preferred`` directory (usually ``$MAYA_HOME/tmp``);
2. ``MAYA_TMPDIR``;
3. ``$MAYA_HOME/tmp``;
4. ``<system temp>/maya-work``.

The first candidate that can be created, is writable and is not on a known
shared filesystem wins. Nothing here silently accepts a shared filesystem: if
every candidate is refused, ``TempRootUnavailable`` is raised with the reasons
so the caller can report a real limitation.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from mayaworkbench.storage.db import SHARED_FILESYSTEMS, filesystem_type


class TempRootUnavailable(RuntimeError):
    """No writable, non-shared temporary directory could be found."""


def _candidates(preferred: str | Path | None) -> list[Path]:
    paths: list[Path] = []
    if preferred is not None:
        paths.append(Path(preferred).expanduser())
    env_tmp = os.environ.get("MAYA_TMPDIR", "").strip()
    if env_tmp:
        paths.append(Path(env_tmp).expanduser())
    home = os.environ.get("MAYA_HOME", "").strip()
    if home:
        paths.append(Path(home).expanduser() / "tmp")
    paths.append(Path(tempfile.gettempdir()) / "maya-work")
    unique: list[Path] = []
    seen: set[str] = set()
    for path in paths:
        key = str(path)
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def local_temp_root(preferred: str | Path | None = None) -> Path:
    """Return an existing, writable, non-shared directory for temporary data."""
    rejected: list[str] = []
    for candidate in _candidates(preferred):
        try:
            candidate.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            rejected.append(f"{candidate}: cannot create ({exc})")
            continue
        if not candidate.is_dir():
            rejected.append(f"{candidate}: not a directory")
            continue
        if not os.access(candidate, os.W_OK):
            rejected.append(f"{candidate}: not writable")
            continue
        fs_type = filesystem_type(candidate)
        if fs_type in SHARED_FILESYSTEMS:
            rejected.append(
                f"{candidate}: shared filesystem ({fs_type}) is not safe for SQLite"
            )
            continue
        return candidate.resolve()
    raise TempRootUnavailable(
        "no local, writable temporary directory is available; "
        + "; ".join(rejected)
    )


__all__ = ["TempRootUnavailable", "local_temp_root"]
