# Design: Nâng Cấp Hybrid `v2.11.1` — Tối Ưu Pha 1 (MoE Cache, CJK Logit Bias, Static Prefix Cache) & Chặn Rò Rỉ Chapter Escalation

- **Ngày tạo:** 2026-12-25
- **Tác giả:** Antigravity / Pair Programming
- **Trạng thái:** Chờ phê duyệt đặc tả (Pending Spec Review)
- **Phiên bản mục tiêu:** `v2.11.1` (`pyproject.toml`, `src/dich_truyen_agent/__init__.py`, `ARCHITECTURE.md`, `.harness/source/guides/shared-main-agent.md`, `.env.example`, và các adapter sinh tự động)
- **Tài liệu liên kết:**
  - Đặc tả nền tảng `v2.11.0`: [2026-12-24-hybrid-llama-server-architecture-design.md](./2026-12-24-hybrid-llama-server-architecture-design.md)
  - Nghiên cứu tối ưu phần cứng & model: [2026-12-25-gemma4-26b-hardware-model-optimization.md](../../research/2026-12-25-gemma4-26b-hardware-model-optimization.md)
  - Báo cáo micro-benchmark Pha 1: [2026-12-25-gemma4-26b-phase1-microbench.md](../../benchmarks/2026-12-25-gemma4-26b-phase1-microbench.md)
  - Báo cáo nghiệm thu thực tế `v2.11.0`: [2026-12-24-v211-hybrid-acceptance.md](../../benchmarks/2026-12-24-v211-hybrid-acceptance.md)

---

## 1. Mục Tiêu & Cơ Sở Thực Chứng

### 1.1. Hai nguồn số liệu thực nghiệm làm nền tảng thiết kế
1. **Micro-benchmark Pha 1 trên `llama-server b13689` (`books/kiem-lai` `Ch.5` & `Ch.84`):**
   - **Thắng lớn #1 — `--moe-cache-fit --moe-cache-cpu-share 0.90`:** Đẩy tốc độ sinh từ `62.72 → 80.56–84.14 tok/s` (`+28.4%` đến `+43.5%`, GPU Util `39.3% → 77.5%`), đánh đổi bằng RAM peak `~45.3 GB` (an toàn trên máy `64 GB`).
   - **Thắng lớn #2 — `logit_bias` chặn `20,572` token chữ Hán (`-100.0`):** Triệt tiêu `100%` lỗi sót chữ Hán ngay ở lượt đầu (`Ch.5`: `4 → 0`; `Ch.84` 3 chunk: `1 → 0`) với **chi phí tốc độ `0.0%`** (`80.56 → 80.54 tok/s`, MTP `34.98% → 35.10%`).
   - **Thắng lớn #3 — Static `system_prompt` (`style_block` + Glossary) với SWA RAM Checkpoints mặc định (`--swa-full false`):** Tái sử dụng `6,179 / 9,434` token (`65.5%`) qua các chunk ở `0 MiB` VRAM phụ trội, cắt `prompt_ms` từ `2,694.8 ms → 1,140.8 ms` (`-57.7%`).
   - **3 giả thuyết đã bị bác bỏ (TUYỆT ĐỐI KHÔNG đưa vào code):**
     - Pin 8 P-core (`-t 8 --cpu-mask 0x5555 --cpu-strict 1 --prio 2`): chậm `-49.1%` (`62.72 → 31.93 tok/s`).
     - Tăng `--spec-draft-p-min 0.75` (`n-max 2/3/4 + ngram-mod`): chậm `-3.0%..-5.5%` do cắt nháp quá sớm.
     - Bật `--swa-full`: chiếm VRAM của `--moe-cache-fit`, làm tụt tốc độ `-44.6%` (`81.38 → 45.11 tok/s`).
2. **Nghiệm thu thực tế `v2.11.0` (`Ch.84–85` & `Ch.1075–1084`):**
   - `Ch.1075–1084` đạt `0` lỗi QA cứng và **thắng `agy_baseline` trên Blind Judge (`8.78` vs `8.55`)**, nhưng **`4/10` chương (`Ch.1077, 1078, 1081, 1083`) bị đẩy nguyên chương sang Bước 4 `chapter_escalated`**, tiêu thụ **`1,184,031` token `agy`** do: (a) lệch tiêu đề `# Chương <id>:` ở Chunk 0 chỉ được phát hiện sau khi ghép toàn chương; (b) biến thể chính tả tiếng Việt `i/y` (`Lý Hy Thánh` vs `Lý Hi Thánh`); và (c) chunk sau khi `agy` cứu hộ không qua hậu kiểm/chuẩn hóa trước khi ghép.

### 1.2. Tại sao phải hoàn tất `v2.11.1` trước Bước 3.0 (Fine-Tuning LoRA/DPO)
- Thiết lập đúng **baseline sản xuất thực sự** (`--moe-cache-fit` + CJK `logit_bias` + prefix cache + giảm `chapter_escalated`) để đo chính xác chất lượng và chi phí token `agy` trước khi đánh giá Bước 3.0.
- Đảm bảo khi tạo tập dữ liệu `rejected` cho DPO ở Pha 3 bằng `llama-server` local, mô hình không lãng phí dung lượng học "chống sót chữ Hán" (đã được `logit_bias` xử lý cứng `100%`) mà tập trung học ngữ nghĩa câu phức, điển cố và văn phong cổ trang.

---

## 2. Tự Động Bật `--moe-cache-fit` Theo Phần Cứng (`models.py` + `llama_server.py`)

### 2.1. Cấu hình `auto` tương thích ngược (`src/dich_truyen_agent/orchestrator/models.py`)
- Đổi kiểu và mặc định trong cả `OrchestratorConfig` lẫn `RunPolicy`:
  - `OrchestratorConfig.llama_n_cpu_moe: int | None = Field(default=None, ge=0)`
  - `RunPolicy.llama_n_cpu_moe: int | None = None`
- Trong `OrchestratorConfig.resolve_hybrid_settings()`:
  - Nếu người dùng truyền `--llama-n-cpu-moe <N>` hoặc đặt `DICH_TRUYEN_LLAMA_N_CPU_MOE=<N>` trong OS env / `.env`: trả về `int >= 0` (ép cứng chế độ tĩnh).
  - Nếu **không** đặt ở cả 3 nguồn trên: trả về `None` (chế độ `auto`).
- **Tương thích `--resume`:**
  - Các file `run_summary.json` cũ của `v2.11.0` lưu `"llama_n_cpu_moe": 13` vẫn giải mã hợp lệ thành `int` (`13`).
  - Các phiên chạy mới ở chế độ `auto` lưu `"llama_n_cpu_moe": null`.
  - Giữ nguyên 100% khả năng chuyển đổi 2 chiều `--resume --engine <agy|hybrid>`.

### 2.2. Hàm dò RAM vật lý & quy tắc sinh cờ (`src/dich_truyen_agent/orchestrator/runners/llama_server.py`)
- Hằng số:
  - `MIN_RAM_GIB_FOR_MOE_CACHE_FIT = 48.0`
  - `DEFAULT_FALLBACK_N_CPU_MOE = 13`
  - `DEFAULT_MOE_CACHE_CPU_SHARE = 0.90`
- Hàm thuần stdlib `detect_total_ram_gib() -> float | None` (0 dependency mới):
  - Windows (`os.name == "nt"`): gọi `ctypes.windll.kernel32.GlobalMemoryStatusEx` lấy `ullTotalPhys / (1024**3)`.
  - POSIX: dùng `os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / (1024**3)` (fallback đọc `MemTotal:` từ `/proc/meminfo`).
  - Mọi ngoại lệ đều bắt an toàn và trả `None`.
- Cập nhật `LlamaServerManager.__init__`:
  - `n_cpu_moe: int | None = None`
  - `moe_cache_cpu_share: float = DEFAULT_MOE_CACHE_CPU_SHARE`
  - `ram_gib_detector: Callable[[], float | None] = detect_total_ram_gib`
- Quy tắc `LlamaServerManager.build_command()`:
  - **Nhánh `auto` (`self.n_cpu_moe is None` và `ram_gib >= MIN_RAM_GIB_FOR_MOE_CACHE_FIT`):**
    Thêm `["--moe-cache-fit", "--moe-cache-cpu-share", f"{self.moe_cache_cpu_share:.2f}"]` và **bỏ hẳn** `--n-cpu-moe` (để không ghi đè tính toán `-cmoe` của `llama-server`). Giữ nguyên `-t` mặc định, `--load-mode none`, `--swa-full` mặc định `false`, và `-md <mtp> --spec-type draft-mtp` (không đặt `--spec-draft-p-min`).
  - **Nhánh fallback (`self.n_cpu_moe is None` và `ram_gib is None` hoặc `ram_gib < MIN_RAM_GIB_FOR_MOE_CACHE_FIT`):**
    Thêm `["--n-cpu-moe", str(DEFAULT_FALLBACK_N_CPU_MOE)]`.
  - **Nhánh ép thủ công (`self.n_cpu_moe is not None`):**
    Thêm `["--n-cpu-moe", str(self.n_cpu_moe)]`.

---

## 3. Bộ Trích Xuất CJK `logit_bias` Từ GGUF (`runners/gguf_vocab.py` + `LlamaServerRunner`)

### 3.1. Mô-đun độc lập `src/dich_truyen_agent/orchestrator/runners/gguf_vocab.py`
Thiết kế thuần Python (`struct` + `re` + `pathlib`, 0 dependency mới, không chạm vùng tensor `13.27 GiB`):
- **Parser header GGUF v2/v3:**
  - Xác minh `magic == b"GGUF"` và `version in (2, 3)`.
  - Đọc `tensor_count` (`uint64`) và `metadata_kv_count` (`uint64`).
  - Duyệt tuần tự `metadata_kv_count` cặp `(key, value_type, value)`, hỗ trợ đầy đủ 13 kiểu giá trị GGUF (`0..12`: `UINT8`, `INT8`, `UINT16`, `INT16`, `UINT32`, `INT32`, `FLOAT32`, `BOOL`, `STRING`, `ARRAY`, `UINT64`, `INT64`, `FLOAT64`), bỏ qua mọi key khác để tối ưu tốc độ và chỉ giải mã danh sách string khi `key == "tokenizer.ggml.tokens"`.
  - Dừng ngay sau khi đọc xong `"tokenizer.ggml.tokens"` (không đọc tensor descriptors hay dữ liệu trọng số).
- **Lọc token chữ Hán:**
  - Biểu thức chính quy: `_CJK_VOCAB_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")`.
  - Loại trừ token byte-fallback thô khớp `^<0x[0-9A-Fa-f]{2}>$`.
  - Kết quả trên `gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf`: đúng `20,572` token ID.
- **Cache trong bộ nhớ tiến trình:**
  - `load_cjk_logit_bias(gguf_path: Path | str, *, bias: float = -100.0) -> tuple[tuple[int, ...], dict[str, float]]`
  - Memoize theo `(str(resolved_path), stat.st_size, stat.st_mtime_ns)` → đọc ~`80 ms` đúng 1 lần mỗi lượt chạy `orchestrate`, không ghi file cache ra đĩa và không cấp phát lại dict ở mỗi chunk.

### 3.2. Tích hợp vào `LlamaServerRunner`
- Bổ sung tham số tùy chọn vào `LlamaServerRunner.__init__`:
  - `llama_model: Path | str | None = None`
  - `ctx_size: int = 16384`
  - `enable_cjk_logit_bias: bool = True`
- Trên lượt gọi `translate_text()` đầu tiên (lazy init):
  - Nếu `self.llama_model` chưa có (chế độ attach vào server chạy sẵn mà không truyền `--llama-model`), gọi `GET /props` (`timeout=2.0s`) một lần duy nhất để đọc `model_path` (fallback `default_generation_settings.model` nếu tồn tại).
  - Nếu file GGUF cục bộ tồn tại và đọc thành công: lưu `self._cjk_logit_bias` và đặt `self._cjk_logit_bias_tokens = len(bias_map)`.
  - Nếu thiếu file, server ở môi trường không trả đường dẫn cục bộ, hoặc gặp lỗi `(OSError, ValueError, struct.error, httpx.HTTPError)`: degrade êm về `self._cjk_logit_bias = None`, `self._cjk_logit_bias_tokens = 0` và **không** làm gãy phiên dịch.
- **Phạm vi áp dụng bắt buộc:**
  - **BẬT** `logit_bias` trên `translate_text()`.
  - **TẮT** `logit_bias` trên `repair_lines()` và `extract_glossary_local()` (vì 2 tác vụ này cần đối chiếu hoặc xuất khóa chữ Hán).

---

## 4. Static Chapter `system_prompt`, Prefix KV-Cache & Bảo Vệ Cửa Sổ `16k`

### 4.1. Cấu trúc prompt tĩnh xuyên suốt các chunk của chương
- Hằng số: `STATIC_SYSTEM_GLOSSARY_MAX_CHARS = 18_000`.
- `HybridTranslationPipeline` tính `chapter_ctx = build_chapter_glossary_context(self.workspace_root, cid, raw_text)` và `chapter_ctx_yaml = _format_glossary_yaml(chapter_ctx)` **1 lần duy nhất trước vòng lặp chunk** của chương `cid`.
- **Chế độ tĩnh mặc định (`len(chapter_ctx_yaml) <= STATIC_SYSTEM_GLOSSARY_MAX_CHARS`):**
  - `system_prompt` hoàn toàn **bất biến giữa Chunk 0 và Chunk `1..N-1`**:
    1. Vai trò dịch giả văn học Trung–Việt.
    2. `_format_style_block(style_data)` (gồm `examples`, `genre_register`, craft rules).
    3. Quy tắc chung bất biến (chỉ xuất văn bản tiếng Việt thuần túy, không YAML/chú thích/chữ Hán, tuân thủ đúng glossary và cấm `rejected_aliases`).
    4. Khối `### Glossary Context` đặt ở cuối `system_prompt`.
  - `user` message chứa mọi phần biến thiên theo chunk:
    1. `### chapter_id: {chapter_id}`
    2. Chỉ thị tiêu đề theo vị trí chunk (`Chunk đầu`: dòng 1 `# Chương {chapter_id}: <Tiêu đề Hán-Việt>`, dòng 2 trống; `Phần tiếp nối`: cấm lặp tiêu đề `# Chương ...`).
    3. `### Ngữ cảnh liền trước (prev_tail)` (nếu có).
    4. `### Nguyên tác tiếng Trung`.
- **Fallback an toàn (`len(chapter_ctx_yaml) > STATIC_SYSTEM_GLOSSARY_MAX_CHARS`):**
  - Giữ `style_block` + quy tắc bất biến trong `system_prompt` và đặt `chunk_ctx_yaml` (lọc riêng theo chunk) ở `user` để không bao giờ chiếm quá nhiều ngân sách cửa sổ `-c 16384`.
- **Lưu ý bảo toàn cache:** `chunk_ctx` vẫn được tính riêng từng chunk để phục vụ `verify_chunk_translation` và `check_glossary_adherence` (không kiểm tra thiếu thuật ngữ của chunk khác).

### 4.2. Sampler, `cache_prompt` & kẹp trần `max_tokens`
- Mặc định mới của `LlamaServerRunner.translate_text()`:
  - `temperature: float = 0.2`
  - `top_p: float = 0.95`
  - `top_k: int = 64`
  - `min_p: float = 0.05`
  - Không bật `DRY` mặc định (giữ trọn tốc độ `80.5–84.1 tok/s` và tránh lệch âm Hán–Việt ở `temp=0.3 + DRY 0.6`).
- Payload JSON gửi `/v1/chat/completions` trên `translate_text()` luôn kèm `"cache_prompt": True`, `"top_k": top_k`, `"min_p": min_p`, và `"logit_bias"` (nếu khả dụng).
- **Kẹp trần phòng vệ cửa sổ `-c 16384`:**
  - `est_prompt_tokens = math.ceil(total_prompt_chars / 2.2) + 128`
  - `safe_max_tokens = max(2048, min(max_tokens, self.ctx_size - est_prompt_tokens - 512))`

### 4.3. Telemetry Prefix Cache & Logit Bias
- `LocalCompletionResult` bổ sung `cached_tokens: int = 0`, trích xuất theo thứ tự ưu tiên từ phản hồi JSON của `llama-server`:
  1. `timings.cache_n` (nếu có)
  2. `usage.prompt_tokens_details.cached_tokens` (nếu có)
  3. `data.tokens_cached` (nếu có)
- `hybrid_summary` bổ sung:
  - `local_total_prompt_tokens`: tổng `prompt_tokens` của mọi lượt gọi local
  - `local_total_cached_tokens`: tổng `cached_tokens` của mọi lượt gọi local
  - `local_prompt_cache_hit_ratio`: `round(cached / prompt, 4)` (`0.0` nếu `prompt == 0`)
  - `cjk_logit_bias_tokens`: số lượng token chữ Hán thực tế đang được chặn (`20572` trên Gemma 4, `0` nếu degrade)

---

## 5. Luồng Chặn Rò Rỉ `chapter_escalated` 3 Tầng

Áp dụng chính sách **cân bằng & an toàn ngữ cảnh** nhằm triệt tiêu tình trạng dịch xong 3–4 chunk rồi mới bị vứt nguyên chương ở bước ghép cuối.

### 5.1. Tầng 1 — Kiểm tra & sửa Header `# Chương <id>:` ngay tại Chunk 0
- Thêm `normalize_hybrid_chunk0_header(text: str, chapter_id: int) -> str` trong `src/dich_truyen_agent/orchestrator/hybrid_quality.py` (không làm thay đổi `normalize_staged_chapter_header` dùng cho nhánh standalone `agy` vì nhánh hybrid tự truyền đúng `chunk_raw` của `chapter_id`):
  1. Chạy `normalize_staged_chapter_header(text, chapter_id)`.
  2. Nếu dòng 1 vẫn chưa khớp `^# (?:Chương|Chuong) {chapter_id}(?!\d)`:
     - Nếu dòng 1 khớp tiêu đề lệch số chương gốc tiếng Trung `^#*\s*(Chương|Chuong)\s+\d+(?!\d)\s*(?:[:.\-–—]\s*(.*))?$` (ví dụ `# Chương 1068: Hỏi Đạo` ở `chapter_id=1077`), viết lại thành `# Chương {chapter_id}: <Tiêu đề>` (hoặc `# Chương {chapter_id}` nếu không có tiêu đề phụ) và đảm bảo dòng 2 là `""`.
     - Nếu dòng 1 là tiêu đề ngắn dạng `# <Tiêu đề>` (`<= 120` ký tự, chưa có chữ `Chương`, dòng 2 để trống), viết lại thành `# Chương {chapter_id}: <Tiêu đề>`.
- Mở rộng `ChunkVerificationResult` thêm `header_ok: bool = True` và `verify_chunk_translation(..., chapter_id: int | None = None)`:
  - Khi `chapter_id is not None and not is_continuation`, kiểm tra dòng 1 khớp `^# (?:Chương|Chuong) {chapter_id}(?!\d)` và `len(lines) >= 2 and lines[1] == ""`.
  - Nếu lỗi: đặt `header_ok = False`, thêm `"bad_header"` vào `reasons`, và đưa dòng 1 vào `bad_lines` để Local Surgical Repair / Chunk-0 Escalation sửa dứt điểm ngay tại Chunk 0.
- `_is_adherence_acceptable(ver, ...)` bắt buộc yêu cầu `ver.header_ok`.

### 5.2. Tầng 2 — Chuẩn hóa Chính tả Tiếng Việt `i/y` Đồng Âm Dấu về Chuẩn Glossary
- Thêm `fold_vietnamese_iy(text: str) -> str` và `canonicalize_glossary_orthography(text: str, glossary_context: GlossaryContext) -> str` trong `src/dich_truyen_agent/orchestrator/hybrid_quality.py`:
  - Bảng cặp cùng thanh điệu: `i↔y`, `í↔ý`, `ì↔ỳ`, `ỉ↔ỷ`, `ĩ↔ỹ`, `ị↔ỵ`.
  - **Ràng buộc âm vị học nghiêm ngặt:** Chỉ gộp `y → i` khi nó là **nguyên âm chính duy nhất đứng cuối âm tiết sau một phụ âm đầu tiếng Việt** (`qu`, `ngh`, `ng`, `nh`, `ch`, `gh`, `gi`, `kh`, `ph`, `th`, `tr`, hoặc một phụ âm đơn `[bcdđghklmnpqrstvx]`, không theo sau bởi chữ cái/số). **Tuyệt đối không gộp** bán nguyên âm cuối vần (`tai ≠ tay`, `mai ≠ may`, `hải ≠ hãy`, `tui ≠ tuy`).
  - Từ `glossary_context.terms`, lập bảng đối chiếu các cụm đa từ (`len(translation.split()) >= 2`) duy nhất theo khóa `fold_vietnamese_iy(translation).casefold()`. Nếu khóa khớp mơ hồ giữa `>= 2` bản dịch chuẩn khác nhau trong cùng chương thì bỏ qua để không sửa nhầm.
  - Quét văn bản dịch với ranh giới từ `(?<!\w)...(?!\w)` và thay thế những cụm lệch mặt chữ `i/y` (ví dụ `Lý Hy Thánh` → `Lý Hi Thánh`) về đúng chuỗi chuẩn của `glossary.yaml` (bảo toàn viết hoa theo từ gốc trong glossary).

### 5.3. Tầng 3 — Word-Boundary `rejected_aliases`, Hậu Kiểm Sau `agy` & Chốt Chặn Cuối
- **Ranh giới từ trong `src/dich_truyen_agent/glossary.py`:**
  - Cập nhật `find_rejected_alias_usages` từ kiểm tra chuỗi con `alias not in text` sang regex ranh giới từ Unicode `(?<!\w){re.escape(alias)}(?!\w)` để loại bỏ dương tính giả khi một alias ngắn nằm bên trong một từ ghép tiếng Việt khác.
- **Chuẩn hóa & hậu kiểm thống nhất trên chunk sau `_escalate_chunk_to_agy`:**
  - Sau khi nhận văn bản từ `agy`, áp đúng chuỗi:
    `normalize_hybrid_chunk0_header` (nếu Chunk 0) / `strip_duplicate_continuation_header` (nếu Chunk `1..N-1`) → `normalize_cjk_punctuation` → `normalize_chunk_quotes` → `canonicalize_glossary_orthography`.
  - Chạy `verify_chunk_translation` lên chunk vừa cứu hộ. Nếu `not ver.ok`, `ver.length_ratio_ok`, và `0 < len(ver.bad_lines) <= MAX_SURGICAL_BAD_LINES`, chạy 1 lượt `llama_runner.repair_lines(...)` tại chỗ (0 quota `agy`) rồi kiểm tra lại.
- **Thay thế an toàn `rejected_aliases` đa từ còn sót ở hậu kiểm cuối chunk:**
  - Bổ sung `replace_residual_multiword_rejected_aliases(text: str, glossary_context: GlossaryContext) -> tuple[str, int]` trong `hybrid_quality.py`.
  - Trong vòng lặp chunk, `rejected_aliases` **vẫn ưu tiên đi qua Local Surgical Repair / Chunk Escalation trước** để sửa câu mượt tự nhiên; chỉ sau khi đã đi hết 2 bước đó mà vẫn còn `rejected_alias` đa từ rõ ràng (`len(alias.split()) >= 2`, `expected_translation` không rỗng, khớp ranh giới từ `(?<!\w)...(?!\w)`), mới tự thay thế sang `ctx_term.translation` nhằm bảo toàn chương ghép thay vì đẩy cả chương 15k chữ lên Bước 4 `agy`.
  - **Bước 4 (`chapter_escalated`)** vẫn được giữ nguyên làm lưới an toàn cuối cùng cho các lỗi nghiêm trọng không thể cứu (lệch `length_ratio`, mất nội dung, hoặc lỗi từ `validate_staged_glossary_consistency` cấp chương).

---

## 6. Đồng Bộ Phiên Bản `2.11.1` & Cấu Hình

- Nâng `version = "2.11.0"` → `"2.11.1"` trong `pyproject.toml` và `__version__ = "2.11.1"` trong `src/dich_truyen_agent/__init__.py`.
- Cập nhật `.env.example` (chuyển chú thích `# DICH_TRUYEN_LLAMA_N_CPU_MOE=` sang mô tả chế độ `auto` khi để trống/comment).
- Bổ sung ghi chú ngắn gọn cho `v2.11.1` trong `ARCHITECTURE.md` (dưới mục `v2.11` / `ADR-0012`) và `.harness/source/guides/shared-main-agent.md` (mô tả chế độ `--moe-cache-fit` tự động theo ngưỡng `48 GiB` RAM), sau đó chạy `uv run python tools/sync_harness_adapters.py` để đồng bộ `AGENTS.md` và `CLAUDE.md`.
- Xác nhận cả `tools/sync_harness_adapters.py --check` lẫn `tools/check_privacy_hygiene.py` đều đạt (`exit code 0`).

---

## 7. Kế Hoạch Kiểm Thử & Nghiệm Thu Đối Chứng A/B ("Kết Quả Bước A")

### 7.1. Kiểm thử tự động offline (0 GPU, 0 quota `agy`)
- **`tests/test_gguf_vocab.py`:** Tạo fixture nhị phân GGUF v3 tối giản có đủ kiểu scalar/string/array, kiểm tra: trích xuất đúng token CJK (`\u3400–\u4dbf`, `\u4e00–\u9fff`, `\uf900–\ufaff`), loại trừ token `<0xE4>` và ASCII/tiếng Việt, cache theo `(path, size, mtime_ns)`, xử lý an toàn file lỗi/magic sai.
- **`tests/test_llama_server_runner.py`:**
  - `LlamaServerManager`: RAM `64.0 GiB` + `n_cpu_moe=None` → xuất `--moe-cache-fit --moe-cache-cpu-share 0.90` và **không** có `--n-cpu-moe`; RAM `32.0 GiB` hoặc `None` → fallback `--n-cpu-moe 13`; truyền tường minh `n_cpu_moe=11` → xuất `--n-cpu-moe 11`.
  - `LlamaServerRunner`: lazy resolve `/props` khi thiếu `llama_model` (attach mode), degrade êm khi không đọc được GGUF, `translate_text` gửi `logit_bias` + `cache_prompt: true` + `top_k: 64` + `min_p: 0.05` + static `system_prompt` chứa glossary + kẹp trần `max_tokens`, còn `repair_lines`/`extract_glossary_local` **không** gửi `logit_bias`; parse đúng `cached_tokens` từ `timings.cache_n` / `usage.prompt_tokens_details.cached_tokens`.
- **`tests/test_hybrid_quality.py`:**
  - `normalize_hybrid_chunk0_header`: sửa số chương lệch (`1068 → 1077`), thêm dòng 2 trống, xử lý `# <Tiêu đề>`.
  - `verify_chunk_translation`: bắt lỗi `bad_header` ngay tại Chunk 0 (`header_ok=False`, line 1 trong `bad_lines`) nhưng bỏ qua với `is_continuation=True`.
  - `fold_vietnamese_iy` & `canonicalize_glossary_orthography`: đổi `Lý Hy Thánh → Lý Hi Thánh`, `Kỳ Lân → Kì Lân` theo glossary, **giữ nguyên** `tai`/`tay`, `mai`/`may`, `hải`/`hãy`, và bỏ qua nếu khóa `i/y` bị trùng giữa 2 bản dịch chuẩn khác nhau.
  - `replace_residual_multiword_rejected_aliases`: chỉ thay thế alias đa từ theo ranh giới từ.
- **`tests/test_glossary.py`:** xác nhận `find_rejected_alias_usages` khớp ranh giới từ Unicode, không bắt nhầm chuỗi con nằm giữa từ ghép.
- **`tests/test_hybrid_orchestrator.py`:** kiểm tra truyền `chapter_ctx_yaml` tĩnh xuyên suốt các chunk (`<= 18,000` chars) và fallback về `chunk_ctx_yaml` (`> 18,000` chars), hậu kiểm + 1 lượt local repair trên chunk sau `_escalate_chunk_to_agy`, thay thế alias đa từ còn sót trước khi ghép để tránh Bước 4, và tương thích đọc `RunPolicy` cũ của `v2.11.0`.
- **Quality gates toàn repo:** `uv lock --check --offline`, `pytest -q`, `ruff check`, `ruff format --check`, `tools/sync_harness_adapters.py --check`, `tools/check_privacy_hygiene.py`.

### 7.2. Nghiệm thu thực tế E2E đối chứng A/B trên Shadow Workspace (không chạm `books/*`)
Chạy `--engine hybrid` trên bản sao cô lập dưới `.tmp/` (xóa sạch sau khi hoàn tất hoặc giữ gitignored) cho đúng 2 lát cắt đối chứng của `v2.11.0`:
- **`Ch.84–85`** (`18,241` CJK, `6` chunks)
- **`Ch.1075–1084`** (`135,703` CJK, `38` chunks, glossary `5,532` mục)
- Model `agy` mặc định hiện hành: `gemini-helium-medium`.
- Chấm **Blind Judge** 5 trục so với `agy_baseline` và lập báo cáo **`docs/benchmarks/2026-12-25-v2111-hybrid-acceptance.md`** đối chiếu trực tiếp `v2.11.0` vs `v2.11.1`:

| Chỉ số đối chiếu | `v2.11.0` (`9420e91`) | Mục tiêu `v2.11.1` |
| :--- | :--- | :--- |
| QA Hard Errors | `0` | **`0`** |
| Decode `tok/s` local | `~82.1` *(không desktop load nặng)* | **`>= 80.0`** *(bền vững dưới tải desktop WDDM)* |
| `local_prompt_cache_hit_ratio` | Chưa đo (`user` glossary) | **`>= 0.50`** *(trên chương chia chunk)* |
| Lỗi sót CJK lượt 1 local | Có phát sinh, nhờ repair vá | **`0`** *(nhờ CJK `logit_bias`)* |
| `chapter_escalated` (`Ch.1075–1084`) | `4/10` | **`<= 1/10`** |
| Tổng token `agy` (`Ch.1075–1084`) | `1,184,031` | **Giảm mạnh `>= 50%`** |
| Blind Judge (TB 2 lát cắt) | `8.04` (`Ch.84–85`: `7.30`, `Ch.1075–1084`: `8.78`) | **Duy trì hoặc cải thiện** — dữ liệu đầu vào chuẩn xác để quyết định Bước 3.0 (LoRA/DPO) |

---

## 8. Phạm Vi Không Bao Gồm (Non-Goals)

- Không triển khai code Fine-Tuning, không đụng Google Cloud / Vertex AI, không xuất LoRA mẫu trong phạm vi Bước A (để sang Bước 3.0 sau khi có báo cáo `v2.11.1`).
- Không thay đổi định dạng lưu trữ `books/*`, `state.yaml`, `glossary.yaml`, hay pipeline export EPUB/PDF.
- Không thay đổi hành vi nhánh mặc định `--engine agy` (kể cả `normalize_staged_chapter_header` cho standalone `agy`).
- Không thêm dependency ngoài mới vào `pyproject.toml`.
- Không bật `--swa-full`, P-core pinning, `--spec-draft-p-min 0.75`, hay `DRY` mặc định.
