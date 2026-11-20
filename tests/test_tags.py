from __future__ import annotations

import pytest

from assay.tags import MAX_TAGS, TagError, in_use, normalise


class TestNormalise:
    def test_trims_lowers_and_drops_repeats_in_order(self) -> None:
        assert normalise([" Back\tMerge ", "frontend", "FRONTEND", "", "  "]) == [
            "back merge",
            "frontend",
        ]

    def test_limits(self) -> None:
        assert normalise(["x" * 40]) == ["x" * 40]
        with pytest.raises(TagError, match="at most 40 characters"):
            normalise(["x" * 41])
        assert len(normalise([f"t{i}" for i in range(MAX_TAGS)] + ["t0"])) == MAX_TAGS
        with pytest.raises(TagError, match="at most 10 tags"):
            normalise([f"t{i}" for i in range(MAX_TAGS + 1)])


def test_in_use_counts_most_used_first_then_by_name() -> None:
    assert in_use([["frontend", "hotfix"], ["backend", "frontend"], ["backend"], []]) == [
        {"tag": "backend", "count": 2},
        {"tag": "frontend", "count": 2},
        {"tag": "hotfix", "count": 1},
    ]
