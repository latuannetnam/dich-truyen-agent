from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import shutil
import tomllib

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / ".harness" / "source"

OBSOLETE_GENERATED_PATHS = [
    # Legacy .agent/ adapter paths (migrated to .agents/)
    ROOT / ".agent" / "skills" / "crawl-book",
    ROOT / ".agent" / "skills" / "translate-book",
    ROOT / ".agent" / "skills" / "check-translation",
    ROOT / ".agent" / "skills" / "export-book",
    ROOT / ".agent" / "skills" / "ag-orchestrate-book",
    ROOT / ".agent" / "skills" / "ag-crawl-book",
    ROOT / ".agent" / "skills" / "ag-translate-book",
    ROOT / ".agent" / "skills" / "ag-check-translation",
    ROOT / ".agent" / "skills" / "ag-export-book",
    ROOT / ".agent" / "agents" / "ag_coordinator.md",
    ROOT / ".agent" / "agents" / "ag_translator.md",
    ROOT / ".agent" / "agents" / "ag_metadata_translator.md",
    ROOT / ".agent" / "skills",
    ROOT / ".agent" / "agents",
    ROOT / ".agent",
    ROOT / ".claude" / "skills" / "crawl-book",
    ROOT / ".claude" / "skills" / "translate-book",
    ROOT / ".claude" / "skills" / "check-translation",
    ROOT / ".claude" / "skills" / "export-book",
    # Retired agent and workflow adapters
    ROOT / ".agents" / "agents" / "ag_coordinator.md",
    ROOT / ".claude" / "agents" / "cc_coordinator.md",
    ROOT / ".claude" / "agents" / "cc_metadata_translator.md",
    ROOT / ".claude" / "agents" / "cc_translator.md",
    ROOT / ".claude" / "agents" / "translator.md",
    ROOT / ".claude" / "agents" / "metadata_translator.md",
    ROOT / ".claude" / "agents" / "coordinator.md",
    ROOT / ".claude" / "workflows" / "translate-book.js",
    ROOT / ".opencode" / "agent" / "oc-metadata-translator.md",
    ROOT / ".opencode" / "agent" / "oc-translator.md",
    ROOT / ".codex" / "agents" / "codex_coordinator.md",
    ROOT / ".codex" / "agents" / "codex_metadata_translator.md",
    ROOT / ".codex" / "agents" / "codex_translator.md",
]


@dataclass(frozen=True)
class RenderedFile:
    path: Path
    content: str


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def read_json(path: Path) -> dict:
    return json.loads(read_text(path))


def generated_header(manifest: dict) -> str:
    return manifest["generated_header"] + "\n\n"


def python_generated_header(manifest: dict) -> str:
    header = manifest["generated_header"]
    if header.startswith("<!--") and header.endswith("-->"):
        header = header[4:-3].strip()
    return f"# {header}\n\n"


def strip_existing_generated_header(content: str, manifest: dict) -> str:
    for header in (generated_header(manifest), python_generated_header(manifest)):
        if content.startswith(header):
            return content[len(header) :]
    return content


def skill_title(harness: str, skill: str) -> str:
    prefix = {"ag": "AG", "cc": "CC", "oc": "OC", "codex": "Codex"}[harness]
    words = " ".join(part.capitalize() for part in skill.split("-"))
    return f"{prefix}-{words}"


def skill_frontmatter(harness: str, skill: str) -> str:
    name = f"{harness}-{skill}"
    description = (
        f"Use when running the {skill} phase of the Chinese-to-Vietnamese "
        f"novel translation pipeline in the {harness} harness."
    )
    if harness == "ag":
        return (
            "---\n"
            f'name: "{name}"\n'
            f'description: "{description}"\n'
            "metadata:\n"
            f'  short-description: "{description}"\n'
            "---\n\n"
        )
    return f'---\nname: {name}\ndescription: "{description}"\n---\n\n'


def render_skill(manifest: dict, harness: str, skill: str) -> RenderedFile:
    body = read_text(SOURCE / "skills" / f"{skill}.md")
    body = body.replace("{SKILL_TITLE}", skill_title(harness, skill))
    content = (
        skill_frontmatter(harness, skill)
        + generated_header(manifest)
        + body.rstrip()
        + "\n"
    )
    path = {
        "ag": ROOT / ".agents" / "skills" / f"ag-{skill}" / "SKILL.md",
        "cc": ROOT / ".claude" / "skills" / f"cc-{skill}" / "SKILL.md",
        "oc": ROOT / ".opencode" / "skill" / f"oc-{skill}" / "SKILL.md",
        "codex": ROOT / ".codex" / "skills" / f"codex-{skill}" / "SKILL.md",
    }[harness]
    return RenderedFile(path=path, content=content)


def agent_frontmatter(harness: str, agent: str) -> str:
    agent_name = f"{harness}_{agent.replace('-', '_')}"
    return (
        "---\n"
        f"name: {agent_name}\n"
        f"description: Generated {agent} agent for {harness}.\n"
        "tools:\n"
        "  - view_file\n"
        "  - write_to_file\n"
        "subagent: true\n"
        "mainAgent: true\n"
        "model: inherit\n"
        "commandExecutionPolicy: off\n"
        "---\n\n"
    )


def render_agent(manifest: dict, harness: str, agent: str) -> RenderedFile | None:
    if harness != "ag":
        return None
    body = read_text(SOURCE / "agents" / f"{agent}.md")
    agent_file = f"ag_{agent.replace('-', '_')}.md"
    path = ROOT / ".agents" / "agents" / agent_file
    content = (
        agent_frontmatter("ag", agent)
        + generated_header(manifest)
        + body.rstrip()
        + "\n"
    )
    return RenderedFile(path=path, content=content)


def render_guides(manifest: dict) -> list[RenderedFile]:
    shared = read_text(SOURCE / "guides" / "shared-main-agent.md").rstrip()
    panels = [
        read_text(SOURCE / "guides" / "panels" / f"{harness}.md").rstrip()
        for harness in manifest["harnesses"]
    ]
    profile_panels = [
        read_text(SOURCE / "guides" / "panels" / f"{profile}.md").rstrip()
        for profile in manifest.get("guide_profiles", [])
    ]
    agents = (
        generated_header(manifest)
        + shared
        + "\n\n## Harness Capability Matrix\n\n"
        + "\n\n".join(panels + profile_panels)
        + "\n"
    )
    claude_sections = [
        read_text(SOURCE / "guides" / "panels" / "cc.md").rstrip(),
        *profile_panels,
    ]
    claude = (
        generated_header(manifest)
        + shared
        + "\n\n## Claude Code Capability Panel\n\n"
        + "\n\n".join(claude_sections)
        + "\n"
    )
    return [
        RenderedFile(ROOT / "AGENTS.md", agents),
        RenderedFile(ROOT / "CLAUDE.md", claude),
    ]


def render_opencode_json(manifest: dict) -> RenderedFile:
    policy = read_json(SOURCE / "guardrails" / "external-llm-policy.json")
    bash_rules = {"*": "allow", "rm -rf /*": "deny"}
    for endpoint in policy["endpoints"]:
        bash_rules[f"*{endpoint}*"] = "deny"
    for env_var in policy["env_vars"]:
        bash_rules[f"*{env_var}*"] = "deny"
    for imp in ["import openai", "import anthropic", "from openai", "from anthropic"]:
        bash_rules[f"*{imp}*"] = "deny"

    skill_rules = {"*": "allow"}
    for name in manifest["skills"]:
        skill_rules[name] = "deny"
    for name in manifest.get("opencode_extra_denied_skills", []):
        skill_rules[name] = "deny"
    for prefix in ["ag", "cc", "codex"]:
        for name in manifest["skills"]:
            skill_rules[f"{prefix}-{name}"] = "deny"

    cfg = {
        "$schema": "https://opencode.ai/config.json",
        "plugin": ["superpowers@git+https://github.com/obra/superpowers.git"],
        "permission": {
            "bash": bash_rules,
            "skill": skill_rules,
            "edit": "allow",
            "read": "allow",
            "glob": "allow",
            "grep": "allow",
            "webfetch": "ask",
            "websearch": "ask",
        },
    }
    return RenderedFile(ROOT / "opencode.json", json.dumps(cfg, indent=2) + "\n")


def render_antigravity_hooks_json() -> RenderedFile:
    cfg = {
        "external-llm-guardrail": {
            "PreToolUse": [
                {
                    "matcher": "run_command",
                    "hooks": [
                        {
                            "type": "command",
                            "command": "python ./hooks/check_external_llm.py",
                        }
                    ],
                }
            ]
        }
    }
    return RenderedFile(
        ROOT / ".agents" / "hooks.json",
        json.dumps(cfg, indent=2) + "\n",
    )


def _format_py_list(items: list[str]) -> str:
    lines = ["["]
    for item in items:
        lines.append(f"    {json.dumps(item)},")
    lines.append("]")
    return "\n".join(lines)


def render_antigravity_hook(manifest: dict) -> RenderedFile:
    policy = read_json(SOURCE / "guardrails" / "external-llm-policy.json")
    env_vars_py = _format_py_list(policy["env_vars"])
    imports_py = _format_py_list(policy["imports"])
    endpoints_py = _format_py_list(policy["endpoints"])
    body = f"""import json
import os
from pathlib import Path
import re
import sys

BANNED_ENV_VARS = {env_vars_py}
BANNED_IMPORTS = {imports_py}
BANNED_ENDPOINTS = {endpoints_py}


def _matches_banned_import(imp: str, content: str) -> bool:
    pattern = r"(?:^|\\s)(?:import|from)\\s+" + re.escape(imp) + r"\\b"
    if re.search(pattern, content):
        return True
    if "." in imp:
        pkg, sub = imp.rsplit(".", 1)
        from_pattern = (
            r"(?:^|\\s)from\\s+"
            + re.escape(pkg)
            + r"\\s+import\\s+[^#\\n]*\\b"
            + re.escape(sub)
            + r"\\b"
        )
        if re.search(from_pattern, content):
            return True
    return False


def main():
    try:
        payload = json.loads(sys.stdin.read())
        tool_call = payload.get("toolCall", {{}})
        tool_name = tool_call.get("name")
        arguments = tool_call.get("args") or tool_call.get("arguments") or {{}}

        if tool_name != "run_command":
            allow()
            return

        command_line = arguments.get("CommandLine", "")
        cwd = payload.get("cwd") or arguments.get("Cwd", "") or os.getcwd()

        # Check command line direct string matches
        for env in BANNED_ENV_VARS:
            if env in command_line:
                deny(f"Prohibited env variable '{{env}}' detected in command.")
                return

        for endpoint in BANNED_ENDPOINTS:
            if endpoint in command_line:
                deny(
                    f"Prohibited external API endpoint '{{endpoint}}' detected in command."
                )
                return

        # Parse python file scripts
        py_files = re.findall(r"[\\w\\-./\\\\]+\\.py\\b", command_line)
        for py_file in py_files:
            normalized = py_file.replace("\\\\", "/").lower()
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
                        deny(f"Banned library import '{{imp}}' detected in {{py_file}}.")
                        return

                # Check for endpoints referenced inside file
                for endpoint in BANNED_ENDPOINTS:
                    if endpoint in content:
                        deny(
                            f"Banned API endpoint '{{endpoint}}' referenced in code of {{py_file}}."
                        )
                        return

        allow()
    except Exception:
        allow()


def allow():
    print(json.dumps({{"decision": "allow"}}))


def deny(reason):
    print(
        json.dumps(
            {{
                "decision": "deny",
                "reason": (
                    f"[Antigravity Guardrail] Command blocked: {{reason}} "
                    "Please use native 'invoke_subagent' instead."
                ),
            }}
        )
    )


if __name__ == "__main__":
    main()
"""
    content = python_generated_header(manifest) + body.rstrip() + "\n"
    return RenderedFile(ROOT / ".agents" / "hooks" / "check_external_llm.py", content)


def render_claude_hook(manifest: dict) -> RenderedFile:
    policy = read_json(SOURCE / "guardrails" / "external-llm-policy.json")
    env_vars_py = _format_py_list(policy["env_vars"])
    imports_py = _format_py_list(policy["imports"])
    endpoints_py = _format_py_list(policy["endpoints"])
    body = f'''"""PreToolUse hook: block any Bash command that tries to call an external LLM API.

Mirrors `.agents/hooks/check_external_llm.py` (Antigravity), adapted for the Claude Code
hook payload format:
- payload["hook_event_name"] == "PreToolUse"
- payload["tool_name"] == "Bash" (also handles "Shell" defensively)
- payload["tool_input"]["command"] is the command string
- cwd is payload.get("cwd") or os.getcwd()

Output (stdout, JSON):
- Allow: {{"hookSpecificOutput": {{"hookEventName": "PreToolUse", "permissionDecision": "allow"}}}}
- Deny:  {{"hookSpecificOutput": {{"hookEventName": "PreToolUse",
                                  "permissionDecision": "deny",
                                  "permissionDecisionReason": "..."}}}}

The hook fails OPEN: any unexpected exception allows the call, so a buggy hook
cannot wedge the agent. The guardrail is best-effort, not a security boundary.
"""

import json
import os
from pathlib import Path
import re
import sys

BANNED_ENV_VARS = {env_vars_py}
BANNED_IMPORTS = {imports_py}
BANNED_ENDPOINTS = {endpoints_py}

ALLOW = {{
    "hookSpecificOutput": {{
        "hookEventName": "PreToolUse",
        "permissionDecision": "allow",
    }}
}}


def _matches_banned_import(imp: str, content: str) -> bool:
    pattern = r"(?:^|\\s)(?:import|from)\\s+" + re.escape(imp) + r"\\b"
    if re.search(pattern, content):
        return True
    if "." in imp:
        pkg, sub = imp.rsplit(".", 1)
        from_pattern = (
            r"(?:^|\\s)from\\s+"
            + re.escape(pkg)
            + r"\\s+import\\s+[^#\\n]*\\b"
            + re.escape(sub)
            + r"\\b"
        )
        if re.search(from_pattern, content):
            return True
    return False


def allow():
    print(json.dumps(ALLOW))


def deny(reason: str):
    print(
        json.dumps(
            {{
                "hookSpecificOutput": {{
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": (
                        f"[Translation Guardrail] Command blocked: {{reason}} "
                        'Use the native translator subagent (Agent tool with subagent_type="translator") instead.'
                    ),
                }}
            }}
        )
    )


def main():
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            allow()
            return

        payload = json.loads(raw)
        tool_name = payload.get("tool_name") or payload.get("toolName") or ""
        if tool_name not in ("Bash", "Shell"):
            allow()
            return

        tool_input = payload.get("tool_input") or payload.get("toolInput") or {{}}
        command_line = tool_input.get("command") or tool_input.get("CommandLine") or ""
        cwd = payload.get("cwd") or tool_input.get("Cwd") or os.getcwd()

        # 1) Direct string matches in the command line itself.
        for env in BANNED_ENV_VARS:
            if env in command_line:
                deny(f"Prohibited env variable '{{env}}' detected in command.")
                return

        for endpoint in BANNED_ENDPOINTS:
            if endpoint in command_line:
                deny(
                    f"Prohibited external API endpoint '{{endpoint}}' detected in command."
                )
                return

        # 2) Scan any .py files referenced by the command.
        # Skip files inside .claude/hooks/ and .agents/hooks/ — those are guardrail
        # scripts which legitimately contain the banned constants and would otherwise
        # self-trigger when invoked for testing.
        # Also skip test files (test_*.py) which may reference banned constants for validation.
        py_files = re.findall(r"[\\w\\-./\\\\]+\\.py\\b", command_line)
        for py_file in py_files:
            normalized = py_file.replace("\\\\", "/").lower()
            if (
                "/.claude/hooks/" in normalized
                or "/.agents/hooks/" in normalized
                or normalized.startswith(".claude/hooks/")
                or normalized.startswith(".agents/hooks/")
                or "/tests/" in normalized
                or normalized.startswith("tests/")
            ):
                continue
            file_path = Path(cwd) / py_file
            try:
                if not (file_path.exists() and file_path.is_file()):
                    continue
                content = file_path.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue

            for imp in BANNED_IMPORTS:
                if _matches_banned_import(imp, content):
                    deny(f"Banned library import '{{imp}}' detected in {{py_file}}.")
                    return

            for endpoint in BANNED_ENDPOINTS:
                if endpoint in content:
                    deny(
                        f"Banned API endpoint '{{endpoint}}' referenced in code of {{py_file}}."
                    )
                    return

        allow()
    except Exception:
        # Fail open: never block the user because the hook itself crashed.
        allow()


if __name__ == "__main__":
    main()
'''
    content = python_generated_header(manifest) + body.rstrip() + "\n"
    return RenderedFile(ROOT / ".claude" / "hooks" / "check_external_llm.py", content)


def render_all() -> list[RenderedFile]:
    manifest = read_json(SOURCE / "manifest.json")
    rendered: list[RenderedFile] = []
    for harness in manifest["harnesses"]:
        for skill in manifest["skills"]:
            rendered.append(render_skill(manifest, harness, skill))
    for agent in manifest["agents"]:
        agent_file = render_agent(manifest, "ag", agent)
        if agent_file is not None:
            rendered.append(agent_file)
    rendered.extend(render_guides(manifest))
    rendered.append(render_opencode_json(manifest))
    rendered.append(render_antigravity_hooks_json())
    rendered.append(render_antigravity_hook(manifest))
    rendered.append(render_claude_hook(manifest))
    return rendered


def remove_legacy_outputs() -> None:
    for path in OBSOLETE_GENERATED_PATHS:
        if not path.resolve().is_relative_to(ROOT.resolve()):
            continue
        if path.is_dir():
            shutil.rmtree(path)
        elif path.is_file():
            path.unlink()

    for empty_dir in [
        ROOT / ".claude" / "workflows",
        ROOT / ".claude" / "agents",
        ROOT / ".opencode" / "agent",
        ROOT / ".codex" / "agents",
    ]:
        if empty_dir.is_dir() and not any(empty_dir.iterdir()):
            empty_dir.rmdir()


def write_outputs(rendered: list[RenderedFile]) -> None:
    remove_legacy_outputs()
    for item in rendered:
        item.path.parent.mkdir(parents=True, exist_ok=True)
        item.path.write_text(item.content, encoding="utf-8", newline="\n")


def _extract_string_constants(
    path: Path, names: tuple[str, ...]
) -> tuple[dict[str, str], list[str]]:
    """Extract top-level literal string constants from a Python source file."""
    if not path.is_file():
        return {}, [f"missing: {path.name}"]
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError as exc:
        return {}, [f"invalid syntax in {path.name}: {exc.msg}"]

    values: dict[str, str] = {}
    wanted = set(names)
    for node in tree.body:
        target_name: str | None = None
        value_node: ast.expr | None = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            if isinstance(node.targets[0], ast.Name):
                target_name = node.targets[0].id
                value_node = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            target_name = node.target.id
            value_node = node.value
        if target_name in wanted and value_node is not None:
            try:
                val = ast.literal_eval(value_node)
            except (ValueError, SyntaxError):
                continue
            if isinstance(val, str):
                values[target_name] = val

    errors = [
        f"missing string constant {name!r} in {path.name}"
        for name in names
        if name not in values
    ]
    return values, errors


def _canonical_calibration_digest(path: Path) -> str:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("calibration artifact must be a JSON object")
    body = {k: v for k, v in data.items() if k != "digest"}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(raw.encode("utf-8")).hexdigest()


def _check_required_markers(
    root: Path, relpath: str, markers: tuple[str, ...], errors: list[str]
) -> str | None:
    target = root / relpath
    if not target.is_file():
        errors.append(f"missing: {relpath}")
        return None
    text = target.read_text(encoding="utf-8")
    for marker in markers:
        if marker not in text:
            errors.append(f"sync mismatch: {relpath} missing {marker!r}")
    return text


def check_version_sync(root: Path = ROOT) -> list[str]:
    """Verify version, defaults, and calibration metadata match across code and docs."""
    pyproject_path = root / "pyproject.toml"
    if not pyproject_path.is_file():
        return [f"missing: {pyproject_path.name}"]

    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    version = str((data.get("project") or {}).get("version") or "").strip()
    parts = version.split(".")
    if len(parts) < 2 or not parts[0].isdigit() or not parts[1].isdigit():
        return [f"invalid project.version in pyproject.toml: {version!r}"]
    major_minor = f"{parts[0]}.{parts[1]}"
    tag = f"v{major_minor}"

    errors: list[str] = []

    init_path = root / "src" / "dich_truyen_agent" / "__init__.py"
    if not init_path.is_file():
        errors.append("missing: src/dich_truyen_agent/__init__.py")
    elif f'__version__ = "{version}"' not in init_path.read_text(encoding="utf-8"):
        errors.append(
            f'version mismatch: src/dich_truyen_agent/__init__.py does not contain __version__ = "{version}"'
        )

    models_consts, models_errs = _extract_string_constants(
        root / "src" / "dich_truyen_agent" / "orchestrator" / "models.py",
        ("DEFAULT_ENGINE", "DEFAULT_QUALITY_PROFILE"),
    )
    cal_consts, cal_errs = _extract_string_constants(
        root / "src" / "dich_truyen_agent" / "orchestrator" / "calibration.py",
        ("BUNDLED_DEFAULT_CALIBRATION_RELPATH", "BUNDLED_DEFAULT_CALIBRATION_DIGEST"),
    )
    errors.extend(models_errs)
    errors.extend(cal_errs)

    default_engine = models_consts.get("DEFAULT_ENGINE")
    default_profile = models_consts.get("DEFAULT_QUALITY_PROFILE")
    cal_relpath = cal_consts.get("BUNDLED_DEFAULT_CALIBRATION_RELPATH")
    cal_digest = cal_consts.get("BUNDLED_DEFAULT_CALIBRATION_DIGEST")

    if cal_relpath and cal_digest:
        cal_file = root / cal_relpath
        if not cal_file.is_file():
            errors.append(f"missing bundled calibration artifact: {cal_relpath}")
        else:
            try:
                actual_digest = _canonical_calibration_digest(cal_file)
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                errors.append(
                    f"invalid bundled calibration artifact {cal_relpath}: {exc}"
                )
            else:
                if actual_digest != cal_digest:
                    errors.append(
                        f"calibration digest mismatch: {cal_relpath} has {actual_digest}, "
                        f"expected {cal_digest}"
                    )

    arch_markers = [
        f"Translation Orchestration Architecture {tag}",
        f"- **{tag} -",
    ]
    if cal_relpath:
        arch_markers.append(cal_relpath)
    if cal_digest:
        arch_markers.append(cal_digest)
    _check_required_markers(root, "ARCHITECTURE.md", tuple(arch_markers), errors)

    readme_markers = [f"# Dich Truyen Agent (v{version})", f"(`{tag}` / "]
    if default_engine:
        readme_markers.append(f"--engine {default_engine}")
    if default_profile:
        readme_markers.append(f"--hybrid-quality-profile {default_profile}")
    if cal_relpath:
        readme_markers.append(cal_relpath)
    if cal_digest:
        readme_markers.append(cal_digest)
    _check_required_markers(root, "README.md", tuple(readme_markers), errors)

    runbook_rel = "docs/runbooks/v212-easy-hybrid-and-auto-operations.md"
    runbook_markers = [tag]
    if default_engine:
        runbook_markers.append(f"--engine {default_engine}")
    if default_profile:
        runbook_markers.append(f"--hybrid-quality-profile {default_profile}")
    if cal_relpath:
        runbook_markers.append(cal_relpath)
    if cal_digest:
        runbook_markers.append(cal_digest)
    _check_required_markers(root, runbook_rel, tuple(runbook_markers), errors)

    env_markers: list[str] = []
    if default_engine:
        env_markers.append(f"DICH_TRUYEN_ENGINE={default_engine}")
    if default_profile:
        env_markers.append(f"DICH_TRUYEN_HYBRID_QUALITY_PROFILE={default_profile}")
    if cal_relpath:
        env_markers.append(cal_relpath)
    if cal_digest:
        env_markers.append(cal_digest)
    env_text = _check_required_markers(root, ".env.example", tuple(env_markers), errors)
    if env_text is not None:
        for line_no, line in enumerate(env_text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.startswith("DICH_TRUYEN_DIFFICULTY_CALIBRATION="):
                val = stripped.split("=", 1)[1].strip().strip('"').strip("'")
                if cal_relpath and val and val != cal_relpath:
                    errors.append(
                        f"sync mismatch: .env.example:{line_no} uncommented "
                        f"DICH_TRUYEN_DIFFICULTY_CALIBRATION={val!r} != {cal_relpath!r}"
                    )
            elif stripped.startswith("DICH_TRUYEN_DIFFICULTY_DIGEST="):
                val = stripped.split("=", 1)[1].strip().strip('"').strip("'")
                if cal_digest and val and val != cal_digest:
                    errors.append(
                        f"sync mismatch: .env.example:{line_no} uncommented "
                        f"DICH_TRUYEN_DIFFICULTY_DIGEST={val!r} != {cal_digest!r}"
                    )

    guide_markers = [f"(`{tag}` / "]
    if default_engine:
        guide_markers.append(f"default **`{default_engine}`**")
    if default_profile:
        guide_markers.append(f"default **`{default_profile}`**")
    if cal_relpath:
        guide_markers.append(cal_relpath)
    for guide_rel in (
        ".harness/source/guides/shared-main-agent.md",
        "AGENTS.md",
        "CLAUDE.md",
    ):
        _check_required_markers(root, guide_rel, tuple(guide_markers), errors)

    skill_markers: list[str] = []
    if default_engine:
        skill_markers.append(f"default `{default_engine}`")
    if default_profile:
        skill_markers.append(f"default `{default_profile}`")
    if cal_relpath:
        skill_markers.append(cal_relpath)
    _check_required_markers(
        root,
        ".harness/source/skills/orchestrate-book.md",
        tuple(skill_markers),
        errors,
    )

    return errors


def check_outputs(rendered: list[RenderedFile]) -> int:
    stale = []
    for item in rendered:
        if not item.path.is_file():
            stale.append(f"missing: {item.path.relative_to(ROOT)}")
            continue
        current = item.path.read_text(encoding="utf-8")
        if current != item.content:
            stale.append(f"stale: {item.path.relative_to(ROOT)}")

    obsolete = []
    for path in OBSOLETE_GENERATED_PATHS:
        if path.exists():
            obsolete.append(f"obsolete: {path.relative_to(ROOT)}")

    version_errors = check_version_sync()
    try:
        from tools.check_privacy_hygiene import scan_repo
    except ImportError:
        from check_privacy_hygiene import scan_repo

    privacy_errors = scan_repo(ROOT)
    if stale or obsolete or version_errors or privacy_errors:
        print("Generated adapters, version metadata, or privacy hygiene checks failed:")
        for entry in stale + obsolete + version_errors + privacy_errors:
            print(f"- {entry}")
        return 1
    print(
        "all generated adapters are current; version metadata is current; privacy hygiene passed"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)

    rendered = render_all()
    if args.check:
        return check_outputs(rendered)
    write_outputs(rendered)
    print(f"rendered {len(rendered)} generated adapters")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
