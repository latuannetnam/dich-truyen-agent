# GENERATED from .harness/source by tools/sync_harness_adapters.py. Do not edit directly.

import json
import os
from pathlib import Path
import re
import sys

BANNED_ENV_VARS = [
    "OPENAI_API_KEY",
    "OPENROUTER_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "DEEPSEEK_API_KEY",
]
BANNED_IMPORTS = [
    "openai",
    "anthropic",
    "google.generativeai",
    "google.genai",
    "openrouter",
]
BANNED_ENDPOINTS = [
    "api.openai.com",
    "openrouter.ai",
    "api.anthropic.com",
    "generativelanguage.googleapis.com",
    "api.deepseek.com",
]


def _matches_banned_import(imp: str, content: str) -> bool:
    pattern = r"(?:^|\s)(?:import|from)\s+" + re.escape(imp) + r"\b"
    if re.search(pattern, content):
        return True
    if "." in imp:
        pkg, sub = imp.rsplit(".", 1)
        from_pattern = (
            r"(?:^|\s)from\s+"
            + re.escape(pkg)
            + r"\s+import\s+[^#\n]*\b"
            + re.escape(sub)
            + r"\b"
        )
        if re.search(from_pattern, content):
            return True
    return False


def main():
    try:
        payload = json.loads(sys.stdin.read())
        tool_call = payload.get("toolCall", {})
        tool_name = tool_call.get("name")
        arguments = tool_call.get("args") or tool_call.get("arguments") or {}

        if tool_name != "run_command":
            allow()
            return

        command_line = arguments.get("CommandLine", "")
        cwd = payload.get("cwd") or arguments.get("Cwd", "") or os.getcwd()

        # Check command line direct string matches
        for env in BANNED_ENV_VARS:
            if env in command_line:
                deny(f"Prohibited env variable '{env}' detected in command.")
                return

        for endpoint in BANNED_ENDPOINTS:
            if endpoint in command_line:
                deny(
                    f"Prohibited external API endpoint '{endpoint}' detected in command."
                )
                return

        # Parse python file scripts
        py_files = re.findall(r"[\w\-./\\]+\.py\b", command_line)
        for py_file in py_files:
            normalized = py_file.replace("\\", "/").lower()
            if (
                "/.agents/hooks/" in normalized
                or "/.claude/hooks/" in normalized
                or normalized.startswith(".agents/hooks/")
                or normalized.startswith(".claude/hooks/")
                or "/tests/" in normalized
                or normalized.startswith("tests/")
            ):
                continue
            file_path = Path(cwd) / py_file
            if file_path.exists() and file_path.is_file():
                content = file_path.read_text(encoding="utf-8", errors="ignore")

                # Check for imports
                for imp in BANNED_IMPORTS:
                    if _matches_banned_import(imp, content):
                        deny(f"Banned library import '{imp}' detected in {py_file}.")
                        return

                # Check for endpoints referenced inside file
                for endpoint in BANNED_ENDPOINTS:
                    if endpoint in content:
                        deny(
                            f"Banned API endpoint '{endpoint}' referenced in code of {py_file}."
                        )
                        return

        allow()
    except Exception:
        allow()


def allow():
    print(json.dumps({"decision": "allow"}))


def deny(reason):
    print(
        json.dumps(
            {
                "decision": "deny",
                "reason": (
                    f"[Antigravity Guardrail] Command blocked: {reason} "
                    "Please use native 'invoke_subagent' instead."
                ),
            }
        )
    )


if __name__ == "__main__":
    main()
