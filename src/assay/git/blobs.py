"""Reading files from a mirror: one git process per read, and a cache of what was read.

A file's content at a commit never changes, so reads are cached by (mirror, commit, path) for the
life of the process. An analysis reads the same files many times (every context pack reads the
convention files, most of which do not exist), and each read used to start two git processes;
on Windows a process start costs 15 to 20 ms.

A miss is cached too: a path absent at a commit stays absent. The one exception is a commit the
mirror does not hold yet, so a fetch clears that mirror's cached misses (`forget_misses`).
"""

from __future__ import annotations

import contextlib
import subprocess
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from assay.git.runner import git_command, git_env

# Only files up to this size are kept in the cache; larger reads go to git every time.
_CACHE_FILE_LIMIT = 2_000_000
# The cache's total size; the least recently used files go first.
_CACHE_BYTES = 64_000_000
_TIMEOUT = 120
# "<oid> <type> <size>": the header git prints for an object it found.
_FOUND_FIELDS = 3


@dataclass(frozen=True)
class _Entry:
    # None: the path is not a file at that commit.
    size: int | None
    # None when absent, or when the file was not read because it is too large.
    content: bytes | None


_lock = threading.Lock()
_cache: OrderedDict[tuple[str, str, str], _Entry] = OrderedDict()
_cached_bytes = 0


def read_blob(git_dir: Path, commit: str, path: str, max_bytes: int) -> bytes | None:
    """The file at `commit:path`, or None when it is absent, not a file, or over max_bytes.

    `commit` and `path` must already be checked by the caller (see Mirror.read_file).
    """
    key = (str(git_dir), commit, path)
    with _lock:
        cached = _cache.get(key)
        if cached is not None:
            _cache.move_to_end(key)
    if cached is not None:
        if cached.size is None or cached.size > max_bytes:
            return None
        if cached.content is not None:
            return cached.content
    entry = _read(git_dir, f"{commit}:{path}", max_bytes)
    if entry is None:
        return None
    _remember(key, entry)
    if entry.size is None or entry.size > max_bytes:
        return None
    return entry.content


def forget_misses(git_dir: Path) -> None:
    """Drop the cached misses for one mirror, after it fetched commits it may not have had."""
    prefix = str(git_dir)
    with _lock:
        for key in [k for k, e in _cache.items() if k[0] == prefix and e.size is None]:
            del _cache[key]


def clear() -> None:
    """Empty the cache (tests)."""
    global _cached_bytes  # noqa: PLW0603 - the module's one cache
    with _lock:
        _cache.clear()
        _cached_bytes = 0


def _remember(key: tuple[str, str, str], entry: _Entry) -> None:
    global _cached_bytes  # noqa: PLW0603 - the module's one cache
    if entry.content is not None and len(entry.content) > _CACHE_FILE_LIMIT:
        entry = _Entry(entry.size, None)  # keep only the size of a large file
    with _lock:
        old = _cache.pop(key, None)
        if old is not None:
            _cached_bytes -= len(old.content or b"")
        _cache[key] = entry
        _cached_bytes += len(entry.content or b"")
        while _cached_bytes > _CACHE_BYTES and _cache:
            _, dropped = _cache.popitem(last=False)
            _cached_bytes -= len(dropped.content or b"")


def _read(git_dir: Path, spec: str, max_bytes: int) -> _Entry | None:
    """Ask one `git cat-file --batch-command` for the object's size, then its content if wanted.

    Returns None when git could not answer (no such repository, a path git's batch protocol cannot
    carry); that result is not cached.
    """
    if "\n" in spec:
        return None
    process = subprocess.Popen(  # noqa: S603 - fixed executable, argument list (no shell)
        git_command(["cat-file", "--batch-command"], git_dir),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=git_env(),
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    # A stuck git must not hang an analysis: kill it after the timeout.
    timer = threading.Timer(_TIMEOUT, process.kill)
    timer.start()
    try:
        if process.stdin is None or process.stdout is None:
            return None
        try:
            return _converse(process.stdin, process.stdout, spec, max_bytes)
        except (OSError, ValueError):
            return None  # git exited early, for example on a missing repository
    finally:
        timer.cancel()
        if process.stdin is not None and not process.stdin.closed:
            with contextlib.suppress(OSError):
                process.stdin.close()
        process.communicate()


def _converse(stdin: IO[bytes], stdout: IO[bytes], spec: str, max_bytes: int) -> _Entry | None:
    stdin.write(f"info {spec}\n".encode())
    stdin.flush()
    line = stdout.readline()
    if not line:
        return None  # git said nothing: it failed
    # Not found: "<spec> missing" or "<spec> ambiguous" (the spec may hold spaces).
    if line.rstrip(b"\n").endswith((b" missing", b" ambiguous")):
        return _Entry(None, None)
    # Found: "<oid> <type> <size>".
    header = line.split()
    if len(header) != _FOUND_FIELDS or header[1] != b"blob" or not header[2].isdigit():
        return _Entry(None, None)
    size = int(header[2])
    if size > max_bytes:
        return _Entry(size, None)
    stdin.write(f"contents {spec}\n".encode())
    stdin.flush()
    stdout.readline()  # the same header again
    content = stdout.read(size)
    if len(content) != size:
        return None
    return _Entry(size, content)
