"""Group-based review for large PRs.

When the reviewable files' diffs do not fit one context pack, the change is split into groups of
related files and every agent reviews each group with its own pack, so every file is reviewed
instead of the overflow being skipped (after alibaba/open-code-review, Apache-2.0). A PR that
fits one pack is reviewed exactly as before.

Grouping is deterministic first. Related files stay together: a test with its source, a header
or interface with its implementation, translations of the same messages; then groups fill up
by directory, within a size budget (the pack budget, diff and surrounding code) and at most
MAX_FILES_PER_GROUP files. A file whose diff alone is over the budget is split by hunks into
windows, each reviewed as its own group.

Only when there are more than MODEL_MIN_FILES files and the rules had to fill a group with files
from unrelated top-level directories is the small model asked, once, to group the files by
their index in a list. Its answer is checked in code (every file in exactly one group, at most
ten files, within the budget); a failed or unusable answer keeps the rules' grouping.

The grouping is stored in the run's config, so a resumed run reviews the same groups.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from assay.analysis.context_pack import (
    PackGroup,
    render_file_diff,
    render_surrounding,
    skip_reason,
)
from assay.db.engine import session_scope
from assay.db.models import AnalysisRun
from assay.git.diff_parse import DiffFile, FileStatus
from assay.llm.gateway import LlmError, LlmRequest, SystemBlock
from assay.pipeline.budget import OVER_CAP, over_cap
from assay.pipeline.common import SnapshotView, context_pack_for, local_mirror
from assay.review.prompts import GROUPER
from assay.review.schema import GROUPING_SCHEMA
from assay.services import Services

MAX_FILES_PER_GROUP = 10
# The model is asked only above this many files: fewer leave nothing for it to decide.
MODEL_MIN_FILES = 4
# The run's config: the groups of the files it reviews, how they were chosen, and, on a
# re-analysis, the groups of the whole PR for agents that review it all again.
GROUPS_KEY = "groups"
GROUPING_KEY = "grouping"
FULL_GROUPS_KEY = "groups_full"
# And the groups of the files agents that stopped part-way last time review again.
RESUME_GROUPS_KEY = "groups_resume"
_LABEL_MAX = 80
_LABEL_PLACES = 3
_TEST_DIRS = frozenset({"test", "tests", "__tests__", "spec", "specs", "testing"})
_LOCALE_DIRS = frozenset({"locale", "locales", "i18n", "l10n", "lang", "langs", "translations"})
_LOCALE_CODES = frozenset(
    [
        "ar",
        "cs",
        "da",
        "de",
        "el",
        "en",
        "es",
        "fi",
        "fr",
        "he",
        "hu",
        "it",
        "ja",
        "ko",
        "nb",
        "nl",
        "no",
        "pl",
        "pt",
        "ru",
        "sv",
        "tr",
        "uk",
        "zh",
    ]
)
_LOCALE_SUFFIX = re.compile(r"^(?P<stem>.+?)[._-](?P<code>[a-z]{2})(?:[_-][a-z]{2})?$")
_TEST_SUFFIXES = ("_test", "_tests", "_spec", ".test", ".spec")


@dataclass(frozen=True)
class ReviewGroup:
    """Files reviewed together in one pack. `window` marks a part of one huge file: the hunks it
    shows (start, end) and which part of how many it is."""

    label: str
    files: tuple[str, ...]
    window: tuple[int, int, int, int] | None = None

    def to_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {"label": self.label, "files": list(self.files)}
        if self.window is not None:
            start, end, part, parts = self.window
            data["windows"] = [
                {"path": self.files[0], "hunks": [start, end], "part": part, "parts": parts}
            ]
        return data

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> ReviewGroup:
        window = None
        windows = data.get("windows") or []
        if windows:
            first = windows[0]
            start, end = first["hunks"]
            window = (int(start), int(end), int(first["part"]), int(first["parts"]))
        return cls(str(data["label"]), tuple(str(p) for p in data["files"]), window)

    def describe(self, number: int, total: int) -> str:
        """An activity line, such as "group 2 of 5: api/ (4 files)"."""
        count = len(self.files)
        size = f"{count} file" + ("" if count == 1 else "s")
        return f"group {number} of {total}: {self.label}" + ("" if self.window else f" ({size})")

    def pack_group(self, number: int, total: int) -> PackGroup:
        windows = {self.files[0]: self.window} if self.window is not None else {}
        return PackGroup(number, total, self.label, frozenset(self.files), windows)


@dataclass(frozen=True)
class FileSize:
    """Characters a file takes in a pack: its diff, and its surrounding code at the head."""

    diff: int
    context: int = 0

    @property
    def total(self) -> int:
        return self.diff + self.context


def diff_sizes(files: list[DiffFile]) -> dict[str, FileSize]:
    return {f.path: FileSize(len(render_file_diff(f))) for f in files}


def needs_grouping(files: list[DiffFile], budget: int) -> bool:
    """True when the diffs do not fit one pack: the single pack would leave files out."""
    return sum(len(render_file_diff(f)) for f in files) > budget


def measure(
    files: list[DiffFile], read_head_file: Callable[[str], bytes | None]
) -> dict[str, FileSize]:
    sizes: dict[str, FileSize] = {}
    for diff_file in files:
        context = 0
        if diff_file.status is not FileStatus.DELETED and diff_file.hunks:
            content = read_head_file(diff_file.path)
            rendered = render_surrounding(diff_file, content) if content is not None else None
            context = len(rendered) if rendered is not None else 0
        sizes[diff_file.path] = FileSize(len(render_file_diff(diff_file)), context)
    return sizes


# --- relations between files ----------------------------------------------------------------


def _stem(name: str) -> str:
    """The name before its first dot, lower case: foo.test.ts and foo.d.ts give foo."""
    body = name.lstrip(".")
    return body.split(".", 1)[0].lower() if body else name.lower()


def _normal_stem(name: str) -> str:
    """The stem without interface and implementation markers: IFoo.cs, FooImpl.java -> foo."""
    stem = _stem(name)
    if len(name) > 2 and name[0] == "I" and name[1].isupper():
        stem = stem[1:]
    for suffix in ("_impl", "impl"):
        if stem.endswith(suffix) and len(stem) > len(suffix):
            return stem.removesuffix(suffix)
    return stem


def subject_of(path: str) -> str | None:
    """The stem of the code a test file tests, or None when it is not a test file.

    test_x.py, x_test.go, x.test.ts, x.spec.ts and XTest.java test x; so does any file in a
    folder such as tests/ or __tests__/.
    """
    directory, name = posixpath.split(path)
    base = name.rsplit(".", 1)[0] if "." in name.lstrip(".") else name
    lower = base.lower()
    subject: str | None = None
    if lower.startswith("test_") and len(base) > len("test_"):
        subject = base[len("test_") :]
    elif suffix := next((x for x in _TEST_SUFFIXES if lower.endswith(x) and lower != x), None):
        subject = base[: -len(suffix)]
    elif base.endswith(("Test", "Tests")) and base[:1].isupper() and base not in ("Test", "Tests"):
        subject = base.removesuffix("s").removesuffix("Test")
    elif any(part.lower() in _TEST_DIRS for part in directory.split("/")):
        subject = name
    return _normal_stem(subject) if subject else None


def _locale_key(path: str) -> str | None:
    """Files of one set of translations share a key: their locale folder, or their name
    without the language code (messages_en.properties, messages_fr.properties)."""
    parts = path.split("/")
    for index, part in enumerate(parts[:-1]):
        if part.lower() in _LOCALE_DIRS:
            return "dir:" + "/".join(parts[: index + 1])
    directory, name = posixpath.split(path)
    base, dot, extension = name.rpartition(".")
    match = _LOCALE_SUFFIX.match(base) if dot else None
    if match is not None and match.group("code") in _LOCALE_CODES:
        return f"name:{directory}/{match.group('stem')}.{extension}"
    return None


def _shared_depth(a: str, b: str) -> int:
    depth = 0
    for left, right in zip(
        posixpath.dirname(a).split("/"), posixpath.dirname(b).split("/"), strict=False
    ):
        if left != right:
            break
        depth += 1
    return depth


def clusters(paths: list[str]) -> list[list[str]]:
    """Related files, in clusters that should not be split: by union of the rules above."""
    parent = {p: p for p in paths}

    def find(path: str) -> str:
        while parent[path] != path:
            parent[path] = parent[parent[path]]
            path = parent[path]
        return path

    def union(a: str, b: str) -> None:
        root_a, root_b = find(a), find(b)
        if root_a != root_b:
            parent[max(root_a, root_b)] = min(root_a, root_b)

    by_key: dict[str, str] = {}
    sources: dict[str, list[str]] = {}
    for path in paths:
        directory, name = posixpath.split(path)
        subject = subject_of(path)
        keys = [f"locale:{key}"] if (key := _locale_key(path)) else []
        if subject is None:
            keys.append(f"stem:{directory}/{_normal_stem(name)}")
            sources.setdefault(_normal_stem(name), []).append(path)
        for key in keys:
            if key in by_key:
                union(by_key[key], path)
            else:
                by_key[key] = path
    for path in paths:
        subject = subject_of(path)
        candidates = sources.get(subject or "", [])
        if subject is not None and candidates:
            # The source nearest the test: the most shared folders, then the first by path.
            best = min(candidates, key=lambda c: (-_shared_depth(c, path), c))
            union(best, path)
    grouped: dict[str, list[str]] = {}
    for path in paths:
        grouped.setdefault(find(path), []).append(path)
    return [
        sorted(members, key=lambda p: (subject_of(p) is not None, p))
        for members in grouped.values()
    ]


# --- packing --------------------------------------------------------------------------------


def _home(members: list[str]) -> str:
    """Where a cluster lives: the folder of its first non-test file."""
    return posixpath.dirname(next((p for p in members if subject_of(p) is None), members[0]))


def _top(directory: str) -> str:
    return directory.split("/", 1)[0]


def label_for(paths: list[str]) -> str:
    """A group's name from its files: one file's path, the folder they share, else their
    folders (and top-level files) in order, such as "shop/, tests/"."""
    if len(paths) == 1:
        return paths[0]
    shared = posixpath.commonpath(paths)
    if shared in paths:
        shared = posixpath.dirname(shared)
    if shared:
        return f"{shared}/"
    places = list(dict.fromkeys(f"{d}/" if (d := posixpath.dirname(p)) else p for p in paths))
    more = len(places) - _LABEL_PLACES
    return ", ".join(places[:_LABEL_PLACES]) + (f" and {more} more" if more > 0 else "")


@dataclass
class _Draft:
    paths: list[str]
    size: int
    tops: set[str]

    def fits(self, other: _Draft, budget: int) -> bool:
        return (
            self.size + other.size <= budget
            and len(self.paths) + len(other.paths) <= MAX_FILES_PER_GROUP
        )

    def absorb(self, other: _Draft) -> None:
        self.paths += other.paths
        self.size += other.size
        self.tops |= other.tops


def chunk(paths: list[str], sizes: dict[str, FileSize], budget: int) -> list[list[str]]:
    """Paths in order, cut into runs within the budget and the file limit."""
    runs: list[list[str]] = []
    used = 0
    for path in paths:
        size = sizes[path].total
        if runs and len(runs[-1]) < MAX_FILES_PER_GROUP and used + size <= budget:
            runs[-1].append(path)
            used += size
        else:
            runs.append([path])
            used = size
    return runs


def _merge_adjacent(
    drafts: list[_Draft], budget: int, same: Callable[[_Draft, _Draft], bool]
) -> list[_Draft]:
    merged: list[_Draft] = []
    for draft in drafts:
        if merged and same(merged[-1], draft) and merged[-1].fits(draft, budget):
            merged[-1].absorb(draft)
        else:
            merged.append(draft)
    return merged


def pack(paths: list[str], sizes: dict[str, FileSize], budget: int) -> tuple[list[list[str]], bool]:
    """Whole files packed into groups: related clusters first, then by folder. Also whether a
    group had to mix files from unrelated top-level folders."""
    drafts: list[_Draft] = []
    ordered = sorted(clusters(paths), key=lambda members: (_home(members), members[0]))
    for members in ordered:
        top = _top(_home(members))
        for run in chunk(members, sizes, budget):
            drafts.append(_Draft(list(run), sum(sizes[p].total for p in run), {top}))
    by_home = _merge_adjacent(drafts, budget, lambda a, b: _home(a.paths) == _home(b.paths))
    by_top = _merge_adjacent(by_home, budget, lambda a, b: a.tops == b.tops)
    final = _merge_adjacent(by_top, budget, lambda _a, _b: True)
    return [d.paths for d in final], any(len(d.tops) > 1 for d in final)


def windows(diff_file: DiffFile, budget: int) -> list[ReviewGroup]:
    """A file whose diff is over the budget, split by hunks into windows within it."""
    spans: list[list[int]] = []
    used = 0
    for index, hunk in enumerate(diff_file.hunks):
        size = len(render_file_diff(replace(diff_file, hunks=[hunk])))
        if spans and used + size <= budget:
            spans[-1][1] = index + 1
            used += size
        else:
            spans.append([index, index + 1])
            used = size
    if len(spans) <= 1:
        return [ReviewGroup(diff_file.path, (diff_file.path,))]
    parts = len(spans)
    return [
        ReviewGroup(
            f"{diff_file.path} (part {number} of {parts})",
            (diff_file.path,),
            (start, end, number, parts),
        )
        for number, (start, end) in enumerate(spans, start=1)
    ]


def rule_groups(
    files: list[DiffFile], sizes: dict[str, FileSize], budget: int
) -> tuple[list[ReviewGroup], bool]:
    """The deterministic grouping, and whether it is poor: a group mixes unrelated folders."""
    whole = [f.path for f in files if sizes[f.path].diff <= budget]
    runs, mixed = pack(whole, sizes, budget)
    groups = [ReviewGroup(label_for(run), tuple(run)) for run in runs]
    for diff_file in files:
        if sizes[diff_file.path].diff > budget:
            groups += windows(diff_file, budget)
    return groups, mixed


# --- the model's grouping -------------------------------------------------------------------


def file_listing(files: list[DiffFile]) -> str:
    return "\n".join(
        f"[{index}] {f.path} ({f.status.value}, +{f.additions} -{f.deletions})"
        for index, f in enumerate(files)
    )


def _clean_label(text: object, paths: list[str]) -> str:
    label = " ".join(str(text or "").split())[:_LABEL_MAX]
    return label or label_for(paths)


def parse_model_groups(
    data: object, paths: list[str], sizes: dict[str, FileSize], budget: int
) -> list[ReviewGroup] | None:
    """The model's groups, checked: unknown indexes ignored, a file in two groups kept in the
    first, files it left out each in a group of their own, and groups over ten files or over
    the budget cut into runs. None when the answer has no list of groups at all."""
    items = data.get("file_groups") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return None
    seen: set[int] = set()
    groups: list[ReviewGroup] = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("files"), list):
            continue
        members: list[str] = []
        for index in item["files"]:
            if isinstance(index, bool) or not isinstance(index, int):
                continue
            if 0 <= index < len(paths) and index not in seen:
                seen.add(index)
                members.append(paths[index])
        if not members:
            continue
        label = _clean_label(item.get("label"), members)
        runs = chunk(members, sizes, budget)
        groups += [
            ReviewGroup(label if len(runs) == 1 else f"{label} ({n} of {len(runs)})", tuple(run))
            for n, run in enumerate(runs, start=1)
        ]
    groups += [ReviewGroup(path, (path,)) for i, path in enumerate(paths) if i not in seen]
    return groups


def ask_model(
    services: Services,
    run_id: int,
    files: list[DiffFile],
    sizes: dict[str, FileSize],
    budget: int,
) -> tuple[list[ReviewGroup] | None, str, int | None]:
    """One small-model call; the groups, or None with the reason they could not be used."""
    request = LlmRequest(
        purpose="grouping",
        model=services.model("small"),
        system=[SystemBlock(GROUPER)],
        user="Group these changed files:\n\n" + file_listing(files),
        schema=GROUPING_SCHEMA,
        max_tokens=8000,
        effort="low",
        run_id=run_id,
    )
    try:
        result = services.llm.complete_json(request)
    except LlmError as exc:
        return None, f"the grouping call failed ({exc}); grouped by rules", None
    if result.refused or result.data is None:
        return None, "the model declined to group the files; grouped by rules", result.call_id
    groups = parse_model_groups(result.data, [f.path for f in files], sizes, budget)
    if groups is None:
        return None, "the grouping answer was not usable; grouped by rules", result.call_id
    return groups, "grouped by the model", result.call_id


# --- the run's groups -----------------------------------------------------------------------


@dataclass(frozen=True)
class Grouping:
    groups: list[ReviewGroup]
    method: str  # "rules" or "model"
    reason: str
    call_id: int | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "reason": self.reason,
            "count": len(self.groups),
            "call_id": self.call_id,
        }


def _under_review(view: SnapshotView, review_only: frozenset[str] | None) -> list[DiffFile]:
    return [
        f
        for f in view.files
        if skip_reason(f) is None and (review_only is None or f.path in review_only)
    ]


def decide(
    services: Services,
    run_id: int | None,
    view: SnapshotView,
    review_only: frozenset[str] | None,
    *,
    use_model: bool,
) -> Grouping | None:
    """How to group the files under review, or None when they fit one pack."""
    budget = services.settings.max_context_chars
    files = _under_review(view, review_only)
    if not needs_grouping(files, budget):
        return None
    mirror = local_mirror(services, view)
    sizes = measure(files, lambda path: mirror.read_file(view.head_sha, path))
    groups, mixed = rule_groups(files, sizes, budget)
    whole = [f for f in files if sizes[f.path].diff <= budget]
    if not (use_model and mixed and len(files) > MODEL_MIN_FILES and run_id is not None):
        return Grouping(groups, "rules", "grouped by related files and folders")
    if over_cap(services, run_id):
        return Grouping(groups, "rules", f"grouped by rules: {OVER_CAP}")
    asked, reason, call_id = ask_model(services, run_id, whole, sizes, budget)
    if asked is None:
        return Grouping(groups, "rules", reason, call_id)
    return Grouping(asked + over_budget(groups, sizes, budget), "model", reason, call_id)


def over_budget(
    groups: list[ReviewGroup], sizes: dict[str, FileSize], budget: int
) -> list[ReviewGroup]:
    """The rules' groups of files whose diff is over the budget, which the model is not shown:
    their windows, or the file as a group of its own when it has a single hunk (no window),
    so none is left out."""
    return [g for g in groups if any(sizes[path].diff > budget for path in g.files)]


def stored_groups(config: dict[str, Any], key: str = GROUPS_KEY) -> list[ReviewGroup] | None:
    """The groups a run stored under `key`: [] when it fits one pack, None when not decided."""
    stored = config.get(key)
    if not isinstance(stored, list):
        return None
    return [ReviewGroup.from_json(g) for g in stored if isinstance(g, dict)]


def ensure_groups(
    services: Services,
    run_id: int,
    view: SnapshotView,
    review_only: frozenset[str] | None,
    *,
    key: str = GROUPS_KEY,
) -> list[ReviewGroup]:
    """The run's groups under `key`, decided once and stored; [] when one pack holds it all.

    Only the run's own groups (GROUPS_KEY) may ask the model. The whole-PR groups of a
    re-analysis are for the few agents that review everything again, so rules decide them.
    """
    with session_scope(services.sessions) as session:
        run = session.get(AnalysisRun, run_id)
        stored = stored_groups(run.config, key) if run is not None else None
    if stored is not None:
        return stored
    grouping = decide(services, run_id, view, review_only, use_model=key == GROUPS_KEY)
    groups = grouping.groups if grouping is not None else []
    with session_scope(services.sessions) as session:
        run = session.get(AnalysisRun, run_id)
        if run is not None:
            update: dict[str, Any] = {key: [g.to_json() for g in groups]}
            if key == GROUPS_KEY and grouping is not None:
                update[GROUPING_KEY] = grouping.to_json()
            run.config = {**run.config, **update}
    return groups


def estimate_groups(
    services: Services, view: SnapshotView, review_only: frozenset[str] | None
) -> tuple[list[int], bool]:
    """For the estimate: the size of each group's pack by the rules ([] when one pack holds
    the files), and whether grouping them would ask the model."""
    budget = services.settings.max_context_chars
    files = _under_review(view, review_only)
    if not needs_grouping(files, budget):
        return [], False
    mirror = local_mirror(services, view)
    sizes = measure(files, lambda path: mirror.read_file(view.head_sha, path))
    groups, mixed = rule_groups(files, sizes, budget)
    total = len(groups)
    chars = [
        len(context_pack_for(services, view, review_only, group.pack_group(n, total)).text)
        for n, group in enumerate(groups, start=1)
    ]
    return chars, mixed and len(files) > MODEL_MIN_FILES
