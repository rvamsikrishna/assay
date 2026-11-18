"""A stand-in for `python -m pr_agent.cli`, for tests: same arguments, same JSON output.

Run as: fake_pr_agent.py --log <file> --mode <ok|empty|fail|garbage> <PR-Agent arguments...>.
It records what it was given (arguments, working folder, files, environment variable names and
the config file) in the log, so tests can check what the app sends.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    log = Path(argv[argv.index("--log") + 1])
    mode = argv[argv.index("--mode") + 1]
    diff_file = Path(argv[argv.index("--diff-file") + 1])
    output = Path(argv[argv.index("--json-output") + 1])
    config = Path(argv[argv.index("--extra_config_url") + 1])
    cwd = Path.cwd()
    log.write_text(
        json.dumps(
            {
                "command": argv[-1],
                "env": sorted(os.environ),
                "key": os.environ.get("ANTHROPIC__KEY", ""),
                "diff": diff_file.read_text(encoding="utf-8"),
                "config": config.read_text(encoding="utf-8"),
                "tree": sorted(
                    p.relative_to(cwd).as_posix() for p in cwd.rglob("*") if p.is_file()
                ),
                "files": {
                    p.relative_to(cwd).as_posix(): p.read_text(encoding="utf-8")
                    for p in cwd.rglob("*")
                    if p.is_file()
                },
            }
        ),
        encoding="utf-8",
    )
    if mode == "fail":
        sys.stdout.write("\x1b[31mERROR | pr_agent | model call failed: rate limited\x1b[0m\n")
        return 1
    if mode == "garbage":
        output.write_text("not json", encoding="utf-8")
        return 0
    issues = []
    if mode == "ok":
        issues = [
            {
                "relevant_file": "api.py\n",
                "issue_header": "SQL Injection\n",
                "issue_content": "The sort value is put into the query. Validate it.\n",
                "start_line": 6,
                "end_line": 6,
            },
            {
                "relevant_file": "api.py\n",
                "issue_header": "Missing Input Handling\n",
                "issue_content": "A missing sort parameter raises KeyError.\n",
                "start_line": 5,
                "end_line": 5,
            },
            {"relevant_file": "", "issue_header": "No file", "start_line": 1, "end_line": 1},
            {"relevant_file": "api.py", "issue_header": "No line", "start_line": 0},
        ]
    output.write_text(
        json.dumps(
            {
                "review": {"key_issues_to_review": issues, "security_concerns": "No"},
                "usage": {"prompt_tokens": 2000, "completion_tokens": 500, "total_tokens": 2500},
                "coverage": {"files_not_reviewed": [], "files_partially_reviewed": []},
            }
        ),
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
