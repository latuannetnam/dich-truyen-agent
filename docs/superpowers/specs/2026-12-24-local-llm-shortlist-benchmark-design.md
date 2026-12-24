# Design: Benchmark Shortlist 5 Local LLM Cho Phương Án Hybrid (`agy` + LM Studio) Trên `books/kiem-lai`

- **Ngày tạo:** 2026-12-24
- **Tác giả:** Antigravity / Pair Programming
- **Trạng thái:** Chờ phê duyệt đặc tả (Pending Spec Review)
- **Phạm vi:** Harness benchmark độc lập dưới `tools/local_benchmark/` và manifest `tools/local_llm_shortlist.yaml`
- **Tập dữ liệu thử nghiệm:** `books/kiem-lai` (`Ch.4..8`, 5 chương liền mạch ngay sau 3 chương seed của `agy`, thể loại Tiên hiệp — `tien_hiep`)

---

## 1. Mục tiêu & Bối cảnh

### 1.1. Bối cảnh phần cứng & dự án
`dich-truyen-agent` (`v2.10.0`) hiện vận hành hoàn toàn qua các phiên `AgyStreamSession` (`agy`), chịu giới hạn quota 5h/tuần với `"useG1Credits": false`. Phương án **Hybrid A** giữ vai trò xương sống cho `agy` (metadata, seed `Ch.1..3`, escalation retry, chương siêu dài/sửa profile) và giao các chương bulk cho **Local LLM** chạy trên máy trạm thông qua **LM Studio** (`http://127.0.0.1:1234`):

| Thành phần | Thông số thực tế trên máy | Ràng buộc vận hành |
| :--- | :--- | :--- |
| **GPU** | NVIDIA GeForce RTX 4070 SUPER (**12 GB VRAM**) | ~9.3 GB VRAM khả dụng dưới tải WDDM desktop thông thường (~2.9 GB nền) |
| **CPU** | Intel Core i7-14700F (20 cores / 28 threads) | Hỗ trợ tốt hybrid CPU+GPU offload cho kiến trúc MoE |
| **RAM** | **64 GB DDR4-3600** (4×16 GB) | Dư dung lượng cho MoE 26B–35B tràn VRAM; băng thông DDR4 không tối ưu cho dense 27B–32B |
| **Runtime** | LM Studio (`lms` CLI, server `http://127.0.0.1:1234`) | Chạy sẵn trên máy; sử dụng `httpx` thuần (`>=0.28`, đã có trong `pyproject.toml`) |

### 1.2. Tập dữ liệu kiểm chứng (`books/kiem-lai`, `Ch.4..8`)
Bộ *Kiếm Lai* (Phong Hỏa Hí Chư Hầu) có văn phong cổ phong, nhiều điển cố, câu dài và xưng hô phức tạp — đóng vai trò bài kiểm tra khắc nghiệt:

- **Lát cắt chuẩn:** `Ch.4..8` (5 chương liền mạch ngay sau 3 chương seed của `agy`), tổng cộng **`19,782` chữ Hán**:
  - `Ch.4` (`0004-chuong-0004.txt`): `4,107` chữ Hán
  - `Ch.5` (`0005-chuong-0005.txt`): `2,448` chữ Hán
  - `Ch.6` (`0006-chuong-0006.txt`): `3,121` chữ Hán
  - `Ch.7` (`0007-chuong-0007.txt`): `5,738` chữ Hán
  - `Ch.8` (`0008-chuong-0008.txt`): `4,368` chữ Hán
- **Trạng thái nền mô phỏng Phương án A:** Sử dụng `tools/clone_book_benchmark.py` với `start_chapter=4, end_chapter=8, reset_glossary=False`:
  - `Ch.1..3` giữ nguyên bản dịch hoàn chỉnh của `agy` (làm ngữ cảnh `prev_tail` đầu vào cho `Ch.4`).
  - `glossary.yaml` giữ lại đúng **`67` thuật ngữ nền** (`52` thuật ngữ `manual` + `15` thuật ngữ phát sinh từ `Ch.1..3`), loại bỏ toàn bộ `6,419` thuật ngữ của các chương sau.
- **Mốc chuẩn đối chiếu (Anchor):** Các bản dịch `Ch.4..8` đã hoàn thành của `agy` trong `books/kiem-lai/translations/` (chỉ đọc).

### 1.3. Mục tiêu
1. Đo đạc khách quan tốc độ (`tok/s`, giây/chương), mức tiêu thụ phần cứng (VRAM/RAM/nhiệt độ) và tỷ lệ vượt cổng kỹ thuật **Attempt-1** của cả 5 model shortlist khi chạy qua đúng các hàm xác thực của repo.
2. Đánh giá công bằng 3 trường phái model (dense đa dụng, model chuyên dịch MT có ép thuật ngữ, và MoE hybrid tận dụng 64 GB RAM).
3. Xuất gói đối chiếu song song và chấm điểm mù (blind rubric 5 tiêu chí, tùy chọn qua `agy`) để chọn ra model đạt ngưỡng triển khai `LocalLlmRunner` chính thức ở giai đoạn tiếp theo.

### 1.4. Nguyên tắc cô lập
- **Forward-Only Storage Rule:** Tuyệt đối không ghi/sửa/xóa bất kỳ file nào trong `books/kiem-lai/`.
- **Không chạm mã sản xuất:** Không sửa `src/dich_truyen_agent/orchestrator/`, `.agents/hooks/check_external_llm.py`, hay `AGENTS.md` trong giai đoạn kiểm chứng này.
- **Không làm rác `books/`:** Toàn bộ workspace nhân bản và kết quả chạy trung gian nằm dưới `.tmp/local-benchmark/<run_id>/<model_key>/` (bổ sung `.tmp/` vào `.gitignore` trong bước triển khai).

---

## 2. Shortlist 5 Model & Manifest (`tools/local_llm_shortlist.yaml`)

Manifest YAML khai báo 5 ứng viên đại diện cho 3 trường phái. Trường `lms_model_id` được ánh xạ mặc định theo tên phổ biến trên Hugging Face / LM Studio và người dùng có thể tùy chỉnh cho khớp với đầu ra `lms ls` (được kiểm tra qua lệnh `preflight`).

| `key` | Model | Trường phái & Quant gợi ý | Vị trí bộ nhớ mục tiêu | `gpu_offload` | `context_length` | `adapter` | Tham số đặc thù |
| :--- | :--- | :--- | :--- | :--- | ---: | :--- | :--- |
| `qwen3.5-9b` | `Qwen3.5-9B` | Dense đa dụng (`Q5_K_M`/`Q6_K`, ~6.5–7.5 GB) | 100% VRAM | `"max"` | `16384` | `general_novel` | `extra_body: {chat_template_kwargs: {enable_thinking: false}}` |
| `gemma-4-12b-it` | `Gemma-4-12B-it` | Dense + Hybrid Attention (`Q4_K_M`/`IQ4_XS`, ~7.5–8.5 GB) | 100% VRAM + KV `Q8_0` | `"max"` | `16384` | `general_novel` | Khuyến nghị bật KV cache `Q8_0` trên LM Studio nếu VRAM trống < 9.5 GB |
| `hy-mt1.5-7b` | `HY-MT1.5-7B` | Tencent chuyên dịch MT (`Q6_K`/`Q8_0`, ~6–7.5 GB) | 100% VRAM | `"max"` | `16384` | `hy_mt_terminology` | `chunk_max_cjk: 2500`; không sinh `staged_yaml` |
| `qwen3.5-35b-a3b` | `Qwen3.5-35B-A3B` | MoE 35B/3B active (`Q4_K_M`, ~21 GB) | Hybrid GPU + 64 GB RAM | `"auto"` | `16384` | `general_novel` | `extra_body: {chat_template_kwargs: {enable_thinking: false}}` |
| `gemma-4-26b-a4b` | `Gemma-4-26B-A4B` | MoE 26B/4B active (`Q4_K_M` ~16.5 GB hybrid hoặc `IQ3_S` ~11 GB VRAM) | Hybrid GPU + 64 GB RAM (hoặc VRAM nén) | `"auto"` | `16384` | `general_novel` | Cho phép ghi đè `gpu_offload` bằng tỷ lệ `0..1` hoặc chạy `--no-auto-load` |

Các trường Pydantic bắt buộc cho mỗi mục model trong `config.py`:
- `key: str` (định danh duy nhất, dùng làm `--identifier` của `lms load` và tên thư mục kết quả)
- `display_name: str`
- `lms_model_id: str` (khớp model key trong `lms ls`)
- `adapter: Literal["general_novel", "hy_mt_terminology"]`
- `context_length: int = 16384`
- `gpu_offload: str | float = "auto"` (`"max"`, `"auto"`, `"off"`, hoặc số `0.0..1.0`)
- `temperature: float = 0.2`
- `top_p: float = 0.9`
- `max_tokens: int = 8192`
- `chunk_max_cjk: int | None = None` (mặc định `2500` cho `hy_mt_terminology`)
- `extra_body: dict[str, Any] = {}`
- `notes: str = ""`

Cấp cấu hình chung của manifest:
- `source_book: str = "books/kiem-lai"`
- `start_chapter: int = 4`
- `end_chapter: int = 8`
- `lm_studio_base_url: str = "http://127.0.0.1:1234"`
- `load_timeout_seconds: int = 180`
- `request_timeout_seconds: int = 600`
- `models: list[ModelSpec]`

---

## 3. Kiến trúc & Phân tách Mô-đun

Cấu trúc thư mục độc lập dưới `tools/`:

```text
tools/
├── local_benchmark/
│   ├── __init__.py          # Export version & public entry points
│   ├── config.py            # Schema Pydantic + nạp/validate tools/local_llm_shortlist.yaml
│   ├── lmstudio.py          # Loopback guard + wrapper CLI `lms` + client HTTP `httpx`
│   ├── prompts.py           # 2 prompt adapters (`general_novel`, `hy_mt_terminology`), chunking, parser & `<think>` strip
│   ├── hardware.py          # Sampler nền 2s đọc `nvidia-smi` và Win32 `GlobalMemoryStatusEx`
│   ├── runner.py            # Nhân bản workspace, dịch tuần tự Ch.4..8, gọi cổng verify/glossary/QA thật, fallback baseline
│   ├── report.py            # Tổng hợp Tier 1, trích đoạn song song, blind-judge shuffle/decode, xuất báo cáo Markdown
│   └── cli.py               # Entry point CLI (`python -m tools.local_benchmark`)
└── local_llm_shortlist.yaml # Manifest 5 model shortlist
```

### Hợp đồng trách nhiệm từng mô-đun
| Mô-đun | Trách nhiệm duy nhất | Phụ thuộc chính |
| :--- | :--- | :--- |
| `config.py` | Load/validate YAML manifest & model schema | `pydantic`, `pyyaml` |
| `lmstudio.py` | Chặn URL ngoài loopback, quản lý `lms` (list/load/unload/status), gửi `/v1/chat/completions`, trích telemetry `stats`/`timings` | `httpx`, `subprocess`, `urllib.parse` |
| `prompts.py` | Dựng messages cho `general_novel` & `hy_mt_terminology`, tách/ghép chunk theo đoạn văn, lọc `<think>...</think>`, tách `===TRANSLATION===` và `===GLOSSARY_YAML===` | `pyyaml`, `re`, `text_norm` |
| `hardware.py` | Chạy thread daemon thu mẫu GPU/RAM mỗi 2 giây trong suốt lượt sinh từng chương, trả về snapshot `HardwareMetrics` | `subprocess` (`nvidia-smi`), `ctypes` (`kernel32`) |
| `runner.py` | Orchestrate nhân bản bằng `clone_book_benchmark`, chạy tuần tự `Ch.4..8`, gọi hàm verify/promote/QA thật của `dich_truyen_agent`, thực thi fallback baseline khi FAIL, lưu `benchmark-result.json` sau từng chương | `tools.clone_book_benchmark`, `dich_truyen_agent.{workspace,glossary,text_norm,qa}` |
| `report.py` | Ghép bảng Tier 1, cắt 3 trích đoạn song song theo chỉ số đoạn cố định, tạo/giải mã gói `blind-judge`, gọi `agy` (chỉ trong lệnh `judge`), dựng báo cáo Markdown | `pyyaml`, `json`, `random`, `subprocess` (`agy` chỉ ở lệnh `judge`) |
| `cli.py` | Parse tham số CLI và điều phối 4 subcommand | `argparse` + các mô-đun trên |

### Giao diện CLI (`uv run python -m tools.local_benchmark <cmd>`)
1. `preflight [--config tools/local_llm_shortlist.yaml]`: kiểm tra `lms server status`, đọc `lms ls`, in bảng trạng thái từng model trong manifest (`READY` / `MISSING`).
2. `run --run-id <id> [--config <path>] [--models <k1,k2>] [--no-auto-load] [--resume]`:
   - Tự động bỏ qua model đã có `benchmark-result.json` hoàn tất khi bật `--resume`.
   - Hỗ trợ `--no-auto-load --models <key>` để dùng model người dùng đã load sẵn (tinh chỉnh tay trong giao diện LM Studio).
3. `report --run-id <id> [--config <path>] [--prepare-blind-judge] [--seed 20261224] [--output docs/benchmarks/YYYY-MM-DD-local-llm-shortlist-kiem-lai.md]`:
   - Xuất báo cáo Tier 1 + file trích đoạn đối chiếu song song `.tmp/local-benchmark/<run_id>/excerpts.md`.
   - Nếu bật `--prepare-blind-judge`, tạo thêm gói chấm mù `.tmp/local-benchmark/<run_id>/blind-judge/` (`candidate_A.md`..`candidate_F.md`, `blind-key.json`, `judge-prompt.md`).
4. `judge --run-id <id> [--judge-model gemini-4-neon-medium]`:
   - Lệnh **opt-in** duy nhất có thể tiêu thụ quota `agy`: gửi gói `blind-judge/` cho `agy` chấm theo rubric 5 tiêu chí có trọng số, lưu `blind-judge/blind-scores.json`. Sau đó chạy lại `report` để giải mã `blind-key.json` và điền điểm vào báo cáo chính.

---

## 4. Vòng đời LM Studio & Ràng buộc An toàn (Loopback Guard)

1. **Chặn cứng endpoint ngoài máy (Loopback-only):**
   - Trước khi khởi tạo `httpx.Client`, `validate_loopback_url(base_url)` phân tích bằng `urllib.parse.urlparse`.
   - Chỉ chấp nhận `scheme == "http"` và `hostname in {"127.0.0.1", "localhost", "::1"}`. Mọi URL khác (https, IP LAN, domain công cộng) ném `ValueError` ngay lập tức.
   - Không import bất kỳ cloud SDK bị cấm nào (`openai`, `anthropic`, `google.genai`, v.v.), đảm bảo tương thích hoàn toàn với `.agents/hooks/check_external_llm.py`.
2. **Chế độ Auto-load (mặc định):**
   - Đọc `lms ls` để đối chiếu `lms_model_id`. Nếu không tìm thấy trên máy, ghi `status: "skipped_missing"` vào kết quả của model đó và tiếp tục model kế tiếp (không dừng cả batch).
   - Trước khi load model mới: gọi `lms unload --all` để giải phóng VRAM/RAM sạch sẽ.
   - Gọi `lms load <lms_model_id> -c <context_length> --gpu <gpu_offload> --identifier <key> -y`.
   - Poll `GET /v1/models` mỗi 2 giây (timeout `load_timeout_seconds = 180`) cho tới khi model identifier xuất hiện sẵn sàng.
   - Trong `finally` sau khi kết thúc cả batch, gọi `lms unload --all` (hoặc giữ nguyên khi dùng `--no-auto-load`).
3. **Chế độ Thủ công (`--no-auto-load`):**
   - Yêu cầu chỉ định đúng 1 model qua `--models <key>`.
   - Kiểm tra `GET /v1/models` có ít nhất 1 model đang load và sử dụng identifier đang active đó để gửi request (tiện khi người dùng muốn tự chỉnh thanh trượt GPU offload, Flash Attention hoặc KV Cache `Q8_0` trong GUI).
4. **Xử lý payload & phòng vệ thinking leak:**
   - Gửi `POST /v1/chat/completions` với `stream: false`, `temperature`, `top_p`, `max_tokens`, và merge `extra_body` (vd: `chat_template_kwargs: {"enable_thinking": false}` cho `Qwen3.5`).
   - Lưu nguyên văn `usage` và các trường tốc độ nếu LM Studio trả về (`stats`, `timings`).
   - Hậu xử lý `strip_thinking_blocks(text)`: xóa mọi cặp `<think>...</think>` (kể cả chưa đóng ở cuối nếu bị cắt `max_tokens`), đồng thời bật cờ `thinking_leaked: bool = True` trong telemetry chương đó.

---

## 5. Thiết kế 2 Prompt Adapters (`prompts.py`)

### 5.1. Adapter `general_novel`
Dùng cho 4 LLM đa dụng (`qwen3.5-9b`, `gemma-4-12b-it`, `qwen3.5-35b-a3b`, `gemma-4-26b-a4b`).

- **System message:** Biên dịch trực tiếp từ `style.yaml` của workspace nhân bản (`tien_hiep`):
  - Giữ đầy đủ `description`, `guidelines` (bao gồm ma trận đại từ cổ trang và danh sách đại từ hiện đại bị cấm), `vocabulary`, `emotion_guidelines`, `voice_guidelines`, `rhythm_guidelines`, `examples`.
  - Định nghĩa chặt chẽ yêu cầu định dạng:
    - Dòng 1: `# Chương <chapter_id>: <Tiêu đề Hán-Việt>` (đầy đủ dấu tiếng Việt), dòng 2 để trống.
    - Không chú thích song ngữ, không sót ký tự Hán, không lời dẫn giải thích.
    - Định dạng đầu ra dùng **delimiters thuần văn bản** thay vì ép escape JSON hàng nghìn từ:
      ```text
      ===TRANSLATION===
      # Chương <chapter_id>: <Tiêu đề Hán-Việt>

      <Nội dung chương tiếng Việt>
      ===GLOSSARY_YAML===
      <YAML đề xuất thuật ngữ mới hoặc rỗng>
      ```
- **User message:** Chứa `chapter_id`, nội dung `glossary_context_path` (đã lọc theo chương và `rejected_aliases`), `prev_tail_path` (~2,500 ký tự cuối chương trước), và toàn văn raw tiếng Trung của chương.
- **Parser:**
  - Tách phần thân sau `===TRANSLATION===` và phần YAML sau `===GLOSSARY_YAML===` (nếu vắng mặt delimiter `===TRANSLATION===`, coi toàn bộ text đã bỏ `<think>` là bản dịch và ghi cờ `format_delimiter_missing: true`).
  - Parse YAML đề xuất theo phòng vệ: nếu model sinh YAML lỗi cú pháp, ghi cờ `glossary_yaml_invalid: true` và **không** phá hủy `staged_txt` (không bỏ qua bản dịch vì lỗi YAML phụ).

### 5.2. Adapter `hy_mt_terminology`
Dùng riêng cho model chuyên dịch `hy-mt1.5-7b` để phản ánh đúng năng lực thiết kế của Tencent HY-MT 1.5.

- **Khung prompt Terminology Intervention + Contextual Translation:**
  - Chỉ sử dụng `role: "user"` theo cấu trúc khuyến nghị của dòng HY-MT:
    - Khối tham khảo thuật ngữ (`glossary` đã lọc khớp với chương, dạng `Hán => Việt`).
    - Khối ngữ cảnh trước (rút gọn tối đa ~800 ký tự cuối của `prev_tail` để giữ trọng tâm dịch câu hiện tại).
    - Chỉ thị ngắn gọn yêu cầu dịch sang tiếng Việt cổ phong, giữ nguyên phân đoạn dòng, chỉ xuất bản dịch (không chú thích).
    - Đoạn raw tiếng Trung cần dịch.
- **Tách/ghép chunk theo đoạn văn (`chunk_max_cjk = 2500`):**
  - Nếu chương vượt quá `chunk_max_cjk` chữ Hán (ví dụ `Ch.4` `4,107`, `Ch.7` `5,738`, `Ch.8` `4,368`), tách tại ranh giới `\n\n` (fallback `\n`) sao cho mỗi chunk `<= 2500` chữ Hán.
  - Chunk 1 dịch cả dòng tiêu đề; các chunk tiếp theo nhận thêm `~400` ký tự cuối của bản dịch chunk liền trước làm ngữ cảnh nối mạch.
  - Ghép toàn bộ chunk bằng `\n\n`, sau đó chạy `normalize_cjk_punctuation()` và `normalize_staged_chapter_header(text, chapter_id)`.
- **Xử lý glossary:** `HY-MT1.5-7B` không tạo `staged_yaml`; trường `new_glossary_terms_accepted` trong báo cáo ghi `N/A (MT-only)`.

---

## 6. Luồng Dịch Tuần tự `Ch.4..8` & Xử lý Ngoại lệ (`runner.py`)

Với mỗi model trong batch, `runner.py` nhân bản một workspace sạch tại `.tmp/local-benchmark/<run_id>/<model_key>/workspace/` bằng:

```python
clone_book_for_benchmark(
    source_dir=project_root / config.source_book,
    target_dir=ws_root,
    new_slug=f"{model_spec.key}-bench",
    reset_glossary=False,
    start_chapter=config.start_chapter,   # 4
    end_chapter=config.end_chapter,       # 8
)
```

Sau đó xử lý tuần tự từng chương `4 → 5 → 6 → 7 → 8` với **đúng 1 lượt (`max_attempts = 1`)** nhằm đo trung thực tỷ lệ đạt Attempt-1 (không retry ẩn):

1. **Chuẩn bị work item:** Gọi `next_translation_work_item(ws_root, include_glossary_context=True)` để tái sử dụng đúng cơ chế lọc `glossary_context_path`, `rejected_aliases` và cắt `prev_tail_path` của repo.
2. **Sinh bản dịch & lấy mẫu phần cứng:** Bật `HardwareSampler` nền (chu kỳ 2s), gọi `lmstudio.chat_completion(...)`, tắt sampler và ghi nhận `wall_seconds`, `usage`, `decode_tok_per_s`, `vram_peak_mb`, `ram_peak_gb`, `gpu_temp_peak_c`.
   - Nếu gặp lỗi HTTP/timeout/context-overflow: đánh dấu `attempt_1_passed = False`, `failure_buckets = ["runtime_error"]` hoặc `["timeout"]`, ghi chi tiết lỗi và chuyển sang bước **5 (FAIL)**.
3. **Chuẩn hóa & ghi staging:** Chạy `normalize_cjk_punctuation()` và `normalize_staged_chapter_header(text, chapter_id)`, ghi `staged_txt` (qua `get_staging_paths`). Với `general_novel`, nếu parse được đề xuất glossary hợp lệ thì ghi thêm `staged_yaml`.
4. **Kiểm tra bằng 2 cổng thật của repo:**
   - `verify_staged_chapter(ws_root, chapter_id, staged_txt_path=staged_txt)`
   - `validate_staged_glossary_consistency(ws_root, chapter_id, proposals, staged_text, raw_path)` (truyền `{}` nếu không có `staged_yaml`).
5. **Phân nhánh theo Phương án A:**
   - **PASS** (cả 2 cổng trả `OperationStatus.OK`): gọi `promote_chapter_translation(ws_root, chapter_id, ...)` để ghi chính thức vào `translations/`, cập nhật `state.yaml` và merge `glossary.yaml` cho `Ch.N+1`.
   - **FAIL:** ghi `attempt_1_passed = False`, `escalated_fallback = True`, lưu `failure_buckets` và thông điệp lỗi chi tiết; sao lưu bản nháp lỗi sang `.tmp/local-benchmark/<run_id>/<model_key>/failed_drafts/ch<N>.txt` để phục vụ đối chiếu lỗi. Sau đó **nạp bản dịch chuẩn của `agy` cho `Ch.N` từ `books/kiem-lai/translations/` vào workspace tạm** (sao chép file + cập nhật `state.yaml` với `status: completed` và SHA-256 thực tế), giúp `Ch.N+1` luôn có `prev_tail` chuẩn xác đúng theo kịch bản Phương án A (`agy` cứu chương lỗi) và đo đủ cả 5 chương không gãy chuỗi.
6. **Lưu lũy tiến:** Ghi `benchmark-result.json` ngay sau mỗi chương hoàn tất để bảo toàn dữ liệu khi gián đoạn.
7. **Chạy QA tổng hợp cuối lát cắt:** Sau `Ch.8`, gọi `run_qa_check(ws_root)` và lọc riêng các findings thuộc `Ch.4..8` (lưu ý tách riêng findings của chương do local promote so với chương phải fallback sang `agy` baseline để không làm nhiễu thống kê cảnh báo của local model).

---

## 7. Hệ thống Đo lường 2 Tầng, Chấm điểm mù & Ngưỡng Quyết định

### 7.1. Tầng 1 — Đo lường Kỹ thuật & Phần cứng (100% tự động, 0 quota `agy`)
| Nhóm | Chỉ số | Nguồn / Công thức |
| :--- | :--- | :--- |
| **Phần cứng** | `vram_baseline_mb`, `vram_peak_mb`, `gpu_util_avg_pct`, `gpu_temp_peak_c`, `ram_peak_gb` | `nvidia-smi --query-gpu=memory.used,utilization.gpu,temperature.gpu --format=csv,noheader,nounits` + Win32 `ctypes.windll.kernel32.GlobalMemoryStatusEx` (chu kỳ 2s) |
| **Hiệu năng** | `wall_seconds`, `prompt_tokens`, `completion_tokens`, `decode_tok_per_s`, `est_minutes_per_100ch` | Ưu tiên `stats`/`timings` từ LM Studio; fallback `completion_tokens / wall_seconds` |
| **Cổng chất lượng repo** | `attempt_1_pass_rate`, `estimated_agy_quota_savings_pct` | `passed_count / 5` (tỷ lệ chương không cần `agy` retry theo Phương án A) |
| **Lỗi nội dung** | `cjk_residue_total`, `glossary_conflict_count`, `archaic_modern_pronoun_warnings`, `curly_quote_warnings`, `terminal_punct_warnings`, `thinking_leaked_count` | Từ `verify_staged_chapter`, `validate_staged_glossary_consistency`, `run_qa_check` và parser |
| **Độ dài & Thuật ngữ** | `expansion_ratio` (so với `agy` baseline), `new_glossary_terms_accepted` | `trans_chars / raw_cjk_chars` (chỉ tính `new_glossary_terms_accepted` cho `general_novel`; `hy-mt1.5-7b` ghi `N/A`) |

### 7.2. Tầng 2 — Trích đoạn Song song & Chấm điểm mù (Opt-in)
1. **Trích xuất 3 phân đoạn đại diện (`.tmp/local-benchmark/<run_id>/excerpts.md`):**
   - Thực hiện trực tiếp bằng Python để không nạp toàn bộ chương vào context của Main Agent.
   - Chọn theo chỉ số đoạn cố định đại diện 3 sắc thái:
     1. Mở chương / tả cảnh (`Ch.4` — đoạn `1..5`).
     2. Hội thoại & xưng hô phức tạp (`Ch.6` — đoạn chứa nhiều cặp ngoặc kép hội thoại nhất trong cửa sổ 6 đoạn liên tiếp).
     3. Hành động / cao trào (`Ch.7` — cửa sổ 6 đoạn dài nhất/mật độ động từ cao).
   - Đặt cạnh nhau `Raw` — `Baseline agy` — từng `Local model` (lấy từ `translations/` nếu pass, hoặc `failed_drafts/` gắn nhãn `[FAILED-DRAFT]` nếu fail).
2. **Chuẩn bị gói chấm mù (`report --prepare-blind-judge --seed 20261224`):**
   - Đưa tất cả model local có bản dịch **cùng bản `agy` baseline làm mỏ neo ẩn**, xáo trộn bằng `random.Random(seed)` và gán nhãn `Candidate A..F`.
   - Ghi:
     - `blind-judge/candidate_<X>.md`: chứa đúng 3 trích đoạn đối chiếu (ẩn danh).
     - `blind-judge/blind-key.json`: ánh xạ `{label: model_key | "agy_baseline"}` kèm `seed`.
     - `blind-judge/judge-prompt.md`: rubric 5 tiêu chí có trọng số (kế thừa từ benchmark `2026-09-27` của repo):
       - Độ chính xác Ngữ nghĩa (*Semantic Fidelity*): **25%** (1–10)
       - Độ mượt & Tự nhiên tiếng Việt (*Vietnamese Fluency*): **25%** (1–10)
       - Sắc thái Văn phong Tiên hiệp (*Xianxia Register & Atmosphere*): **20%** (1–10)
       - Tính nhất quán Xưng hô & Đại từ (*Pronouns & Discourse Consistency*): **15%** (1–10)
       - Chuẩn mực Ngữ pháp & Dấu câu (*Grammar & Typography*): **15%** (1–10)
3. **Thực thi chấm mù (`judge --run-id <id> --judge-model gemini-4-neon-medium`):**
   - Bước opt-in, gọi `agy` 1 lượt độc lập (không tự động chạy trong `run` hay `report`), bắt buộc trả về JSON điểm số lưu vào `blind-judge/blind-scores.json`.
4. **Giải mã & Xuất báo cáo (`report`):**
   - Đọc `blind-key.json` + `blind-scores.json`, tính điểm trọng số và độ lệch `delta_vs_agy`, rồi xuất báo cáo tổng hợp tại `docs/benchmarks/YYYY-MM-DD-local-llm-shortlist-kiem-lai.md`.

### 7.3. Ngưỡng quyết định (Decision Gate)
| Phán quyết | Điều kiện | Hướng áp dụng |
| :--- | :--- | :--- |
| **ĐẠT (PASS)** | `attempt_1_pass_rate >= 80%` (`>= 4/5`) **VÀ** `blind_score >= 7.5/10` (lệch `<= 1.0` so với mỏ neo `agy`) **VÀ** tốc độ TB `<= 240s/chương` | Đủ chuẩn triển khai `LocalLlmRunner` theo Phương án A cho cả `tien_hiep` |
| **CÓ ĐIỀU KIỆN (CONDITIONAL)** | Không rơi vào `LOẠI` và chưa đủ cả 3 ngưỡng `ĐẠT` (vd: `attempt_1_pass_rate` `60–79%`, lệch điểm `1.0–1.5`, hoặc tốc độ `> 240s/chương`) | Cân nhắc dùng cho `do_thi` / `mat_the` hoặc làm fallback khi cạn quota `agy` |
| **LOẠI (REJECT)** | `attempt_1_pass_rate < 60%` **HOẶC** hỏng văn phong/xưng hô nặng (`delta > 1.5`) | Không dùng để dịch bulk |

*(Thứ tự đánh giá tất định: xét `LOẠI` trước, tiếp theo xét `ĐẠT`, các trường hợp còn lại xếp `CÓ ĐIỀU KIỆN`. Nếu chưa chạy lệnh opt-in `judge`, báo cáo ghi rõ trạng thái `PENDING_BLIND_JUDGE` và chỉ xếp hạng sơ bộ theo Tầng 1.)*

---

## 8. Kế hoạch Kiểm thử & Rủi ro

### 8.1. Kiểm thử tự động (`tests/test_local_benchmark.py`)
Hoàn toàn offline (dùng `httpx.MockTransport`, mock `subprocess.run` cho `lms`/`nvidia-smi`/`agy` và mock RAM sampler):
1. **Loopback guard:** chấp nhận `http://127.0.0.1:1234`, `http://localhost:1234`, `http://[::1]:1234`; từ chối `https://api.openai.com`, `http://192.168.1.10:1234`, `http://example.com`.
2. **Manifest loader:** validate `tools/local_llm_shortlist.yaml` hợp lệ, đủ 5 model, đúng adapter và giá trị mặc định.
3. **Prompt adapters & parser:**
   - `general_novel`: nạp đúng quy tắc `tien_hiep`, tách `===TRANSLATION===` / `===GLOSSARY_YAML===`, giữ nguyên bản dịch khi YAML lỗi cú pháp, lọc `<think>...</think>` và bật `thinking_leaked`.
   - `hy_mt_terminology`: tách/ghép chunk ở ranh giới đoạn văn (`<= chunk_max_cjk`), không rò rỉ yêu cầu sinh YAML.
4. **Runner flow:** trên workspace tạm giả lập `Ch.4..8`, kiểm chứng:
   - Nhánh **PASS** promote thật và truyền ngữ cảnh sang chương kế tiếp.
   - Nhánh **FAIL** lưu `failed_drafts/`, ghi đúng `failure_buckets`, nạp bản `agy` baseline làm `prev_tail` cho chương sau (`escalated_fallback=True`), không làm sập cả run.
   - Cơ chế `--resume` bỏ qua model đã hoàn tất.
5. **Report & Blind Judge:** xáo trộn với `seed` cho kết quả tái lập, giải mã `blind-key.json` + `blind-scores.json` đúng trọng số 5 tiêu chí và xuất Markdown đúng ngưỡng PASS/CONDITIONAL/REJECT.

### 8.2. Lệnh kiểm chứng sau khi triển khai
```powershell
$env:PYTHONUTF8=1
$env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_local_benchmark.py -q
uv run python -m pytest -q
uv run ruff check src tests tools/local_benchmark main.py tools/sync_harness_adapters.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run ruff format --check src tests tools/local_benchmark main.py tools/sync_harness_adapters.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
```

### 8.3. Phạm vi không bao gồm (Non-Goals)
- Không chỉnh sửa `src/dich_truyen_agent/orchestrator/`, `src/dich_truyen_agent/cli.py`, `.agents/hooks/check_external_llm.py`, hay `AGENTS.md`.
- Không triển khai `LocalLlmRunner` sản xuất hoặc ADR mở khóa loopback runner (chỉ thực hiện sau khi có kết quả benchmark đạt chuẩn).
- Không tích hợp backend `llama-server` trực tiếp (có thể bổ sung sau nếu model MoE đạt chất lượng nhưng cần tối ưu tensor offload vượt quá LM Studio).
- Không tự động tải model dung lượng lớn từ Internet (người dùng chủ động chọn tải trong LM Studio và xác nhận qua `preflight`).
