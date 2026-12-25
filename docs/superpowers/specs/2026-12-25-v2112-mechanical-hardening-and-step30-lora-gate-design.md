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

## 5. Cờ Tùy Chọn `--llama-lora`, `--llama-mtp-model none` & Đồng Bộ Phiên Bản `2.11.2`

- **Cấu hình & CLI:**
  - `src/dich_truyen_agent/orchestrator/models.py`: thêm `llama_lora: str | None = None` vào `OrchestratorConfig`, `RunPolicy`, và `resolve_hybrid_settings()` (đọc `DICH_TRUYEN_LLAMA_LORA`, mặc định `None`). Chuẩn hóa giá trị sentinel `"none" | "off" | "false" | "0"` → `None` cho cả `llama_mtp_model` (`--llama-mtp-model none` / `DICH_TRUYEN_LLAMA_MTP_MODEL=none`) lẫn `llama_lora` (giống quy ước `--agy-fallback-model none`).
  - `src/dich_truyen_agent/cli.py`: thêm cờ `--llama-lora <path>`, cho phép truyền cả `--llama-lora` và `--llama-mtp-model none` kèm `--resume` giống các cờ `--llama-*` khác.
  - `src/dich_truyen_agent/orchestrator/orchestrator.py`: bổ sung `"llama_lora"` vào danh sách trường khôi phục khi `--resume` và `.env` fallback khi chuyển `agy → hybrid`; thêm guard `"llama_mtp_model" in hybrid_overrides` và `"llama_lora" in hybrid_overrides` để `.env` không bao giờ bật lại MTP/LoRA khi người dùng đã truyền tường minh `none`.
  - `src/dich_truyen_agent/orchestrator/hybrid.py`: truyền `llama_lora=config.llama_lora` sang `LlamaServerManager(...)`.
- **`LlamaServerManager` (`src/dich_truyen_agent/orchestrator/runners/llama_server.py`):**
  - Thêm tham số tùy chọn `llama_lora: Path | str | None = None`.
  - Trong `start()` (chỉ khi `autostart` và chưa attach server ngoài): nếu `self.llama_lora is not None and not self.llama_lora.is_file()`, ném `LlamaServerUnavailableError(f"llama-server LoRA adapter not found: {self.llama_lora}")`.
  - Trong `build_command()`: khi `self.llama_lora is not None`, thêm `["--lora", str(self.llama_lora)]`.
- **Đồng bộ phiên bản `2.11.2`:**
  - Nâng `2.11.1 → 2.11.2` trong `pyproject.toml`, `uv.lock`, `src/dich_truyen_agent/__init__.py`, `tests/test_orchestrator_models.py`.
  - Cập nhật `.env.example` (thêm `# DICH_TRUYEN_LLAMA_LORA=`, ghi chú `none` tắt MTP), `ARCHITECTURE.md` (sub-bullet `v2.11.2` dưới `v2.11`), `.harness/source/guides/shared-main-agent.md`, và chạy `uv run python tools/sync_harness_adapters.py` để đồng bộ `AGENTS.md` / `CLAUDE.md`.

---

## 6. Thiết Kế Công Cụ Chuyển Đổi Sản Xuất (`tools/convert_gemma4_lora.py`) & Cổng Kiểm Chứng Bước 3.0 (`tools/local_benchmark/lora_smoketest.py`)

### 6.1. Sự thật cấu trúc đã xác minh trên upstream `HF` + `llama.cpp` + `llama.dll b13689`
- **Tensor names trên `unsloth/gemma-4-26B-A4B-it` (`model.safetensors.index.json`):**
  - Khối ngôn ngữ dùng tiền tố `model.language_model.layers.{i}.{self_attn,mlp}.*` (`5` tầng Global `5,11,17,23,29` không có `v_proj`; `experts.{gate_up_proj,down_proj}`).
  - Khối hình ảnh `model.vision_tower.encoder.layers.{i}.*` **cũng có** `q_proj/k_proj/v_proj/o_proj/gate_proj/up_proj/down_proj` → phải **từ chối cứng** `vision_tower`/`embed_vision`/`audio_tower`.
- **Không cần hoán vị hàng RoPE (`0` permutation):** `Gemma4Model` trong `llama.cpp/conversion/gemma.py` giữ nguyên thứ tự chiều `q_proj`/`k_proj` (dùng `rope_freqs.weight` riêng cho proportional RoPE). Bố cục row-major PyTorch PEFT `lora_A (r, in)` / `lora_B (out, r)` khớp **1-1 không cần đảo byte** với GGML `[ne0=in, ne1=r]` / `[ne0=r, ne1=out]` (và 3D MoE `[ne0, r, 128]` / `[r, ne1, 128]`).
- **`llama.dll b13689`** đã tích hợp kiểm tra GGUF adapter (`general.type="adapter"`, `adapter.type="lora"`, `adapter.lora.alpha`, nhánh 3D `' has incorrect expert count`).

### 6.2. Công cụ CLI chuyển đổi sản xuất `tools/convert_gemma4_lora.py` (0 dependency ML ngoài)
- Đọc `adapter_config.json` + `adapter_model.safetensors` (`F16`, `BF16` qua bảng LUT 65,536 phần tử có clamp `±65504`, và `F32`) và đối chiếu trực tiếp header `.gguf` local (**không cần tải 52 GB HF base model**).
- `inspect_gemma4_lora_targets(base_gguf_path, *, include_experts=False) -> list[LoraTargetTensor]`: trả đúng `205` tensor 2D (hoặc `205 + 60 = 265` khi bật `include_experts=True` cho `ffn_gate_up_exps`/`ffn_down_exps` `[ne0, ne1, 128]`).
- `map_peft_key_to_gguf(key) -> tuple[str, str] | None`: nhận diện các biến thể tiền tố PEFT/Unsloth (`base_model.model.model.language_model.layers...`, hậu tố `.default`), **ném lỗi cứng** nếu phát hiện `vision_tower`/`embed_vision`/`audio_tower`, ánh xạ 1-1 sang `blk.{i}.attn_{q,k,v,output}.weight` / `blk.{i}.ffn_{gate,up,down}.weight` (+ 3D `experts.{gate_up_proj,down_proj}`).
- `write_gguf_lora_adapter(out_path, lora_pairs, *, alpha=16.0, architecture="gemma4") -> Path`: xuất file GGUF v3 `GGML_TYPE_F16` (`type=1`), căn lề 32-byte, kiểm tra khớp kích thước từng cặp với base GGUF.

### 6.3. Ma trận đo A/B mở rộng Bước 3.0 (`tools/local_benchmark/lora_smoketest.py`, Port `1239`, `$0`)
Sinh mock PEFT `.safetensors`, chuyển đổi thật end-to-end qua `tools/convert_gemma4_lora.py`, rồi chạy qua `LlamaServerManager(..., llama_lora=...)` & `LlamaServerRunner` (`--moe-cache-fit --moe-cache-cpu-share 0.90` + `28,815` `logit_bias` + compact static glossary) trên `Ch.5` (`single-shot`) + `Ch.84` (`Chunk 0` & `Chunk 1`):

| Cấu hình | Mô tả | Mục tiêu đo |
| :--- | :--- | :--- |
| **`C0_base_mtp_on`** | Không LoRA, bật MTP | Đường cơ sở tốc độ, `--moe-cache-mib`, MTP %, `cached_tokens` |
| **`C1_2d_r16_zero`** | 2D Dense `r=16`, `B=0` | Kiểm chứng nạp sạch & bảo toàn phân phối gốc |
| **`C2a_2d_r16_tiny`** / **`C2b_2d_r32_tiny`** / **`C2c_2d_r64_tiny`** | 2D Dense (`1e-4` khác 0), rank `16 / 32 / 64` | Đo trần `--moe-cache-mib` và chi phí CUDA kernel theo bậc rank |
| **`C3a_2d_perturbed_mtp_on`** vs **`C3b_2d_perturbed_mtp_off`** | 2D Dense nhiễu `~1.5%` chuẩn trọng số (`σ_A = 1/sqrt(ne0)`, `σ_B = 0.015 * sqrt(r) / alpha`) ở bậc rank tốt nhất từ `C2`, **Bật MTP** vs **Tắt MTP (`--llama-mtp-model none`)** | Xác định độ tụt MTP khi phân phối dịch chuyển thật và điểm cắt bật/tắt MTP |
| **`C4_3d_experts_r8_probe`** | 3D MoE Expert LoRA (`r=8`, `ffn_gate_up_exps` + `ffn_down_exps`) | Kết luận dứt khoát `llama-server b13689 + --moe-cache-fit` có hỗ trợ 3D Expert LoRA không |

### Quy tắc chọn cấu hình sang Pha 3 (ghi vào `docs/benchmarks/2026-12-25-gemma4-26b-step30-lora-smoketest.md`)
- Giữ Bước 3.0 thuần kỹ thuật/hiệu năng (`$0`, `0` quota `agy`) để chốt Go/No-Go nhanh.
- **Mặc định an toàn cho `A100 40GB` Spot:** chọn **2D Dense ở bậc rank cao nhất (`r=32` hoặc `r=64`, fallback `r=16`) giữ được `decode >= 65.0 tok/s`**.
- **Ứng viên mở rộng 3D MoE Experts (`r=8`):** chỉ đưa vào Pha 3 nếu `C4_3d_experts_r8_probe` chạy ổn định `0` crash với `--moe-cache-fit` **và** giữ được `decode >= 60.0 tok/s`.
- **NO-GO với `--lora` runtime (chuyển hướng Merge BF16):** nếu `C2/C3` crash khi chạy kèm `--moe-cache-fit` hoặc `decode < 45.0 tok/s` ở cả MTP ON lẫn MTP OFF.

---

## 7. Kế Hoạch Kiểm Thử & Phạm Vi Không Bao Gồm (Non-Goals)

### 7.1. Kiểm thử tự động offline + 6 quality gates
- `tests/test_gguf_vocab.py`: kiểm chứng lọc CJK + Hangul + Kana, loại trừ `<0xXX>` và dấu câu.
- `tests/test_llama_server_runner.py`: `_estimate_prompt_tokens` tách biệt Đông Á vs Việt/Latin, không còn fence ```` ```yaml ````, rule `4.` giữ dấu phân cảnh, cờ `--lora` và lỗi `LlamaServerUnavailableError` khi file LoRA thiếu.
- `tests/test_hybrid_quality.py`: bắt ký tự Hangul/Kana trong `verify_chunk_translation`, `normalize_scene_dividers` (`***`/`---` → `————` khi raw dùng `—`), `dropped_content` (`ratio < 2.20` hoặc `< 50%` số đoạn khi `raw_paras >= 8`), `missing_scene_dividers` chẩn đoán.
- `tests/test_hybrid_orchestrator.py` & `tests/test_orchestrator_models.py`: `_format_local_glossary_compact` bỏ `note` và giữ `ngôi kể`/`thoại`/`cấm`, `dropped_content` bỏ qua `repair_lines` đi thẳng sang chunk escalation, `llama_lora` & `--llama-mtp-model none` trong `RunPolicy` & `--resume`, version `2.11.2`.
- `tests/test_convert_gemma4_lora.py`: kiểm chứng `BF16/F32/F16` `.safetensors` reader, `map_peft_key_to_gguf` (bao gồm từ chối `vision_tower`), đối chiếu shape 2D & 3D với base GGUF, căn lề 32-byte và header GGUF v3 adapter.
- `tests/test_lora_smoketest.py`: test synthetic mock PEFT → `convert_gemma4_lora` → `--moe-cache-mib` log parser → evaluator `select_phase3_recommendation`.
- Đạt đủ 6 quality gates: `uv lock --check --offline`, `pytest -q`, `ruff check`, `ruff format --check`, `tools/sync_harness_adapters.py --check`, `tools/check_privacy_hygiene.py` (mở rộng `ruff` cho `tools/convert_gemma4_lora.py`).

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
