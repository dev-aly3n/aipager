"""Bounded reading of Claude Code transcripts (roadmap 8.175).

A transcript can be gigabytes: every screenshot Claude takes is one line
holding the image as base64, 1 to 10 MB, some 50 MB. Reading one whole
(``read()``, ``read_text()``, ``for line in f``) made the daemon grow to
twice the file's size, four times as text when one line held an emoji, and
the kernel killed it. Every reader of a transcript goes through here:

- the file is read in pieces of :data:`CHUNK_BYTES`;
- a line longer than :data:`THIN_FROM_BYTES` is *thinned* while it is read:
  every run of :data:`BASE64_RUN_MIN` or more base64 characters is dropped
  by a byte look (:data:`_BASE64_RUN`), never decoded or parsed. Base64
  holds no quote or backslash, so a run always lies inside one JSON string
  and the line stays valid JSON: an image block keeps its ``type`` and
  ``media_type`` and loses only its ``data``; the text beside it is kept;
- a line still longer than :data:`LINE_MAX_BYTES` once thinned is skipped:
  its pieces are dropped as they are read, it is never held whole.

So a reader holds at most about one chunk plus :data:`LINE_MAX_BYTES`,
whatever the file's size. Standard library only: the hook loads this
module too.
"""

from __future__ import annotations

import errno
import io
import os
import re
from typing import BinaryIO, Iterator

#: How much is read from the file at a time.
CHUNK_BYTES: int = 1024 * 1024

#: A line longer than this is thinned as it is read.
THIN_FROM_BYTES: int = 64 * 1024

#: The longest line any reader holds once thinned; a longer one is skipped
#: (yielded as ``None`` by :func:`iter_forward`, ``b""`` by
#: :func:`iter_reversed`). A tool call that writes a file of several MB is
#: such a line only when its text is longer than this.
LINE_MAX_BYTES: int = 8 * 1024 * 1024

#: The shortest run of base64 characters that is dropped from a long line.
#: No text a person or Claude writes has 1024 letters and digits in a row
#: without a space or a punctuation mark; an image's data always has.
BASE64_RUN_MIN: int = 1024
_BASE64_RUN = re.compile(rb"[A-Za-z0-9+/=]{%d,}" % BASE64_RUN_MIN)

#: A file at least this big whose read offset is unknown (0) is not read
#: from its start: see :func:`start_offset`.
BIG_FILE_BYTES: int = 32 * 1024 * 1024

#: Where such a read starts instead: this far before the end.
START_TAIL_BYTES: int = 4 * 1024 * 1024

#: The most one call of a forward reader takes from the file; the next
#: call goes on from where it stopped.
READ_BUDGET_BYTES: int = 32 * 1024 * 1024


def open_transcript(path) -> BinaryIO:
    """``open(path, "rb")`` for a file *path* only (a number would be taken
    as a file descriptor). Raises OSError like ``open``."""
    if not isinstance(path, (str, bytes, os.PathLike)):
        raise OSError(errno.EINVAL, os.strerror(errno.EINVAL), repr(path))
    return open(path, "rb")


def thin(data: bytes) -> bytes:
    """*data* without its base64 runs (see the module docstring)."""
    return _BASE64_RUN.sub(b"", data)


def start_offset(size: int, offset: int) -> int:
    """Where a forward read meant to start at *offset* begins: *offset*,
    except an unknown one (0) in a file of :data:`BIG_FILE_BYTES` or more,
    which starts :data:`START_TAIL_BYTES` before the end (the first line
    there is cut, :func:`iter_forward` skips it when told ``cut=True``).
    What lies before is not read: a busy card after such a start shows only
    the rows and text of the last few MB."""
    if offset == 0 and size >= BIG_FILE_BYTES:
        return size - START_TAIL_BYTES
    return offset


_B64_CHARS = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/="


class _Line:
    """The pieces of one line being read, held bounded: kept as they are
    while the line is at most :data:`THIN_FROM_BYTES` long, thinned once it
    is longer, dropped once the thinned line passes :data:`LINE_MAX_BYTES`.
    The result is the same whatever the chunks it was read in: a line of
    up to 64 KB comes out exactly as in the file, a longer one exactly as
    :func:`thin` makes it (a base64 run cut by a chunk edge is carried to
    the next piece, at most :data:`BASE64_RUN_MIN` bytes of it).

    *backwards*: the pieces come last first (:func:`iter_reversed_at`)."""

    __slots__ = ("pieces", "raw_len", "kept_len", "thinning", "too_long",
                 "backwards", "carry", "in_run")

    def __init__(self, too_long: bool = False, backwards: bool = False) -> None:
        self.backwards = backwards
        self._reset(too_long)

    def _reset(self, too_long: bool = False) -> None:
        self.pieces: list[bytes] = []
        self.raw_len = 0
        self.kept_len = 0
        self.thinning = False
        self.too_long = too_long
        self.carry = b""        # an open base64 run shorter than the minimum
        self.in_run = False     # the open run is long: the rest of it goes

    def _keep(self, piece: bytes) -> None:
        self.pieces.append(piece)
        self.kept_len += len(piece)
        if self.kept_len > LINE_MAX_BYTES:
            self.too_long, self.pieces, self.kept_len = True, [], 0
            self.carry, self.in_run = b"", False

    def _thin_piece(self, piece: bytes) -> None:
        if self.backwards:
            if self.in_run:
                piece = piece.rstrip(_B64_CHARS)
                if not piece:
                    return
                self.in_run = False
            data = piece + self.carry
            cut = len(data) - len(data.lstrip(_B64_CHARS))
            edge, body = data[:cut], data[cut:]
        else:
            if self.in_run:
                piece = piece.lstrip(_B64_CHARS)
                if not piece:
                    return
                self.in_run = False
            data = self.carry + piece
            cut = len(data.rstrip(_B64_CHARS))
            body, edge = data[:cut], data[cut:]
        if len(edge) >= BASE64_RUN_MIN:
            self.in_run, self.carry = True, b""
        else:
            self.carry = edge
        self._keep(thin(body))

    def add(self, piece: bytes) -> None:
        if self.too_long:
            return
        self.raw_len += len(piece)
        if self.thinning:
            self._thin_piece(piece)
            return
        self.pieces.append(piece)
        self.kept_len += len(piece)
        if self.raw_len > THIN_FROM_BYTES:
            self.thinning = True
            raw, self.pieces, self.kept_len = self.pieces, [], 0
            for one in raw:
                self._thin_piece(one)
                if self.too_long:
                    return

    def take(self) -> bytes | None:
        """The line (``None`` when too long); the buffer is empty after."""
        if self.too_long:
            line = None
        else:
            if self.carry:
                self._keep(self.carry)
            pieces = self.pieces
            if self.too_long:
                line = None
            elif len(pieces) == 1:
                line = pieces[0]
            else:
                line = b"".join(reversed(pieces) if self.backwards else pieces)
        self._reset()
        return line


def iter_forward(fh: BinaryIO, start: int, *, budget: int | None = READ_BUDGET_BYTES,
                 cut: bool = False) -> Iterator[tuple[int, bytes | None]]:
    """The complete lines of *fh* from byte *start* on, as ``(end, line)``:
    *end* is the offset just past the line's newline, *line* the line
    without it (thinned when long, see :class:`_Line`), ``None`` for a
    line skipped as too long. A last line with no newline yet is not
    yielded. Stops at a line end once *budget* bytes are passed (``None``:
    no budget). With *cut* the first line is taken to start before *start*
    and is skipped (its end is still yielded, with ``None``)."""
    fh.seek(start)
    pos = start
    limit = None if budget is None else start + budget
    line = _Line(too_long=cut)
    while True:
        buf = fh.read(CHUNK_BYTES)
        if not buf:
            return
        i = 0
        while True:
            nl = buf.find(b"\n", i)
            if nl < 0:
                line.add(buf[i:])
                break
            line.add(buf[i:nl])
            end = pos + nl + 1
            yield end, line.take()
            i = nl + 1
            if limit is not None and end >= limit:
                return
        pos += len(buf)


def read_forward(path, offset: int, *, budget: int | None = READ_BUDGET_BYTES,
                 ) -> tuple[list[bytes], int]:
    """The complete lines of *path* from *offset* (through
    :func:`start_offset`), skipped ones left out, and the offset after the
    last one. Raises OSError like ``open``."""
    with open_transcript(path) as fh:
        size = fh.seek(0, os.SEEK_END)
        if offset > size:
            return [], offset
        begin = start_offset(size, offset)
        lines: list[bytes] = []
        new_offset = offset
        for end, line in iter_forward(fh, begin, budget=budget, cut=begin != offset):
            new_offset = end
            if line is not None:
                lines.append(line)
        return lines, new_offset


def read_forward_bytes(data: bytes, offset: int, *,
                       budget: int | None = READ_BUDGET_BYTES) -> tuple[list[bytes], int]:
    """:func:`read_forward` on *data* in memory (for tests and small
    buffers)."""
    lines: list[bytes] = []
    new_offset = offset
    begin = start_offset(len(data), offset)
    for end, line in iter_forward(io.BytesIO(data), begin, budget=budget, cut=begin != offset):
        new_offset = end
        if line is not None:
            lines.append(line)
    return lines, new_offset


def iter_reversed(fh: BinaryIO, end: int | None = None,
                  chunk_bytes: int = 65536) -> Iterator[bytes]:
    """The lines of *fh* last first (of its first *end* bytes with *end*),
    exactly ``data.split(b"\\n")`` reversed: the empty piece after a final
    newline is yielded, and a last line with no newline too. A long line
    is thinned; one still longer than :data:`LINE_MAX_BYTES` is yielded
    as ``b""``. An empty file yields nothing."""
    for _at, line in iter_reversed_at(fh, end, chunk_bytes):
        yield line


def iter_reversed_at(fh: BinaryIO, end: int | None = None,
                     chunk_bytes: int = 65536) -> Iterator[tuple[int, bytes]]:
    """:func:`iter_reversed` with the offset each line starts at in the
    file (true offsets: a thinned line is shorter than the bytes it
    took)."""
    fh.seek(0, os.SEEK_END)
    pos = fh.tell() if end is None else min(end, fh.tell())
    line = _Line(backwards=True)
    any_bytes = pos > 0
    while pos > 0:
        read_size = min(chunk_bytes, pos)
        pos -= read_size
        fh.seek(pos)
        buf = fh.read(read_size)
        stop = len(buf)
        nl = buf.rfind(b"\n", 0, stop)
        while nl != -1:
            line.add(buf[nl + 1:stop])
            got = line.take()
            yield pos + nl + 1, b"" if got is None else got
            del got
            stop = nl
            nl = buf.rfind(b"\n", 0, stop)
        line.add(buf[:stop])
    if any_bytes:
        got = line.take()
        yield 0, b"" if got is None else got


def last_lines(path, count: int) -> list[bytes]:
    """The last *count* complete lines of *path*, oldest first, as
    :func:`iter_reversed` gives them (a skipped line is ``b""``); a last
    line with no newline yet is left out. Raises OSError like ``open``."""
    out: list[bytes] = []
    with open_transcript(path) as fh:
        lines = iter_reversed(fh)
        next(lines, None)       # after the last newline: not a complete line
        for line in lines:
            out.append(line)
            if len(out) >= count:
                break
    out.reverse()
    return out


__all__ = [
    "BASE64_RUN_MIN", "BIG_FILE_BYTES", "CHUNK_BYTES", "LINE_MAX_BYTES",
    "READ_BUDGET_BYTES", "START_TAIL_BYTES", "THIN_FROM_BYTES", "iter_forward",
    "iter_reversed", "iter_reversed_at", "last_lines", "open_transcript", "read_forward",
    "read_forward_bytes",
    "start_offset", "thin",
]
