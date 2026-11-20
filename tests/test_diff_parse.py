from __future__ import annotations

from pathlib import Path

import pytest

from assay.git.diff_parse import (
    DiffFile,
    DiffParseError,
    DiffSide,
    FileStatus,
    LineKind,
    parse_diff,
    unquote_c,
)
from tests.gitutil import WorkRepo


def _by_path(files: list[DiffFile]) -> dict[str, DiffFile]:
    return {f.path: f for f in files}


@pytest.fixture
def repo(tmp_path: Path) -> WorkRepo:
    return WorkRepo(tmp_path / "work")


class TestRealGitOutput:
    def test_modified_file_line_numbers(self, repo: WorkRepo) -> None:
        repo.write("app.py", "".join(f"line {n}\n" for n in range(1, 21)))
        base = repo.commit()
        lines = [f"line {n}\n" for n in range(1, 21)]
        lines[4] = "changed 5\n"
        lines.insert(10, "inserted\n")
        del lines[16]
        repo.write("app.py", "".join(lines))
        head = repo.commit()

        (f,) = parse_diff(repo.diff(base, head))
        assert (f.old_path, f.new_path, f.status) == ("app.py", "app.py", FileStatus.MODIFIED)
        assert (f.additions, f.deletions) == (2, 2)
        all_lines = [line for h in f.hunks for line in h.lines]
        deleted = [(line.old_no, line.text) for line in all_lines if line.kind is LineKind.DELETE]
        added = [(line.new_no, line.text) for line in all_lines if line.kind is LineKind.ADD]
        assert deleted == [(5, "line 5"), (16, "line 16")]
        assert added == [(5, "changed 5"), (11, "inserted")]
        for line in all_lines:
            if line.kind is LineKind.CONTEXT:
                assert line.text == f"line {line.old_no}"
                assert line.new_no is not None

    def test_added_deleted_and_empty_files(self, repo: WorkRepo) -> None:
        repo.write("gone.txt", "bye\n")
        base = repo.commit()
        repo.remove("gone.txt")
        repo.write("new.txt", "hello\nworld\n")
        repo.write("empty.txt", "")
        head = repo.commit()

        files = _by_path(parse_diff(repo.diff(base, head)))
        assert files["gone.txt"].status is FileStatus.DELETED
        assert files["gone.txt"].new_path is None
        assert files["gone.txt"].deletions == 1
        assert files["new.txt"].status is FileStatus.ADDED
        assert files["new.txt"].old_path is None
        assert files["new.txt"].hunks[0].lines[1].new_no == 2
        assert files["empty.txt"].status is FileStatus.ADDED
        assert files["empty.txt"].hunks == []

    def test_renames(self, repo: WorkRepo) -> None:
        body = "".join(f"row {n}\n" for n in range(30))
        repo.write("old/name.py", body)
        repo.write("pure/a.py", body.replace("row", "col"))
        base = repo.commit()
        repo.remove("old/name.py")
        repo.write("new/name.py", body.replace("row 3\n", "row three\n"))
        repo.remove("pure/a.py")
        repo.write("pure/b.py", body.replace("row", "col"))
        head = repo.commit()

        files = _by_path(parse_diff(repo.diff(base, head)))
        edited = files["new/name.py"]
        assert (edited.status, edited.old_path) == (FileStatus.RENAMED, "old/name.py")
        assert edited.similarity is not None
        assert edited.similarity < 100
        assert (edited.additions, edited.deletions) == (1, 1)
        pure = files["pure/b.py"]
        assert (pure.status, pure.old_path, pure.similarity, pure.hunks) == (
            FileStatus.RENAMED,
            "pure/a.py",
            100,
            [],
        )

    def test_spaces_and_unicode_in_paths(self, repo: WorkRepo) -> None:
        repo.write("dir with space/my file.txt", "a\n")
        repo.write("café/日本.txt", "a\n")
        base = repo.commit()
        repo.write("dir with space/my file.txt", "b\n")
        repo.write("café/日本.txt", "b\n")
        repo.write("brand new/x y.txt", "c\n")
        head = repo.commit()

        files = _by_path(parse_diff(repo.diff(base, head)))
        assert set(files) == {"dir with space/my file.txt", "café/日本.txt", "brand new/x y.txt"}
        assert files["dir with space/my file.txt"].old_path == "dir with space/my file.txt"
        assert files["brand new/x y.txt"].status is FileStatus.ADDED

    def test_binary_file(self, repo: WorkRepo) -> None:
        repo.write("img.bin", bytes(range(256)))
        base = repo.commit()
        repo.write("img.bin", bytes(reversed(range(256))))
        head = repo.commit()
        (f,) = parse_diff(repo.diff(base, head))
        assert f.binary
        assert f.hunks == []
        assert f.path == "img.bin"

    def test_mode_change(self, repo: WorkRepo) -> None:
        repo.write("run.sh", "echo hi\n")
        base = repo.commit()
        repo.git("update-index", "--chmod=+x", "run.sh")
        repo.git("commit", "--quiet", "-m", "chmod")
        head = repo.git("rev-parse", "HEAD")
        (f,) = parse_diff(repo.diff(base, head))
        assert (f.old_mode, f.new_mode, f.status, f.hunks) == (
            "100644",
            "100755",
            FileStatus.MODIFIED,
            [],
        )

    def test_no_newline_at_end_of_file(self, repo: WorkRepo) -> None:
        repo.write("a.txt", "one\ntwo")
        base = repo.commit()
        repo.write("a.txt", "one\ntwo\nthree")
        head = repo.commit()
        (f,) = parse_diff(repo.diff(base, head))
        lines = f.hunks[0].lines
        assert [(line.kind, line.text, line.no_newline) for line in lines] == [
            (LineKind.CONTEXT, "one", False),
            (LineKind.DELETE, "two", True),
            (LineKind.ADD, "two", False),
            (LineKind.ADD, "three", True),
        ]

    def test_content_that_looks_like_headers(self, repo: WorkRepo) -> None:
        repo.write("sql.txt", "keep\n-- comment\n++ plus\n@@ not a hunk\ndiff --git x y\n")
        base = repo.commit()
        repo.write("sql.txt", "keep\n+++ b/fake\n--- a/fake\n")
        head = repo.commit()
        (f,) = parse_diff(repo.diff(base, head))
        texts = [(line.kind, line.text) for line in f.hunks[0].lines]
        assert (LineKind.DELETE, "-- comment") in texts
        assert (LineKind.DELETE, "diff --git x y") in texts
        assert (LineKind.ADD, "+++ b/fake") in texts
        assert (LineKind.ADD, "--- a/fake") in texts
        assert f.path == "sql.txt"

    def test_crlf_content_is_preserved(self, repo: WorkRepo) -> None:
        repo.write("win.txt", b"a\r\nb\r\n")
        base = repo.commit()
        repo.write("win.txt", b"a\r\nc\r\n")
        head = repo.commit()
        (f,) = parse_diff(repo.diff(base, head))
        assert [line.text for line in f.hunks[0].lines] == ["a\r", "b\r", "c\r"]

    def test_round_trip_json(self, repo: WorkRepo) -> None:
        repo.write("a.txt", "x\ny")
        base = repo.commit()
        repo.write("a.txt", "x\nz\n")
        head = repo.commit()
        (f,) = parse_diff(repo.diff(base, head))
        restored = DiffFile.from_json(f.to_json())
        assert restored == f
        assert f.to_json()["additions"] == 1


class TestHunkContaining:
    @pytest.fixture
    def diff_file(self) -> DiffFile:
        text = (
            "diff --git a/f.py b/f.py\nindex 1..2 100644\n--- a/f.py\n+++ b/f.py\n"
            "@@ -1,3 +1,4 @@\n a\n-b\n+B\n+C\n c\n"
            "@@ -20,2 +21,2 @@ def g():\n x\n-y\n+Y\n"
        )
        (f,) = parse_diff(text)
        return f

    def test_lines_inside_one_hunk(self, diff_file: DiffFile) -> None:
        assert diff_file.hunk_containing(DiffSide.RIGHT, 1, 4) is diff_file.hunks[0]
        assert diff_file.hunk_containing(DiffSide.LEFT, 2, 2) is diff_file.hunks[0]
        assert diff_file.hunk_containing(DiffSide.RIGHT, 22, 22) is diff_file.hunks[1]
        assert diff_file.hunks[1].section == "def g():"

    def test_lines_outside_or_spanning_hunks(self, diff_file: DiffFile) -> None:
        assert diff_file.hunk_containing(DiffSide.RIGHT, 5, 5) is None
        assert diff_file.hunk_containing(DiffSide.RIGHT, 4, 21) is None
        assert diff_file.hunk_containing(DiffSide.LEFT, 4, 4) is None
        assert diff_file.hunk_containing(DiffSide.RIGHT, 3, 2) is None


class TestSyntheticEdgeCases:
    def test_quoted_paths_with_escapes(self) -> None:
        text = (
            'diff --git "a/tab\\there" "b/tab\\there"\n'
            "new file mode 100644\n--- /dev/null\n"
            '+++ "b/tab\\there"\n@@ -0,0 +1 @@\n+x\n'
        )
        (f,) = parse_diff(text)
        assert f.path == "tab\there"
        assert f.status is FileStatus.ADDED

    def test_octal_escaped_path(self) -> None:
        name = '"{}/caf\\303\\251"'
        text = (
            f"diff --git {name.format('a')} {name.format('b')}\nindex 1..2\n"
            f"--- {name.format('a')}\n+++ {name.format('b')}\n@@ -1 +1 @@\n-a\n+b\n"
        )
        (f,) = parse_diff(text)
        assert f.path == "café"

    def test_unquoted_a_and_quoted_b(self) -> None:
        text = (
            'diff --git a/plain "b/q\\"uote"\nsimilarity index 100%\n'
            'rename from plain\nrename to "q\\"uote"\n'
        )
        (f,) = parse_diff(text)
        assert (f.old_path, f.new_path, f.status) == ("plain", 'q"uote', FileStatus.RENAMED)

    def test_ambiguous_header_resolved_by_markers(self) -> None:
        text = "diff --git a/x y b/z w\nindex 1..2\n--- a/x y\t\n+++ b/z w\t\n@@ -1 +1 @@\n-a\n+b\n"
        (f,) = parse_diff(text)
        assert (f.old_path, f.new_path) == ("x y", "z w")

    def test_copy(self) -> None:
        text = "diff --git a/a b/b\nsimilarity index 90%\ncopy from a\ncopy to b\n"
        (f,) = parse_diff(text)
        assert (f.status, f.old_path, f.new_path, f.similarity) == (FileStatus.COPIED, "a", "b", 90)

    def test_hunk_without_counts_and_empty_context_line(self) -> None:
        text = "diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -3 +3,2 @@\n\n+x\n"
        (f,) = parse_diff(text)
        assert [(line.kind, line.old_no, line.new_no) for line in f.hunks[0].lines] == [
            (LineKind.CONTEXT, 3, 3),
            (LineKind.ADD, None, 4),
        ]

    def test_empty_input(self) -> None:
        assert parse_diff(b"") == []

    @pytest.mark.parametrize(
        ("text", "message"),
        [
            ("index 1..2\n", "before the first file header"),
            ("diff --git a/f b/f\nweird line\n", "unexpected diff header"),
            ("diff --git a/f b/f\n@@ bad @@\n", "bad hunk header"),
            ("diff --git a/f b/f\n@@ -1,2 +1,2 @@\n a\n", "ended inside a hunk"),
            ("diff --git a/f b/f\n@@ -1 +1 @@\n?a\n", "unexpected line in hunk"),
            ("diff --git a/f b/f\n@@ -1 +1 @@\n-a\n+b\nxyz\n", "unexpected diff header"),
            ("diff --git a/f b/f\n@@ -1,0 +1,0 @@\n\\ No newline\n", "before any line"),
            ("diff --git a/x y b/z w\nindex 1..2\n", "could not determine"),
            ("diff --git a/f b/f\n--- x/f\n", "expected 'a/' prefix"),
            ('diff --git "a/f b/f\n', "unterminated quote"),
        ],
    )
    def test_malformed_input(self, text: str, message: str) -> None:
        with pytest.raises(DiffParseError, match=message):
            parse_diff(text)

    def test_hunk_overflow_is_detected(self) -> None:
        with pytest.raises(DiffParseError, match="more lines than its header"):
            parse_diff("diff --git a/f b/f\n@@ -1,1 +1,0 @@\n a\n")


class TestUnquote:
    def test_plain(self) -> None:
        assert unquote_c("plain/path") == "plain/path"

    def test_escapes(self) -> None:
        assert unquote_c('"a\\\\b\\"c\\n\\t"') == 'a\\b"c\n\t'

    @pytest.mark.parametrize(
        ("raw", "message"), [("x\\", "dangling"), ("\\9", "unknown escape"), ("\\08", "bad octal")]
    )
    def test_errors(self, raw: str, message: str) -> None:
        with pytest.raises(DiffParseError, match=message):
            unquote_c(raw)
