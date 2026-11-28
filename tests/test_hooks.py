import json
import subprocess
import sys
from pathlib import Path

import pytest

HOOK_SCRIPT = str(Path(".agents/hooks/check_external_llm.py").absolute())
HOOKS_JSON = Path(".agents/hooks.json")
POLICY = Path(".harness/source/guardrails/external-llm-policy.json")
GENERATED_HEADER = "GENERATED from .harness/source"


def run_hook(stdin_data):
    res = subprocess.run(
        [sys.executable, HOOK_SCRIPT],
        input=json.dumps(stdin_data),
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(res.stdout.strip())


@pytest.mark.parametrize("arg_key", ["args", "arguments"])
def test_hook_allows_normal_command(arg_key: str):
    payload = {
        "toolCall": {
            "name": "run_command",
            arg_key: {
                "CommandLine": "uv run python main.py check-gate --workspace books/test --type crawl-approved",
                "Cwd": ".",
            },
        }
    }
    result = run_hook(payload)
    assert result["decision"] == "allow"


@pytest.mark.parametrize("arg_key", ["args", "arguments"])
def test_hook_denies_banned_env_vars(arg_key: str):
    payload = {
        "toolCall": {
            "name": "run_command",
            arg_key: {
                "CommandLine": "$env:OPENAI_API_KEY='123'; python test.py",
                "Cwd": ".",
            },
        }
    }
    result = run_hook(payload)
    assert result["decision"] == "deny"
    assert "OPENAI_API_KEY" in result["reason"]


@pytest.mark.parametrize("arg_key", ["args", "arguments"])
@pytest.mark.parametrize(
    ("import_stmt", "expected_imp"),
    [
        ("import openai", "openai"),
        ("from google import genai\nimport google.genai", "google.genai"),
    ],
)
def test_hook_denies_banned_imports(
    tmp_path: Path, arg_key: str, import_stmt: str, expected_imp: str
):
    bad_script = tmp_path / "bad_script.py"
    bad_script.write_text(f"{import_stmt}\nprint('hello')", encoding="utf-8")

    payload: dict = {
        "toolCall": {
            "name": "run_command",
            arg_key: {
                "CommandLine": f"python {bad_script.name}",
            },
        }
    }
    if arg_key == "args":
        payload["cwd"] = str(tmp_path)
    else:
        payload["toolCall"][arg_key]["Cwd"] = str(tmp_path)

    result = run_hook(payload)
    assert result["decision"] == "deny"
    assert f"Banned library import '{expected_imp}'" in result["reason"]


def test_antigravity_hooks_json_schema():
    assert HOOKS_JSON.is_file(), f"Missing {HOOKS_JSON}"
    data = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))
    assert "PreToolUse" not in data, "PreToolUse must be wrapped under a named hook key"
    assert "external-llm-guardrail" in data
    pre = data["external-llm-guardrail"]["PreToolUse"]
    assert isinstance(pre, list) and pre
    assert pre[0]["matcher"] == "run_command"
    hook = pre[0]["hooks"][0]
    assert hook["type"] == "command"
    assert hook["command"] == "python ./hooks/check_external_llm.py"


def test_antigravity_hook_uses_shared_policy_terms():
    policy = POLICY.read_text(encoding="utf-8")
    hook = Path(".agents/hooks/check_external_llm.py").read_text(encoding="utf-8")
    assert "api.openai.com" in policy
    assert "api.openai.com" in hook
    assert "OPENAI_API_KEY" in hook
    assert "google.genai" in policy
    assert "google.genai" in hook
    assert GENERATED_HEADER in hook


def test_claude_hook_uses_shared_policy_terms():
    policy = POLICY.read_text(encoding="utf-8")
    hook = Path(".claude/hooks/check_external_llm.py").read_text(encoding="utf-8")
    assert "api.openai.com" in policy
    assert "api.openai.com" in hook
    assert "OPENAI_API_KEY" in hook
    assert "google.genai" in policy
    assert "google.genai" in hook
    assert GENERATED_HEADER in hook
