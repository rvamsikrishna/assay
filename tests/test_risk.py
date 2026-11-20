from __future__ import annotations

from assay.analysis.risk import risk_parts, risk_score


def test_quiet_pr_scores_low() -> None:
    signals = {
        "size": "XS",
        "sensitive": {},
        "ci_status": "success",
        "additions": 2,
        "deletions": 1,
        "test_files": ["t.py"],
    }
    assert risk_score(signals, []) == 0
    assert risk_parts(signals, []) == []


def test_contributions_and_order() -> None:
    signals = {
        "size": "M",
        "sensitive": {"auth": ["a.py"], "migrations": ["m.sql"]},
        "ci_status": "failure",
        "additions": 300,
        "deletions": 20,
        "test_files": [],
    }
    parts = risk_parts(signals, ["high", "medium"])
    assert [(p.reason, p.points) for p in parts] == [
        ("touches auth, migrations", 30),
        ("2 open finding(s)", 20),
        ("size M", 12),
        ("CI failure", 10),
        ("no test files changed", 5),
    ]
    assert risk_score(signals, ["high", "medium"]) == 77


def test_caps() -> None:
    signals = {
        "size": "XL",
        "sensitive": {
            area: ["x"] for area in ("auth", "migrations", "infrastructure", "ci", "dependencies")
        },
        "ci_status": "failure",
        "additions": 1,
        "deletions": 0,
    }
    parts = {p.reason.split(" ")[0]: p.points for p in risk_parts(signals, ["critical"] * 5)}
    assert parts["touches"] == 30
    assert parts["5"] == 40
    assert risk_score(signals, ["critical"] * 5) == 100


def test_unknown_values_are_ignored() -> None:
    assert (
        risk_score(
            {"size": "?", "sensitive": {"weird": ["x"]}, "ci_status": "unknown"}, ["mystery"]
        )
        == 0
    )
