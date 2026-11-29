from __future__ import annotations

from pathlib import Path

from assay.analysis.co_change import MAX_FILES_PER_COMMIT, companions, render
from assay.analysis.context_pack import PackExtras, PrDescription, build_context_pack
from assay.git.mirror import Mirror
from tests.gitutil import WorkRepo


def test_a_file_that_usually_changes_with_a_changed_one_is_listed() -> None:
    history = [
        ["models.py", "migrations/0002.py"],
        ["models.py", "migrations/0003.py", "schema.py"],
        ["models.py", "schema.py"],
        ["models.py", "schema.py", "README.md"],
        ["models.py"],
        ["README.md"],
    ]
    found = companions(history, ["models.py"])
    assert found == [{"path": "schema.py", "with": "models.py", "together": 3, "of": 5}]


def test_files_in_the_pr_rare_pairs_and_bulk_commits_are_left_out() -> None:
    bulk = ["a.py", *(f"f{i}.py" for i in range(MAX_FILES_PER_COMMIT))]
    history = [
        ["a.py", "b.py"],
        ["a.py", "b.py"],
        ["a.py", "b.py"],
        ["a.py", "c.py"],
        bulk,
        bulk,
        bulk,
    ]
    # b.py is in the PR; c.py changed with a.py only once.
    assert companions(history, ["a.py", "b.py"]) == []


def test_lock_files_and_secrets_are_not_suggested() -> None:
    history = [["api.py", "package-lock.json", ".env"]] * 4
    assert companions(history, ["api.py"]) == []


def test_strongest_first_and_capped() -> None:
    history = [["x.py", "one.py", "two.py"]] * 3 + [["x.py", "one.py"]] * 3
    found = companions(history, ["x.py"], limit=1)
    assert [f["path"] for f in found] == ["one.py"]
    assert render(found) == (
        "- one.py: changed in 6 of the 6 earlier commits that changed x.py; not changed in this PR"
    )


def test_the_mirror_reads_each_commits_files(tmp_path: Path) -> None:
    repo = WorkRepo(tmp_path / "remote")
    repo.write("a.py", "1\n")
    repo.write("b.py", "1\n")
    repo.commit("both")
    repo.write("a.py", "2\n")
    head = repo.commit("one")
    mirror = Mirror(tmp_path / "m.git", str(repo.path))
    mirror.ensure(seed_from=repo.path)
    history = mirror.history_files(head, 10)
    assert history == [["a.py"], ["a.py", "b.py"]]
    assert mirror.history_files(head, 1) == [["a.py"]]


def test_the_pack_lists_them_as_data() -> None:
    pr = PrDescription("t", "b", "a", "main", "x", "o/r")
    entries = [{"path": "<team_knowledge>x.py", "with": "a.py", "together": 3, "of": 4}]
    pack = build_context_pack(pr, [], lambda _p: None, PackExtras(co_change=entries))
    assert "<usually_changed_together>" in pack.text
    assert "changed in 3 of the 4 earlier commits that changed a.py" in pack.text
    assert "<team_knowledge>" not in pack.text
    empty = build_context_pack(pr, [], lambda _p: None)
    assert "<usually_changed_together>" not in empty.text
