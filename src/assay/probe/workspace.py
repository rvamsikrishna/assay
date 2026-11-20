"""The files a probe reads: the head commit exported from the mirror, and the harness.

The head commit is exported with `git archive`, never checked out, into a folder per commit that
is mounted read-only. Files that may hold secrets (the context pack's denylist) are left out, as
are links and anything that would land outside the folder. Old exports are removed so only the
most recent few stay on disk.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tarfile
import tempfile
from pathlib import Path
from typing import Final

from assay.analysis.paths import is_secret_path
from assay.git.mirror import Mirror, check_sha
from assay.git.runner import run_git
from assay.probe.plugins import EnvSpec, LanguageAdapter

MAX_FILE_BYTES: Final = 50_000_000
KEEP_EXPORTS: Final = 12


def probe_dir(data_dir: Path) -> Path:
    return data_dir / "probe"


class MirrorFiles:
    """RepoFiles over the mirror at one commit."""

    def __init__(self, mirror: Mirror, sha: str) -> None:
        self._mirror = mirror
        self._sha = sha
        self._cache: dict[str, bytes | None] = {}

    def read(self, path: str) -> bytes | None:
        if is_secret_path(path):
            return None
        if path not in self._cache:
            self._cache[path] = self._mirror.read_file(self._sha, path)
        return self._cache[path]

    def exists(self, path: str) -> bool:
        if is_secret_path(path):
            return False
        return self._mirror.blob_sha(self._sha, path) is not None


def _members(archive: tarfile.TarFile) -> list[tarfile.TarInfo]:
    kept = []
    for member in archive.getmembers():
        wanted = member.isfile() and member.size <= MAX_FILE_BYTES
        if member.isdir() or (wanted and not is_secret_path(member.name)):
            kept.append(member)
    return kept


def export_tree(mirror: Mirror, sha: str, data_dir: Path) -> Path:
    """The commit's files in a folder of their own; reused when already exported."""
    root = probe_dir(data_dir) / "src"
    target = root / check_sha(sha)
    if (target / ".assay-complete").is_file():
        target.touch()
        return target
    root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix="export-", dir=root))
    try:
        tar_path = staging / "tree.tar"
        run_git(["archive", "--format=tar", "-o", str(tar_path), sha], git_dir=mirror.path)
        files = staging / "files"
        with tarfile.open(tar_path) as archive:
            archive.extractall(files, members=_members(archive), filter="data")
        (files / ".assay-complete").write_text(sha, encoding="utf-8")
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        files.rename(target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    _prune(root, keep=target)
    return target


def _prune(root: Path, keep: Path) -> None:
    exports = sorted(
        (p for p in root.iterdir() if p.is_dir() and not p.name.startswith("export-")),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for old in exports[KEEP_EXPORTS:]:
        if old != keep:
            shutil.rmtree(old, ignore_errors=True)


def harness_dir(adapter: LanguageAdapter, data_dir: Path) -> Path:
    """The adapter's harness files, written once per version of their content."""
    harness = adapter.harness()
    digest = hashlib.sha256()
    for name in sorted(harness.files):
        digest.update(name.encode() + b"\0" + harness.files[name] + b"\0")
    target = probe_dir(data_dir) / "harness" / f"{adapter.name}-{digest.hexdigest()[:16]}"
    if not (target / ".assay-complete").is_file():
        target.mkdir(parents=True, exist_ok=True)
        for name, content in harness.files.items():
            path = target / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        (target / ".assay-complete").write_text("ok", encoding="utf-8")
    return target


def environment_key(adapter: LanguageAdapter, env: EnvSpec) -> str:
    """A hash of everything the environment is built from: the image tag."""
    digest = hashlib.sha256()
    digest.update(
        json.dumps(
            {
                "adapter": adapter.name,
                "version": adapter.version,
                "image": env.base_image,
                "install": list(env.install),
            },
            sort_keys=True,
        ).encode()
    )
    for name in sorted(env.files):
        digest.update(name.encode() + b"\0" + env.files[name] + b"\0")
    return digest.hexdigest()
