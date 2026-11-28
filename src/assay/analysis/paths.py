"""Classification of file paths. Rules only; no model is involved."""

from __future__ import annotations

import fnmatch
import re
from pathlib import PurePosixPath

_LOCKFILES = {
    "package-lock.json",
    "npm-shrinkwrap.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "bun.lockb",
    "poetry.lock",
    "uv.lock",
    "pipfile.lock",
    "pdm.lock",
    "cargo.lock",
    "gemfile.lock",
    "composer.lock",
    "go.sum",
    "gradle.lockfile",
    "packages.lock.json",
    "podfile.lock",
    "pubspec.lock",
    "mix.lock",
    "flake.lock",
}
_GENERATED_GLOBS = (
    "*.min.js",
    "*.min.css",
    "*.map",
    "*_pb2.py",
    "*_pb2.pyi",
    "*_pb2_grpc.py",
    "*.pb.go",
    "*.pb.cc",
    "*.pb.h",
    "*.generated.*",
    "*.g.dart",
    "*.freezed.dart",
    "*.designer.cs",
    "*.snap",
)
_GENERATED_DIRS = {
    "node_modules",
    "vendor",
    "third_party",
    "dist",
    "build",
    "out",
    "__generated__",
    "generated",
    ".next",
    "coverage",
}
_SECRET_GLOBS = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "*.kdbx",
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
    ".npmrc",
    ".pypirc",
    ".netrc",
    "credentials",
    "*.tfstate",
    "*.tfstate.*",
)
_SECRET_ALLOWED = {".env.example", ".env.sample", ".env.template", ".env.dist"}

# Sensitive areas (PLAN.md section 4, stage 1). Each rule matches the lowercased path.
_SENSITIVE_RULES: dict[str, tuple[re.Pattern[str], ...]] = {
    "auth": (
        re.compile(
            r"(^|/|_|-)(auth|authn|authz|login|logout|session|sessions|oauth|oidc|saml|jwt|"
            r"permission|permissions|acl|rbac|password|passwords|crypto|security|csrf)(/|_|-|\.|$)"
        ),
    ),
    "migrations": (
        re.compile(r"(^|/)(migrations?|migrate|alembic/versions|db/migrate|flyway|liquibase)/"),
        re.compile(r"\.sql$"),
        re.compile(r"(^|/)schema\.(prisma|rb|sql)$"),
    ),
    "ci": (
        re.compile(r"(^|/)\.github/workflows/"),
        re.compile(r"(^|/)\.github/actions/"),
        re.compile(r"(^|/)\.gitlab-ci\.ya?ml$"),
        re.compile(r"(^|/)\.circleci/"),
        re.compile(r"(^|/)jenkinsfile$"),
        re.compile(r"(^|/)azure-pipelines\.ya?ml$"),
        re.compile(r"(^|/)bitbucket-pipelines\.yml$"),
    ),
    "dependencies": (
        re.compile(
            r"(^|/)(package\.json|requirements[^/]*\.txt|pyproject\.toml|setup\.py|setup\.cfg|"
            r"pipfile|go\.mod|cargo\.toml|gemfile|pom\.xml|build\.gradle(\.kts)?|"
            r"[^/]*\.csproj|composer\.json|pubspec\.yaml|mix\.exs)$"
        ),
    ),
    "infrastructure": (
        re.compile(r"(^|/)(dockerfile[^/]*|docker-compose[^/]*\.ya?ml|compose\.ya?ml)$"),
        re.compile(r"\.(tf|tfvars|hcl)$"),
        re.compile(r"(^|/)(k8s|kubernetes|helm|charts|terraform|infra|deploy|deployment)/"),
    ),
}

_LANGUAGES = {
    ".py": "Python",
    ".pyi": "Python",
    ".js": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".jsx": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".go": "Go",
    ".rs": "Rust",
    ".java": "Java",
    ".kt": "Kotlin",
    ".kts": "Kotlin",
    ".scala": "Scala",
    ".rb": "Ruby",
    ".php": "PHP",
    ".cs": "C#",
    ".c": "C",
    ".h": "C",
    ".cc": "C++",
    ".cpp": "C++",
    ".hpp": "C++",
    ".swift": "Swift",
    ".m": "Objective-C",
    ".dart": "Dart",
    ".sql": "SQL",
    ".sh": "Shell",
    ".bash": "Shell",
    ".ps1": "PowerShell",
    ".html": "HTML",
    ".css": "CSS",
    ".scss": "CSS",
    ".vue": "Vue",
    ".svelte": "Svelte",
    ".tf": "Terraform",
    ".yaml": "YAML",
    ".yml": "YAML",
    ".json": "JSON",
    ".toml": "TOML",
    ".md": "Markdown",
    ".proto": "Protobuf",
    ".graphql": "GraphQL",
}


def _name(path: str) -> str:
    return PurePosixPath(path).name.lower()


def generated_reason(path: str) -> str | None:
    """Why a file is excluded from LLM context as generated or vendored, or None."""
    lowered = path.lower()
    name = _name(path)
    if name in _LOCKFILES:
        return "lock file"
    if any(fnmatch.fnmatchcase(name, pattern) for pattern in _GENERATED_GLOBS):
        return "generated file"
    parts = lowered.split("/")[:-1]
    if any(part in _GENERATED_DIRS for part in parts):
        return "generated or vendored directory"
    return None


def is_secret_path(path: str) -> bool:
    """Files whose content must never be sent to the model or read by tools."""
    name = _name(path)
    if name in _SECRET_ALLOWED:
        return False
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in _SECRET_GLOBS)


def sensitive_areas(path: str) -> list[str]:
    lowered = path.lower()
    return [
        area for area, rules in _SENSITIVE_RULES.items() if any(r.search(lowered) for r in rules)
    ]


def language(path: str) -> str | None:
    name = _name(path)
    if name == "dockerfile" or name.startswith("dockerfile."):
        return "Dockerfile"
    return _LANGUAGES.get(PurePosixPath(name).suffix)


def is_test_support_path(path: str) -> bool:
    """Tests and what only tests use: fixtures, mocks, stubs and test data."""
    lowered = path.lower()
    return is_test_path(path) or bool(
        re.search(
            r"(^|/)(fixtures?|__mocks__|mocks?|stubs?|testdata|test-data|test_data)/", lowered
        )
        or re.search(r"\.(mock|mocks|fixture|fixtures|stub)\.[a-z]+$", _name(path))
    )


def is_test_path(path: str) -> bool:
    lowered = path.lower()
    name = _name(path)
    return bool(
        re.search(r"(^|/)(tests?|__tests__|spec|specs|testing)/", lowered)
        or re.match(r"(test_.*|.*_test)\.[a-z]+$", name)
        or re.search(r"\.(test|spec)\.[a-z]+$", name)
    )
