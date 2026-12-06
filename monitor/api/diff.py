"""Patience line diff, unified hunk assembly and page slicing.

Ported from the legacy Node implementation; keys keep the legacy camelCase
names because the web client consumes them verbatim.
"""

from __future__ import annotations

from typing import Callable, TypedDict

CONTEXT = 3
MAX_OUT = 4000
MAX_LINES = 400_000
PAGE_DEFAULT = 1200
PAGE_MAX = 3000


class DiffLine(TypedDict, total=False):
    t: str
    s: str
    o: int
    n: int


class DiffHunk(TypedDict):
    oldStart: int
    oldLines: int
    newStart: int
    newLines: int
    lines: list[DiffLine]


class LineDiff(TypedDict):
    additions: int
    deletions: int
    truncated: bool
    hunks: list[DiffHunk]


class DiffPage(TypedDict):
    hunks: list[DiffHunk]
    offset: int
    nextOffset: int
    totalLines: int
    hasMore: bool


def split_source_lines(text: str) -> tuple[list[str], bool]:
    """Split on LF, strip CRLF and cap the line count."""
    if not text:
        return [], False
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    lines = [line[:-1] if line.endswith("\r") else line for line in lines]
    if len(lines) > MAX_LINES:
        return lines[:MAX_LINES], True
    return lines, False


def _lis_anchors(pairs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    tails: list[int] = []
    prev = [-1] * len(pairs)
    for k, (_, b_pos) in enumerate(pairs):
        lo, hi = 0, len(tails)
        while lo < hi:
            mid = (lo + hi) // 2
            if pairs[tails[mid]][1] < b_pos:
                lo = mid + 1
            else:
                hi = mid
        if lo > 0:
            prev[k] = tails[lo - 1]
        if lo == len(tails):
            tails.append(k)
        else:
            tails[lo] = k
    out: list[tuple[int, int]] = []
    k = tails[-1] if tails else -1
    while k >= 0:
        out.append(pairs[k])
        k = prev[k]
    out.reverse()
    return out


def patience_anchors(
    a: list[str], b: list[str], a_lo: int, a_hi: int, b_lo: int, b_hi: int
) -> list[tuple[int, int]]:
    """Lines occurring exactly once in both ranges, as increasing anchors."""
    b_count: dict[str, int] = {}
    b_pos: dict[str, int] = {}
    for j in range(b_lo, b_hi):
        seen = b_count.get(b[j])
        b_count[b[j]] = 1 if seen is None else seen + 1
        if seen is None:
            b_pos[b[j]] = j
    a_count: dict[str, int] = {}
    for i in range(a_lo, a_hi):
        seen = a_count.get(a[i])
        a_count[a[i]] = 1 if seen is None else seen + 1
    pairs: list[tuple[int, int]] = []
    for i in range(a_lo, a_hi):
        if a_count[a[i]] != 1:
            continue
        j = b_pos.get(a[i])
        if j is None or b_count[a[i]] != 1:
            continue
        pairs.append((i, j))
    return _lis_anchors(pairs)


def _patience_walk(
    a: list[str],
    b: list[str],
    a_lo: int,
    a_hi: int,
    b_lo: int,
    b_hi: int,
    emit: Callable[[str, str], None],
    depth: int = 0,
) -> None:
    while a_lo < a_hi and b_lo < b_hi and a[a_lo] == b[b_lo]:
        emit(" ", a[a_lo])
        a_lo += 1
        b_lo += 1
    suffix = 0
    while (
        a_hi - suffix > a_lo
        and b_hi - suffix > b_lo
        and a[a_hi - 1 - suffix] == b[b_hi - 1 - suffix]
    ):
        suffix += 1
    a_end = a_hi - suffix
    b_end = b_hi - suffix
    if a_lo == a_end:
        for j in range(b_lo, b_end):
            emit("+", b[j])
    elif b_lo == b_end:
        for i in range(a_lo, a_end):
            emit("-", a[i])
    else:
        anchors = (
            []
            if depth >= 200
            else patience_anchors(a, b, a_lo, a_end, b_lo, b_end)
        )
        if not anchors:
            for i in range(a_lo, a_end):
                emit("-", a[i])
            for j in range(b_lo, b_end):
                emit("+", b[j])
        else:
            ai, bi = a_lo, b_lo
            for x, y in anchors:
                _patience_walk(a, b, ai, x, bi, y, emit, depth + 1)
                emit(" ", a[x])
                ai, bi = x + 1, y + 1
            _patience_walk(a, b, ai, a_end, bi, b_end, emit, depth + 1)
    for k in range(suffix):
        emit(" ", a[a_end + k])


class _HunkSink:
    """Collects ops into unified hunks, capped output and exact totals."""

    def __init__(self, max_out: int, context: int):
        self.hunks: list[DiffHunk] = []
        self.additions = 0
        self.deletions = 0
        self.truncated = False
        self.old_no = 1
        self.new_no = 1
        self.cur: DiffHunk | None = None
        self.old_base = 0
        self.new_base = 0
        self.trail = 0
        self.pending: list[DiffLine] = []
        self.out = 0
        self.stopped = False
        self.max_out = max_out
        self.context = context

    def push(self, t: str, s: str) -> None:
        if t == " ":
            line: DiffLine = {"t": " ", "s": s, "o": self.old_no, "n": self.new_no}
            self.old_no += 1
            self.new_no += 1
            if self.stopped:
                return
            if self.cur is not None:
                self.cur["lines"].append(line)
                self.trail += 1
                if self.trail > self.context:
                    self.cur["lines"].pop()
                    self.trail -= 1
                    self._close()
                    self.pending = [line]
            else:
                self.pending.append(line)
                if len(self.pending) > self.context:
                    self.pending.pop(0)
            return
        if t == "+":
            self.additions += 1
        else:
            self.deletions += 1
        if self.stopped:
            return
        if self.cur is None:
            self.old_base = self.pending[0]["o"] if self.pending else self.old_no
            self.new_base = self.pending[0]["n"] if self.pending else self.new_no
            self.cur = {
                "oldStart": 0,
                "oldLines": 0,
                "newStart": 0,
                "newLines": 0,
                "lines": list(self.pending),
            }
        self.pending = []
        self.trail = 0
        if t == "+":
            self.cur["lines"].append({"t": "+", "s": s, "n": self.new_no})
            self.new_no += 1
        else:
            self.cur["lines"].append({"t": "-", "s": s, "o": self.old_no})
            self.old_no += 1
        if self.out + len(self.cur["lines"]) >= self.max_out:
            self.stopped = True
            self.truncated = True
            self._close()

    def finish(self) -> None:
        self._close()

    def _close(self) -> None:
        cur = self.cur
        self.cur = None
        self.trail = 0
        if cur is None or not cur["lines"]:
            return
        old_start = 0
        new_start = 0
        old_lines = 0
        new_lines = 0
        seen_old = False
        seen_new = False
        for line in cur["lines"]:
            if "o" in line:
                old_lines += 1
                if not seen_old:
                    old_start = line["o"]
                    seen_old = True
            if "n" in line:
                new_lines += 1
                if not seen_new:
                    new_start = line["n"]
                    seen_new = True
        # A hunk with no lines on one side reports the position before it (-0,0).
        cur["oldStart"] = old_start if seen_old else max(0, self.old_base - 1)
        cur["newStart"] = new_start if seen_new else max(0, self.new_base - 1)
        cur["oldLines"] = old_lines
        cur["newLines"] = new_lines
        self.hunks.append(cur)
        self.out += len(cur["lines"])


def diff_lines(
    a: list[str], b: list[str], max_out: int = MAX_OUT, context: int = CONTEXT
) -> LineDiff:
    """Unified line diff over two line arrays (no trailing newline needed)."""
    sink = _HunkSink(max_out, context)
    _patience_walk(a, b, 0, len(a), 0, len(b), sink.push)
    sink.finish()
    return {
        "additions": sink.additions,
        "deletions": sink.deletions,
        "truncated": sink.truncated,
        "hunks": sink.hunks,
    }


def flatten_hunks(
    diff: LineDiff,
) -> tuple[list[tuple[int, DiffLine]], list[int]]:
    """Flatten hunks to (hunk index, line) pairs plus each hunk's start."""
    flat: list[tuple[int, DiffLine]] = []
    hunk_start: list[int] = []
    for index, hunk in enumerate(diff["hunks"]):
        hunk_start.append(len(flat))
        for line in hunk["lines"]:
            flat.append((index, line))
    return flat, hunk_start


def paginate(flat: list[tuple[int, DiffLine]], hunk_start: list[int], hunks: list[DiffHunk],
             offset: int, limit: int) -> DiffPage:
    """Slice a flattened diff, renumbering hunks that a page boundary cuts."""
    total = len(flat)
    start = min(offset, total)
    end = min(total, start + limit)
    # Prefer a page boundary on a context line so a change block stays whole.
    if end < total and end > 0 and flat[end][0] == flat[end - 1][0] and flat[end][1]["t"] != " ":
        stop = min(total, end + limit)
        k = end
        while k < stop and flat[k][1]["t"] != " ":
            k += 1
        if k < stop:
            end = k
    page: list[DiffHunk] = []
    i = start
    while i < end:
        hi = flat[i][0]
        j = i + 1
        while j < end and flat[j][0] == hi:
            j += 1
        src = hunks[hi]
        whole = i == hunk_start[hi] and j == hunk_start[hi] + len(src["lines"])
        if whole:
            page.append(src)
        else:
            old_start = src["oldStart"]
            new_start = src["newStart"]
            for k in range(hunk_start[hi], i):
                if "o" in flat[k][1]:
                    old_start += 1
                if "n" in flat[k][1]:
                    new_start += 1
            old_lines = 0
            new_lines = 0
            for k in range(i, j):
                if "o" in flat[k][1]:
                    old_lines += 1
                if "n" in flat[k][1]:
                    new_lines += 1
            page.append(
                {
                    "oldStart": old_start if old_lines else max(0, old_start - 1),
                    "oldLines": old_lines,
                    "newStart": new_start if new_lines else max(0, new_start - 1),
                    "newLines": new_lines,
                    "lines": [flat[k][1] for k in range(i, j)],
                }
            )
        i = j
    return {
        "hunks": page,
        "offset": start,
        "nextOffset": end,
        "totalLines": total,
        "hasMore": end < total,
    }
