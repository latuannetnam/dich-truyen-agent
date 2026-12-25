# Design: Gói Vá Cơ Học Hybrid `v2.11.2` (Compact Glossary, `28,815`-Token Multi-Script Logit Bias, Dropped-Content Guard, `--llama-lora`) & Cổng Kiểm Chứng Bước 3.0

- **Ngày tạo:** 2026-12-25
- **Tác giả:** Antigravity / Pair Programming
- **Trạng thái:** Chờ phê duyệt đặc tả (Pending Spec Review)
- **Phiên bản mục tiêu:** `v2.11.2` (`pyproject.toml`, `src/dich_truyen_agent/__init__.py`, `ARCHITECTURE.md`, `.harness/source/guides/shared-main-agent.md`, `.env.example`, và các adapter sinh tự động)
- **Tài liệu liên kết:**
  - Đặc tả `v2.11.1`: [2026-12-25-v2111-hybrid-phase1-and-escalation-hardening-design.md](./2026-12-25-v2111-hybrid-phase1-and-escalation-hardening-design.md)
  - Báo cáo nghiệm thu thực tế `v2.11.1`: [2026-12-25-v2111-hybrid-acceptance.md](../../benchmarks/2026-12-25-v2111-hybrid-acceptance.md)
  - Nghiên cứu tối ưu phần cứng & model: [2026-12-25-gemma4-26b-hardware-model-optimization.md](../../research/2026-12-25-gemma4-26b-hardware-model-optimization.md)
  - Sẵn sàng Google Cloud Pha 3: [2026-12-25-gemma4-26b-phase3-gcp-finetuning-readiness.md](../../research/2026-12-25-gemma4-26b-phase3-gcp-finetuning-readiness.md)

---

## 1. Bối Cảnh Thực Chứng & Mục Tiêu

Các số liệu đo trực tiếp trên `books/kiem-lai` và header nhị phân của `gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf` sau lượt nghiệm thu `v2.11.1` (`8e86c73`) chỉ ra 4 vấn đề / dữ kiện cụ thể:

1. **Glossary YAML đa dòng làm phình prompt và đánh sập prefix cache trên sách `> 5,000` thuật ngữ:**
   - Do mang theo trường `note` dài dòng và định dạng YAML đa dòng, `chapter_ctx_yaml` ở `Ch.1075–1084` vọt lên **`26,742–40,031` ký tự** (vượt trần `STATIC_SYSTEM_GLOSSARY_MAX_CHARS = 18,000`), đẩy `prompt_tokens` ở `Ch.1081` lên **`12,238–13,167`** trong `-c 16384`. Bộ kẹp `max_tokens` hạ đầu ra xuống `2,048` token gây cụt chunk, buộc `Ch.1081` rơi vào `chapter_escalated` và kéo `local_prompt_cache_hit_ratio` tụt còn **`4.25%`**.
   - Chuyển sang định dạng **1 dòng cô đọng** (giữ nguyên **100%** thuật ngữ của chương, bỏ `note`) giảm **`65%–70%`** dung lượng:

| Chương | Số thuật ngữ | YAML đa dòng (ký tự) | Compact 1 dòng (ký tự) | Mức giảm |
| ---: | ---: | ---: | ---: | ---: |
| `Ch.84` | `84` | `13,049` | **`4,605`** | `-64.7%` |
| `Ch.1075` | `160` | `26,742` | **`8,733`** | `-67.3%` |
| `Ch.1078` | `174` | `26,786` | **`7,959`** | `-70.3%` |
| `Ch.1081` | `235` | `40,031` | **`13,814`** | `-65.5%` |
| `Ch.1083` | `206` | `34,554` | **`11,155`** | `-67.7%` |

2. **Rò rỉ ký tự Hangul (`숙` ở `Ch.1077`):** Bộ từ vựng `262,144` token của Gemma 4 gồm `20,572` CJK + `4,678` Hangul + `4,886` Kana → hợp nhất **`28,815` token** (`10.99%` vocab, đã loại trừ token byte-fallback `<0xXX>`).
3. **Bỏ sót đoạn giữa chunk & lệch dấu phân cảnh (`————` vs `***`):** Ngưỡng `len(translated) / len(raw) >= 1.5` hiện tại quá lỏng để phát hiện trường hợp model làm rơi ~`45%` nội dung của một chunk dài.
4. **Cấu trúc tensor 2D LoRA thực tế trên `gemma-4-26B-A4B-it` GGUF:** Quét trực tiếp 658 tensor header xác nhận có chính xác **`205` tensor 2D mục tiêu** cho LoRA trải trên 30 tầng ngôn ngữ:
   - `25` tầng SWA (`blk.0..4, 6..10, 12..16, 18..22, 24..28`) × `7` tensor: `attn_q`, `attn_k`, `attn_v`, `attn_output`, `ffn_gate`, `ffn_up`, `ffn_down` (`175` tensor).
   - `5` tầng Global `K = V` (`blk.5, 11, 17, 23, 29`) × `6` tensor: `attn_q`, `attn_k`, `attn_output`, `ffn_gate`, `ffn_up`, `ffn_down` (**không có `attn_v.weight`** → `30` tensor).
   - Tổng cộng: **`205` tensor 2D** (tách biệt hoàn toàn với tensor 3D `ffn_gate_up_exps.weight` và `ffn_down_exps.weight`).

**Mục tiêu kép:** (1) Hoàn tất gói vá cơ học nhỏ **`v2.11.2`** (không hi sinh VRAM của `--moe-cache-fit`, không cắt bỏ thuật ngữ chương) và kiểm chứng nhanh trên `Ch.1081`; (2) Chạy ngay **Bước 3.0 (`$0`, port `1239`)** để ra quyết định Go/No-Go có cơ sở định lượng trước khi đụng tới Google Cloud Vertex AI.

---

## 2. Compact 1-Line Local Glossary & Ước Lượng Token Tách Biệt (`hybrid.py`, `llama_server.py`)

### 2.1. Định dạng bảng thuật ngữ cô đọng chỉ cho `llama-server`
- Giữ nguyên `_format_glossary_yaml(ctx)` cho `_escalate_chunk_to_agy` (không ảnh hưởng nhánh `agy`).
- Bổ sung `_format_local_glossary_compact(ctx: Any) -> str` trong `src/dich_truyen_agent/orchestrator/hybrid.py`:
  - Mỗi thuật ngữ xuất đúng 1 dòng:
    `- <CJK> => <translation> (<category>[; ngôi kể: <narrator_pronoun>][; thoại: <dialogue_pronouns>][; cấm: <alias1>, <alias2>])`
  - Lược bỏ các trường không phục vụ dịch thuật trực tiếp trên model local (`note`, `source`, `is_canonical`).
  - Đưa `ngôi kể` và `thoại` ngay sát tên nhân vật nhằm cải thiện khả năng giữ đúng giới tính/xưng hô.
- Trong `LlamaServerRunner.translate_text()`: khi chèn `Glossary Context` vào `system_prompt` (nếu `<= 18,000` ký tự) hoặc `user` (fallback nếu `> 18,000` ký tự), xuất thẳng `### Glossary Context\n{glossary_block}` (bỏ khối fence ```` ```yaml ```` dư thừa).

### 2.2. Công thức ước lượng prompt token chính xác theo loại ký tự
- Bổ sung `_estimate_prompt_tokens(text: str) -> int` trong `src/dich_truyen_agent/orchestrator/runners/llama_server.py`:
  - Đếm ký tự Đông Á (`_EAST_ASIAN_CHAR_RE` bao phủ CJK, Hangul, Kana) và ký tự còn lại (tiếng Việt, Latin, dấu câu, khoảng trắng).
  - `est = math.ceil(east_asian_chars * 0.90 + other_chars * 0.34) + 128`.
- Giữ công thức kẹp an toàn:
  - `safe_max_tokens = max(2048, min(max_tokens, self.ctx_size - est_prompt_tokens - 512))`.
- Trên `Ch.1081` (chunk `3.5k` CJK + compact static glossary `13.8k` ký tự Việt/Latin + style block), `est_prompt_tokens` giảm về **`~7,900–8,500`**, giữ `safe_max_tokens >= 7,000–8,000` thay vì bị kẹp cứng ở `2,048`.

---

## 3. Mở Rộng `logit_bias` Chặn `28,815` Token Đông Á (`gguf_vocab.py`, `hybrid_quality.py`)

### 3.1. Bộ lọc đa hệ chữ trong `src/dich_truyen_agent/orchestrator/runners/gguf_vocab.py`
- Mở rộng biểu thức chính quy lọc từ vựng GGUF (vẫn loại trừ token byte-fallback `^<0x[0-9A-Fa-f]{2}>$` và giữ nguyên chữ ký hàm `extract_cjk_token_ids` / `load_cjk_logit_bias` để tương thích ngược 100%):
  ```python
  EAST_ASIAN_SCRIPT_RE = re.compile(
      r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"  # CJK Unified + Ext A + Compat
      r"\u1100-\u11ff\u3130-\u318f\ua960-\ua97f\uac00-\ud7af\ud7b0-\ud7ff"  # Hangul
      r"\u3040-\u309f\u30a0-\u30ff\u31f0-\u31ff]"  # Hiragana + Katakana
  )
  ```
- Trên `gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf`, tổng số token bị chặn là **`28,815`** (`20,572` CJK + `4,678` Hangul + `4,886` Kana, có giao nhẹ giữa các nhóm).
- Vẫn chỉ gắn `logit_bias` (`-100.0`) trên `translate_text()`, **tắt** trên `repair_lines()` và `extract_glossary_local()`.

### 3.2. Quét hậu kiểm Hangul/Kana/CJK-ExtA trong `hybrid_quality.py`
- Xuất `FOREIGN_EAST_ASIAN_RE` (dùng cùng 3 hệ chữ với `EAST_ASIAN_SCRIPT_RE`) trong `src/dich_truyen_agent/orchestrator/hybrid_quality.py`.
- Trong `verify_chunk_translation()`, dùng `FOREIGN_EAST_ASIAN_RE.finditer(translated_text)` thay cho `CJK_IDEOGRAPH_RE.finditer(...)` để mọi rò rỉ Hangul/Kana/CJK (từ server ngoài hoặc chunk `agy` cứu hộ) đều bị đưa vào `cjk_char_count` và `bad_lines` (`cjk_residue:<char>`).

---

## 4. Bảo Toàn Dấu Phân Cảnh (`————`) & Cổng Chống Hụt Đoạn Lớn (`hybrid_quality.py`, `llama_server.py`, `hybrid.py`)

### 4.1. Chỉ thị & chuẩn hóa dấu phân cảnh
- Thêm quy tắc `4.` vào `system_prompt` của `LlamaServerRunner.translate_text()`:
  `"4. Dịch ĐẦY ĐỦ từng đoạn, không tóm tắt hay bỏ sót câu; giữ nguyên các dòng phân cảnh (ví dụ `————`)."`
- Thêm `normalize_scene_dividers(raw_text: str, translated_text: str) -> str` trong `hybrid_quality.py` (gọi trong `HybridTranslationPipeline._postprocess_chunk_text`):
  - Biểu thức nhận diện dòng phân cảnh em-dash: `_EMDASH_DIVIDER_RE = re.compile(r"^[ \t]*[—─]{3,}[ \t]*$", re.MULTILINE)`.
  - Biểu thức nhận diện dòng phân cảnh sao/gạch: `_ALT_DIVIDER_RE = re.compile(r"^[ \t]*(?:[*＊]{3,}|-{3,})[ \t]*$")`.
  - Khi `raw_text` có ít nhất `1` dòng `_EMDASH_DIVIDER_RE` và **không** có dòng `_ALT_DIVIDER_RE`, tự động viết lại mọi dòng độc lập khớp `_ALT_DIVIDER_RE` trong `translated_text` thành `"————"` (không tốn thêm lượt repair).

### 4.2. Cổng phát hiện hụt đoạn / tóm tắt trên chunk dài
- Mở rộng `ChunkVerificationResult` thêm 2 trường:
  - `dropped_content: bool = False`
  - `missing_scene_dividers: int = 0` (bộ đếm chẩn đoán: `max(0, raw_dividers - vi_dividers)`, không tự gây escalate).
- Kiểm tra `dropped_content` áp dụng khi `raw_cjk >= 1000`:
  - `vi_body`: bỏ dòng 1 `# Chương ...` và dòng trống kế tiếp khi `not is_continuation`.
  - Đếm số đoạn văn xuôi không rỗng và không phải dòng phân cảnh (`raw_prose_paras`, `vi_prose_paras`, tách theo `\n+`).
  - Nếu **`len(vi_body.strip()) / raw_cjk < 2.20`** **hoặc** (**`raw_prose_paras >= 8`** và **`vi_prose_paras < max(2, math.floor(raw_prose_paras * 0.50))`**):
    - Đặt `dropped_content = True`, `length_ratio_ok = False`, và thêm `"dropped_content"` vào `reasons`.
    - `hybrid.py` tự động chuyển thẳng chunk bị mất đoạn sang `_escalate_chunk_to_agy` (vì `repair_lines` cấp dòng không thể phục hồi đoạn văn đã bị bỏ sót).

---

## 5. Cờ Tùy Chọn `--llama-lora` & Đồng Bộ Phiên Bản `2.11.2`

- **Cấu hình & CLI:**
  - `src/dich_truyen_agent/orchestrator/models.py`: thêm `llama_lora: str | None = None` vào `OrchestratorConfig`, `RunPolicy`, và `resolve_hybrid_settings()` (đọc `DICH_TRUYEN_LLAMA_LORA`, mặc định `None`).
  - `src/dich_truyen_agent/cli.py`: thêm cờ `--llama-lora <path>`, cho phép truyền kèm `--resume` giống các cờ `--llama-*` khác.
  - `src/dich_truyen_agent/orchestrator/orchestrator.py`: bổ sung `"llama_lora"` vào danh sách trường khôi phục khi `--resume` và `.env` fallback khi chuyển `agy → hybrid`.
  - `src/dich_truyen_agent/orchestrator/hybrid.py`: truyền `llama_lora=config.llama_lora` sang `LlamaServerManager(...)`.
- **`LlamaServerManager` (`src/dich_truyen_agent/orchestrator/runners/llama_server.py`):**
  - Thêm tham số tùy chọn `llama_lora: Path | str | None = None`.
  - Trong `start()` (chỉ khi `autostart` và chưa attach server ngoài): nếu `self.llama_lora is not None and not self.llama_lora.is_file()`, ném `LlamaServerUnavailableError(f"llama-server LoRA adapter not found: {self.llama_lora}")`.
  - Trong `build_command()`: khi `self.llama_lora is not None`, thêm `["--lora", str(self.llama_lora)]`.
- **Đồng bộ phiên bản `2.11.2`:**
  - Nâng `2.11.1 → 2.11.2` trong `pyproject.toml`, `uv.lock`, `src/dich_truyen_agent/__init__.py`, `tests/test_orchestrator_models.py`.
  - Cập nhật `.env.example` (thêm `# DICH_TRUYEN_LLAMA_LORA=`), `ARCHITECTURE.md` (sub-bullet `v2.11.2` dưới `v2.11`), `.harness/source/guides/shared-main-agent.md`, và chạy `uv run python tools/sync_harness_adapters.py` để đồng bộ `AGENTS.md` / `CLAUDE.md`.

---

## 6. Thiết Kế Công Cụ & Cổng Kiểm Chứng Bước 3.0 (`tools/local_benchmark/lora_smoketest.py`)

Công cụ độc lập pure-Python (`struct`, `math`, `json`, `httpx`, 0 dependency mới) nằm trong `tools/local_benchmark/lora_smoketest.py`, tái sử dụng trực tiếp `LlamaServerManager` và `LlamaServerRunner` của `v2.11.2` (chạy trên port riêng **`1239`**, **`$0`**, `0` quota `agy`):

1. **`inspect_gemma4_lora_targets(base_gguf_path: Path) -> list[LoraTargetTensor]`:**
   - Đọc header metadata + tensor descriptors từ file `.gguf` cơ sở (không đọc tensor weights).
   - Lọc nghiêm ngặt các tensor **2D** khớp `^blk\.(\d+)\.(attn_q|attn_k|attn_v|attn_output|ffn_gate|ffn_up|ffn_down)\.weight$`.
   - Xác nhận đúng `205` tensor trên `gemma-4-26B-A4B-it` (`0` tensor `attn_v` ở các tầng global `5, 11, 17, 23, 29`; `0` tensor 3D `ffn_*_exps`).
2. **`write_synthetic_gguf_lora(out_path, targets, *, rank=16, alpha=16.0, mode="zero"|"nonzero") -> Path`:**
   - Xuất file nhị phân GGUF v3 adapter chuẩn mà `llama.dll b13689` yêu cầu:
     - Metadata: `general.architecture="gemma4"`, `general.type="adapter"`, `adapter.type="lora"`, `adapter.lora.alpha=float32(alpha)`, `general.alignment=uint32(32)`.
     - `410` tensor `GGML_TYPE_F16` (`type=1`), căn lề 32 byte: `<name>.lora_a` shape `[ne0, rank]` và `<name>.lora_b` shape `[rank, ne1]` (đúng thứ tự dimensions `[ne0, ne1]` của GGUF / đã transpose của `llama.cpp`).
     - `mode="zero"`: `A = 1e-3` FP16, `B = 0.0` FP16 (kiểm tra nạp sạch + bảo toàn phân phối gốc).
     - `mode="nonzero"`: `A, B = ±1e-4` FP16 xen kẽ tất định (buộc CUDA kernel chạy thật 100% phép nhân ma trận LoRA trên cả `205` tensor ở mọi token decode & MTP verify).
   - Dung lượng ước tính mỗi adapter `r=16` FP16: `~135 MB` (ghi vào `.tmp/step30-lora/` và xóa sạch sau khi đo xong).
3. **`audit_hf_to_gguf_lora_mapping(targets) -> dict[str, Any]`:**
   - Kiểm chứng biểu thức regex Unsloth/PEFT dự kiến dùng ở Pha 3:
     `r"^(?:language_model\.)?model\.layers\.\d+\.(?:self_attn\.(?:q|k|v|o)_proj|mlp\.(?:gate|up|down)_proj)$"`
   - Xác nhận ánh xạ 1-1 tới đúng `205` tensor GGUF (`q_proj→attn_q`, `k_proj→attn_k`, `v_proj→attn_v`, `o_proj→attn_output`, `gate_proj→ffn_gate`, `up_proj→ffn_up`, `down_proj→ffn_down`) và **loại trừ tuyệt đối** `vision_tower.*` cùng `experts.*`.
4. **Ma trận đo A/B trực tiếp trên port `1239`:**
   - Chạy lần lượt `C0_no_lora`, `C1_zero_lora_r16`, `C2_nonzero_lora_r16` (cùng bật `--moe-cache-fit --moe-cache-cpu-share 0.90` + `draft-mtp` + `28,815` `logit_bias` + compact static glossary).
   - Đầu vào mỗi cấu hình: `Ch.5` (`single-shot`) + `Ch.84` (`Chunk 0` & `Chunk 1`).
   - Ghi lại: dung lượng `--moe-cache-mib` thực tế từ log server, `decode tok/s` từng lượt & `% chênh lệch vs C0`, `MTP acceptance %`, `Ch.84 Chunk 1 cached_tokens`, trạng thái crash/lỗi CUDA, và xuất báo cáo `docs/benchmarks/2026-12-25-gemma4-26b-step30-lora-smoketest.md`.

### Tiêu chí cổng quyết định Go/No-Go (Bước 3.0)
- **GO sang Pha 3 (Vertex AI `A100 40GB` Spot LoRA/DPO):**
  - `C2_nonzero_lora_r16` chạy hoàn tất `0` crash / `0` lỗi kernel CUDA.
  - `decode >= 60.0 tok/s` và suy giảm `<= 25%` so với `C0_no_lora`.
  - `MTP acceptance >= 25%` trên `C1_zero_lora_r16` và `C2_nonzero_lora_r16`.
  - `Ch.84 Chunk 1` giữ được `cached_tokens > 0`.
  - Đối chiếu ánh xạ `205/205` tensor 2D HF↔GGUF hợp lệ.
- **NO-GO với `--lora` runtime (chuyển hướng Merge BF16 vào trọng số gốc):**
  - Xung đột / crash khi chạy đồng thời với `--moe-cache-fit` hoặc `draft-mtp`, **hoặc** `decode < 45.0 tok/s`.

---

## 7. Kế Hoạch Kiểm Thử & Phạm Vi Không Bao Gồm (Non-Goals)

### 7.1. Kiểm thử tự động offline + 6 quality gates
- `tests/test_gguf_vocab.py`: kiểm chứng lọc CJK + Hangul + Kana, loại trừ `<0xXX>` và dấu câu.
- `tests/test_llama_server_runner.py`: `_estimate_prompt_tokens` tách biệt CJK vs Việt/Latin, không còn fence ```` ```yaml ````, rule `4.` giữ dấu phân cảnh, cờ `--lora` và lỗi `LlamaServerUnavailableError` khi file LoRA thiếu.
- `tests/test_hybrid_quality.py`: bắt ký tự Hangul/Kana trong `verify_chunk_translation`, `normalize_scene_dividers` (`***`/`---` → `————` khi raw dùng `—`), `dropped_content` (`ratio < 2.20` hoặc `< 50%` số đoạn khi `raw_paras >= 8`), `missing_scene_dividers` chẩn đoán.
- `tests/test_hybrid_orchestrator.py` & `tests/test_orchestrator_models.py`: `_format_local_glossary_compact` bỏ `note` và giữ `ngôi kể`/`thoại`/`cấm`, `dropped_content` bỏ qua `repair_lines` đi thẳng sang chunk escalation, `llama_lora` trong `RunPolicy` & `--resume`, version `2.11.2`.
- `tests/test_lora_smoketest.py`: test synthetic GGUF v3 base header → `inspect_gemma4_lora_targets` (bỏ tensor 3D & thiếu `attn_v` tầng global) → `write_synthetic_gguf_lora` (căn lề 32-byte, header metadata `adapter`/`lora`, shape `[ne0, rank]` & `[rank, ne1]`, `zero` vs `nonzero`) → `audit_hf_to_gguf_lora_mapping`.
- Đạt đủ 6 quality gates: `uv lock --check --offline`, `pytest -q`, `ruff check`, `ruff format --check`, `tools/sync_harness_adapters.py --check`, `tools/check_privacy_hygiene.py`.

### 7.2. Kiểm chứng thực tế tiết kiệm quota (`Ch.1081` + Bước 3.0)
1. **Shadow test `Ch.1081` (`--hybrid-glossary-mode off --stop-after translate`, `0` token mining):**
   - Xác nhận: `cjk_logit_bias_tokens == 28,815`, `prompt_tokens` từng chunk về `~6.5k–8.5k` (không chunk nào bị kẹp `2,048`), `local_prompt_cache_hit_ratio >= 0.35`, và `chapter_escalated == 0`.
2. **Smoke-test Bước 3.0 trên port `1239` (`$0`, `0` quota `agy`):**
   - Ghi báo cáo `docs/benchmarks/2026-12-25-gemma4-26b-step30-lora-smoketest.md` kèm kết luận **GO / NO-GO** cho Pha 3, dọn sạch `.tmp/`.

### 7.3. Phạm vi không bao gồm (Non-Goals)
- Không chạy lại toàn bộ 12 chương `Ch.84–85` + `Ch.1075–1084` ở vòng này (để tiết kiệm thời gian & quota `agy`).
- Không khởi chạy job huấn luyện trên Google Cloud Vertex AI (chờ kết luận GO từ Bước 3.0).
- Không triển khai bộ chấm mật độ cổ văn (Classical/Allusion Router) trong `v2.11.2`.
- Không sửa `books/*`, không đổi hành vi nhánh mặc định `--engine agy`, không thêm dependency mới vào `pyproject.toml`.
