"""Golden tests for the patience diff port and page slicing."""

from __future__ import annotations

import json

from monitor.api import diff
from monitor.api.diff import diff_lines, flatten_hunks, paginate, split_source_lines


def render(hunks: list[dict]) -> str:
    """Render hunks as a unified-diff string with 1-based headers."""
    out: list[str] = []
    for hunk in hunks:
        out.append(
            "@@ -"
            + str(hunk["oldStart"])
            + ","
            + str(hunk["oldLines"])
            + " +"
            + str(hunk["newStart"])
            + ","
            + str(hunk["newLines"])
            + " @@"
        )
        for line in hunk["lines"]:
            out.append(line["t"] + line["s"])
    return "\n".join(out)


def test_empty_files() -> None:
    result = diff_lines([], [])
    assert result == {"additions": 0, "deletions": 0, "truncated": False, "hunks": []}


def test_added_lines_golden() -> None:
    result = diff_lines([], ["alpha", "beta"])
    assert (result["additions"], result["deletions"], result["truncated"]) == (2, 0, False)
    assert render(result["hunks"]) == "@@ -0,0 +1,2 @@\n+alpha\n+beta"
    assert result["hunks"][0]["lines"] == [
        {"t": "+", "s": "alpha", "n": 1},
        {"t": "+", "s": "beta", "n": 2},
    ]


def test_removed_lines_golden() -> None:
    result = diff_lines(["alpha", "beta"], [])
    assert (result["additions"], result["deletions"]) == (0, 2)
    assert render(result["hunks"]) == "@@ -1,2 +0,0 @@\n-alpha\n-beta"


def test_identical_lines_have_no_hunks() -> None:
    result = diff_lines(["alpha", "beta"], ["alpha", "beta"])
    assert result == {"additions": 0, "deletions": 0, "truncated": False, "hunks": []}


def test_replacement_golden() -> None:
    result = diff_lines(["alpha", "b", "gamma"], ["alpha", "x", "gamma"])
    assert (result["additions"], result["deletions"]) == (1, 1)
    assert render(result["hunks"]) == (
        "@@ -1,3 +1,3 @@\n alpha\n-b\n+x\n gamma"
    )


def test_moved_line_golden() -> None:
    result = diff_lines(["a", "b", "c", "d"], ["b", "c", "d", "a"])
    assert (result["additions"], result["deletions"]) == (1, 1)
    assert render(result["hunks"]) == (
        "@@ -1,4 +1,4 @@\n-a\n b\n c\n d\n+a"
    )


def test_nearby_changes_merge_into_one_hunk() -> None:
    base = [f"keep{i}" for i in range(12)]
    target = list(base)
    target[2] = "changed2"
    target[6] = "changed6"
    result = diff_lines(base, target)
    assert len(result["hunks"]) == 1
    assert render(result["hunks"]) == (
        "@@ -1,10 +1,10 @@\n"
        " keep0\n keep1\n-keep2\n+changed2\n keep3\n keep4\n keep5\n"
        "-keep6\n+changed6\n keep7\n keep8\n keep9"
    )


def test_distant_changes_split_hunks() -> None:
    base = [f"keep{i}" for i in range(12)]
    target = list(base)
    target[2] = "changed2"
    target[7] = "changed7"
    result = diff_lines(base, target)
    assert len(result["hunks"]) == 2
    assert render(result["hunks"]) == (
        "@@ -1,6 +1,6 @@\n"
        " keep0\n keep1\n-keep2\n+changed2\n keep3\n keep4\n keep5\n"
        "@@ -7,5 +7,5 @@\n"
        " keep6\n-keep7\n+changed7\n keep8\n keep9\n keep10"
    )


def test_output_cap_keeps_exact_totals() -> None:
    result = diff_lines([f"x{i}" for i in range(10)], [], max_out=3)
    assert (result["additions"], result["deletions"], result["truncated"]) == (0, 10, True)
    assert render(result["hunks"]) == "@@ -1,3 +0,0 @@\n-x0\n-x1\n-x2"


def test_paginate_middle_pages() -> None:
    base = [f"line{i}" for i in range(20)]
    target = list(base)
    target[2] = "changed2"
    target[15] = "changed15"
    result = diff_lines(base, target)
    flat, hunk_start = flatten_hunks(result)

    first = paginate(flat, hunk_start, result["hunks"], 2, 6)
    assert (first["offset"], first["nextOffset"], first["totalLines"], first["hasMore"]) == (
        2,
        8,
        15,
        True,
    )
    assert render(first["hunks"]) == (
        "@@ -3,4 +3,4 @@\n-line2\n+changed2\n line3\n line4\n line5\n"
        "@@ -13,1 +13,1 @@\n line12"
    )

    second = paginate(flat, hunk_start, result["hunks"], 8, 6)
    assert (second["offset"], second["nextOffset"], second["hasMore"]) == (8, 14, True)
    assert render(second["hunks"]) == (
        "@@ -14,5 +14,5 @@\n line13\n line14\n-line15\n+changed15\n line16\n line17"
    )


def test_paginate_splits_hunk_and_renumbers() -> None:
    base = [f"line{i}" for i in range(20)]
    target = list(base)
    target[2] = "changed2"
    target[15] = "changed15"
    result = diff_lines(base, target)
    flat, hunk_start = flatten_hunks(result)

    page = paginate(flat, hunk_start, result["hunks"], 2, 1)
    assert (page["nextOffset"], page["hasMore"]) == (3, True)
    assert render(page["hunks"]) == "@@ -3,1 +2,0 @@\n-line2"


def test_paginate_extends_to_next_context_line() -> None:
    base = [f"line{i}" for i in range(20)]
    target = list(base)
    target[2] = "changed2"
    target[15] = "changed15"
    result = diff_lines(base, target)
    flat, hunk_start = flatten_hunks(result)

    page = paginate(flat, hunk_start, result["hunks"], 8, 3)
    assert (page["nextOffset"], page["hasMore"]) == (12, True)
    assert render(page["hunks"]) == (
        "@@ -14,3 +14,3 @@\n line13\n line14\n-line15\n+changed15"
    )


def test_paginate_past_end_is_empty() -> None:
    base = [f"line{i}" for i in range(20)]
    target = list(base)
    target[2] = "changed2"
    result = diff_lines(base, target)
    flat, hunk_start = flatten_hunks(result)

    page = paginate(flat, hunk_start, result["hunks"], 99, 5)
    assert page == {
        "hunks": [],
        "offset": len(flat),
        "nextOffset": len(flat),
        "totalLines": len(flat),
        "hasMore": False,
    }


def test_split_source_lines_strips_trailing_and_crlf() -> None:
    assert split_source_lines("") == ([], False)
    assert split_source_lines("a\nb\n") == (["a", "b"], False)
    assert split_source_lines("a\r\nb") == (["a", "b"], False)
    assert split_source_lines("a\n\n") == (["a", ""], False)


def test_split_source_lines_caps(monkeypatch) -> None:
    monkeypatch.setattr(diff, "MAX_LINES", 2)
    assert split_source_lines("a\nb\nc") == (["a", "b"], True)


def test_diff_serializes_with_legacy_keys() -> None:
    result = diff_lines(["a", "b"], ["a", "c"])
    encoded = json.dumps(result, ensure_ascii=False, sort_keys=True)
    assert '"oldStart"' in encoded and '"newLines"' in encoded
    assert '"additions": 1' in encoded and '"deletions": 1' in encoded
