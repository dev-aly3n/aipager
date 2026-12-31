"""Where aipager finds the programs it starts by name (roadmap 8.169).

Only through the absolute entries of ``PATH``. A ``.``, an empty entry or a
relative one names a folder relative to wherever the lookup or the program
runs: for ``git`` in /diff that is the project folder, so a ``git`` the
project holds would run with the daemon's rights.
"""

from __future__ import annotations

import os
import shutil


def absolute_path(path: str | None = None) -> str:
    """*path* (default ``PATH``) with only its absolute entries."""
    raw = os.environ.get("PATH", "") if path is None else path
    return os.pathsep.join(d for d in raw.split(os.pathsep) if os.path.isabs(d))


def find(name: str) -> str | None:
    """The full path of the program *name* in an absolute ``PATH`` entry,
    or None when there is none."""
    folders = absolute_path()
    return shutil.which(name, path=folders) if folders else None
