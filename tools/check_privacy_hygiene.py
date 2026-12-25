"""Automated privacy, personal-path, cloud-ID, and secret hygiene scanner."""

from __future__ import annotations

import argparse
from collections.abc import Iterable
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]

_GENERIC_CI_USERS = frozenset(
    {
        "admin",
        "administrator",
        "codespace",
        "containeradministrator",
        "debian",
        "default",
        "public",
        "root",
        "runner",
        "ubuntu",
        "user",
        "vscode",
    }
)

_SAFE_EMAIL_DOMAINS = frozenset(
    {
        "anthropic.com",
        "example.com",
        "example.net",
        "example.org",
        "github.com",
        "localhost",
        "python.org",
        "test.local",
        "users.noreply.github.com",
    }
)

_FORBIDDEN_FILE_NAMES = (
    re.compile(r"(?i)^\.env(?:\.(?!example$).+)?$"),
    re.compile(r"(?i)^\.pypirc$"),
    re.compile(r"(?i).*service[-_]account.*\.json$"),
    re.compile(r"(?i).*credentials.*\.json$"),
    re.compile(r"(?i).*\.(?:pem|key|pfx|p12)$"),
)

_SKIP_EXTENSIONS = frozenset(
    {
        ".epub",
        ".gif",
        ".gguf",
        ".ico",
        ".jar",
        ".jpeg",
        ".jpg",
        ".pdf",
        ".png",
        ".pyc",
        ".so",
        ".sqlite",
        ".webp",
        ".woff",
        ".woff2",
        ".zip",
    }
)

_STATIC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "windows_user_path",
        re.compile(
            r"(?i)[A-Za-z]:\\Users\\(?!(?:Public|Default|All Users)\b|<)[A-Za-z0-9._-]+"
        ),
    ),
    (
        "windows_user_path_posix",
        re.compile(r"(?i)[A-Za-z]:/Users/(?!(?:Public|Default)\b|<)[A-Za-z0-9._-]+"),
    ),
    (
        "wsl_windows_user_path",
        re.compile(r"(?i)/mnt/[a-z]/Users/(?!<)[A-Za-z0-9._-]+"),
    ),
    (
        "unix_home_path",
        re.compile(
            r"/(?:Users|home)/(?!(?:runner|ubuntu|user|debian|vscode|root|admin)\b|<)[A-Za-z0-9._-]+"
        ),
    ),
    ("file_drive_uri", re.compile(r"(?i)file:///[A-Za-z]:/")),
    (
        "gcp_billing_account_id",
        re.compile(r"\b[0-9A-F]{6}-[0-9A-F]{6}-[0-9A-F]{6}\b"),
    ),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    (
        "github_classic_token",
        re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}\b"),
    ),
    ("github_fine_grained_token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b")),
    ("gitlab_token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b")),
    ("cloud_llm_api_key", re.compile(r"\bsk-(?:proj|ant|live)-[A-Za-z0-9_-]{20,}\b")),
    (
        "private_key_block",
        re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"),
    ),
)

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")


def _dynamic_host_patterns() -> list[tuple[str, re.Pattern[str]]]:
    patterns: list[tuple[str, re.Pattern[str]]] = []
    seen_users: set[str] = set()
    for env_key in ("USERNAME", "USER"):
        val = (os.environ.get(env_key) or "").strip()
        if not val or val.lower() in _GENERIC_CI_USERS or val.lower() in seen_users:
            continue
        if len(val) < 3:
            continue
        seen_users.add(val.lower())
        esc = re.escape(val)
        patterns.append(
            (
                "local_os_username_path",
                re.compile(
                    rf"(?i)(?:[A-Za-z]:[\\/]{esc}(?:[\\/]|$)|/(?:Users|home)/{esc}(?:/|$))"
                ),
            )
        )
    computer = (os.environ.get("COMPUTERNAME") or "").strip()
    if computer and len(computer) >= 5 and computer.lower() not in _GENERIC_CI_USERS:
        patterns.append(
            ("local_computer_name", re.compile(rf"(?i)\b{re.escape(computer)}\b"))
        )
    return patterns


def scan_text(
    text: str,
    *,
    source: str = "<text>",
    line_offset: int = 0,
    include_host_env: bool = True,
) -> list[str]:
    """Return human-readable hygiene violations found in `text`."""
    patterns = list(_STATIC_PATTERNS)
    if include_host_env:
        patterns.extend(_dynamic_host_patterns())

    findings: list[str] = []
    for idx, line in enumerate(text.splitlines(), start=1):
        if "privacy-scan: ignore" in line:
            continue
        lineno = idx + line_offset
        for label, rx in patterns:
            for match in rx.finditer(line):
                snippet = match.group(0)
                if len(snippet) > 40:
                    snippet = f"{snippet[:12]}...{snippet[-6:]}"
                findings.append(f"{source}:{lineno}: [{label}] {snippet}")
        for match in _EMAIL_RE.finditer(line):
            domain = match.group(1).lower()
            if domain not in _SAFE_EMAIL_DOMAINS and not domain.endswith(
                ".users.noreply.github.com"
            ):
                findings.append(f"{source}:{lineno}: [personal_email] {match.group(0)}")
    return findings


def is_forbidden_path(rel_path: str) -> bool:
    """Return True when a repo-relative filename matches sensitive file patterns."""
    name = Path(rel_path).name
    return any(rx.match(name) for rx in _FORBIDDEN_FILE_NAMES)


def _git_lines(root: Path, *args: str) -> list[str]:
    out = subprocess.check_output(
        ["git", *args],
        cwd=root,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return [line for line in out.splitlines() if line.strip()]


def _iter_repo_files(root: Path) -> list[str]:
    tracked = _git_lines(root, "ls-files")
    untracked = [
        line[3:]
        for line in _git_lines(root, "status", "--porcelain", "-uall")
        if line.startswith("?? ")
    ]
    return sorted(set(tracked) | set(untracked))


def scan_repo(root: Path = ROOT, *, include_host_env: bool = True) -> list[str]:
    """Scan all tracked and non-ignored untracked text files inside `root`."""
    findings: list[str] = []
    for rel in _iter_repo_files(root):
        if is_forbidden_path(rel):
            findings.append(f"{rel}: [forbidden_sensitive_file]")
            continue
        path = root / rel
        if not path.is_file() or path.suffix.lower() in _SKIP_EXTENSIONS:
            continue
        if path.stat().st_size > 5_000_000:
            continue
        try:
            raw = path.read_bytes()
            if b"\x00" in raw[:4096]:
                continue
            text = raw.decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        findings.extend(scan_text(text, source=rel, include_host_env=include_host_env))
    return findings


def _scan_unified_diff(diff_text: str, *, include_host_env: bool = True) -> list[str]:
    findings: list[str] = []
    current_file = "<diff>"
    current_line = 0
    hunk_re = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
    for raw_line in diff_text.splitlines():
        if raw_line.startswith("+++ b/"):
            current_file = raw_line[6:]
            continue
        if raw_line.startswith("+++ /dev/null"):
            current_file = "<deleted>"
            continue
        m = hunk_re.match(raw_line)
        if m:
            current_line = int(m.group(1))
            continue
        if raw_line.startswith("+") and not raw_line.startswith("+++"):
            if (
                current_file != "<deleted>"
                and Path(current_file).suffix.lower() not in _SKIP_EXTENSIONS
            ):
                findings.extend(
                    scan_text(
                        raw_line[1:],
                        source=current_file,
                        line_offset=current_line - 1,
                        include_host_env=include_host_env,
                    )
                )
            current_line += 1
        elif not raw_line.startswith("-") and not raw_line.startswith("\\"):
            current_line += 1
    return findings


def scan_staged(root: Path = ROOT, *, include_host_env: bool = True) -> list[str]:
    """Scan staged file names and staged added lines before commit."""
    findings: list[str] = []
    staged_files = _git_lines(
        root, "diff", "--cached", "--name-only", "--diff-filter=ACMR"
    )
    for rel in staged_files:
        if is_forbidden_path(rel):
            findings.append(f"{rel}: [forbidden_sensitive_file]")
    diff_text = subprocess.check_output(
        ["git", "diff", "--cached", "-U0", "--no-color", "--diff-filter=ACMR"],
        cwd=root,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    findings.extend(_scan_unified_diff(diff_text, include_host_env=include_host_env))
    return findings


def scan_commit_range(
    commit_range: str,
    root: Path = ROOT,
    *,
    include_host_env: bool = True,
) -> list[str]:
    """Scan all added lines and added/modified filenames across a git commit range."""
    findings: list[str] = []
    diff_text = subprocess.check_output(
        ["git", "log", "-p", "-U0", "--no-color", "--diff-filter=ACMR", commit_range],
        cwd=root,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    cur_commit = ""
    current_file = "<commit>"
    current_line = 0
    hunk_re = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
    for raw_line in diff_text.splitlines():
        if raw_line.startswith("commit "):
            cur_commit = raw_line.split()[1][:8]
            continue
        if raw_line.startswith("+++ b/"):
            current_file = raw_line[6:]
            if is_forbidden_path(current_file):
                findings.append(
                    f"{cur_commit}:{current_file}: [forbidden_sensitive_file]"
                )
            continue
        m = hunk_re.match(raw_line)
        if m:
            current_line = int(m.group(1))
            continue
        if raw_line.startswith("+") and not raw_line.startswith("+++"):
            if Path(current_file).suffix.lower() not in _SKIP_EXTENSIONS:
                findings.extend(
                    scan_text(
                        raw_line[1:],
                        source=f"{cur_commit}:{current_file}",
                        line_offset=current_line - 1,
                        include_host_env=include_host_env,
                    )
                )
            current_line += 1
        elif not raw_line.startswith("-") and not raw_line.startswith("\\"):
            current_line += 1
    return findings


def _print_findings(findings: Iterable[str]) -> None:
    print("Privacy / sensitive-data hygiene check failed:")
    for item in findings:
        print(f"- {item}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--repo",
        action="store_true",
        help="Scan all tracked and non-ignored untracked files (default).",
    )
    mode.add_argument(
        "--staged",
        action="store_true",
        help="Scan staged filenames and staged added diff lines (for pre-commit).",
    )
    mode.add_argument(
        "--commit-range",
        type=str,
        help="Scan added diff lines across a git commit range (for pre-push).",
    )
    args = parser.parse_args(argv)

    if args.staged:
        findings = scan_staged(ROOT)
    elif args.commit_range:
        findings = scan_commit_range(args.commit_range, ROOT)
    else:
        findings = scan_repo(ROOT)

    if findings:
        _print_findings(findings)
        return 1
    print("privacy hygiene check passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
