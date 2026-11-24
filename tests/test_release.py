from __future__ import annotations

import zipfile
from pathlib import Path

from scripts.build_release import REQUIRED, check_wheel

COMPLETE = (
    *REQUIRED,
    "assay/frontend_dist/assets/index-abc.js",
    "assay-0.1.0.dist-info/licenses/NOTICE",
    "assay/cli.py",
)


def _wheel(tmp_path: Path, names: tuple[str, ...]) -> Path:
    wheel = tmp_path / "assay-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        for name in names:
            archive.writestr(name, "x")
    return wheel


class TestCheckWheel:
    def test_complete_wheel_passes(self, tmp_path: Path) -> None:
        assert check_wheel(_wheel(tmp_path, COMPLETE)) == []

    def test_reports_each_missing_part(self, tmp_path: Path) -> None:
        names = tuple(n for n in COMPLETE if "frontend_dist" not in n and "licenses" not in n)
        problems = check_wheel(_wheel(tmp_path, names))
        assert "missing assay/frontend_dist/index.html" in problems
        assert "missing the frontend's assets" in problems
        assert "missing the NOTICE file in the wheel's licenses" in problems

    def test_refuses_local_data_and_key_files(self, tmp_path: Path) -> None:
        names = (*COMPLETE, "assay/assay.sqlite3", "assay/deploy.pem", "assay/x.cpython-312.pyc")
        problems = check_wheel(_wheel(tmp_path, names))
        assert problems == [
            "must not ship assay/assay.sqlite3",
            "must not ship assay/deploy.pem",
            "must not ship assay/x.cpython-312.pyc",
        ]
