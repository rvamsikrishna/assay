"""AACR-Bench: download a pinned copy, validate it, and group the reference comments by PR.

The dataset is published on Hugging Face as `Alibaba-Aone/aacr-bench` (Apache-2.0): a flat JSON
array, one object per review comment. v2, the default, has 944 comments on 151 PRs, all marked
correct; v1 has 2,145, of which 640 are marked incorrect (label 0). Only label 1 comments are
references (the ground truth).

Which commit is which: `pr_source_commit` is the base and `pr_target_commit` the head. The
dataset's own converter (github.com/alibaba/aacr-bench, evaluation/converters/aacr_bench.py)
maps source_commit to base_commit and target_commit to head_commit and diffs base...head, and
GitHub agrees: for microsoft/typescript-go#1446 and gofr-dev/gofr#1681 the source commit is the
PR's base SHA, while the target commit is an earlier head of the PR (the version the comments
were written against), not its final head. So the review must be pinned to these commits, and
the diff is taken from their merge base, as GitHub shows a PR.

`project_main_language` is the repository's main language, not the changed files' (the
typescript-go PRs are Go).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Literal

import httpx2
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from assay.bench.guard import BenchError, bench_dir
from assay.db.types import utcnow
from assay.github.urls import PrRef, parse_pr_ref

REPO_ID: Final = "Alibaba-Aone/aacr-bench"
# The Hugging Face revision the benchmark is pinned to, and each file's SHA-256 at it, so a
# later change to the dataset cannot silently change what a score means.
REVISION: Final = "86705ac25e4da6d8fdf178ef12c07bf28de3f491"
VERSIONS: Final[dict[str, tuple[str, str]]] = {
    "v2": (
        "data/v2/dataset.json",
        "98ef74e4d4d9adb08b6b6feab41294df785ebc9312570e1a77bbff48638c4129",
    ),
    "v1": (
        "data/v1/dataset.json",
        "0804505f0a474765ce2840c832cfeaa6c4f0250dd6ccb169fe73c6758b245a86",
    ),
}
MANIFEST: Final = "dataset.json"
_MAX_BYTES: Final = 50_000_000
_SHA_RE: Final = re.compile(r"^[0-9a-f]{40}$")


def download_url(version: str) -> str:
    path, _sha = VERSIONS[version]
    return f"https://huggingface.co/datasets/{REPO_ID}/resolve/{REVISION}/{path}"


class BenchRow(BaseModel):
    """One review comment as the dataset has it."""

    model_config = ConfigDict(extra="ignore")

    project_main_language: str
    pr_url: str
    pr_source_commit: str
    pr_target_commit: str
    pr_change_line_count: int
    pr_category: str = ""
    is_ai_comment: bool
    note: str
    path: str
    side: Literal["left", "right"]
    source_model: str = ""
    from_line: int
    to_line: int
    category: str
    context: str
    label: Literal[0, 1]

    @field_validator("pr_source_commit", "pr_target_commit")
    @classmethod
    def _full_sha(cls, value: str) -> str:
        if not _SHA_RE.fullmatch(value):
            raise ValueError(f"not a full commit SHA: {value!r}")
        return value

    @field_validator("pr_url")
    @classmethod
    def _pr_url(cls, value: str) -> str:
        parse_pr_ref(value)
        return value


@dataclass(frozen=True)
class Reference:
    """A correct review comment: what a good review of the PR would say."""

    path: str
    start_line: int
    end_line: int
    side: str
    text: str
    category: str
    context: str


@dataclass(frozen=True)
class BenchPr:
    url: str
    ref: PrRef
    base_sha: str
    head_sha: str
    language: str
    change_lines: int
    references: list[Reference] = field(default_factory=list)

    @property
    def key(self) -> str:
        """A file-name-safe identifier, such as `gofr-dev__gofr__1681`."""
        return f"{self.ref.owner}__{self.ref.repo}__{self.ref.number}"

    @property
    def repo(self) -> str:
        return f"{self.ref.owner}/{self.ref.repo}".lower()


def normalise_path(path: str) -> str:
    """Forward slashes and no leading ./ or /, so the dataset's and Assay's paths compare."""
    cleaned = path.replace("\\/", "/").replace("\\", "/").strip()
    while cleaned.startswith(("./", "/")):
        cleaned = cleaned.removeprefix("./").removeprefix("/")
    return cleaned


def parse_rows(data: object) -> list[BenchRow]:
    if not isinstance(data, list):
        raise BenchError("the dataset is not a JSON array of review comments")
    rows: list[BenchRow] = []
    for index, item in enumerate(data):
        try:
            rows.append(BenchRow.model_validate(item))
        except ValidationError as exc:
            problem = exc.errors()[0]
            where = ".".join(str(part) for part in problem["loc"])
            raise BenchError(f"dataset row {index}: {where}: {problem['msg']}") from exc
    return rows


def group_prs(rows: list[BenchRow]) -> list[BenchPr]:
    """PRs in first-seen order with their correct comments; PRs left with none are dropped."""
    found: dict[str, BenchPr] = {}
    for row in rows:
        ref = parse_pr_ref(row.pr_url)
        pr = found.get(ref.key)
        if pr is None:
            pr = BenchPr(
                url=ref.html_url,
                ref=ref,
                base_sha=row.pr_source_commit,
                head_sha=row.pr_target_commit,
                language=row.project_main_language,
                change_lines=row.pr_change_line_count,
            )
            found[ref.key] = pr
        if (pr.base_sha, pr.head_sha) != (row.pr_source_commit, row.pr_target_commit):
            raise BenchError(f"{row.pr_url} appears with two different commit pairs")
        if row.label != 1 or not row.note.strip():
            continue
        pr.references.append(
            Reference(
                path=normalise_path(row.path),
                # One v1 row has its range reversed.
                start_line=min(row.from_line, row.to_line),
                end_line=max(row.from_line, row.to_line),
                side=row.side,
                text=row.note.strip(),
                category=row.category,
                context=row.context,
            )
        )
    return [pr for pr in found.values() if pr.references]


def dataset_path(data_dir: Path, version: str) -> Path:
    return bench_dir(data_dir) / f"aacr-bench-{version}.json"


Fetcher = Callable[[str], bytes]


def http_fetch(url: str) -> bytes:  # pragma: no cover - network; tests pass a fetcher
    with httpx2.Client(timeout=120, follow_redirects=True) as client:
        response = client.get(url)
        response.raise_for_status()
        if len(response.content) > _MAX_BYTES:
            raise BenchError(f"{url} is larger than expected")
        return response.content


def fetch(data_dir: Path, version: str = "v2", fetcher: Fetcher | None = None) -> dict[str, Any]:
    """Download the pinned dataset into <data>/bench/, check it, and record what was fetched."""
    if version not in VERSIONS:
        raise BenchError(f"unknown dataset version {version!r}; choose {', '.join(VERSIONS)}")
    url = download_url(version)
    content = (fetcher or http_fetch)(url)
    digest = hashlib.sha256(content).hexdigest()
    expected = VERSIONS[version][1]
    if digest != expected:
        raise BenchError(
            f"the downloaded dataset does not match the pinned copy (SHA-256 {digest[:12]}, "
            f"expected {expected[:12]})"
        )
    try:
        data = json.loads(content)
    except ValueError as exc:
        raise BenchError(f"the dataset is not JSON: {exc}") from exc
    rows = parse_rows(data)
    prs = group_prs(rows)
    target = dataset_path(data_dir, version)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    manifest = {
        "repo": REPO_ID,
        "revision": REVISION,
        "version": version,
        "url": url,
        "sha256": digest,
        "file": target.name,
        "fetched_at": utcnow().isoformat(),
        "comments": len(rows),
        "references": sum(len(pr.references) for pr in prs),
        "prs": len(prs),
    }
    write_json(bench_dir(data_dir) / MANIFEST, manifest)
    return manifest


def load(data_dir: Path) -> tuple[dict[str, Any], list[BenchPr]]:
    """The fetched dataset's manifest and its PRs. Raises BenchError before `fetch`."""
    manifest_path = bench_dir(data_dir) / MANIFEST
    if not manifest_path.is_file():
        raise BenchError("no dataset here yet; run: uv run assay bench fetch --data <folder>")
    manifest = read_json(manifest_path)
    content = (bench_dir(data_dir) / str(manifest["file"])).read_bytes()
    if hashlib.sha256(content).hexdigest() != manifest["sha256"]:
        raise BenchError("the dataset file changed since it was fetched; fetch it again")
    return manifest, group_prs(parse_rows(json.loads(content)))


def read_json(path: Path) -> Any:  # noqa: ANN401 - parsed JSON of any shape
    return json.loads(path.read_bytes())


def write_json(path: Path, data: object) -> None:
    """Write through a temporary file, so an interrupted run never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(json.dumps(data, indent=1, sort_keys=True).encode("utf-8") + b"\n")
    temporary.replace(path)
