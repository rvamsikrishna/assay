"""PR-Agent as one optional agent (PLAN.md sections 1 and 4, "PR-Agent baseline").

PR-Agent runs as a command-line tool in its own virtual environment, in its plain-diff mode:
the app hands it a diff file and the changed files at the head, in a private temporary folder,
and reads its review from a JSON file. In that mode PR-Agent never talks to GitHub, so it needs
no token and has nothing to post to. What it sends to the model is what the app wrote: the
diff and files of reviewable paths only, with secrets masked, the same rule as every other
outbound text.

Its findings have a file and lines but no quoted code, severity or heading, so the adapter
quotes the lines it points at, and guesses a heading and severity from the finding's short
header. They then go through the anchor check, merging and verification like any other
agent's; the verifier re-rates severity.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from assay.analysis.secret_scan import mask_secrets
from assay.git.diff_parse import DiffFile, FileStatus
from assay.git.mirror import Mirror
from assay.llm.pricing import cost_usd
from assay.review.anchor import split_lines

PR_AGENT_VERSION: Final = "0.50.0"
PR_AGENT_SLUG: Final = "pr-agent"
RUN_TIMEOUT_SECONDS: Final = 600
INSTALL_TIMEOUT_SECONDS: Final = 1200
MAX_FINDINGS: Final = 6

# The only variables the subprocess inherits; everything else (tokens included) stays out.
_ENV_KEEP = ("SYSTEMROOT", "PATH", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA")

# A heading and severity guessed from a finding's short header, first match wins.
_HEADER_RULES: Final[tuple[tuple[re.Pattern[str], str, str], ...]] = tuple(
    (re.compile(pattern, re.IGNORECASE), category, severity)
    for pattern, category, severity in (
        (
            r"secur|inject|credential|secret|password|token|xss|csrf|ssrf|auth|traversal|"
            r"deserial|vulnerab",
            "security",
            "high",
        ),
        (r"perform|n\+1|slow|memory|leak|inefficien|quadratic|scan", "performance", "medium"),
        (r"break|signature|compat|contract|api change|migration", "breaking", "medium"),
        (r"exception|error|handling|crash|unhandled", "error_handling", "medium"),
        (r"\btest", "tests", "low"),
        (r"maintain|readab|naming|duplicat|dead code|unused", "maintainability", "low"),
    )
)


class PrAgentError(Exception):
    pass


@dataclass(frozen=True)
class PrAgentResult:
    findings: list[dict[str, Any]] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    files_not_reviewed: list[str] = field(default_factory=list)


def venv_dir(data_dir: Path) -> Path:
    return data_dir / "pr-agent" / ".venv"


def venv_python(data_dir: Path) -> Path:
    scripts = "Scripts" if os.name == "nt" else "bin"
    name = "python.exe" if os.name == "nt" else "python"
    return venv_dir(data_dir) / scripts / name


def installed_version(data_dir: Path) -> str | None:
    """The PR-Agent version in the app's environment, or None when it is not installed."""
    if not venv_python(data_dir).exists():
        return None
    # Read from the package's metadata folder: cheap enough for every page load.
    for info in sorted(venv_dir(data_dir).glob("**/site-packages/pr_agent-*.dist-info")):
        return info.name.removeprefix("pr_agent-").removesuffix(".dist-info")
    return None


def install(data_dir: Path) -> str:
    """Create the environment and install the pinned PR-Agent. Returns the version installed."""
    target = venv_dir(data_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    uv = shutil.which("uv")
    package = f"pr-agent=={PR_AGENT_VERSION}"
    if uv is not None:
        steps = [
            [uv, "venv", "--python", "3.12", str(target)],
            [uv, "pip", "install", "--python", str(venv_python(data_dir)), package],
        ]
    else:
        steps = [
            [sys.executable, "-m", "venv", str(target)],
            [str(venv_python(data_dir)), "-m", "pip", "install", package],
        ]
    for step in steps:
        done = subprocess.run(  # noqa: S603 - fixed commands; the package is pinned
            step, capture_output=True, timeout=INSTALL_TIMEOUT_SECONDS, check=False
        )
        if done.returncode != 0:
            message = done.stderr.decode("utf-8", "replace").strip()[-1500:]
            raise PrAgentError(f"{' '.join(step[:3])} failed: {message}")
    version = installed_version(data_dir)
    if version is None:
        raise PrAgentError("PR-Agent was installed but cannot be imported")
    return version


def config_toml(model: str, extra_instructions: str) -> str:
    """Settings for one run. A file, because PR-Agent refuses some of them as arguments."""
    instructions = json.dumps(extra_instructions)  # a valid TOML basic string
    return "\n".join(
        [
            "[config]",
            f'model = "anthropic/{model}"',
            "fallback_models = []",
            "publish_output_progress = false",
            "use_repo_settings_file = false",
            "use_global_settings_file = false",
            "repo_context_files = []",
            "",
            "[pr_reviewer]",
            f"num_max_findings = {MAX_FINDINGS}",
            "persistent_finding_state = false",
            "require_ticket_analysis_review = false",
            f"extra_instructions = {instructions}",
            "",
        ]
    )


def prepare(
    workdir: Path,
    mirror: Mirror,
    merge_base: str,
    head: str,
    files: list[DiffFile],
) -> list[str]:
    """Write the masked diff and the changed files at head. Returns the paths sent."""
    paths = [f.path for f in files]
    tree = workdir / "tree"
    tree.mkdir(parents=True, exist_ok=True)
    diff = mirror.diff_text(merge_base, head, paths) if paths else ""
    (workdir / "pr.diff").write_bytes(mask_secrets(diff).encode("utf-8"))
    for diff_file in files:
        if diff_file.status is FileStatus.DELETED:
            continue
        content = mirror.read_file(head, diff_file.path)
        if content is None:
            continue
        target = tree / diff_file.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(mask_secrets(content.decode("utf-8", "replace")).encode("utf-8"))
    return paths


def run(
    command: list[str],
    workdir: Path,
    *,
    api_key: str,
    model: str,
    extra_instructions: str,
) -> dict[str, Any]:
    """Run PR-Agent's review on the prepared folder and return its JSON output."""
    config = workdir / "assay.toml"
    config.write_bytes(config_toml(model, extra_instructions).encode("utf-8"))
    output = workdir / "review.json"
    env = {k: v for k, v in os.environ.items() if k.upper() in _ENV_KEEP}
    env.update(
        {
            "ANTHROPIC__KEY": api_key,
            "PYTHONIOENCODING": "utf-8",
            # litellm: no usage telemetry, and no download of its model price list.
            "LITELLM_TELEMETRY": "False",
            "LITELLM_LOCAL_MODEL_COST_MAP": "True",
        }
    )
    args = [
        *command,
        "--diff-file",
        str(workdir / "pr.diff"),
        "--json-output",
        str(output),
        "--extra_config_url",
        str(config),
        "review",
    ]
    try:
        done = subprocess.run(  # noqa: S603 - our own interpreter and fixed arguments
            args,
            env=env,
            cwd=workdir / "tree",
            capture_output=True,
            timeout=RUN_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise PrAgentError(f"PR-Agent did not finish in {RUN_TIMEOUT_SECONDS} seconds") from exc
    if not output.exists():
        log = done.stdout.decode("utf-8", "replace") + done.stderr.decode("utf-8", "replace")
        raise PrAgentError(f"PR-Agent wrote no review (exit {done.returncode}): {_last_error(log)}")
    try:
        data = json.loads(output.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise PrAgentError("PR-Agent's review file is not valid JSON") from exc
    if not isinstance(data, dict):
        raise PrAgentError("PR-Agent's review file is not a JSON object")
    return data


_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _last_error(log: str) -> str:
    """The last error line of PR-Agent's log, without colours, for the reviewer to read."""
    lines = [_ANSI.sub("", line).strip() for line in log.splitlines()]
    errors = [line for line in lines if "ERROR" in line or "Error" in line]
    text = (errors or [line for line in lines if line] or ["no output"])[-1]
    return mask_secrets(text)[:500]


def guess_heading(header: str) -> tuple[str, str]:
    for pattern, category, severity in _HEADER_RULES:
        if pattern.search(header):
            return category, severity
    return "correctness", "medium"


def _first_sentence(text: str) -> str:
    match = re.match(r"(.+?[.!?])(\s|$)", text.strip(), re.DOTALL)
    return (match.group(1) if match else text.strip())[:400]


def to_raw_findings(
    data: dict[str, Any], read_head: Callable[[str], list[str] | None]
) -> PrAgentResult:
    """PR-Agent's review JSON as raw findings in the app's format (see review.schema)."""
    review = data.get("review")
    if not isinstance(review, dict):
        raise PrAgentError("PR-Agent's review has no 'review' object")
    issues = review.get("key_issues_to_review") or []
    if not isinstance(issues, list):
        raise PrAgentError("PR-Agent's 'key_issues_to_review' is not a list")
    findings: list[dict[str, Any]] = []
    for issue in issues:
        if not isinstance(issue, dict):
            continue
        path = str(issue.get("relevant_file") or "").strip()
        header = str(issue.get("issue_header") or "").strip()
        content = str(issue.get("issue_content") or "").strip()
        try:
            start = int(issue.get("start_line") or 0)
            end = int(issue.get("end_line") or start)
        except (TypeError, ValueError):
            continue
        if not path or not header or start < 1:
            continue
        lines = read_head(path) or []
        # PR-Agent does not quote code; quote the lines it points at so the anchor check can
        # at least confirm they exist (it does not confirm they are the right ones).
        quote = "\n".join(lines[start - 1 : max(start, end)]) if start <= len(lines) else ""
        category, severity = guess_heading(header)
        findings.append(
            {
                "category": category,
                "severity": severity,
                "title": header,
                "why_it_matters": _first_sentence(content),
                "detail": content,
                "path": path,
                "side": "RIGHT",
                "start_line": start,
                "end_line": max(start, end),
                "quote": quote,
                "suggested_fix": None,
                "assumptions": [],
            }
        )
    usage = data.get("usage") or {}
    coverage = data.get("coverage") or {}
    return PrAgentResult(
        findings=findings,
        prompt_tokens=int(usage.get("prompt_tokens") or 0),
        completion_tokens=int(usage.get("completion_tokens") or 0),
        files_not_reviewed=[str(p).strip() for p in coverage.get("files_not_reviewed") or []],
    )


def review(  # noqa: PLR0913 - one run, its inputs
    command: list[str],
    mirror: Mirror,
    merge_base: str,
    head: str,
    files: list[DiffFile],
    *,
    api_key: str,
    model: str,
    extra_instructions: str,
) -> tuple[PrAgentResult, float]:
    """Prepare, run and parse one review. Returns the result and its cost in USD."""
    with tempfile.TemporaryDirectory(prefix="assay-pr-agent-") as tmp:
        workdir = Path(tmp)
        prepare(workdir, mirror, merge_base, head, files)
        data = run(
            command, workdir, api_key=api_key, model=model, extra_instructions=extra_instructions
        )

    def read_head(path: str) -> list[str] | None:
        content = mirror.read_file(head, path)
        return split_lines(content) if content is not None else None

    result = to_raw_findings(data, read_head)
    cost = cost_usd(
        model,
        input_tokens=result.prompt_tokens,
        output_tokens=result.completion_tokens,
        cache_read=0,
        cache_write=0,
    )
    return result, cost


def default_command(data_dir: Path) -> list[str]:
    return [str(venv_python(data_dir)), "-m", "pr_agent.cli"]
