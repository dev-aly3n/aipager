"""Bounded reading of Claude Code transcripts (roadmap 8.175).

A transcript can be gigabytes: every screenshot Claude takes is one line
holding the image as base64, 1 to 10 MB, some 50 MB. Reading one whole
(``read()``, ``read_text()``, ``for line in f``) made the daemon grow to
twice the file's size, four times as text when one line held an emoji, and
the kernel killed it. Every reader of a transcript goes through here:

- the file is read in pieces of :data:`CHUNK_BYTES`;
- a line of up to :data:`THIN_FROM_BYTES` comes out exactly as it is;
- a longer one is *thinned*: every JSON string value that is nothing but
  :data:`BASE64_RUN_MIN` or more base64 characters (an image's ``data``)
  becomes ``""``. Found by a byte look, never decoded or parsed: the run
  lies between an opening quote (one after ``:``, ``[``, ``,``, ``{`` or a
  blank: inside a string every quote is ``\\"``) and a closing one (after a
  base64 character, so no ``\\"``), so dropping it leaves valid JSON, equal
  to the line but for that value.
  Text is never such a value unless it is one word of 1024 letters. The
  line is read twice for that: once to find where it ends, once to thin
  it, a run found cut by a chunk edge is looked up in the file again;
- a line still longer than :data:`LINE_MAX_BYTES` once thinned is never
  held whole: a tool result is given as a short line that says what it is
  (its head says so, :data:`_TOOL_RESULT_HEAD`); anything else as
  :data:`UNREADABLE`, which every scan that decides rights takes for the
  strictest answer (``aipager.dtach.enforce``).

So a reader holds at most about one chunk plus :data:`LINE_MAX_BYTES`,
whatever the file's size. Standard library only: the hook loads this
module too.
"""

from __future__ import annotations

import errno
import io
import json
import os
import re
from typing import BinaryIO, Iterator

#: How much is read from the file at a time.
CHUNK_BYTES: int = 1024 * 1024

#: A line longer than this is thinned.
THIN_FROM_BYTES: int = 64 * 1024

#: The longest line any reader holds once thinned.
LINE_MAX_BYTES: int = 8 * 1024 * 1024

#: The shortest base64 string value that is dropped from a long line.
BASE64_RUN_MIN: int = 1024
_B64_CHARS = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/="
#: Led by its quote: that is what the search runs to, so plain text costs
#: next to nothing (a run with no quote before it is never dropped).
_RUN = re.compile(rb'"([A-Za-z0-9+/=]{%d,})' % BASE64_RUN_MIN)
#: A whole string value: its opening quote follows ``:``, ``[``, ``,``, ``{``
#: or a blank (inside a string a quote follows ``\``), its closing quote
#: follows a base64 character (so it is no ``\"``).
_OPENERS = b":[,{ \t\r\n"
_WHOLE_VALUE = re.compile(rb'(?<=[:\[,{ \t\r\n]")[A-Za-z0-9+/=]{%d,}(?=")' % BASE64_RUN_MIN)


def _opens_value(two: bytes) -> bool:
    """*two* (the two bytes before a run) are an opening quote of a string."""
    return len(two) == 2 and two[1:] == b'"' and two[:1] in _OPENERS

#: How Claude Code begins a tool result's line (measured on 2.1.3xx
#: transcripts): the one kind of line over :data:`LINE_MAX_BYTES` that is
#: read by its head. A prompt's text comes only after ``"content":``, as a
#: string, so no text can make a line look like this.
_TOOL_RESULT_HEAD = re.compile(
    rb'\{"parentUuid":(?:"[^"\\]*"|null),"isSidechain":(true|false),'
    rb'(?:"promptId":"[^"\\]*",)?"type":"user","message":\{"role":"user",'
    rb'"content":\[\{"tool_use_id":"([^"\\]*)","type":"tool_result"')
_HEAD_BYTES = 4096

#: A file at least this big whose read offset is unknown (0) is not read
#: from its start: see :func:`start_offset`.
BIG_FILE_BYTES: int = 32 * 1024 * 1024

#: Where such a read starts instead: this far before the end.
START_TAIL_BYTES: int = 4 * 1024 * 1024

#: The most one call of a forward reader takes from the file; the next
#: call goes on from where it stopped.
READ_BUDGET_BYTES: int = 32 * 1024 * 1024

#: How far a read on the daemon's event loop reaches into a file: there a
#: tap waits for it. A long line in it is read twice (to find its end, then
#: to thin it), so such a read takes 2 MB at most. What lies further is
#: read in a thread (``aipager.bot.animation.prefetch_transcript``) or not
#: at all.
LOOP_READ_BYTES: int = 1024 * 1024


class Unreadable(bytes):
    """A line that could not be read (too long even thinned, and not a tool
    result). Empty as bytes, so a reader that only looks for markers passes
    it over; a scan that decides rights must not: see
    :func:`is_unreadable`."""


UNREADABLE = Unreadable(b"")


class Thinned(bytes):
    """A line this module changed (an image's data dropped). Valid JSON when
    the line in the file is; a scan that decides rights takes one that is
    not for the strictest answer (:func:`is_thinned`), while a line that is
    broken in the file itself (a crash) is passed over, as always."""


def is_thinned(line) -> bool:
    return isinstance(line, Thinned)


def is_unreadable(line) -> bool:
    return isinstance(line, Unreadable)


def open_transcript(path) -> BinaryIO:
    """``open(path, "rb")`` for a file *path* only (a number would be taken
    as a file descriptor). Raises OSError like ``open``."""
    if not isinstance(path, (str, bytes, os.PathLike)):
        raise OSError(errno.EINVAL, os.strerror(errno.EINVAL), repr(path))
    return open(path, "rb")


def thin(data: bytes) -> bytes:
    """*data* with each whole base64 string value of 1024 or more
    characters emptied (see the module docstring)."""
    return _WHOLE_VALUE.sub(b"", data)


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


# ---- one long line, from the file ---------------------------------------------

class _TooLong(Exception):
    pass


class _Out:
    __slots__ = ("parts", "size")

    def __init__(self) -> None:
        self.parts: list[bytes] = []
        self.size = 0

    def add(self, data: bytes) -> None:
        if data:
            self.size += len(data)
            if self.size > LINE_MAX_BYTES:
                raise _TooLong
            self.parts.append(data)


def _run_end(fh: BinaryIO, at: int, end: int) -> tuple[int, bytes]:
    """Where the base64 run that goes on at *at* ends (before *end*), and
    the byte after it (``b""`` at *end*)."""
    fh.seek(at)
    while at < end:
        buf = fh.read(min(CHUNK_BYTES, end - at))
        if not buf:
            break
        lead = len(buf) - len(buf.lstrip(_B64_CHARS))
        if lead < len(buf):
            return at + lead, buf[lead:lead + 1]
        at += len(buf)
    return end, b""


def _copy(fh: BinaryIO, start: int, end: int, out: _Out) -> None:
    fh.seek(start)
    while start < end:
        buf = fh.read(min(CHUNK_BYTES, end - start))
        if not buf:
            break
        out.add(buf)
        start += len(buf)


def _thin_span(fh: BinaryIO, start: int, end: int) -> bytes:
    """The line at ``[start, end)`` of *fh*, thinned as :func:`thin` would
    thin it whole. Raises :class:`_TooLong`."""
    out = _Out()
    pos = start         # the file offset of data[0]
    data = b""          # a short base64 tail carried from the piece before
    before = b""        # the two bytes before data[0]
    fh.seek(start)
    while True:
        want = end - (pos + len(data))
        chunk = fh.read(min(CHUNK_BYTES, want)) if want > 0 else b""
        data += chunk
        final = not chunk or pos + len(data) >= end
        i = 0
        jumped = False
        while True:
            m = _RUN.search(data, i)
            if m is None:
                break
            s, e = m.span(1)
            prev = (before + data[:s])[-2:] if s < 2 else data[s - 2:s]
            out.add(data[i:s])
            if e == len(data) and not final:
                # The run goes on past what is read: its end is in the file.
                run_end, nxt = _run_end(fh, pos + e, end)
                if not (_opens_value(prev) and nxt == b'"'):
                    _copy(fh, pos + s, run_end, out)
                pos, data, before = run_end, b"", b"AA"
                fh.seek(run_end)
                jumped = True
                break
            nxt = data[e:e + 1]
            if not (_opens_value(prev) and nxt == b'"'):
                out.add(data[s:e])
            i = e
        if jumped:
            continue
        rest = data[i:]
        if final:
            out.add(rest)
            return b"".join(out.parts)
        keep = len(rest.rstrip(_B64_CHARS))     # a run still open
        # carried with its quote; with none before it, it is only text
        keep = keep - 1 if rest[keep - 1:keep] == b'"' else len(rest)
        out.add(rest[:keep])
        cut = i + keep
        before = (before + data[:cut])[-2:]
        pos += cut
        data = data[cut:]


def _long_line(fh: BinaryIO, start: int, end: int) -> bytes:
    """The line at ``[start, end)`` (over :data:`THIN_FROM_BYTES`): thinned;
    when still too long, a tool result as a short line saying so, anything
    else :data:`UNREADABLE`. Leaves *fh*'s position where it was."""
    back = fh.tell()
    try:
        try:
            line = _thin_span(fh, start, end)
            return line if len(line) == end - start else Thinned(line)
        except _TooLong:
            fh.seek(start)
            m = _TOOL_RESULT_HEAD.match(fh.read(min(_HEAD_BYTES, end - start)))
            if m is None:
                return UNREADABLE
            return json.dumps({
                "isSidechain": m.group(1) == b"true", "type": "user",
                "message": {"role": "user", "content": [{
                    "tool_use_id": m.group(2).decode("utf-8", "replace"),
                    "type": "tool_result", "content": ""}]}},
                separators=(",", ":")).encode()
    finally:
        fh.seek(back)


# ---- iterating --------------------------------------------------------------------

def iter_forward(fh: BinaryIO, start: int, *, budget: int | None = READ_BUDGET_BYTES,
                 cut: bool = False, window: int | None = None,
                 ) -> Iterator[tuple[int, bytes | None]]:
    """The complete lines of *fh* from byte *start* on, as ``(end, line)``:
    *end* is the offset just past the line's newline, *line* the line
    without it (see the module docstring for a long one). A last line with
    no newline yet is not yielded. Stops at a line end once *budget* bytes
    are passed (``None``: no budget). With *cut* the first line is taken to
    start before *start* and is skipped (its end is still yielded, with
    ``None``). With *window*, nothing past ``start + window`` is read: a
    line that ends further is not yielded (the next read, with more room,
    takes it)."""
    fh.seek(start)
    stop_at = None if window is None else start + window
    pos = start             # the file offset of buf[0]
    limit = None if budget is None else start + budget
    line_at = start         # where the open line begins
    pieces: list[bytes] = []
    size = 0
    skip = cut
    while True:
        want = CHUNK_BYTES if stop_at is None else min(CHUNK_BYTES, stop_at - pos)
        buf = fh.read(want) if want > 0 else b""
        if not buf:
            return
        i = 0
        while True:
            nl = buf.find(b"\n", i)
            if nl < 0:
                if not skip:
                    size += len(buf) - i
                    if size <= THIN_FROM_BYTES:
                        pieces.append(buf[i:])
                    else:
                        pieces = []
                break
            end = pos + nl + 1
            if skip:
                line = None
            else:
                size += nl - i
                if size <= THIN_FROM_BYTES:
                    line = b"".join(pieces) + buf[i:nl] if pieces else buf[i:nl]
                else:
                    line = _long_line(fh, line_at, end - 1)
            pieces, size, skip, line_at = [], 0, False, end
            yield end, line
            i = nl + 1
            if limit is not None and end >= limit:
                return
        pos += len(buf)


def read_forward(path, offset: int, *, budget: int | None = READ_BUDGET_BYTES,
                 window: int | None = None) -> tuple[list[bytes], int]:
    """The complete lines of *path* from *offset* (through
    :func:`start_offset`) and the offset after the last one; *window* as
    for :func:`iter_forward`. Raises OSError like ``open``."""
    with open_transcript(path) as fh:
        size = fh.seek(0, os.SEEK_END)
        if offset > size:
            return [], offset
        return _collect(fh, size, offset, budget, window)


def read_forward_bytes(data: bytes, offset: int, *,
                       budget: int | None = READ_BUDGET_BYTES) -> tuple[list[bytes], int]:
    """:func:`read_forward` on *data* in memory (tests, small buffers)."""
    return _collect(io.BytesIO(data), len(data), offset, budget)


def _collect(fh, size, offset, budget, window=None):
    begin = start_offset(size, offset)
    lines: list[bytes] = []
    new_offset = offset
    for end, line in iter_forward(fh, begin, budget=budget, cut=begin != offset,
                                  window=window):
        new_offset = end
        if line is not None and not is_unreadable(line):
            lines.append(line)
    return lines, new_offset


def iter_reversed(fh: BinaryIO, end: int | None = None,
                  chunk_bytes: int = 65536,
                  thin_from: int | None = None) -> Iterator[bytes]:
    """The lines of *fh* last first (of its first *end* bytes with *end*),
    ``data.split(b"\\n")`` reversed: the piece after the last newline is
    yielded first (``b""`` when the file ends with one). A long line as the
    module docstring says. An empty file yields nothing."""
    for _at, line in iter_reversed_at(fh, end, chunk_bytes, thin_from=thin_from):
        yield line


def iter_reversed_at(fh: BinaryIO, end: int | None = None,
                     chunk_bytes: int = 65536, max_bytes: int | None = None,
                     thin_from: int | None = None,
                     ) -> Iterator[tuple[int, bytes]]:
    """:func:`iter_reversed` with the offset each line starts at in the
    file (true offsets: a thinned line is shorter than the bytes it
    took). With *max_bytes*, nothing before the last *max_bytes* is read:
    the lines end with the last one that starts inside them. *thin_from*:
    thin only lines longer than this (:data:`THIN_FROM_BYTES`): a reader
    that holds one line at a time and only looks at its bytes takes them as
    they are, which is many times faster."""
    thin_from = THIN_FROM_BYTES if thin_from is None else thin_from
    fh.seek(0, os.SEEK_END)
    pos = fh.tell() if end is None else min(end, fh.tell())
    floor = 0 if max_bytes is None else max(0, pos - max_bytes)
    line_end = pos          # where the open line ends
    pieces: list[bytes] = []    # its pieces, newest first
    size = 0
    any_bytes = pos > 0
    while pos > floor:
        read_size = min(chunk_bytes, pos - floor)
        pos -= read_size
        fh.seek(pos)
        buf = fh.read(read_size)
        stop = len(buf)
        nl = buf.rfind(b"\n", 0, stop)
        while nl != -1:
            at = pos + nl + 1
            size += stop - nl - 1
            if size <= thin_from:
                piece = buf[nl + 1:stop]
                line = b"".join([piece, *reversed(pieces)]) if pieces else piece
            else:
                line = _long_line(fh, at, line_end)
            yield at, line
            del line
            pieces, size, line_end = [], 0, at - 1
            stop = nl
            nl = buf.rfind(b"\n", 0, stop)
        size += stop
        if size <= thin_from:
            pieces.append(buf[:stop])
        else:
            pieces = []
    if any_bytes and floor == 0:
        if size <= thin_from:
            yield 0, b"".join(reversed(pieces))
        else:
            yield 0, _long_line(fh, 0, line_end)


def last_lines(path, count: int, *, max_bytes: int | None = None) -> list[bytes]:
    """The last *count* complete lines of *path*, oldest first, as
    :func:`iter_reversed` gives them; a last line with no newline yet is
    left out. With *max_bytes*, only lines that start in the last
    *max_bytes*. Raises OSError like ``open``."""
    out: list[bytes] = []
    with open_transcript(path) as fh:
        lines = (line for _at, line in iter_reversed_at(fh, max_bytes=max_bytes))
        next(lines, None)       # after the last newline: not a complete line
        for line in lines:
            out.append(line)
            if len(out) >= count:
                break
    out.reverse()
    return out


__all__ = [
    "BASE64_RUN_MIN", "BIG_FILE_BYTES", "CHUNK_BYTES", "LINE_MAX_BYTES",
    "LOOP_READ_BYTES", "READ_BUDGET_BYTES", "START_TAIL_BYTES", "THIN_FROM_BYTES", "UNREADABLE",
    "Thinned", "Unreadable", "is_thinned", "is_unreadable", "iter_forward", "iter_reversed", "iter_reversed_at",
    "last_lines", "open_transcript", "read_forward", "read_forward_bytes",
    "start_offset", "thin",
]
