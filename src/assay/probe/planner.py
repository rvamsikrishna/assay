"""The model's part in probing (PLAN.md section 6, "Inputs" and "Outside services").

Two jobs. `suggest` reads a function, its file and its callers (in this repository and in the
other repositories chat may read) and proposes stubs for its outside boundaries and cases worth
trying, each with what should happen. `interpret` turns words you typed ("pass 1 and 2") into
arguments, kept as a probe you review before anything runs: nothing runs from free text.

The model gives argument values as JSON text, which is parsed and checked here; a case that
does not parse is dropped rather than guessed at.
"""

from __future__ import annotations

import json
from typing import Any, Final

from sqlalchemy.orm import Session

from assay.analysis.secret_scan import mask_secrets
from assay.chat.tools import Resolver
from assay.db.engine import session_scope
from assay.db.models import Job, ProbeTarget
from assay.git.mirror import MirrorError
from assay.git.runner import GitError
from assay.github.rest import GitHubError
from assay.groups import chat_scope
from assay.llm.gateway import LlmError, LlmRequest, SystemBlock
from assay.pipeline.common import (
    PipelineError,
    SnapshotView,
    load_snapshot_view,
    local_mirror,
    review_snapshot,
)
from assay.probe.service import ProbeError, new_probe, set_default_stubs
from assay.review.anchor import split_lines
from assay.secrets import SecretError
from assay.services import Services

PROBE_SUGGEST_JOB: Final = "probe_suggest"
PROBE_INTERPRET_JOB: Final = "probe_interpret"
MAX_CASES: Final = 8
MAX_SOURCE_LINES: Final = 400
MAX_HEAD_LINES: Final = 80
MAX_OTHER_CALLERS: Final = 20

_STRING = {"type": "string"}
_CASE_FIELDS: dict[str, Any] = {
    "label": _STRING,
    "args_json": _STRING,
    "kwargs_json": _STRING,
    "receiver_expr": _STRING,
    "expect_kind": {"type": "string", "enum": ["any", "returns", "raises"]},
    "expect_value_json": _STRING,
    "expect_type": _STRING,
}


def _strict(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


SUGGEST_SCHEMA: Final = _strict(
    {
        "notes": _STRING,
        "boundaries": {
            "type": "array",
            "items": _strict(
                {
                    "target": _STRING,
                    "what": _STRING,
                    "behaviour": {"type": "string", "enum": ["return", "raise", "fake"]},
                    "value_json": _STRING,
                }
            ),
        },
        "cases": {"type": "array", "items": _strict({**_CASE_FIELDS, "why": _STRING})},
    }
)

INTERPRET_SCHEMA: Final = _strict(
    {"understood": {"type": "boolean"}, "problem": _STRING, **_CASE_FIELDS}
)

_STUB_RULES: Final = {
    "python": """\
Stub targets in Python:
- A dotted name where the probed code looks the name up: if app/billing.py does \
`from app.notify import send`, stub `app.billing.send`, not `app.notify.send`. A module \
attribute used as `notify.send(...)` after `from app import notify` is `app.billing.notify.send`.
- A bare name defined or imported in the probed function's own module: `send`.
- A whole package, faked: `firebase_admin` (every attribute and call is recorded and returns \
another fake). Use this for SDKs, and for any package that may not be installed.
- Something inside a package: `firebase_admin.messaging.send`.
Values are JSON. Argument values may also be {"$expr": "Python expression"}, evaluated in the \
probed module's namespace, for values JSON cannot express: \
{"$expr": "__import__('datetime').date(2024, 1, 31)"} or {"$expr": "Order(id=1, total=0)"}.
For a method (Class.method), receiver_expr builds the instance: "Orders(scale=2)"; leave it \
empty to call the class with no arguments.""",
    "typescript": """\
Stub targets in TypeScript and JavaScript:
- An export of a repository file: `src/notify.ts#sendNotification` (path from the repository \
root, then # and the export name). Calls inside that same file are not affected.
- A whole package, faked: `firebase-admin` (every property and call is recorded and returns \
another fake).
- An export of a package: `firebase-admin#messaging`.
Values are JSON. Argument values may also be {"$expr": "JavaScript expression"}, evaluated \
with the module's exports in scope: {"$expr": "new Date('2024-01-31')"}. Named arguments \
(kwargs) are passed as one last object argument; prefer positional arguments.
For a method (Class.method), receiver_expr builds the instance: "new Orders(2)"; leave it \
empty to construct the class with no arguments.""",
}

SUGGEST: Final = """\
You help a code reviewer probe one function from a pull request: call it in a sandbox with \
chosen arguments and see what it does. The sandbox has no network and no secrets.

1. boundaries: list what the function reaches outside itself that cannot work in the sandbox \
or should not really run: notification senders, SDK clients (Firebase, Stripe, AWS...), HTTP \
calls, database sessions, message queues, the clock if the result depends on it. Propose a stub \
for each: behaviour "return" with value_json (a realistic JSON value the code can use), "raise" \
with value_json {"type": "ErrorName", "message": "..."}, or "fake" (value_json ""). Prefer \
faking whole SDK packages. Leave pure helpers in the repository alone: they should really run.
2. cases: up to 8 calls worth trying, most revealing first: the normal path, then edge cases \
the code may not handle (empty or missing values, zero, boundaries, wrong types the callers \
could pass, the error path of each stub). Use the callers to pick realistic arguments. For \
each, say what should happen if the code is correct: expect_kind "returns" with \
expect_value_json, "raises" with expect_type (the error's class name), or "any" when you \
cannot tell. Do not expect the buggy behaviour; expect the correct one, so a failing case \
shows a problem. why: one short sentence.
3. notes: one or two sentences on what the function depends on.

args_json is a JSON array, kwargs_json a JSON object ("{}" when none), expect_value_json a \
JSON value ("" unless expect_kind is "returns"). Leave unused fields as empty strings.
"""

INTERPRET: Final = """\
A code reviewer describes, in their own words, a call to one function. Turn it into the call: \
args_json (a JSON array), kwargs_json (a JSON object, "{}" when none), receiver_expr (for a \
method, an expression building the instance; else empty) and, if they say what should happen, \
expect_kind with expect_value_json or expect_type (else expect_kind "any"). label: a few words \
naming the case. If the words do not describe a call to this function, set understood to false \
and say why in problem; otherwise problem is empty. Do not invent arguments they did not ask \
for, beyond defaults the function needs.
"""


# The function and what calls it.


def _numbered(lines: list[str], start: int, end: int) -> str:
    return "\n".join(f"{n:>5} | {lines[n - 1]}" for n in range(start, end + 1))


def function_source(
    services: Services, view: SnapshotView, target: ProbeTarget
) -> tuple[str, dict[str, Any]]:
    """The function's file header and body as numbered lines, and what the adapter says of it."""
    mirror = local_mirror(services, view)
    content = mirror.read_file(view.head_sha, target.path)
    adapter = services.probing.adapters.get(target.language)
    if content is None or adapter is None:
        raise ProbeError(f"{target.path} cannot be read at the head commit.")
    text = content.decode("utf-8", errors="replace")
    lines = split_lines(content)
    info = next(
        (f for f in adapter.functions(target.path, text) if f.qualname == target.qualname),
        None,
    )
    if info is None:
        raise ProbeError(f"{target.qualname} is no longer in {target.path}.")
    head_end = min(len(lines), MAX_HEAD_LINES, info.line - 1)
    body_end = min(info.end_line, info.line + MAX_SOURCE_LINES - 1)
    parts = []
    if head_end >= 1:
        parts.append(f"The top of {target.path}:\n```\n{_numbered(lines, 1, head_end)}\n```")
    parts.append(
        f"The function ({target.qualname}):\n```\n{_numbered(lines, info.line, body_end)}\n```"
    )
    return "\n\n".join(parts), info.to_json()


def _other_callers(resolvers: dict[str, Resolver], name: str) -> list[dict[str, Any]]:
    """Where other readable repositories use the name. Fetching may fail; that is not fatal."""
    found: list[dict[str, Any]] = []
    for repo, resolve in sorted(resolvers.items()):
        try:
            target = resolve()
            hits, _ = target.mirror.grep(target.head_sha, name, regex=False, limit=10)
        except (MirrorError, GitError, GitHubError, SecretError, ValueError):
            continue
        for hit in hits:
            if len(found) < MAX_OTHER_CALLERS:
                found.append(
                    {
                        "repo": repo,
                        "path": hit.path,
                        "line": hit.line,
                        "text": hit.text.strip()[:200],
                    }
                )
    return found


def _callers_text(view: SnapshotView, name: str, others: list[dict[str, Any]]) -> str:
    lines = []
    for entry in view.call_sites:
        if entry.get("symbol") == name:
            lines += [f"- {h['path']}:{h['line']}: {h['text']}" for h in entry.get("hits", [])]
    lines += [f"- {o['repo']}: {o['path']}:{o['line']}: {o['text']}" for o in others]
    if not lines:
        return "No callers were found outside the diff."
    return "Callers outside the diff:\n" + "\n".join(lines)


# Parsing what the model wrote.


def _json(text: str, default: Any) -> Any:  # noqa: ANN401 - JSON
    text = (text or "").strip()
    if not text:
        return default
    return json.loads(text)


def case_fields(raw: dict[str, Any]) -> dict[str, Any]:
    """A probe's fields from a case the model wrote. Raises ValueError when it does not parse."""
    args = _json(str(raw.get("args_json", "")), [])
    kwargs = _json(str(raw.get("kwargs_json", "")), {})
    if not isinstance(args, list) or not isinstance(kwargs, dict):
        raise TypeError("args must be a list and kwargs an object")
    kind = raw.get("expect_kind") if raw.get("expect_kind") in ("returns", "raises") else "any"
    expect: dict[str, Any] = {"kind": kind}
    if kind == "returns":
        expect["value"] = _json(str(raw.get("expect_value_json", "")), None)
    elif kind == "raises":
        expect["type"] = str(raw.get("expect_type") or "").strip() or "Exception"
    receiver = str(raw.get("receiver_expr") or "").strip()
    return {
        "label": str(raw.get("label") or "").strip(),
        "args": args,
        "kwargs": kwargs,
        "receiver": {"$expr": receiver} if receiver else None,
        "expect": expect,
    }


def stub_fields(raw: dict[str, Any]) -> dict[str, Any] | None:
    target = str(raw.get("target") or "").strip()
    if not target:
        return None
    behaviour = raw.get("behaviour") if raw.get("behaviour") in ("return", "raise") else "fake"
    try:
        value = _json(str(raw.get("value_json", "")), None) if behaviour != "fake" else None
    except ValueError:
        return None
    return {"target": target, "behaviour": behaviour, "value": value}


# Jobs.


def queue_suggest(session: Session, target: ProbeTarget) -> None:
    if target.suggest_state == "working":
        raise ProbeError("Suggestions are already being made.")
    target.suggest_state = "working"
    target.suggest_error = None
    session.add(Job(type=PROBE_SUGGEST_JOB, payload={"target_id": target.id}))
    session.flush()


def queue_interpret(session: Session, target: ProbeTarget, text: str) -> None:
    words = text.strip()
    if not words:
        raise ProbeError("Say what to call it with.")
    session.add(
        Job(type=PROBE_INTERPRET_JOB, payload={"target_id": target.id, "text": words[:2000]})
    )
    session.flush()


def _context(services: Services, target_id: int) -> tuple[SnapshotView, ProbeTarget, Any]:
    with services.sessions() as session:
        target = session.get(ProbeTarget, target_id)
        if target is None:
            raise PipelineError(f"probe target {target_id} not found")
        snapshot = review_snapshot(session, target.pr_id)
        if snapshot is None:
            raise PipelineError("the PR has no snapshot")
        view = load_snapshot_view(session, snapshot.id)
        scope = chat_scope(session, services, target.pr_id)
        session.expunge(target)
    return view, target, scope


def _system(
    view: SnapshotView, target: ProbeTarget, source: str, callers: str
) -> list[SystemBlock]:
    rules = _STUB_RULES.get(target.language, _STUB_RULES["python"])
    return [
        SystemBlock(
            f"Repository: {view.full_name}. Pull request: {view.title}\n\n{source}\n\n{callers}"
        ),
        SystemBlock(rules),
    ]


def _fail_suggest(services: Services, target_id: int, message: str) -> None:
    with session_scope(services.sessions) as session:
        target = session.get(ProbeTarget, target_id)
        if target is not None:
            target.suggest_state = "failed"
            target.suggest_error = message
    services.events.bump()


def suggest(services: Services, target_id: int) -> None:
    """The probe_suggest job: stubs for the boundaries, and cases kept as suggested probes."""
    try:
        view, target, scope = _context(services, target_id)
        source, info = function_source(services, view, target)
    except ProbeError as exc:
        _fail_suggest(services, target_id, str(exc))
        return
    others = _other_callers(scope.others, str(info["name"]))
    request = LlmRequest(
        purpose="probe_suggest",
        model=services.model("specialist", view.repo_id),
        system=_system(view, target, source, _callers_text(view, str(info["name"]), others)),
        user=SUGGEST + f"\nThe function: {target.qualname} in {target.path}.",
        schema=SUGGEST_SCHEMA,
        max_tokens=8000,
        effort="medium",
    )
    try:
        result = services.llm.complete_json(request)
    except LlmError as exc:
        _fail_suggest(services, target_id, str(exc))
        return
    if result.refused or result.data is None:
        _fail_suggest(services, target_id, "The model declined to suggest cases.")
        return
    data = result.data
    stubs = [s for s in (stub_fields(b) for b in data.get("boundaries", [])) if s is not None]
    with session_scope(services.sessions) as session:
        stored = session.get(ProbeTarget, target_id)
        if stored is None:
            return
        try:
            set_default_stubs(stored, stubs)
        except ProbeError:
            set_default_stubs(stored, [])
        stored.notes = mask_secrets(str(data.get("notes") or ""))[:2000]
        stored.callers = others
        # Suggestions not yet run are replaced; ones you ran or changed are yours now.
        for probe in list(stored.probes):
            if probe.origin == "suggested" and not probe.runs:
                session.delete(probe)
        session.flush()
        for raw in data.get("cases", [])[:MAX_CASES]:
            try:
                fields = case_fields(raw)
                fields["note"] = mask_secrets(str(raw.get("why") or ""))
                new_probe(session, stored, fields, origin="suggested")
            except (TypeError, ValueError, ProbeError):
                continue
        stored.suggest_state = "done"
        stored.suggest_error = None
    services.events.bump()


def interpret(services: Services, target_id: int, text: str) -> None:
    """The probe_interpret job: your words as a probe, not yet run."""
    try:
        view, target, _scope = _context(services, target_id)
        source, _info = function_source(services, view, target)
    except ProbeError as exc:
        _interpret_failed(services, target_id, text, str(exc))
        return
    request = LlmRequest(
        purpose="probe_interpret",
        model=services.model("specialist", view.repo_id),
        system=_system(view, target, source, ""),
        user=INTERPRET + f"\nThe function: {target.qualname}. The reviewer wrote:\n{text}",
        schema=INTERPRET_SCHEMA,
        max_tokens=2000,
        effort="low",
    )
    try:
        result = services.llm.complete_json(request)
    except LlmError as exc:
        _interpret_failed(services, target_id, text, str(exc))
        return
    data = result.data
    if result.refused or data is None:
        _interpret_failed(services, target_id, text, "The model declined.")
        return
    if not data.get("understood", False):
        problem = str(data.get("problem") or "").strip() or "That is not a call to this function."
        _interpret_failed(services, target_id, text, problem)
        return
    try:
        fields = case_fields(data)
    except (TypeError, ValueError):
        _interpret_failed(services, target_id, text, "The arguments could not be read.")
        return
    with session_scope(services.sessions) as session:
        stored = session.get(ProbeTarget, target_id)
        if stored is not None:
            fields["label"] = fields["label"] or text[:80]
            fields["note"] = text
            try:
                new_probe(session, stored, fields, origin="typed")
                stored.typed_error = None
            except ProbeError as exc:
                stored.typed_error = f"“{text[:80]}”: {exc}"
    services.events.bump()


def _interpret_failed(services: Services, target_id: int, text: str, message: str) -> None:
    """Shown where the typed words were, so you can rephrase."""
    with session_scope(services.sessions) as session:
        target = session.get(ProbeTarget, target_id)
        if target is not None:
            target.typed_error = f"“{text[:80]}”: {message}"
    services.events.bump()
