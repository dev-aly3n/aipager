"""Write a small file that is owner-only from its first byte.

The problem report files (roadmap 8.112) used to be written at the
umask's mode and narrowed to 0600 only after the content was in
(roadmap 8.115): for that moment another local user could read them.
Here the temporary file is created 0600 before anything is written, then
renamed over the target, so the target is never wider and never half
written.
"""

from __future__ import annotations

import os
from pathlib import Path

from aipager import own_files
from aipager._test_guard import check_write


def write_private(target: Path, text: str, *, dir_mode: int | None = None) -> None:
    """Atomically replace *target* with *text* (UTF-8), mode 0600.

    The temporary file beside it has a new name for every write
    (:func:`aipager.own_files.write`), so two processes that write at the
    same moment each put their own whole file in place. What a killed write
    left (it can hold the bot token) is removed: such a name, when it is
    older than a minute (:func:`aipager.own_files.drop_leftovers`), and the
    one name older releases used, ``<name>.tmp``. A missing parent folder is
    created, with *dir_mode* when given. Raises ``OSError`` (and, under
    pytest, :class:`aipager._test_guard.RealHomeWriteError`)."""
    target = Path(target)
    check_write(target)
    if dir_mode is None:
        target.parent.mkdir(parents=True, exist_ok=True)
    else:
        target.parent.mkdir(parents=True, exist_ok=True, mode=dir_mode)
    old = target.with_name(target.name + ".tmp")
    try:
        if os.lstat(old).st_uid == os.getuid():
            os.unlink(old)
    except OSError:
        pass
    own_files.drop_leftovers(target)
    own_files.write(target, text)
