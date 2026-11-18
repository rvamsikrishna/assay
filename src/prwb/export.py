"""A PR's assessment and review as one Markdown document, for hand-offs.

Built from the same read models the UI shows (`web.views.pr_detail`), so the export never says
something the screen does not. Text from the PR and the model is copied as written; code is put
in fences longer than any backtick run inside it, so it cannot close its own block.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime
from typing import Any

VERDICT_LABEL = {
    "needs_changes": "Needs changes",
    "careful_look": "Needs a careful look",
    "safe": "Safe to approve",
}
HEADING_STATE_LABEL = {
    "findings": "Findings",
    "clean": "Checked, nothing found",
    "not_checked": "Not checked",
    "partial": "Partly checked",
}
DRAFT_STATE_LABEL = {
    "selected": "to post",
    "draft": "not selected",
    "posted": "posted",
    "outdated": "outdated",
}
SEVERITY_ORDER = ["critical", "high", "medium", "low", "nit"]
# Shown as unresolved; dismissed and outdated findings are listed briefly after them.
OPEN_STATES = {"open", "converted"}


def fence(code: str, language: str = "") -> str:
    """A fenced block that `code` cannot end early."""
    longest = max((len(run) for run in re.findall(r"`+", code)), default=0)
    ticks = "`" * max(3, longest + 1)
    return f"{ticks}{language}\n{code.rstrip(chr(10))}\n{ticks}"


def one_line(text: str | None) -> str:
    """Text safe for a heading, list item or table cell."""
    return " ".join((text or "").split()).replace("|", "\\|")


def location(path: str | None, start: int | None, end: int | None, side: str | None = None) -> str:
    if not path:
        return "whole PR"
    if end is None:
        return f"`{path}`"
    lines = f"{start}-{end}" if start is not None and start != end else str(end)
    old = " (old code)" if side == "LEFT" else ""
    return f"`{path}:{lines}`{old}"


def _quote(text: str) -> str:
    return "\n".join(f"> {line}" if line else ">" for line in text.strip().splitlines())


def _header(detail: dict[str, Any], exported_at: datetime) -> list[str]:
    pr = detail["pr"]
    out = [f"# {one_line(pr['title']) or '(untitled)'}", ""]
    facts = [f"[{pr['repo']}#{pr['number']}]({pr['url']})"]
    if pr.get("author"):
        facts.append(f"by {pr['author']}")
    if pr.get("head_ref"):
        facts.append(f"`{pr['head_ref']}` → `{pr['base_ref']}`")
    files = pr["changed_files"]
    plural = "" if files == 1 else "s"
    facts.append(f"+{pr['additions']} -{pr['deletions']} in {files} file{plural}")
    out.append(" · ".join(facts))
    snapshot = detail.get("snapshot")
    reviewed = f"commit `{snapshot['head_sha'][:12]}`" if snapshot else "no analysed commit"
    out += ["", f"Reviewed at {reviewed}, exported {exported_at:%Y-%m-%d %H:%M} UTC.", ""]
    return out


def _verdict(detail: dict[str, Any]) -> list[str]:
    run = detail.get("done_run")
    out = ["## Verdict", ""]
    if not run or not run.get("verdict"):
        return [*out, "Not assessed yet.", ""]
    line = f"**{VERDICT_LABEL.get(run['verdict'], run['verdict'])}**"
    risk = detail["pr"].get("risk_score")
    if risk is not None:
        line += f" · risk {risk}/100"
    out.append(line)
    if run.get("verdict_reason"):
        out += ["", run["verdict_reason"].strip()]
    if detail.get("risk"):
        out += ["", "Risk comes from:"]
        out += [f"- {one_line(part['reason'])} (+{part['points']})" for part in detail["risk"]]
    return [*out, ""]


def _explanation(detail: dict[str, Any]) -> list[str]:
    run = detail.get("done_run") or {}
    explanation = detail.get("explanation") or {}
    out: list[str] = []
    if run.get("summary"):
        out += ["## Summary", "", run["summary"].strip(), ""]
    if explanation.get("why"):
        out += ["### Why", "", explanation["why"].strip(), ""]
    if explanation.get("how"):
        out += ["### How", "", explanation["how"].strip(), ""]
    walkthrough = explanation.get("walkthrough") or []
    reviewed = [step for step in walkthrough if not step.get("skipped")]
    skipped = [step for step in walkthrough if step.get("skipped")]
    if reviewed:
        out += ["### Reading order", ""]
        for index, step in enumerate(reviewed, start=1):
            summary = one_line(step.get("summary"))
            out.append(f"{index}. `{step['path']}`" + (f": {summary}" if summary else ""))
        out.append("")
    if skipped:
        out += ["Not reviewed:", ""]
        out += [f"- `{step['path']}` ({one_line(step['skipped'])})" for step in skipped]
        out.append("")
    return out


def _coverage(detail: dict[str, Any]) -> list[str]:
    headings = detail.get("headings") or []
    if not detail.get("done_run") or not headings:
        return []
    out = ["## What was checked", "", "| Area | Result | Note |", "| --- | --- | --- |"]
    for heading in headings:
        state = HEADING_STATE_LABEL.get(heading["state"], heading["state"])
        if heading["finding_count"]:
            state += f" ({heading['finding_count']})"
        note = heading["reason"] if heading["state"] in {"not_checked", "partial"} else ""
        out.append(f"| {one_line(heading['label'])} | {state} | {one_line(note)} |")
    return [*out, ""]


def _finding(index: int, finding: dict[str, Any], labels: dict[str, str]) -> list[str]:
    where = location(
        finding.get("path"), finding.get("start_line"), finding.get("end_line"), finding.get("side")
    )
    facts = [
        where,
        labels.get(finding["category"], finding["category"]),
        f"{finding['confidence']} confidence",
    ]
    if finding["anchor_status"] == "unanchored":
        facts.append("could not be matched to the code")
    out = [f"### {index}. [{finding['severity']}] {one_line(finding['title'])}", ""]
    out += [" · ".join(facts), ""]
    if finding.get("why_it_matters"):
        out += [finding["why_it_matters"].strip(), ""]
    if finding.get("detail"):
        out += [finding["detail"].strip(), ""]
    for quote in finding.get("evidence") or []:
        where = location(quote.get("path"), quote.get("start_line"), quote.get("end_line"))
        out += [f"Evidence at {where}:", "", fence(quote.get("quote", "")), ""]
    if finding.get("assumptions"):
        out += ["Assumes:", ""]
        out += [f"- {one_line(item)}" for item in finding["assumptions"]]
        out.append("")
    fix = finding.get("suggested_fix")
    if fix and fix.get("code"):
        lines = location(finding.get("path"), fix.get("start_line"), fix.get("end_line"))
        out += [f"Suggested replacement for {lines}:", "", fence(fix["code"]), ""]
    return out


def _findings(detail: dict[str, Any]) -> list[str]:
    if not detail.get("done_run"):
        return []
    labels = {h["slug"]: h["label"] for h in detail.get("headings") or []}
    findings = detail.get("findings") or []
    active = sorted(
        (f for f in findings if f["state"] in OPEN_STATES),
        key=lambda f: SEVERITY_ORDER.index(f["severity"]),
    )
    closed = [f for f in findings if f["state"] not in OPEN_STATES]
    out = [f"## Findings ({len(active)})", ""]
    if not active:
        out += ["None open.", ""]
    for index, finding in enumerate(active, start=1):
        out += _finding(index, finding, labels)
    if closed:
        out += ["Set aside:", ""]
        out += [
            f"- [{f['severity']}] {one_line(f['title'])} ({f['state']})"
            for f in sorted(closed, key=lambda f: SEVERITY_ORDER.index(f["severity"]))
        ]
        out.append("")
    return out


def _review(detail: dict[str, Any]) -> list[str]:
    body = (detail["pr"].get("review_body") or "").strip()
    drafts = detail.get("drafts") or []
    if not body and not drafts:
        return []
    out = ["## My review", ""]
    if body:
        out += [_quote(body), ""]
    for draft in drafts:
        where = location(
            draft.get("path"), draft.get("start_line"), draft.get("end_line"), draft.get("side")
        )
        state = DRAFT_STATE_LABEL.get(draft["state"], draft["state"])
        mine = ", my own" if draft["origin"] == "manual" else ""
        out += [f"**{where}** ({state}{mine})", "", draft["body"].strip(), ""]
        if draft.get("suggestion_code"):
            out += [fence(draft["suggestion_code"], "suggestion"), ""]
    return out


def _posted(detail: dict[str, Any]) -> list[str]:
    posted = detail.get("posted_reviews") or []
    if not posted:
        return []
    out = ["## Posted to GitHub", ""]
    for review in posted:
        when = (review.get("posted_at") or "")[:16].replace("T", " ")
        comments = review["comment_count"]
        out.append(
            f"- [{review['event'].replace('_', ' ').lower()}]({review['html_url']}) on {when}, "
            f"{comments} comment{'' if comments == 1 else 's'}, at `{review['head_sha'][:12]}`"
        )
    return [*out, ""]


def _linked(linked: Iterable[dict[str, Any]]) -> list[str]:
    others = [pr for pr in linked if not pr.get("is_current")]
    if not others:
        return []
    out = ["## Linked pull requests", ""]
    for pr in others:
        verdict = VERDICT_LABEL.get(pr.get("verdict") or "", "not assessed")
        out.append(
            f"- [{pr['repo']}#{pr['number']}]({pr['url']}) {one_line(pr['title'])} ({verdict})"
        )
    return [*out, ""]


def pr_markdown(
    detail: dict[str, Any], linked: Iterable[dict[str, Any]], exported_at: datetime
) -> str:
    """The whole document. `detail` is `pr_detail`; `linked` the PR's group members."""
    sections = [
        _header(detail, exported_at),
        _verdict(detail),
        _linked(linked),
        _explanation(detail),
        _coverage(detail),
        _findings(detail),
        _review(detail),
        _posted(detail),
    ]
    text = "\n".join(line for section in sections for line in section)
    return re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"


def export_filename(repo: str, number: int) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "-", f"{repo}-{number}") + "-review.md"
