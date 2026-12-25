# Hybrid Mechanical Hardening (`v2.11.2`) & Step 3.0 LoRA Gate Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship `v2.11.2` mechanical hardening (compact 1-line local glossary, split-script token estimator, `28,815`-token East-Asian `logit_bias` blocking CJK+Hangul+Kana, scene-divider normalization, dropped-content completeness gate, `--llama-lora`, and `--llama-mtp-model none`), build the standalone pure-Python PEFT `.safetensors` → GGUF v3 LoRA converter (`tools/convert_gemma4_lora.py`) and Step 3.0 matrix benchmarker (`tools/local_benchmark/lora_smoketest.py`), verify `Ch.1081` on an isolated shadow workspace, and run the port-`1239` Step 3.0 Go/No-Go smoke-test (`$0`, `0` `agy` quota).

**Architecture:** All domain artifacts (`state.yaml`, `chapters.yaml`, `translations/`, `glossary.yaml`, `reports/`) and `--engine agy` remain unchanged. `gguf_vocab.py` widens the vocab regex to CJK+Hangul+Kana (`28,815` tokens); `hybrid_quality.py` scans foreign East-Asian scripts, normalizes scene dividers, and detects dropped content (`ratio < 2.20` or `< 50%` prose paragraphs); `hybrid.py` sends a compact 1-line glossary exclusively to `llama-server` (keeping YAML for `agy`); `models.py`/`cli.py`/`orchestrator.py`/`llama_server.py` add `--llama-lora` and `"none"` sentinel disabling for `--llama-mtp-model`/`--llama-lora`; `tools/convert_gemma4_lora.py` converts PEFT/Unsloth `.safetensors` directly into 32-byte-aligned `F16` GGUF v3 adapters using the local base `.gguf` header; `tools/local_benchmark/lora_smoketest.py` runs `C0`, `C1`, `C2a/b/c`, `C3a/b`, and `C4` on port `1239`.

**Tech Stack:** Python 3.13+, `pydantic>=2.13`, `pyyaml>=6.0`, `httpx>=0.28`, stdlib `struct`/`json`/`math`/`re`/`pathlib`/`random`, `llama-server b13689` (CUDA) + `gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf` + `mtp-gemma-4-26B-A4B-it.gguf`, `pytest>=9`, `ruff>=0.15`.

**Spec:** `docs/superpowers/specs/2026-12-25-v2112-mechanical-hardening-and-step30-lora-gate-design.md`

---

## Windows PowerShell Environment

Run every CLI command in this plan with:

```powershell
$env:PYTHONUTF8=1
$env:UV_CACHE_DIR="$PWD\.uv-cache"
```

---

## File Structure

- Modify: `src/dich_truyen_agent/orchestrator/runners/gguf_vocab.py` — export `EAST_ASIAN_SCRIPT_RE` covering CJK Unified/ExtA/Compat + Hangul + Hiragana/Katakana (`28,815` tokens on Gemma 4), keeping `extract_cjk_token_ids` and `load_cjk_logit_bias` backward-compatible.
- Modify: `src/dich_truyen_agent/orchestrator/hybrid_quality.py` — export `FOREIGN_EAST_ASIAN_RE`, switch residue scanning to it, add `normalize_scene_dividers(raw_text, translated_text)`, add `dropped_content: bool = False` and `missing_scene_dividers: int = 0` to `ChunkVerificationResult`, and enforce the `raw_cjk >= 1000` completeness gate.
- Modify: `src/dich_truyen_agent/orchestrator/models.py` — add `llama_lora: str | None = None` and `"none"/"off"/"false"/"0" -> None` sentinel parsing for `llama_mtp_model` and `llama_lora`.
- Modify: `src/dich_truyen_agent/cli.py` — add `--llama-lora` flag and wire it into both fresh start and `--resume` `hybrid_overrides`.
- Modify: `src/dich_truyen_agent/orchestrator/orchestrator.py` — restore `llama_lora` on `--resume` and guard `"llama_mtp_model" in hybrid_overrides` / `"llama_lora" in hybrid_overrides` against `.env` re-enabling explicitly disabled settings.
- Modify: `src/dich_truyen_agent/orchestrator/runners/llama_server.py` — add `_estimate_prompt_tokens(text)`, drop ```` ```yaml ```` fence around `Glossary Context`, add rule `4.` (complete translation + preserve `————` dividers), add `llama_lora` validation (`LlamaServerUnavailableError` if missing) and `--lora <path>` emission.
- Modify: `src/dich_truyen_agent/orchestrator/hybrid.py` — add `_format_local_glossary_compact(ctx)` for `llama-server` calls (preserving `_format_glossary_yaml` for `agy`), pass `llama_lora=config.llama_lora`, call `normalize_scene_dividers` inside `_postprocess_chunk_text`.
- Modify: `pyproject.toml`, `uv.lock`, `src/dich_truyen_agent/__init__.py`, `.env.example`, `ARCHITECTURE.md`, `.harness/source/guides/shared-main-agent.md` + regenerate `AGENTS.md`, `CLAUDE.md` — bump version `2.11.1 -> 2.11.2`.
- Create: `tools/convert_gemma4_lora.py` — standalone pure-Python PEFT/Unsloth `.safetensors` (`BF16`/`F16`/`F32`) → GGUF v3 `F16` LoRA adapter converter CLI using local base `.gguf` header (strictly rejecting `vision_tower`/`embed_vision`/`audio_tower`, supporting 2D Dense & 3D MoE Experts).
- Create: `tools/local_benchmark/lora_smoketest.py` — Step 3.0 synthetic PEFT generator, converter E2E harness, `--moe-cache-mib` log parser, port-`1239` A/B matrix runner (`C0`, `C1`, `C2a/b/c`, `C3a/b`, `C4`), and `select_phase3_recommendation`.
- Modify: `tests/test_gguf_vocab.py`, `tests/test_hybrid_quality.py`, `tests/test_orchestrator_models.py`, `tests/test_llama_server_runner.py`, `tests/test_hybrid_orchestrator.py`.
- Create: `tests/test_convert_gemma4_lora.py`, `tests/test_lora_smoketest.py`.
- Create: `docs/benchmarks/2026-12-25-gemma4-26b-step30-lora-smoketest.md` — combined `Ch.1081` verification + Step 3.0 LoRA matrix Go/No-Go report.

---

### Task 1: `28,815`-Token East-Asian `logit_bias`, Foreign-Script Residue Check, Scene-Divider Normalizer & Dropped-Content Gate

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/runners/gguf_vocab.py`
- Modify: `src/dich_truyen_agent/orchestrator/hybrid_quality.py`
- Modify: `tests/test_gguf_vocab.py`
- Modify: `tests/test_hybrid_quality.py`

- [ ] **Step 1: Write failing tests in `tests/test_gguf_vocab.py` and `tests/test_hybrid_quality.py`**

Append to `tests/test_gguf_vocab.py`:

```python
def test_extract_cjk_token_ids_blocks_hangul_and_kana() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        clear_cjk_logit_bias_cache()
        tokens = [
            "Trần",   # 0: Vietnamese
            "숙",     # 1: Hangul syllable
            "ㄱ",     # 2: Hangul compat jamo
            "あ",     # 3: Hiragana
            "ア",     # 4: Katakana
            "剑",     # 5: CJK Unified
            "<0xEC>", # 6: raw byte token (excluded)
            "。",     # 7: fullwidth punctuation (excluded)
            "————",   # 8: em-dash divider (excluded)
        ]
        gguf = _write_synthetic_gguf_v3(Path(td) / "ea.gguf", tokens)
        assert extract_cjk_token_ids(gguf) == (1, 2, 3, 4, 5)
```

Append to `tests/test_hybrid_quality.py`:

```python
def test_verify_chunk_flags_hangul_and_kana_residue() -> None:
    ctx = GlossaryContext(chapter_id=1077, terms={})
    raw = "星" * 300
    vi = "Vị danh 숙 (túc) và あいう bước đi trong đêm dài. " * 22
    ver = verify_chunk_translation(raw, vi, ctx, is_continuation=True)
    assert ver.ok is False
    assert ver.cjk_char_count >= 4
    assert any("cjk_residue:숙" in bl["reason"] for bl in ver.bad_lines)


def test_normalize_scene_dividers_rewrites_stars_when_raw_uses_emdash() -> None:
    from dich_truyen_agent.orchestrator.hybrid_quality import normalize_scene_dividers

    raw = "甲段。\n\n————\n\n乙段。"
    vi = "Đoạn A.\n\n***\n\nĐoạn B.\n\n---\n\nĐoạn C."
    assert (
        normalize_scene_dividers(raw, vi)
        == "Đoạn A.\n\n————\n\nĐoạn B.\n\n————\n\nĐoạn C."
    )
    # Do not rewrite when raw itself uses ***
    raw_stars = "甲段。\n\n***\n\n乙段。"
    assert normalize_scene_dividers(raw_stars, vi) == vi


def test_verify_chunk_dropped_content_gate_and_missing_dividers() -> None:
    ctx = GlossaryContext(chapter_id=85, terms={})
    raw_paras = ["甲" * 120] * 10 + ["————"] + ["乙" * 120] * 2
    raw = "\n\n".join(raw_paras)  # 1,440 CJK, 12 prose paras, 1 divider

    # Summarized short output (< 2.20 chars/CJK) -> dropped_content=True, length_ratio_ok=False
    too_short = "\n\n".join(["Đoạn văn ngắn ngủi tóm tắt."] * 12)
    ver_short = verify_chunk_translation(raw, too_short, ctx, is_continuation=True)
    assert ver_short.ok is False
    assert ver_short.dropped_content is True
    assert ver_short.length_ratio_ok is False
    assert "dropped_content" in ver_short.reasons
    assert ver_short.missing_scene_dividers == 1

    # Merged/dropped paragraphs (< 50% of 12 prose paras = < 6) even with enough chars -> dropped_content=True
    few_paras = "\n\n".join(["Một đoạn rất dài kể lại chuyện xưa. " * 35] * 4)
    ver_paras = verify_chunk_translation(raw, few_paras, ctx, is_continuation=True)
    assert ver_paras.ok is False
    assert ver_paras.dropped_content is True
    assert ver_paras.length_ratio_ok is False
    assert "dropped_content" in ver_paras.reasons

    # Healthy output passes while missing_scene_dividers stays diagnostic-only
    healthy = "\n\n".join(["Trần Bình An chậm rãi bước qua con ngõ nhỏ vắng lặng này. " * 7] * 12)
    ver_ok = verify_chunk_translation(raw, healthy, ctx, is_continuation=True)
    assert ver_ok.ok is True
    assert ver_ok.dropped_content is False
    assert ver_ok.missing_scene_dividers == 1
```

- [ ] **Step 2: Run tests to verify they fail**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_gguf_vocab.py::test_extract_cjk_token_ids_blocks_hangul_and_kana tests/test_hybrid_quality.py::test_verify_chunk_flags_hangul_and_kana_residue tests/test_hybrid_quality.py::test_normalize_scene_dividers_rewrites_stars_when_raw_uses_emdash tests/test_hybrid_quality.py::test_verify_chunk_dropped_content_gate_and_missing_dividers -v
```
Expected: FAIL

- [ ] **Step 3: Implement minimal edits in `gguf_vocab.py` and `hybrid_quality.py`**

In `src/dich_truyen_agent/orchestrator/runners/gguf_vocab.py`, replace `_CJK_VOCAB_RE` with:

```python
EAST_ASIAN_SCRIPT_RE = re.compile(
    r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"  # CJK Unified + Ext A + Compat
    r"\u1100-\u11ff\u3130-\u318f\ua960-\ua97f\uac00-\ud7af\ud7b0-\ud7ff"  # Hangul
    r"\u3040-\u309f\u30a0-\u30ff\u31f0-\u31ff]"  # Hiragana + Katakana
)
_CJK_VOCAB_RE = EAST_ASIAN_SCRIPT_RE
```

In `src/dich_truyen_agent/orchestrator/hybrid_quality.py`:
- Import `EAST_ASIAN_SCRIPT_RE` from `dich_truyen_agent.orchestrator.runners.gguf_vocab` and alias `FOREIGN_EAST_ASIAN_RE = EAST_ASIAN_SCRIPT_RE`.
- Add divider regexes and helper:
```python
_EMDASH_DIVIDER_RE = re.compile(r"^[ \t]*[—─]{3,}[ \t]*$")
_ALT_DIVIDER_RE = re.compile(r"^[ \t]*(?:[*＊]{3,}|-{3,})[ \t]*$")


def _is_divider_line(line: str) -> bool:
    return bool(_EMDASH_DIVIDER_RE.match(line) or _ALT_DIVIDER_RE.match(line))


def _count_prose_paragraphs(text: str) -> int:
    return sum(
        1
        for line in re.split(r"\r?\n+", text)
        if line.strip() and not _is_divider_line(line)
    )


def _count_scene_dividers(text: str) -> int:
    return sum(1 for line in text.splitlines() if _is_divider_line(line))


def normalize_scene_dividers(raw_text: str, translated_text: str) -> str:
    """Rewrite standalone *** / --- dividers to ———— when raw_text exclusively uses em-dash dividers."""
    if not raw_text or not translated_text:
        return translated_text
    raw_lines = raw_text.splitlines()
    has_emdash = any(_EMDASH_DIVIDER_RE.match(ln) for ln in raw_lines)
    has_alt = any(_ALT_DIVIDER_RE.match(ln) for ln in raw_lines)
    if not has_emdash or has_alt:
        return translated_text
    out_lines: list[str] = []
    for line in translated_text.splitlines(keepends=True):
        ending = ""
        if line.endswith("\r\n"):
            core, ending = line[:-2], "\r\n"
        elif line.endswith(("\n", "\r")):
            core, ending = line[:-1], line[-1]
        else:
            core = line
        if _ALT_DIVIDER_RE.match(core):
            out_lines.append("————" + ending)
        else:
            out_lines.append(line)
    return "".join(out_lines)
```
- Extend `ChunkVerificationResult`:
```python
    dropped_content: bool = False
    missing_scene_dividers: int = 0
```
- In `verify_chunk_translation()`:
  - Replace `CJK_IDEOGRAPH_RE.finditer(translated_text)` with `FOREIGN_EAST_ASIAN_RE.finditer(translated_text)`.
  - Compute `missing_scene_dividers = max(0, _count_scene_dividers(raw_text) - _count_scene_dividers(translated_text))`.
  - After the existing `length_ratio` check, add:
```python
    dropped_content = False
    if raw_cjk >= 1000 and translated_text.strip():
        vi_body = translated_text
        if not is_continuation and lines and lines[0].lstrip().startswith("# "):
            body_start = 2 if len(lines) >= 2 and lines[1] == "" else 1
            vi_body = "\n".join(lines[body_start:])
        raw_prose_paras = _count_prose_paragraphs(raw_text)
        vi_prose_paras = _count_prose_paragraphs(vi_body)
        vi_body_len = len(vi_body.strip())
        if (vi_body_len / raw_cjk < 2.20) or (
            raw_prose_paras >= 8
            and vi_prose_paras < max(2, math.floor(raw_prose_paras * 0.50))
        ):
            dropped_content = True
            length_ratio_ok = False
            reasons.append("dropped_content")
```
  - Pass `dropped_content=dropped_content` and `missing_scene_dividers=missing_scene_dividers` to `ChunkVerificationResult(...)`.

- [ ] **Step 4: Run tests to verify they pass**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_gguf_vocab.py tests/test_hybrid_quality.py -v
```
Expected: PASS

- [ ] **Step 5: Commit**

```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
git add src/dich_truyen_agent/orchestrator/runners/gguf_vocab.py src/dich_truyen_agent/orchestrator/hybrid_quality.py tests/test_gguf_vocab.py tests/test_hybrid_quality.py
git commit -m "feat(v2.11.2): expand logit_bias to CJK+Hangul+Kana, normalize dividers, and add dropped-content gate"
```

---

### Task 2: Compact 1-Line Local Glossary, Split-Script Token Estimator, `--llama-lora` & `--llama-mtp-model none`

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/models.py`
- Modify: `src/dich_truyen_agent/cli.py`
- Modify: `src/dich_truyen_agent/orchestrator/orchestrator.py`
- Modify: `src/dich_truyen_agent/orchestrator/runners/llama_server.py`
- Modify: `src/dich_truyen_agent/orchestrator/hybrid.py`
- Modify: `tests/test_orchestrator_models.py`
- Modify: `tests/test_llama_server_runner.py`
- Modify: `tests/test_hybrid_orchestrator.py`

- [ ] **Step 1: Write failing tests in `test_orchestrator_models.py`, `test_llama_server_runner.py`, and `test_hybrid_orchestrator.py`**

Append to `tests/test_orchestrator_models.py`:

```python
def test_resolve_hybrid_settings_lora_and_mtp_none(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "DICH_TRUYEN_LLAMA_MTP_MODEL=/env/mtp.gguf\n"
        "DICH_TRUYEN_LLAMA_LORA=/env/adapter.gguf\n",
        encoding="utf-8",
    )
    default_resolved = OrchestratorConfig.resolve_hybrid_settings(env_file=env_file)
    assert default_resolved["llama_mtp_model"] == "/env/mtp.gguf"
    assert default_resolved["llama_lora"] == "/env/adapter.gguf"

    disabled = OrchestratorConfig.resolve_hybrid_settings(
        explicit_llama_mtp_model="none",
        explicit_llama_lora="off",
        env_file=env_file,
    )
    assert disabled["llama_mtp_model"] is None
    assert disabled["llama_lora"] is None

    legacy = RunPolicy.model_validate({"engine": "hybrid"})
    assert legacy.llama_lora is None
```

Append to `tests/test_llama_server_runner.py`:

```python
def test_manager_lora_flag_and_missing_file_error(tmp_path: Path) -> None:
    exe = tmp_path / "llama-server.exe"
    model = tmp_path / "model.gguf"
    lora = tmp_path / "adapter.lora.gguf"
    exe.write_bytes(b"bin")
    model.write_bytes(b"mod")
    lora.write_bytes(b"lora")

    mgr = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        llama_bin=exe,
        llama_model=model,
        llama_lora=lora,
        n_cpu_moe=None,
        ram_gib_detector=lambda: 64.0,
    )
    cmd = mgr.build_command()
    idx = cmd.index("--lora")
    assert cmd[idx + 1] == str(lora)

    mgr_missing = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        llama_bin=exe,
        llama_model=model,
        llama_lora=tmp_path / "missing.lora.gguf",
        autostart=True,
        transport=httpx.MockTransport(lambda req: httpx.Response(503)),
    )
    with pytest.raises(LlamaServerUnavailableError, match="LoRA adapter not found"):
        mgr_missing.start()


def test_estimate_prompt_tokens_distinguishes_east_asian_vs_vietnamese() -> None:
    from dich_truyen_agent.orchestrator.runners.llama_server import (
        _estimate_prompt_tokens,
    )

    cjk_text = "剑" * 3000
    vi_text = "Trần Bình An bước đi " * 150  # 3,150 chars Latin/Vietnamese
    assert _estimate_prompt_tokens(cjk_text) > _estimate_prompt_tokens(vi_text)
    assert _estimate_prompt_tokens(vi_text) < 1500
    assert _estimate_prompt_tokens(cjk_text) >= 2800
```

Append to `tests/test_hybrid_orchestrator.py`:

```python
def test_format_local_glossary_compact_omits_notes_and_highlights_pronouns() -> None:
    from dich_truyen_agent.models import GlossaryContext, GlossaryContextTerm
    from dich_truyen_agent.orchestrator.hybrid import _format_local_glossary_compact

    ctx = GlossaryContext(
        chapter_id=1081,
        terms={
            "钟倩": GlossaryContextTerm(
                translation="Chung Thiến",
                category="character",
                narrator_pronoun="hắn",
                dialogue_pronouns="ta / ngươi",
                rejected_aliases=["Chung Thiên"],
                note="Một ghi chú rất dài không cần gửi cho mô hình local." * 10,
            ),
            "骊珠洞天": GlossaryContextTerm(
                translation="Ly Châu Động Thiên",
                category="location",
                note="Ghi chú dài.",
            ),
        },
    )
    compact = _format_local_glossary_compact(ctx)
    assert "```yaml" not in compact
    assert "ghi chú rất dài" not in compact
    assert (
        "- 钟倩 => Chung Thiến (character; ngôi kể: hắn; thoại: ta / ngươi; cấm: Chung Thiên)"
        in compact
    )
    assert "- 骊珠洞天 => Ly Châu Động Thiên (location)" in compact


def test_cli_llama_lora_and_mtp_none_forwarding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dich_truyen_agent import cli
    from dich_truyen_agent.orchestrator.models import RunOutcome

    ws = tmp_path / "ws"
    ws.mkdir()
    captured: dict[str, Any] = {}

    class _FakeOrch:
        def resume(
            self,
            workspace: Path,
            decision: Any = None,
            *,
            engine_override: str | None = None,
            hybrid_overrides: dict[str, Any] | None = None,
        ) -> RunOutcome:
            captured["engine_override"] = engine_override
            captured["hybrid_overrides"] = dict(hybrid_overrides or {})
            return RunOutcome(
                status="completed",
                run_id="r1",
                selected_span=("translate", "qa"),
                current_phase="qa",
                exit_code=0,
            )

    monkeypatch.setattr(cli, "BookOrchestrator", lambda: _FakeOrch())
    args = cli.build_parser().parse_args(
        [
            "orchestrate",
            "--workspace",
            str(ws),
            "--resume",
            "--engine",
            "hybrid",
            "--llama-mtp-model",
            "none",
            "--llama-lora",
            "/tmp/tien_hiep.lora.gguf",
        ]
    )
    out = cli.run_orchestrate(args)
    assert out.exit_code == 0
    assert captured["engine_override"] == "hybrid"
    assert captured["hybrid_overrides"]["llama_mtp_model"] is None
    assert captured["hybrid_overrides"]["llama_lora"] == "/tmp/tien_hiep.lora.gguf"
```

- [ ] **Step 2: Run tests to verify they fail**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_orchestrator_models.py::test_resolve_hybrid_settings_lora_and_mtp_none tests/test_llama_server_runner.py::test_manager_lora_flag_and_missing_file_error tests/test_llama_server_runner.py::test_estimate_prompt_tokens_distinguishes_east_asian_vs_vietnamese tests/test_hybrid_orchestrator.py::test_format_local_glossary_compact_omits_notes_and_highlights_pronouns tests/test_hybrid_orchestrator.py::test_cli_llama_lora_and_mtp_none_forwarding -v
```
Expected: FAIL

- [ ] **Step 3: Implement minimal edits across `models.py`, `cli.py`, `orchestrator.py`, `llama_server.py`, and `hybrid.py`**

1. **`src/dich_truyen_agent/orchestrator/models.py`:**
   - Add `llama_lora: str | None = None` to `OrchestratorConfig` and `RunPolicy` (and `RunPolicy.from_config`).
   - Add `explicit_llama_lora: str | None = None` to `resolve_hybrid_settings()`, plus sentinel helper:
```python
        def _pick_optional_path(explicit: str | None, key: str) -> str | None:
            raw = (
                explicit.strip()
                if explicit is not None and explicit.strip()
                else _read_env_value(key, env_file)
            )
            if raw is None:
                return None
            if raw.lower() in {"none", "off", "false", "0"}:
                return None
            return raw
```
     and use `_pick_optional_path` for both `"llama_mtp_model"` and `"llama_lora"`.

2. **`src/dich_truyen_agent/cli.py`:**
   - Add `orch.add_argument("--llama-lora", type=str, default=None)`.
   - In `hybrid_overrides` builder:
```python
    if getattr(args, "llama_mtp_model", None) is not None:
        raw_mtp = str(args.llama_mtp_model).strip()
        hybrid_overrides["llama_mtp_model"] = (
            None if raw_mtp.lower() in {"none", "off", "false", "0"} else raw_mtp
        )
    if getattr(args, "llama_lora", None) is not None:
        raw_lora = str(args.llama_lora).strip()
        hybrid_overrides["llama_lora"] = (
            None if raw_lora.lower() in {"none", "off", "false", "0"} else raw_lora
        )
```
   - Pass `explicit_llama_lora=getattr(args, "llama_lora", None)` into `OrchestratorConfig.resolve_hybrid_settings(...)` and `llama_lora=hybrid_cfg["llama_lora"]` into `OrchestratorConfig(...)`.

3. **`src/dich_truyen_agent/orchestrator/orchestrator.py`:**
   - Add `"llama_lora"` to the `policy` restore loop tuple and the `.env` fallback tuple.
   - Guard both `"llama_mtp_model"` and `"llama_lora"` in the `.env` fallback loop:
```python
                    elif k in ("llama_mtp_model", "llama_lora"):
                        explicit = bool(hybrid_overrides and k in hybrid_overrides)
                        if not explicit and not config_kwargs.get(k) and env_hybrid.get(k):
                            config_kwargs[k] = env_hybrid[k]
```

4. **`src/dich_truyen_agent/orchestrator/runners/llama_server.py`:**
   - Import `EAST_ASIAN_SCRIPT_RE` from `dich_truyen_agent.orchestrator.runners.gguf_vocab`.
   - Add helper:
```python
def _estimate_prompt_tokens(text: str) -> int:
    """Estimate prompt token count distinguishing East-Asian glyphs (~0.90) from Latin/Vietnamese (~0.34)."""
    east_asian = len(EAST_ASIAN_SCRIPT_RE.findall(text))
    other = max(0, len(text) - east_asian)
    return math.ceil(east_asian * 0.90 + other * 0.34) + 128
```
   - Add `llama_lora: Path | str | None = None` to `LlamaServerManager.__init__` storing `self.llama_lora = Path(llama_lora) if llama_lora else None`.
   - In `LlamaServerManager.start()` (after `llama_model` existence check):
```python
        if self.llama_lora is not None and not self.llama_lora.is_file():
            raise LlamaServerUnavailableError(
                f"llama-server LoRA adapter not found: {self.llama_lora}"
            )
```
   - In `LlamaServerManager.build_command()`:
```python
        if self.llama_lora is not None:
            cmd.extend(["--lora", str(self.llama_lora)])
```
   - In `LlamaServerRunner.translate_text()`:
     - Add rule `4. Dịch ĐẦY ĐỦ từng đoạn, không tóm tắt hay bỏ sót câu; giữ nguyên các dòng phân cảnh (ví dụ \`————\`).` to `system_parts`.
     - Replace `f"### Glossary Context\n```yaml\n{static_glossary_candidate}\n```"` with `f"### Glossary Context\n{static_glossary_candidate}"` (and same for fallback `glossary_context_text` in `user_parts`).
     - Replace `est_prompt_tokens = math.ceil((len(system_prompt) + len(user_content)) / 2.2) + 128` with `est_prompt_tokens = _estimate_prompt_tokens(system_prompt + "\n" + user_content)`.

5. **`src/dich_truyen_agent/orchestrator/hybrid.py`:**
   - Import `normalize_scene_dividers` from `dich_truyen_agent.orchestrator.hybrid_quality`.
   - Add `_format_local_glossary_compact(ctx: Any) -> str`:
```python
def _format_local_glossary_compact(ctx: Any) -> str:
    terms = getattr(ctx, "terms", None)
    if not terms:
        return ""
    lines: list[str] = []
    for term, entry in terms.items():
        meta: list[str] = [str(entry.category)]
        if entry.narrator_pronoun:
            meta.append(f"ngôi kể: {entry.narrator_pronoun}")
        if entry.dialogue_pronouns:
            meta.append(f"thoại: {entry.dialogue_pronouns}")
        if entry.rejected_aliases:
            meta.append("cấm: " + ", ".join(entry.rejected_aliases))
        lines.append(f"- {term} => {entry.translation} ({'; '.join(meta)})")
    return "\n".join(lines)
```
   - Pass `llama_lora=config.llama_lora` to `LlamaServerManager(...)` in `HybridTranslationPipeline.__init__`.
   - In `_postprocess_chunk_text`, accept optional `raw_text: str = ""` and call `cleaned = normalize_scene_dividers(raw_text, cleaned)` when `raw_text` is provided.
   - Use `_format_local_glossary_compact(chapter_ctx)` for `system_glossary_context_text` and `_format_local_glossary_compact(ctx)` for local `translate_text` & `repair_lines` (keeping `_format_glossary_yaml(ctx)` for `_escalate_chunk_to_agy`).

- [ ] **Step 4: Run tests to verify they pass**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_orchestrator_models.py tests/test_llama_server_runner.py tests/test_hybrid_orchestrator.py -v
```
Expected: PASS

- [ ] **Step 5: Commit**

```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
git add src/dich_truyen_agent/orchestrator/models.py src/dich_truyen_agent/cli.py src/dich_truyen_agent/orchestrator/orchestrator.py src/dich_truyen_agent/orchestrator/runners/llama_server.py src/dich_truyen_agent/orchestrator/hybrid.py tests/test_orchestrator_models.py tests/test_llama_server_runner.py tests/test_hybrid_orchestrator.py
git commit -m "feat(v2.11.2): add compact local glossary, split token estimator, --llama-lora, and MTP none toggle"
```

---

### Task 3: Bump Version to `2.11.2`, Update Docs / `.env.example`, Regenerate Adapters & Run 6 Quality Gates

**Files:**
- Modify: `pyproject.toml`, `uv.lock`, `src/dich_truyen_agent/__init__.py`, `tests/test_orchestrator_models.py`, `.env.example`, `ARCHITECTURE.md`, `.harness/source/guides/shared-main-agent.md`
- Regenerate: `AGENTS.md`, `CLAUDE.md`

- [ ] **Step 1: Update version metadata and docs**

- `pyproject.toml`: `version = "2.11.2"`
- `src/dich_truyen_agent/__init__.py`: `__version__ = "2.11.2"`
- `tests/test_orchestrator_models.py`: update `"2.11.1"` → `"2.11.2"` and `"dich-truyen-agent/2.11.1"` → `"dich-truyen-agent/2.11.2"`.
- `.env.example`: document `none` disables MTP and add `# DICH_TRUYEN_LLAMA_LORA=`.
- `ARCHITECTURE.md`: append concise `v2.11.2` sub-bullet under `v2.11`.
- `.harness/source/guides/shared-main-agent.md`: note `--llama-lora` and `--llama-mtp-model none` in the `--engine <agy|hybrid>` bullet.

- [ ] **Step 2: Refresh lockfile, sync adapters & run all 6 quality gates**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv lock --offline
uv run python tools/sync_harness_adapters.py
# Restore CRLF-only noise on untouched generated files if any before checking
uv lock --check --offline
uv run python -m pytest -q
uv run ruff check src tests main.py tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run ruff format --check src tests main.py tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run python tools/sync_harness_adapters.py --check
uv run python tools/check_privacy_hygiene.py
```
Expected: all 6 exit `0`.

- [ ] **Step 3: Commit**

```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
git add pyproject.toml uv.lock src/dich_truyen_agent/__init__.py tests/test_orchestrator_models.py .env.example ARCHITECTURE.md .harness/source/guides/shared-main-agent.md AGENTS.md CLAUDE.md
git commit -m "chore(v2.11.2): bump version, document --llama-lora and MTP toggle, and sync adapters"
```

---

### Task 4: Production Pure-Python PEFT `.safetensors` → GGUF v3 LoRA Converter CLI (`tools/convert_gemma4_lora.py`)

**Files:**
- Create: `tools/convert_gemma4_lora.py`
- Create: `tests/test_convert_gemma4_lora.py`

- [ ] **Step 1: Write failing tests in `tests/test_convert_gemma4_lora.py`**

```python
from __future__ import annotations

import json
from pathlib import Path
import struct

import pytest

from tools.convert_gemma4_lora import (
    bf16_bytes_to_f16_bytes,
    convert_peft_to_gguf_lora,
    f32_bytes_to_f16_bytes,
    inspect_gemma4_lora_targets,
    map_peft_key_to_gguf,
    read_safetensors,
    write_safetensors,
)


def _pstr(s: str) -> bytes:
    raw = s.encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw


def _write_synthetic_base_gguf(path: Path) -> Path:
    kv = _pstr("general.architecture") + struct.pack("<I", 8) + _pstr("gemma4")
    tensors = [
        ("blk.0.attn_q.weight", (8, 4), 2),
        ("blk.0.attn_v.weight", (8, 4), 2),
        ("blk.0.ffn_gate.weight", (8, 6), 2),
        ("blk.0.ffn_gate_up_exps.weight", (8, 6, 4), 2),
        ("blk.0.ffn_down_exps.weight", (3, 8, 4), 2),
        ("blk.5.attn_q.weight", (8, 4), 2),  # global layer: no attn_v
    ]
    parts = [b"GGUF", struct.pack("<IQQ", 3, len(tensors), 1), kv]
    offset = 0
    for name, dims, ttype in tensors:
        parts.append(_pstr(name))
        parts.append(struct.pack("<I", len(dims)))
        parts.append(b"".join(struct.pack("<Q", d) for d in dims))
        parts.append(struct.pack("<IQ", ttype, offset))
        offset += 64
    path.write_bytes(b"".join(parts))
    return path


def test_inspect_targets_and_key_mapping(tmp_path: Path) -> None:
    base = _write_synthetic_base_gguf(tmp_path / "base.gguf")
    dense = inspect_gemma4_lora_targets(base, include_experts=False)
    assert [t.name for t in dense] == [
        "blk.0.attn_q.weight",
        "blk.0.attn_v.weight",
        "blk.0.ffn_gate.weight",
        "blk.5.attn_q.weight",
    ]
    both = inspect_gemma4_lora_targets(base, include_experts=True)
    assert len(both) == 6

    assert map_peft_key_to_gguf(
        "base_model.model.model.language_model.layers.0.self_attn.q_proj.lora_A.default.weight"
    ) == ("blk.0.attn_q.weight", "a")
    assert map_peft_key_to_gguf(
        "model.language_model.layers.5.mlp.down_proj.lora_B.weight"
    ) == ("blk.5.ffn_down.weight", "b")
    assert map_peft_key_to_gguf(
        "base_model.model.model.language_model.layers.0.experts.gate_up_proj.lora_A.weight"
    ) == ("blk.0.ffn_gate_up_exps.weight", "a")
    with pytest.raises(ValueError, match="non-language module"):
        map_peft_key_to_gguf(
            "model.vision_tower.encoder.layers.0.self_attn.q_proj.lora_A.weight"
        )


def test_dtype_conversions_and_peft_to_gguf_roundtrip(tmp_path: Path) -> None:
    # BF16 1.0 (0x3F80) and F32 -0.5 convert accurately to F16
    assert struct.unpack("<e", bf16_bytes_to_f16_bytes(struct.pack("<H", 0x3F80)))[0] == pytest.approx(1.0)
    assert struct.unpack("<e", f32_bytes_to_f16_bytes(struct.pack("<f", -0.5)))[0] == pytest.approx(-0.5)

    base = _write_synthetic_base_gguf(tmp_path / "base.gguf")
    peft_dir = tmp_path / "peft"
    peft_dir.mkdir()
    (peft_dir / "adapter_config.json").write_text(
        json.dumps({"r": 2, "lora_alpha": 4.0}), encoding="utf-8"
    )
    # blk.0.attn_q.weight has GGUF shape [ne0=8, ne1=4] -> A: (r=2, in=8), B: (out=4, r=2)
    a_data = struct.pack("<" + "f" * (2 * 8), *([0.25] * 16))
    b_data = struct.pack("<" + "f" * (4 * 2), *([0.5] * 8))
    st_path = peft_dir / "adapter_model.safetensors"
    write_safetensors(
        st_path,
        {
            "base_model.model.model.language_model.layers.0.self_attn.q_proj.lora_A.weight": (
                "F32",
                (2, 8),
                a_data,
            ),
            "base_model.model.model.language_model.layers.0.self_attn.q_proj.lora_B.weight": (
                "F32",
                (4, 2),
                b_data,
            ),
        },
    )
    loaded = read_safetensors(st_path)
    assert len(loaded) == 2

    out_gguf = tmp_path / "adapter.lora.gguf"
    summary = convert_peft_to_gguf_lora(
        base_gguf_path=base,
        safetensors_path=st_path,
        out_path=out_gguf,
        alpha=4.0,
    )
    assert summary["pairs"] == 1
    assert summary["tensors"] == 2
    assert summary["rank"] == 2
    raw = out_gguf.read_bytes()
    assert raw[:4] == b"GGUF"
    ver, n_tensors, n_kv = struct.unpack("<IQQ", raw[4:24])
    assert ver == 3
    assert n_tensors == 2
    assert n_kv == 5
    # Verify 32-byte alignment
    assert len(raw) % 32 == 0 or summary["data_offset"] % 32 == 0
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_convert_gemma4_lora.py -v
```
Expected: FAIL (`ModuleNotFoundError: No module named 'tools.convert_gemma4_lora'`)

- [ ] **Step 3: Implement `tools/convert_gemma4_lora.py`**

```python
from __future__ import annotations

import argparse
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import re
import struct
import sys
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from dich_truyen_agent.orchestrator.runners.gguf_vocab import (  # noqa: E402
    _read_exact,
    _read_string,
    _read_u32,
    _read_u64,
    _skip_value,
)

_GGUF_MAGIC = b"GGUF"
_GGML_TYPE_F16 = 1
_DEFAULT_ALIGNMENT = 32

_DENSE_TARGET_RE = re.compile(
    r"^blk\.(\d+)\.(attn_q|attn_k|attn_v|attn_output|ffn_gate|ffn_up|ffn_down)\.weight$"
)
_EXPERT_TARGET_RE = re.compile(r"^blk\.(\d+)\.(ffn_gate_up_exps|ffn_down_exps)\.weight$")

_FORBIDDEN_MODULE_RE = re.compile(r"(?:vision_tower|embed_vision|audio_tower)", re.IGNORECASE)
_PEFT_DENSE_RE = re.compile(
    r"^(?:base_model\.model\.)?(?:model\.)?(?:language_model\.)?layers\.(\d+)\."
    r"(self_attn\.(q|k|v|o)_proj|mlp\.(gate|up|down)_proj)\."
    r"lora_([ABab])(?:\.[^.]+)?\.weight$"
)
_PEFT_EXPERT_RE = re.compile(
    r"^(?:base_model\.model\.)?(?:model\.)?(?:language_model\.)?layers\.(\d+)\."
    r"experts\.(gate_up_proj|down_proj)\.lora_([ABab])(?:\.[^.]+)?$"
)
_ATTN_MAP = {"q": "attn_q", "k": "attn_k", "v": "attn_v", "o": "attn_output"}
_MLP_MAP = {"gate": "ffn_gate", "up": "ffn_up", "down": "ffn_down"}
_EXPERT_MAP = {"gate_up_proj": "ffn_gate_up_exps", "down_proj": "ffn_down_exps"}


@dataclass(frozen=True)
class LoraTargetTensor:
    """GGUF base weight tensor descriptor eligible for LoRA adaptation."""

    name: str
    layer: int
    dims: tuple[int, ...]
    is_expert: bool = False


def inspect_gemma4_lora_targets(
    base_gguf_path: Path | str, *, include_experts: bool = False
) -> list[LoraTargetTensor]:
    """Parse base GGUF header + tensor descriptors and return eligible LoRA targets."""
    path = Path(base_gguf_path)
    targets: list[LoraTargetTensor] = []
    with path.open("rb") as fh:
        magic = _read_exact(fh, 4)
        if magic != _GGUF_MAGIC:
            raise ValueError(f"invalid GGUF magic header in {path}: {magic!r}")
        version = _read_u32(fh)
        if version not in (2, 3):
            raise ValueError(f"unsupported GGUF version {version} in {path}")
        tensor_count = _read_u64(fh)
        kv_count = _read_u64(fh)
        for _ in range(kv_count):
            _read_string(fh)
            vtype = _read_u32(fh)
            _skip_value(fh, vtype)
        for _ in range(tensor_count):
            name = _read_string(fh)
            n_dims = _read_u32(fh)
            dims = tuple(_read_u64(fh) for _ in range(n_dims))
            _ttype = _read_u32(fh)
            _offset = _read_u64(fh)
            m_dense = _DENSE_TARGET_RE.match(name)
            if m_dense is not None and len(dims) == 2:
                targets.append(
                    LoraTargetTensor(
                        name=name,
                        layer=int(m_dense.group(1)),
                        dims=dims,
                        is_expert=False,
                    )
                )
            elif include_experts:
                m_exp = _EXPERT_TARGET_RE.match(name)
                if m_exp is not None and len(dims) == 3:
                    targets.append(
                        LoraTargetTensor(
                            name=name,
                            layer=int(m_exp.group(1)),
                            dims=dims,
                            is_expert=True,
                        )
                    )
    return targets


def map_peft_key_to_gguf(key: str) -> tuple[str, str] | None:
    """Map a PEFT/Unsloth Gemma 4 LoRA key to (gguf_base_tensor_name, 'a'|'b')."""
    if _FORBIDDEN_MODULE_RE.search(key):
        raise ValueError(f"Refusing non-language module LoRA tensor: {key}")
    m_d = _PEFT_DENSE_RE.match(key)
    if m_d is not None:
        layer = int(m_d.group(1))
        ab = m_d.group(6).lower()
        if m_d.group(3):
            return f"blk.{layer}.{_ATTN_MAP[m_d.group(3)]}.weight", ab
        return f"blk.{layer}.{_MLP_MAP[m_d.group(4)]}.weight", ab
    m_e = _PEFT_EXPERT_RE.match(key)
    if m_e is not None:
        layer = int(m_e.group(1))
        ab = m_e.group(3).lower()
        return f"blk.{layer}.{_EXPERT_MAP[m_e.group(2)]}.weight", ab
    return None


@lru_cache(maxsize=1)
def _bf16_to_f16_lut() -> tuple[bytes, ...]:
    table: list[bytes] = []
    for raw in range(65536):
        val = struct.unpack("<f", struct.pack("<I", raw << 16))[0]
        if val > 65504.0:
            val = 65504.0
        elif val < -65504.0:
            val = -65504.0
        table.append(struct.pack("<e", val))
    return tuple(table)


def bf16_bytes_to_f16_bytes(data: bytes) -> bytes:
    """Convert little-endian BF16 raw bytes to IEEE FP16 raw bytes with ±65504 clamping."""
    lut = _bf16_to_f16_lut()
    return b"".join(lut[val] for (val,) in struct.iter_unpack("<H", data))


def f32_bytes_to_f16_bytes(data: bytes) -> bytes:
    """Convert little-endian F32 raw bytes to IEEE FP16 raw bytes with ±65504 clamping."""
    out = bytearray((len(data) // 4) * 2)
    pos = 0
    for (val,) in struct.iter_unpack("<f", data):
        if val > 65504.0:
            val = 65504.0
        elif val < -65504.0:
            val = -65504.0
        struct.pack_into("<e", out, pos, val)
        pos += 2
    return bytes(out)


def _to_f16_bytes(dtype: str, data: bytes) -> bytes:
    if dtype == "F16":
        return data
    if dtype == "BF16":
        return bf16_bytes_to_f16_bytes(data)
    if dtype == "F32":
        return f32_bytes_to_f16_bytes(data)
    raise ValueError(f"Unsupported safetensors dtype for LoRA export: {dtype}")


def write_safetensors(
    path: Path | str, tensors: dict[str, tuple[str, tuple[int, ...], bytes]]
) -> Path:
    """Write a minimal valid .safetensors file from {name: (dtype, shape, raw_bytes)}."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    header: dict[str, Any] = {}
    chunks: list[bytes] = []
    offset = 0
    for name, (dtype, shape, raw) in tensors.items():
        header[name] = {
            "dtype": dtype,
            "shape": list(shape),
            "data_offsets": [offset, offset + len(raw)],
        }
        chunks.append(raw)
        offset += len(raw)
    hdr_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
    pad = (8 - (len(hdr_bytes) % 8)) % 8
    hdr_bytes += b" " * pad
    with out.open("wb") as fh:
        fh.write(struct.pack("<Q", len(hdr_bytes)))
        fh.write(hdr_bytes)
        for chunk in chunks:
            fh.write(chunk)
    return out


def read_safetensors(
    path: Path | str,
) -> dict[str, tuple[str, tuple[int, ...], bytes]]:
    """Read tensors from a .safetensors file into {name: (dtype, shape, raw_bytes)}."""
    src = Path(path)
    with src.open("rb") as fh:
        hdr_len = _read_u64(fh)
        header = json.loads(_read_exact(fh, hdr_len).decode("utf-8"))
        data_base = 8 + hdr_len
        out: dict[str, tuple[str, tuple[int, ...], bytes]] = {}
        for name, meta in header.items():
            if name == "__metadata__":
                continue
            start, end = meta["data_offsets"]
            fh.seek(data_base + start)
            out[name] = (
                str(meta["dtype"]),
                tuple(int(d) for d in meta["shape"]),
                _read_exact(fh, end - start),
            )
    return out


def _pack_gguf_str(s: str) -> bytes:
    b = s.encode("utf-8")
    return struct.pack("<Q", len(b)) + b


def _pack_kv_str(k: str, v: str) -> bytes:
    return _pack_gguf_str(k) + struct.pack("<I", 8) + _pack_gguf_str(v)


def _pack_kv_f32(k: str, v: float) -> bytes:
    return _pack_gguf_str(k) + struct.pack("<If", 6, float(v))


def _pack_kv_u32(k: str, v: int) -> bytes:
    return _pack_gguf_str(k) + struct.pack("<II", 4, int(v))


def convert_peft_to_gguf_lora(
    *,
    base_gguf_path: Path | str,
    safetensors_path: Path | str,
    out_path: Path | str,
    alpha: float | None = None,
    architecture: str = "gemma4",
    alignment: int = _DEFAULT_ALIGNMENT,
) -> dict[str, Any]:
    """Convert a PEFT/Unsloth Gemma 4 .safetensors LoRA adapter into a 32-byte-aligned F16 GGUF v3 adapter."""
    st_file = Path(safetensors_path)
    if alpha is None:
        cfg_file = st_file.parent / "adapter_config.json"
        if cfg_file.is_file():
            cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
            alpha = float(cfg.get("lora_alpha", 16.0))
        else:
            alpha = 16.0

    base_targets = {
        t.name: t for t in inspect_gemma4_lora_targets(base_gguf_path, include_experts=True)
    }
    raw_tensors = read_safetensors(st_file)
    grouped: dict[str, dict[str, tuple[str, tuple[int, ...], bytes]]] = {}
    for key, val in raw_tensors.items():
        mapped = map_peft_key_to_gguf(key)
        if mapped is None:
            continue
        base_name, ab = mapped
        grouped.setdefault(base_name, {})[ab] = val

    if not grouped:
        raise ValueError(f"No Gemma 4 LoRA tensor pairs found in {st_file}")

    gguf_tensors: list[tuple[str, tuple[int, ...], bytes]] = []
    detected_rank: int | None = None
    for base_name in sorted(grouped):
        pair = grouped[base_name]
        if "a" not in pair or "b" not in pair:
            raise ValueError(f"Incomplete LoRA pair for {base_name}: found {sorted(pair)}")
        target = base_targets.get(base_name)
        if target is None:
            raise ValueError(f"LoRA target {base_name} not present in base GGUF")
        dtype_a, shape_a, bytes_a = pair["a"]
        dtype_b, shape_b, bytes_b = pair["b"]
        if len(target.dims) == 2:
            ne0, ne1 = target.dims
            if shape_a != (shape_a[0], ne0) or shape_b != (ne1, shape_a[0]):
                raise ValueError(
                    f"Shape mismatch for {base_name}: base={target.dims}, A={shape_a}, B={shape_b}"
                )
            rank = shape_a[0]
            gguf_dims_a = (ne0, rank)
            gguf_dims_b = (rank, ne1)
        else:
            ne0, ne1, n_exp = target.dims
            # 3D expert PEFT layout: (n_exp, r, ne0) / (n_exp, ne1, r)
            if shape_a != (n_exp, shape_a[1], ne0) or shape_b != (n_exp, ne1, shape_a[1]):
                raise ValueError(
                    f"3D expert shape mismatch for {base_name}: base={target.dims}, A={shape_a}, B={shape_b}"
                )
            rank = shape_a[1]
            gguf_dims_a = (ne0, rank, n_exp)
            gguf_dims_b = (rank, ne1, n_exp)
        if detected_rank is None:
            detected_rank = rank
        gguf_tensors.append((f"{base_name}.lora_a", gguf_dims_a, _to_f16_bytes(dtype_a, bytes_a)))
        gguf_tensors.append((f"{base_name}.lora_b", gguf_dims_b, _to_f16_bytes(dtype_b, bytes_b)))

    kvs = [
        _pack_kv_str("general.architecture", architecture),
        _pack_kv_str("general.type", "adapter"),
        _pack_kv_str("adapter.type", "lora"),
        _pack_kv_f32("adapter.lora.alpha", float(alpha)),
        _pack_kv_u32("general.alignment", alignment),
    ]
    header_parts = [
        _GGUF_MAGIC,
        struct.pack("<IQQ", 3, len(gguf_tensors), len(kvs)),
        *kvs,
    ]
    offset = 0
    tensor_infos: list[bytes] = []
    padded_payloads: list[bytes] = []
    for name, dims, data in gguf_tensors:
        tensor_infos.append(
            _pack_gguf_str(name)
            + struct.pack("<I", len(dims))
            + b"".join(struct.pack("<Q", d) for d in dims)
            + struct.pack("<IQ", _GGML_TYPE_F16, offset)
        )
        pad = (alignment - (len(data) % alignment)) % alignment
        padded_payloads.append(data + (b"\x00" * pad))
        offset += len(data) + pad

    prefix = b"".join(header_parts) + b"".join(tensor_infos)
    hdr_pad = (alignment - (len(prefix) % alignment)) % alignment
    data_offset = len(prefix) + hdr_pad

    dst = Path(out_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with dst.open("wb") as fh:
        fh.write(prefix)
        if hdr_pad:
            fh.write(b"\x00" * hdr_pad)
        for payload in padded_payloads:
            fh.write(payload)

    return {
        "pairs": len(grouped),
        "tensors": len(gguf_tensors),
        "rank": detected_rank,
        "alpha": float(alpha),
        "data_offset": data_offset,
        "size_bytes": dst.stat().st_size,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Convert PEFT/Unsloth Gemma 4 .safetensors LoRA to F16 GGUF v3 adapter."
    )
    parser.add_argument("--base-gguf", type=Path, required=True)
    parser.add_argument("--peft-dir", type=Path, default=None)
    parser.add_argument("--safetensors", type=Path, default=None)
    parser.add_argument("--outfile", type=Path, required=True)
    parser.add_argument("--alpha", type=float, default=None)
    args = parser.parse_args(argv)

    st_path = args.safetensors
    if st_path is None:
        if args.peft_dir is None:
            raise SystemExit("Provide either --peft-dir or --safetensors")
        st_path = args.peft_dir / "adapter_model.safetensors"
    summary = convert_peft_to_gguf_lora(
        base_gguf_path=args.base_gguf,
        safetensors_path=st_path,
        out_path=args.outfile,
        alpha=args.alpha,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Run tests & ruff checks**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_convert_gemma4_lora.py -v
uv run ruff check tools/convert_gemma4_lora.py tests/test_convert_gemma4_lora.py
uv run ruff format --check tools/convert_gemma4_lora.py tests/test_convert_gemma4_lora.py
```
Expected: PASS

- [ ] **Step 5: Commit**

```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
git add tools/convert_gemma4_lora.py tests/test_convert_gemma4_lora.py
git commit -m "feat(step30): add pure-Python PEFT safetensors to GGUF v3 LoRA converter CLI"
```

---

### Task 5: Step 3.0 Synthetic Matrix Benchmarker (`tools/local_benchmark/lora_smoketest.py`)

**Files:**
- Create: `tools/local_benchmark/lora_smoketest.py`
- Create: `tests/test_lora_smoketest.py`

- [ ] **Step 1: Write failing tests in `tests/test_lora_smoketest.py`**

```python
from __future__ import annotations

from tools.local_benchmark.lora_smoketest import (
    parse_moe_cache_mib,
    select_phase3_recommendation,
)


def test_parse_moe_cache_mib_from_server_log() -> None:
    log = (
        "common_moe_cache_fit: same as: -cmoe --moe-cache-mib 4312 "
        "--moe-cache-cpu-share 0.90 -lm none -t 20\n"
    )
    assert parse_moe_cache_mib(log) == 4312
    assert parse_moe_cache_mib("no cache line here") is None


def test_select_phase3_recommendation_rules() -> None:
    results = [
        {"name": "C0_base_mtp_on", "ok": True, "avg_decode_tok_s": 82.0},
        {"name": "C2a_2d_r16_tiny", "ok": True, "avg_decode_tok_s": 76.0, "rank": 16},
        {"name": "C2b_2d_r32_tiny", "ok": True, "avg_decode_tok_s": 71.0, "rank": 32},
        {"name": "C2c_2d_r64_tiny", "ok": True, "avg_decode_tok_s": 61.0, "rank": 64},
        {"name": "C4_3d_experts_r8_probe", "ok": True, "avg_decode_tok_s": 63.0},
    ]
    rec = select_phase3_recommendation(results)
    assert rec["verdict"] == "GO"
    assert rec["recommended_2d_rank"] == 32
    assert rec["include_3d_experts_candidate"] is True

    no_go = select_phase3_recommendation(
        [
            {"name": "C0_base_mtp_on", "ok": True, "avg_decode_tok_s": 82.0},
            {"name": "C2a_2d_r16_tiny", "ok": True, "avg_decode_tok_s": 40.0, "rank": 16},
        ]
    )
    assert no_go["verdict"] == "NO_GO_RUNTIME_LORA_MERGE_BF16"
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_lora_smoketest.py -v
```
Expected: FAIL

- [ ] **Step 3: Implement `tools/local_benchmark/lora_smoketest.py`**

```python
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import random
import re
import struct
import sys
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "src"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from dich_truyen_agent.glossary import build_chapter_glossary_context  # noqa: E402
from dich_truyen_agent.orchestrator.hybrid import _format_local_glossary_compact  # noqa: E402
from dich_truyen_agent.orchestrator.hybrid_quality import split_chapter_into_semantic_chunks  # noqa: E402
from dich_truyen_agent.orchestrator.runners.llama_server import (  # noqa: E402
    LlamaServerManager,
    LlamaServerRunner,
)
from tools.convert_gemma4_lora import (  # noqa: E402
    convert_peft_to_gguf_lora,
    inspect_gemma4_lora_targets,
    write_safetensors,
)
import yaml  # noqa: E402

_MOE_CACHE_MIB_RE = re.compile(r"--moe-cache-mib\s+(\d+)")


def parse_moe_cache_mib(log_text: str) -> int | None:
    """Extract the auto-fitted --moe-cache-mib value from llama-server logs."""
    matches = _MOE_CACHE_MIB_RE.findall(log_text)
    return int(matches[-1]) if matches else None


def select_phase3_recommendation(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Choose the Phase 3 training configuration per the Step 3.0 Go/No-Go rules."""
    dense_runs = [
        r
        for r in results
        if r.get("name", "").startswith("C2") and r.get("ok") and r.get("rank")
    ]
    passing_65 = [r for r in dense_runs if float(r.get("avg_decode_tok_s", 0.0)) >= 65.0]
    best_2d = max(
        passing_65, key=lambda r: int(r["rank"]), default=None
    )
    max_any_2d = max(
        (float(r.get("avg_decode_tok_s", 0.0)) for r in dense_runs), default=0.0
    )
    c4 = next(
        (r for r in results if r.get("name") == "C4_3d_experts_r8_probe"), None
    )
    include_3d = bool(
        c4 and c4.get("ok") and float(c4.get("avg_decode_tok_s", 0.0)) >= 60.0
    )
    if best_2d is not None:
        return {
            "verdict": "GO",
            "recommended_2d_rank": int(best_2d["rank"]),
            "recommended_2d_tok_s": float(best_2d["avg_decode_tok_s"]),
            "include_3d_experts_candidate": include_3d,
        }
    if max_any_2d >= 45.0:
        best_fallback = max(dense_runs, key=lambda r: float(r.get("avg_decode_tok_s", 0.0)))
        return {
            "verdict": "GO_CAUTIOUS",
            "recommended_2d_rank": int(best_fallback["rank"]),
            "recommended_2d_tok_s": float(best_fallback["avg_decode_tok_s"]),
            "include_3d_experts_candidate": include_3d,
        }
    return {
        "verdict": "NO_GO_RUNTIME_LORA_MERGE_BF16",
        "recommended_2d_rank": None,
        "recommended_2d_tok_s": max_any_2d,
        "include_3d_experts_candidate": False,
    }


def _gguf_to_peft_base(name: str) -> str | None:
    m = re.match(
        r"^blk\.(\d+)\.(attn_q|attn_k|attn_v|attn_output|ffn_gate|ffn_up|ffn_down)\.weight$",
        name,
    )
    if m is not None:
        layer = m.group(1)
        rev = {
            "attn_q": "self_attn.q_proj",
            "attn_k": "self_attn.k_proj",
            "attn_v": "self_attn.v_proj",
            "attn_output": "self_attn.o_proj",
            "ffn_gate": "mlp.gate_proj",
            "ffn_up": "mlp.up_proj",
            "ffn_down": "mlp.down_proj",
        }[m.group(2)]
        return f"base_model.model.model.language_model.layers.{layer}.{rev}"
    m_e = re.match(r"^blk\.(\d+)\.(ffn_gate_up_exps|ffn_down_exps)\.weight$", name)
    if m_e is not None:
        layer = m_e.group(1)
        rev_e = {
            "ffn_gate_up_exps": "experts.gate_up_proj",
            "ffn_down_exps": "experts.down_proj",
        }[m_e.group(2)]
        return f"base_model.model.model.language_model.layers.{layer}.{rev_e}"
    return None


def _pack_const_f16(count: int, value: float) -> bytes:
    return struct.pack("<e", value) * count


def _pack_alt_f16(count: int, mag: float) -> bytes:
    pos = struct.pack("<e", mag)
    neg = struct.pack("<e", -mag)
    half = count // 2
    buf = (pos + neg) * half
    if count % 2:
        buf += pos
    return buf


def _pack_gauss_f16(count: int, sigma: float, seed: int) -> bytes:
    rng = random.Random(seed)
    vals = [max(-65504.0, min(65504.0, rng.gauss(0.0, sigma))) for _ in range(count)]
    return struct.pack(f"<{count}e", *vals)


def build_synthetic_adapter(
    *,
    base_gguf: Path,
    scratch_dir: Path,
    name: str,
    rank: int,
    alpha: float,
    mode: str,
    include_experts: bool = False,
) -> Path:
    targets = inspect_gemma4_lora_targets(base_gguf, include_experts=include_experts)
    if include_experts:
        targets = [t for t in targets if t.is_expert]
    tensors: dict[str, tuple[str, tuple[int, ...], bytes]] = {}
    for idx, t in enumerate(targets):
        prefix = _gguf_to_peft_base(t.name)
        if prefix is None:
            continue
        if not t.is_expert:
            ne0, ne1 = t.dims
            shape_a, shape_b = (rank, ne0), (ne1, rank)
            ka, kb = f"{prefix}.lora_A.weight", f"{prefix}.lora_B.weight"
        else:
            ne0, ne1, n_exp = t.dims
            shape_a, shape_b = (n_exp, rank, ne0), (n_exp, ne1, rank)
            ka, kb = f"{prefix}.lora_A", f"{prefix}.lora_B"
        n_a = math.prod(shape_a)
        n_b = math.prod(shape_b)
        if mode == "zero":
            raw_a = _pack_const_f16(n_a, 1e-3)
            raw_b = _pack_const_f16(n_b, 0.0)
        elif mode == "tiny":
            raw_a = _pack_alt_f16(n_a, 1e-4)
            raw_b = _pack_alt_f16(n_b, 1e-4)
        elif mode == "perturbed":
            sigma_a = 1.0 / math.sqrt(ne0)
            sigma_b = 0.015 * math.sqrt(rank) / max(alpha, 1e-6)
            raw_a = _pack_gauss_f16(n_a, sigma_a, 1000 + idx)
            raw_b = _pack_gauss_f16(n_b, sigma_b, 2000 + idx)
        else:
            raise ValueError(f"Unknown mode: {mode}")
        tensors[ka] = ("F16", shape_a, raw_a)
        tensors[kb] = ("F16", shape_b, raw_b)

    st_path = scratch_dir / f"{name}.safetensors"
    out_gguf = scratch_dir / f"{name}.lora.gguf"
    write_safetensors(st_path, tensors)
    convert_peft_to_gguf_lora(
        base_gguf_path=base_gguf,
        safetensors_path=st_path,
        out_path=out_gguf,
        alpha=alpha,
    )
    st_path.unlink(missing_ok=True)
    return out_gguf


def _run_config(
    *,
    name: str,
    llama_bin: Path,
    base_gguf: Path,
    mtp_gguf: Path | None,
    lora_gguf: Path | None,
    log_path: Path,
    port: int,
    style_data: dict[str, Any],
    prompts: list[dict[str, Any]],
    rank: int | None = None,
) -> dict[str, Any]:
    log_path.unlink(missing_ok=True)
    mgr = LlamaServerManager(
        base_url=f"http://127.0.0.1:{port}",
        llama_bin=llama_bin,
        llama_model=base_gguf,
        llama_mtp_model=mtp_gguf,
        llama_lora=lora_gguf,
        n_cpu_moe=None,
        autostart=True,
        log_path=log_path,
    )
    runner = LlamaServerRunner(
        base_url=f"http://127.0.0.1:{port}",
        llama_model=base_gguf,
        timeout_seconds=300.0,
    )
    runs: list[dict[str, Any]] = []
    error: str | None = None
    try:
        with mgr:
            prev_tail = ""
            for p in prompts:
                res = runner.translate_text(
                    chapter_id=p["chapter_id"],
                    style_data=style_data,
                    glossary_context_text=p["glossary"],
                    system_glossary_context_text=p["system_glossary"],
                    prev_tail_text=prev_tail if p["is_continuation"] else "",
                    raw_text=p["raw_text"],
                    is_continuation=p["is_continuation"],
                    max_tokens=4096,
                )
                runs.append(
                    {
                        "label": p["label"],
                        "decode_tok_s": round(res.decode_tok_per_s, 2),
                        "prompt_tokens": res.prompt_tokens,
                        "cached_tokens": res.cached_tokens,
                        "completion_tokens": res.completion_tokens,
                        "draft_total": res.draft_total,
                        "draft_accepted": res.draft_accepted,
                        "wall_seconds": res.wall_seconds,
                    }
                )
                if p["chapter_id"] == 84:
                    prev_tail = res.content[-1500:]
    except Exception as exc:
        error = str(exc)

    log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""
    tot_draft = sum(r["draft_total"] for r in runs)
    tot_acc = sum(r["draft_accepted"] for r in runs)
    avg_tps = (
        round(sum(r["decode_tok_s"] for r in runs) / len(runs), 2) if runs else 0.0
    )
    ch84_c1 = next((r for r in runs if r["label"] == "ch84_c1"), None)
    return {
        "name": name,
        "rank": rank,
        "mtp_enabled": mtp_gguf is not None,
        "lora_size_mb": round(lora_gguf.stat().st_size / (1024**2), 1)
        if lora_gguf and lora_gguf.is_file()
        else 0.0,
        "ok": error is None and len(runs) == len(prompts),
        "error": error,
        "moe_cache_mib": parse_moe_cache_mib(log_text),
        "avg_decode_tok_s": avg_tps,
        "mtp_accept_pct": round(100.0 * tot_acc / tot_draft, 2) if tot_draft > 0 else 0.0,
        "ch84_c1_cached_tokens": ch84_c1["cached_tokens"] if ch84_c1 else 0,
        "runs": runs,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Step 3.0 LoRA compatibility & speed matrix.")
    parser.add_argument("--workspace", type=Path, default=_ROOT / "books" / "kiem-lai")
    parser.add_argument("--scratch-dir", type=Path, default=_ROOT / ".tmp" / "step30-lora")
    parser.add_argument("--port", type=int, default=1239)
    parser.add_argument("--out-json", type=Path, default=None)
    args = parser.parse_args(argv)

    home = Path(os.environ["USERPROFILE"])
    llama_bin = home / ".local" / "llama-server" / "bin" / "llama-server.exe"
    base_gguf = home / ".local" / "llama-server" / "models" / "gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf"
    mtp_gguf = home / ".local" / "llama-server" / "models" / "mtp-gemma-4-26B-A4B-it.gguf"
    args.scratch_dir.mkdir(parents=True, exist_ok=True)

    style_data = yaml.safe_load((args.workspace / "style.yaml").read_text(encoding="utf-8"))
    ch5_raw = (args.workspace / "raw" / "0005-chuong-0005.txt").read_text(encoding="utf-8")
    ch84_raw = (args.workspace / "raw" / "0084-chuong-0084.txt").read_text(encoding="utf-8")
    ch84_chunks = split_chapter_into_semantic_chunks(ch84_raw, target_cjk=3500)
    g5 = _format_local_glossary_compact(build_chapter_glossary_context(args.workspace, 5, ch5_raw))
    g84 = _format_local_glossary_compact(build_chapter_glossary_context(args.workspace, 84, ch84_raw))
    prompts = [
        {"label": "ch5", "chapter_id": 5, "raw_text": ch5_raw, "glossary": g5, "system_glossary": g5, "is_continuation": False},
        {"label": "ch84_c0", "chapter_id": 84, "raw_text": ch84_chunks[0], "glossary": g84, "system_glossary": g84, "is_continuation": False},
        {"label": "ch84_c1", "chapter_id": 84, "raw_text": ch84_chunks[1], "glossary": g84, "system_glossary": g84, "is_continuation": True},
    ]

    results: list[dict[str, Any]] = []
    results.append(
        _run_config(
            name="C0_base_mtp_on", llama_bin=llama_bin, base_gguf=base_gguf, mtp_gguf=mtp_gguf,
            lora_gguf=None, log_path=args.scratch_dir / "c0.log", port=args.port,
            style_data=style_data, prompts=prompts,
        )
    )

    c1_lora = build_synthetic_adapter(base_gguf=base_gguf, scratch_dir=args.scratch_dir, name="c1_zero_r16", rank=16, alpha=16.0, mode="zero")
    results.append(
        _run_config(
            name="C1_2d_r16_zero", llama_bin=llama_bin, base_gguf=base_gguf, mtp_gguf=mtp_gguf,
            lora_gguf=c1_lora, log_path=args.scratch_dir / "c1.log", port=args.port,
            style_data=style_data, prompts=prompts, rank=16,
        )
    )
    c1_lora.unlink(missing_ok=True)

    for label, r in (("C2a_2d_r16_tiny", 16), ("C2b_2d_r32_tiny", 32), ("C2c_2d_r64_tiny", 64)):
        lp = build_synthetic_adapter(base_gguf=base_gguf, scratch_dir=args.scratch_dir, name=label, rank=r, alpha=float(r), mode="tiny")
        results.append(
            _run_config(
                name=label, llama_bin=llama_bin, base_gguf=base_gguf, mtp_gguf=mtp_gguf,
                lora_gguf=lp, log_path=args.scratch_dir / f"{label}.log", port=args.port,
                style_data=style_data, prompts=prompts, rank=r,
            )
        )
        lp.unlink(missing_ok=True)

    prelim = select_phase3_recommendation(results)
    best_r = prelim["recommended_2d_rank"] or 16
    c3_lora = build_synthetic_adapter(base_gguf=base_gguf, scratch_dir=args.scratch_dir, name=f"c3_pert_r{best_r}", rank=best_r, alpha=float(best_r), mode="perturbed")
    results.append(
        _run_config(
            name="C3a_2d_perturbed_mtp_on", llama_bin=llama_bin, base_gguf=base_gguf, mtp_gguf=mtp_gguf,
            lora_gguf=c3_lora, log_path=args.scratch_dir / "c3a.log", port=args.port,
            style_data=style_data, prompts=prompts, rank=best_r,
        )
    )
    results.append(
        _run_config(
            name="C3b_2d_perturbed_mtp_off", llama_bin=llama_bin, base_gguf=base_gguf, mtp_gguf=None,
            lora_gguf=c3_lora, log_path=args.scratch_dir / "c3b.log", port=args.port,
            style_data=style_data, prompts=prompts, rank=best_r,
        )
    )
    c3_lora.unlink(missing_ok=True)

    c4_lora = build_synthetic_adapter(base_gguf=base_gguf, scratch_dir=args.scratch_dir, name="c4_experts_r8", rank=8, alpha=8.0, mode="tiny", include_experts=True)
    results.append(
        _run_config(
            name="C4_3d_experts_r8_probe", llama_bin=llama_bin, base_gguf=base_gguf, mtp_gguf=mtp_gguf,
            lora_gguf=c4_lora, log_path=args.scratch_dir / "c4.log", port=args.port,
            style_data=style_data, prompts=prompts, rank=8,
        )
    )
    c4_lora.unlink(missing_ok=True)

    payload = {"results": results, "recommendation": select_phase3_recommendation(results)}
    out_text = json.dumps(payload, indent=2, ensure_ascii=False)
    if args.out_json is not None:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(out_text, encoding="utf-8")
    print(out_text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Run tests & ruff checks**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_lora_smoketest.py -v
uv run ruff check tools/local_benchmark/lora_smoketest.py tests/test_lora_smoketest.py
uv run ruff format --check tools/local_benchmark/lora_smoketest.py tests/test_lora_smoketest.py
```
Expected: PASS

- [ ] **Step 5: Commit**

```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
git add tools/local_benchmark/lora_smoketest.py tests/test_lora_smoketest.py
git commit -m "feat(step30): add synthetic PEFT-to-GGUF LoRA rank, MTP, and 3D expert matrix benchmarker"
```

---

### Task 6: Live Targeted `Ch.1081` Verification + Live Step 3.0 Port-`1239` Smoke-Test & Report

**Files:**
- Create: `docs/benchmarks/2026-12-25-gemma4-26b-step30-lora-smoketest.md`

- [ ] **Step 1: Verify real GGUF token count & tensor counts (`0` GPU, `0` quota)**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; $env:PYTHONPATH="src"
uv run python -c "import os, pathlib; from dich_truyen_agent.orchestrator.runners.gguf_vocab import extract_cjk_token_ids; from tools.convert_gemma4_lora import inspect_gemma4_lora_targets; p = pathlib.Path(os.environ['USERPROFILE']) / '.local/llama-server/models/gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf'; print('blocked_tokens:', len(extract_cjk_token_ids(p))); print('dense_2d:', len(inspect_gemma4_lora_targets(p, include_experts=False))); print('total_with_experts:', len(inspect_gemma4_lora_targets(p, include_experts=True)))"
```
Expected: `blocked_tokens: 28815`, `dense_2d: 205`, `total_with_experts: 265`.

- [ ] **Step 2: Run isolated shadow test on `Ch.1081` (`--hybrid-glossary-mode off --stop-after translate`, `0` mining token)**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python tools/clone_book_benchmark.py --source books/kiem-lai --target .tmp/v2112-ch1081 --slug v2112-ch1081 --keep-glossary --start-chapter 1081 --end-chapter 1081 --glossary-snapshot books/kiem-lai/checkpoints/glossary-snapshots/chapter-1050.yaml
uv run python main.py orchestrate --workspace .tmp/v2112-ch1081 --start-at translate --stop-after translate --engine hybrid --hybrid-glossary-mode off -y --json
```
Expected: `cjk_logit_bias_tokens == 28815`, `prompt_tokens` per chunk down from `12.2k–13.2k` to `~6.5k–8.5k` (`0` chunks clamped to `2048`), `local_prompt_cache_hit_ratio >= 0.35`, and `chapter_escalated == 0`.

- [ ] **Step 3: Run Step 3.0 A/B matrix on port `1239` (`$0`, `0` `agy` quota)**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m tools.local_benchmark.lora_smoketest --out-json .tmp/step30-lora/results.json
```
Expected: completes matrix `C0..C4` and prints JSON `recommendation` (`GO` / `GO_CAUTIOUS` / `NO_GO_RUNTIME_LORA_MERGE_BF16`).

- [ ] **Step 4: Write sanitized report `docs/benchmarks/2026-12-25-gemma4-26b-step30-lora-smoketest.md`, clean `.tmp/`, check hygiene & commit**

Summarize both `Ch.1081` `v2.11.2` before/after metrics and the full `C0..C4` Step 3.0 table (`%USERPROFILE%` only, zero personal OS paths), then:

```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
Remove-Item -Recurse -Force .tmp/v2112-ch1081, .tmp/step30-lora
uv run python tools/check_privacy_hygiene.py
git add docs/benchmarks/2026-12-25-gemma4-26b-step30-lora-smoketest.md
git commit -m "docs(benchmarks): add v2.11.2 Ch.1081 verification and Step 3.0 LoRA smoke-test report"
```
Expected: `privacy hygiene check passed` and clean commit.
