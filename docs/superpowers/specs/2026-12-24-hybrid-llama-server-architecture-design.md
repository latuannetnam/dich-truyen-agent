# Design: Kiến Trúc Hybrid `v2.11` (`agy` + `llama-server`), Tối Ưu Chương Siêu Dài & Chuyển Đổi Chế Độ Linh Hoạt

- **Ngày tạo:** 2026-12-24
- **Tác giả:** Antigravity / Pair Programming
- **Trạng thái:** Chờ phê duyệt đặc tả (Pending Spec Review)
- **Phiên bản mục tiêu:** `v2.11.0` (`pyproject.toml`, `ARCHITECTURE.md` / `ADR-0012`, `.harness/source/guides/shared-main-agent.md`, và các adapter sinh tự động)
- **Cơ sở thực chứng:**
  - [2026-12-24-local-llm-shortlist-kiem-lai.md](../../benchmarks/2026-12-24-local-llm-shortlist-kiem-lai.md) (5-model shortlist trên `books/kiem-lai` `Ch.4..8`)
  - [2026-12-24-gemma4-26b-optimization-ch4-8.md](../../benchmarks/2026-12-24-gemma4-26b-optimization-ch4-8.md) (`PASS`: `Gemma-4-26B-A4B QAT-UD-Q4_K_XL` + `llama-server b13689` + MTP)
  - [2026-12-24-gemma4-26b-long-chapters-ch84-85.md](../../benchmarks/2026-12-24-gemma4-26b-long-chapters-ch84-85.md) (Stress test `Ch.84..85`, `9,031` & `9,210` chữ Hán)

---

## 1. Mục tiêu & Cơ sở Thực chứng

### 1.1. Kết quả đo thực tế làm nền tảng thiết kế
Trên máy trạm mục tiêu (**Windows 11 · Intel Core i7-14700F · 64 GB DDR4-3600 · NVIDIA RTX 4070 SUPER 12 GB VRAM**), cấu hình vô địch từ 3 vòng benchmark là:

- **Engine:** `llama-server.exe` (`ggml-org/llama.cpp` `b13689`, CUDA 12.4)
- **Model:** `gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf` (`13.27 GB`) + MTP draft `mtp-gemma-4-26B-A4B-it.gguf` (`0.23 GB`)
- **Hiệu năng `Ch.4..8` (vòng đạt `PASS`):** `4/5 (80%)` Attempt-1 Pass, **`61.5 tok/s`**, **`84.5 giây/chương`** (nhanh gấp **`5.8×`** so với baseline LM Studio mặc định `492.3s` / `15.0 tok/s`), RAM peak giảm `-12.8 GB` (`48.0 → 35.2 GB`), VRAM peak `11.2 GB`, điểm Blind Judge **`7.75/10`** (so với `agy_baseline` **`8.45`**, lệch chỉ **`+0.70`**, mục Tiên hiệp đạt `8` vs `7`).
- **Phát hiện ở stress test chương dài `Ch.84..85` (`9,031` & `9,210` CJK):** Tốc độ vẫn rất bền (`57.7 tok/s`, `198.7s/ch`, VRAM chỉ `10.16 GB` ở `32k` ctx), nhưng dịch đơn lượt >`9k` chữ khiến số lỗi vặt tăng nhẹ (`1` chữ Hán sót ở `Ch.84`, `3` chữ ở `Ch.85`, nhầm 1 địa danh nhỏ, đảo 1 dấu ngoặc kép → Blind Score `7.38` vs `8.35`).
- **Phát hiện về glossary:** Khi gộp dịch + sinh YAML trong 1 lượt, các LLM local đều sinh **`0` thuật ngữ mới**.

### 1.2. Mục tiêu kiến trúc `v2.11.0`
1. Cho phép chuyển đổi sạch giữa chế độ **thuần `agy`** (`--engine agy`, mặc định — bảo toàn 100% hành vi `v2.10`) và chế độ **hybrid** (`--engine hybrid`, kết hợp `agy` + `llama-server`), **kể cả khi đang tạm dừng và `--resume`**.
2. Tối ưu chất lượng và tốc độ cho **chương dài / siêu dài** (`6,501..14,000` CJK) bằng **Balanced Semantic Chunking** + **Local Surgical Repair** mà không cần restart `llama-server` lên `32k` context.
3. Tận dụng **`agy` Pre-Window Glossary Mining** theo cửa sổ ngân sách CJK (`30,000` CJK, warm `AgyStreamSession`) để khóa trước tên riêng/đại từ với chi phí chỉ ~`10–15%` quota `agy` (tiết kiệm ~`85–90%` quota tổng).
4. Cài đặt cố định stack thắng cuộc lên **SSD `%USERPROFILE%\.local\llama-server\`** và dọn sạch **`~33.5 GB`** tệp benchmark thừa.
5. Thiết lập cơ chế **kiểm tra đồng bộ phiên bản tự động** giữa `pyproject.toml`, `ARCHITECTURE.md`, `.harness/source/guides/shared-main-agent.md` và các adapter sinh tự động.

---

## 2. Chuyển Đổi Chế Độ `agy` ↔ `hybrid`, Pause/Resume & Cấu Hình

### 2.1. Cờ CLI & Biến môi trường (`.env`)
Thứ tự ưu tiên tuân theo quy ước hiện có của `OrchestratorConfig`:
`CLI flag` → `OS environment variable` → `.env` → giá trị mặc định.

| Cờ CLI (`main.py orchestrate`) | Biến môi trường (`.env`) | Mặc định | Ý nghĩa |
| :--- | :--- | :--- | :--- |
| `--engine <agy\|hybrid>` | `DICH_TRUYEN_ENGINE` | `agy` | Chọn backend dịch thuật (`agy` standalone giữ nguyên `v2.10`) |
| `--llama-url <url>` | `DICH_TRUYEN_LLAMA_URL` | `http://127.0.0.1:1235` | Endpoint loopback của `llama-server` (port `1235` tránh đụng LM Studio `1234`) |
| `--llama-bin <path>` | `DICH_TRUYEN_LLAMA_BIN` | `null` | Đường dẫn `llama-server.exe` (tự dò PATH nếu trống và không autostart) |
| `--llama-model <path>` | `DICH_TRUYEN_LLAMA_MODEL` | `null` | Đường dẫn file `.gguf` chính (`gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf`) |
| `--llama-mtp-model <path>` | `DICH_TRUYEN_LLAMA_MTP_MODEL` | `null` | Đường dẫn file draft MTP tùy chọn (`mtp-gemma-4-26B-A4B-it.gguf`) |
| `--llama-n-cpu-moe <int>` | `DICH_TRUYEN_LLAMA_N_CPU_MOE` | `13` | Số layer MoE đầu đặt trên CPU/RAM |
| `--llama-no-autostart` | `DICH_TRUYEN_LLAMA_AUTOSTART` | `true` | Khi truyền cờ (hoặc `false`), chỉ nối vào server đã bật sẵn |
| `--hybrid-chunk-threshold <int>` | `DICH_TRUYEN_HYBRID_CHUNK_THRESHOLD` | `6500` | Ngưỡng `raw_cjk` bắt đầu bật Semantic Chunking |
| `--hybrid-chunk-target <int>` | `DICH_TRUYEN_HYBRID_CHUNK_TARGET` | `4000` | Độ dài CJK mục tiêu cho mỗi chunk cân bằng |
| `--hybrid-max-local-cjk <int>` | `DICH_TRUYEN_HYBRID_MAX_LOCAL_CJK` | `14000` | Trên ngưỡng này định tuyến thẳng sang `agy` (`150k` ctx) |
| `--hybrid-glossary-mode <agy\|local\|off>` | `DICH_TRUYEN_HYBRID_GLOSSARY_MODE` | `agy` | Chế độ khai thác thuật ngữ cho cửa sổ local |
| `--hybrid-glossary-window-cjk <int>` | `DICH_TRUYEN_HYBRID_GLOSSARY_WINDOW_CJK` | `30000` | Ngân sách chữ Hán tối đa cho mỗi lượt Pre-Window `agy` Glossary Mining (tối đa `10` chương/lượt) |

Các trường tương ứng được bổ sung vào cả `OrchestratorConfig` lẫn `RunPolicy` trong `src/dich_truyen_agent/orchestrator/models.py` (có giá trị mặc định khớp `v2.10` để đọc các `run_summary.json` cũ không bao giờ lỗi).

### 2.2. Chuyển đổi 2 chiều khi Tạm dừng & `--resume`
1. **Validation trong `src/dich_truyen_agent/cli.py`:**
   - Khi truyền `--resume`, tiếp tục **chặn** các cờ khởi tạo (`--url`, `--slug`, `--title`, `--author`, `--style`, `--limit`) và các cờ đổi pha/scope/model (`--start-at`, `--stop-after`, `--batch-size`, `--agy-*`, `--formats`, v.v.).
   - **Cho phép tường minh** truyền `--engine` cùng các cờ vận hành hybrid (`--llama-*`, `--hybrid-*`) kèm `--resume`.
2. **Hợp đồng `BookOrchestrator.resume(...)`:**
   - Mở rộng chữ ký:
     `resume(workspace_root, *, decision=None, engine_override=None, hybrid_overrides=None)`
   - Nếu **không** truyền `--engine` (và không truyền cờ `--llama-*`/`--hybrid-*`): khôi phục nguyên vẹn `engine` và cấu hình hybrid từ `run_policy` đã lưu trong `run_summary.json`.
   - Nếu **có** truyền `--engine` hoặc bất kỳ cờ hybrid nào:
     - Ghi đè các trường tương ứng lên `OrchestratorConfig` đã khôi phục.
     - Cập nhật lại `run_policy` trong `run_summary.json` để các lần `--resume` kế tiếp tiếp tục dùng chế độ mới nhất.
     - Ghi 1 sự kiện kiểm toán vào `run_summary.hybrid_summary["engine_switches"]`:
       `{"timestamp": "<ISO-8601Z>", "from_engine": "agy", "to_engine": "hybrid", "completed_chapters": <int>, "overrides": {...}}`.
3. **Đảm bảo tính liền mạch 2 chiều:**
   - **`agy` → `hybrid`:** Ví dụ phiên `agy` tạm dừng vì chạm quota tuần (`exit code 2`) hoặc Ctrl-C; người dùng chạy:
     ```powershell
     uv run python main.py orchestrate --workspace books/<slug> --resume --engine hybrid [--hybrid-glossary-mode local|off]
     ```
     Khi kết hợp `--hybrid-glossary-mode local` hoặc `off`, orchestrator bỏ qua kiểm tra quota `agy` ở đầu pha dịch để tiếp tục dịch hoàn toàn bằng `llama-server` ngay lập tức.
   - **`hybrid` → `agy`:** Người dùng chạy:
     ```powershell
     uv run python main.py orchestrate --workspace books/<slug> --resume --engine agy
     ```
     Orchestrator **không** khởi chạy `llama-server`, tiếp tục chính xác từ chương `pending` tiếp theo trong `state.yaml` với đầy đủ `prev_tail` và `glossary.yaml` mà phiên `hybrid` đã tạo ra.
   - Mọi artifact chính (`state.yaml`, `translations/`, `glossary.yaml`, `checkpoints/`, `reports/`) có định dạng hoàn toàn giống nhau giữa hai chế độ.

---

## 3. Quản Trị Phiên Bản Đồng Bộ `pyproject.toml` & `ADR-0012`

### 3.1. Quy tắc bắt buộc khi nâng phiên bản kiến trúc
- Nâng `version = "2.10.0"` → **`version = "2.11.0"`** trong `pyproject.toml` cùng lúc với:
  1. `ARCHITECTURE.md`: header `Translation Orchestration Architecture v2.11`, bullet lịch sử `- **v2.11 - ...**`, và mục **`ADR-0012`**.
  2. `.harness/source/guides/shared-main-agent.md`: tham chiếu `v2.11` / `ADR-0001..ADR-0012` và tài liệu cờ `--engine` / hybrid.
  3. Chạy `uv run python tools/sync_harness_adapters.py` để đồng bộ `AGENTS.md`, `CLAUDE.md`, và toàn bộ skills/guides.
- Cập nhật danh sách `Versioned changes must update:` trong `ARCHITECTURE.md`, đưa **`pyproject.toml` (`version = "X.Y.Z"`)** lên làm mục bắt buộc số 1 mỗi khi thay đổi phiên bản kiến trúc `vX.Y`.

### 3.2. Kiểm tra đồng bộ tự động (chống lệch phiên bản)
1. **Mở rộng `tools/sync_harness_adapters.py --check`:**
   - Dùng `tomllib` (stdlib Python 3.13) đọc `project.version` từ `pyproject.toml` và trích `MAJOR.MINOR` (ví dụ `2.11`).
   - Kiểm tra bắt buộc tất cả 4 nơi đều khớp `v{MAJOR}.{MINOR}`:
     - `ARCHITECTURE.md` chứa `Translation Orchestration Architecture v{MAJOR}.{MINOR}` và bullet `- **v{MAJOR}.{MINOR} -`
     - `.harness/source/guides/shared-main-agent.md` chứa ``(`v{MAJOR}.{MINOR}` / ``
     - `AGENTS.md` và `CLAUDE.md` (sau đồng bộ) chứa đúng `v{MAJOR}.{MINOR}`.
   - Nếu lệch bất kỳ file nào, trả exit code khác `0` kèm thông báo chỉ rõ file và phiên bản lệch.
2. **Test tự động `tests/test_version_sync.py`:**
   - Xác nhận repository hiện tại vượt qua kiểm tra đồng bộ phiên bản.
   - Tạo bản sao tạm có `pyproject.toml` bị đổi sang `2.99.0` và xác nhận hàm kiểm tra phát hiện đúng lỗi lệch phiên bản.

### 3.3. Chính sách guardrail (`ADR-0012`)
- **Giữ nguyên 100%** lệnh cấm cloud external LLM API trong `.harness/source/guardrails/external-llm-policy.json` và `.agents/hooks/check_external_llm.py` (`openai`, `anthropic`, `google.genai`, `openrouter`, `deepseek`, v.v.).
- `ADR-0012` cho phép tường minh việc kết nối **loopback-only local `llama-server`** (`http://127.0.0.1`, `http://localhost`, `http://[::1]`) qua `httpx` thuần (`trust_env=False`) khi người dùng chọn `--engine hybrid`.

---

## 4. Dọn Dẹp Đĩa (~`33.5 GB`) & Cài Đặt Cố Định Lên SSD

Thực hiện dọn dẹp và di chuyển sang SSD `C:` (trống `209 GB`, rút thời gian load server từ ~60s trên HDD xuống ~5s trên SSD):

### 4.1. Cài đặt cố định (~`14.85 GB` trên SSD `C:`)
- Tạo `%USERPROFILE%\.local\llama-server\bin\` và di chuyển toàn bộ `.tmp\llama-cpp\*` (`1.35 GB`).
- Tạo `%USERPROFILE%\.local\llama-server\models\` và di chuyển:
  - `.tmp\models-opt\gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf` (`13.27 GB`)
  - `.tmp\models-opt\mtp-gemma-4-26B-A4B-it.gguf` (`0.23 GB`)
- Cập nhật `.env` cục bộ (gitignored) với 3 biến:
  ```env
  DICH_TRUYEN_LLAMA_BIN=%USERPROFILE%\.local\llama-server\bin\llama-server.exe
  DICH_TRUYEN_LLAMA_MODEL=%USERPROFILE%\.local\llama-server\models\gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf
  DICH_TRUYEN_LLAMA_MTP_MODEL=%USERPROFILE%\.local\llama-server\models\mtp-gemma-4-26B-A4B-it.gguf
  ```
- Cập nhật `.env.example` với các khóa mẫu ở dạng comment.

### 4.2. Xóa tệp benchmark thừa (~`33.5 GB` giải phóng)
- Xóa `.tmp\models-opt\Gemma4-26B-A4B-QAT-Uncensored-HauhauCS-Balanced-Q4_K_M.gguf` (`15.64 GB`) và thư mục `.tmp\models-opt\` rỗng.
- Xóa `.tmp\mmproj-backup\` (`2.13 GB`).
- Xóa `%USERPROFILE%\.cache\lm-studio\models\unsloth\gemma-4-26B-A4B-it-GGUF\` (`15.78 GB`).
- Xóa `.tmp\local-benchmark\` (`0.01 GB`) và `.tmp\llama-cpp\` rỗng sau khi di chuyển.
- **Giữ nguyên:** 3 báo cáo trong `docs/benchmarks/` và công cụ `tools/local_benchmark/` + `tools/local_llm_shortlist.yaml` để tái sử dụng khi cần đo model mới trong tương lai.

---

## 5. `LlamaServerManager` & `LlamaServerRunner`

Mô-đun mới: **`src/dich_truyen_agent/orchestrator/runners/llama_server.py`** (tách biệt hoàn toàn với `agy.py` và `agy_stream.py`).

### 5.1. Bảo mật Loopback & Kiểu trả về
- `validate_loopback_url(base_url: str) -> str`: dùng `urllib.parse.urlparse`, chỉ cho phép `scheme == "http"` và `hostname in {"127.0.0.1", "localhost", "::1"}`; ném `ValueError` với mọi URL khác.
- Dùng `httpx.Client(base_url=..., trust_env=False, timeout=...)` để tránh proxy env vars đánh chặn loopback.
- `LocalCompletionResult` (dataclass/Pydantic): `content`, `wall_seconds`, `prompt_tokens`, `completion_tokens`, `decode_tok_per_s`, `draft_total`, `draft_accepted`, `raw_usage`.

### 5.2. Vòng đời Attach-or-Spawn (`LlamaServerManager`)
- Chỉ mở context manager khi thực sự bước vào vòng dịch chương local ở chế độ `hybrid`.
- Các pha `crawl`, `qa`, `export` và khoảng thời gian ngủ chờ quota 5h của `agy` **không** khởi chạy / giữ tiến trình `llama-server`.
- **Trình tự `__enter__`:**
  1. Gửi `GET /health` (timeout `2s`). Nếu trả `200 OK` → gắn vào server sẵn có (`owned_process = False`).
  2. Nếu chưa chạy và `autostart == False` → raise `LlamaServerUnavailableError` để orchestrator trả `status="blocked"`, `error_code="llama_server_unavailable"`.
  3. Nếu `autostart == True` → kiểm tra đường dẫn `llama_bin` & `llama_model` tồn tại, mở file log `reports/runs/<run_id>/harness/llama_server.log`, và gọi `subprocess.Popen` (không qua shell) với bộ cờ chuẩn:
     ```text
     <llama_bin> -m <llama_model> --host <host> --port <port>
       -c 16384 -np 1 -ngl 99 -fa on -ctk q8_0 -ctv q8_0
       --no-mmproj --reasoning off --reasoning-budget 0 --load-mode none
       --n-cpu-moe <llama_n_cpu_moe> --alias local-translator
       [-md <llama_mtp_model> --spec-type draft-mtp]   # nếu có file MTP
     ```
  4. Poll `GET /health` mỗi `1s` (tối đa `180s`), kiểm tra `proc.poll()` ở mỗi nhịp để báo lỗi tức thì nếu tiến trình thoát sớm.
  5. Đăng ký `atexit` dọn tiến trình dự phòng.
- **Trình tự `__exit__`:** Nếu `owned_process == True`, gọi `proc.terminate()`, chờ tối đa `10s`, fallback `proc.kill()`, đóng file log và gỡ `atexit` handler → trả sạch ~`11 GB` VRAM và ~`22 GB` RAM.
- Hỗ trợ phương thức `restart()` (tối đa 1 lần cho mỗi sự cố crash giữa chừng trước khi tính vào crash counter).

### 5.3. Ba phương thức của `LlamaServerRunner`
1. **`translate_text(*, chapter_id, style_data, glossary_context_text, prev_tail_text, raw_text, is_continuation=False, max_tokens=12288, temperature=0.2, top_p=0.9) -> LocalCompletionResult`:**
   - Prompt thuần văn bản (bỏ hoàn toàn yêu cầu sinh `GLOSSARY_YAML` để tối đa hóa độ mượt và không mất token).
   - Khi `is_continuation=False`: yêu cầu dòng 1 là `# Chương <chapter_id>: <Tiêu đề Hán-Việt>` và dòng 2 để trống.
   - Khi `is_continuation=True`: cấm lặp lại tiêu đề chương và chỉ thị tiếp nối mạch xưng hô/văn phong từ `prev_tail_text`.
   - Lọc phòng vệ mọi cặp `<think>...</think>` hoặc thẻ thinking chưa đóng nếu phát sinh.
2. **`repair_lines(*, chapter_id, bad_lines, glossary_context_text, style_data, max_tokens=2048) -> tuple[list[dict[str, Any]], LocalCompletionResult]`:**
   - Chỉ gửi các dòng bị lỗi (kèm 1 dòng ngữ cảnh liền trước và liền sau), mô tả lỗi cụ thể (`cjk_residue`, `rejected_alias`, `modern_pronoun`), và các mục glossary khớp.
   - Yêu cầu trả về DUY NHẤT JSON: `{"patches": [{"line": <int>, "text": "<single-line repaired text>"}]}`.
   - Parse phòng vệ (hỗ trợ cả JSON thuần và fenced ````json`); chỉ chấp nhận các `line` nằm đúng trong tập được yêu cầu.
3. **`extract_glossary_local(*, chapter_id, raw_text, existing_glossary_text, max_tokens=2048) -> tuple[dict[str, GlossaryTerm], LocalCompletionResult]`:**
   - Chỉ dùng khi `--hybrid-glossary-mode local`.
   - Yêu cầu trả JSON các thuật ngữ mới (nhân vật kèm `narrator_pronoun`/`dialogue_pronouns`, địa danh, tông môn, pháp bảo, cảnh giới) không trùng `existing_glossary_text`.

---

## 6. Luồng Dịch Hybrid (`hybrid.py`), Chương Siêu Dài & Pre-Window Glossary Mining

Mô-đun mới: **`src/dich_truyen_agent/orchestrator/hybrid.py`**. Trong `GraphRunner._translate_node`, khi `config.engine == "hybrid"`, gọi `HybridTranslationPipeline.run_translation_loop(...)`; khi `config.engine == "agy"`, giữ nguyên **100%** code path `v2.10`.

### 6.1. Ma trận định tuyến
| Loại tác vụ / Độ dài `raw_cjk` | Bộ xử lý | Ghi chú |
| :--- | :--- | :--- |
| Metadata, tìm tác giả, sửa crawl profile | **`agy`** | Giữ nguyên `v2.10` |
| Chương seed (`1 .. seed_chapters`) | **`agy`** (`escalation_model`) | Khóa giọng văn, xưng hô và glossary nền |
| Chương thường (`<= hybrid_chunk_threshold_cjk`, mặc định `6,500`) | **`llama-server` 1 lượt** (`16k` ctx) + Local Surgical Repair | ~`84.5s/ch`, `61.5 tok/s` |
| **Chương dài (`6,501 .. 14,000` CJK)** | **`llama-server` Balanced Semantic Chunking** (`16k` ctx) + Local Surgical Repair | Mỗi chunk ~`3,000..4,000` CJK, không cần `32k` ctx |
| **Chương cực đại (`> hybrid_max_local_cjk`, mặc định `14,000`)** hoặc fail sau Local Repair | **Escalate sang `agy`** (`AgyStreamSession` `150k` ctx) | Dùng `escalation_model` / `fallback_model` theo `AttemptJournal` |

### 6.2. Balanced Semantic Chunking (tối ưu chương dài/siêu dài)
Hàm `split_chapter_into_semantic_chunks(raw_text, target_cjk=4000) -> list[str]`:
1. Nếu `raw_cjk <= target_cjk` (hoặc `<= hybrid_chunk_threshold_cjk` ở caller), trả về `[raw_text]`.
2. Tính số chunk tối thiểu `M = max(2, math.ceil(raw_cjk / target_cjk))` và mục tiêu cân bằng `ideal = raw_cjk / M`.
3. Chia `raw_text` thành danh sách đoạn theo `\n\n` (fallback `\n` nếu 1 đoạn quá lớn > `target_cjk * 1.25`).
4. Chọn `M - 1` điểm cắt tại ranh giới đoạn gần nhất với `k * ideal` (`k = 1..M-1`), sao cho mọi chunk đều có nội dung và cân bằng (ví dụ chương `9,100` CJK → **3 chunk ~`3,030` CJK**, không để chunk cuối bị cụt còn vài trăm chữ).
5. **Thực thi nối mạch từng chunk:**
   - Với từng chunk `i` (`0..M-1`): gọi `build_chapter_glossary_context()` lọc đúng các thuật ngữ xuất hiện trong chunk `i` (giữ prompt gọn gàng, tăng độ bám thuật ngữ).
   - `i == 0`: `is_continuation=False`, nhận `prev_tail` của chương trước (`~2,500` ký tự cuối).
   - `i >= 1`: `is_continuation=True`, nhận **`~1,500` ký tự cuối bản dịch chunk `i-1`** làm `prev_tail_text`.
6. **Ghép & làm sạch:** Nối bằng `\n\n`; nếu chunk `i >= 1` vẫn lỡ sinh dòng đầu khớp `^# (?:Chương|Chuong)\b`, tự động gọt dòng tiêu đề lặp đó trước khi ghép; sau cùng chạy `normalize_cjk_punctuation()` và `normalize_staged_chapter_header(text, chapter_id)`.

### 6.3. Local Surgical Repair (vá lỗi cục bộ, 0 quota `agy`)
1. Sau khi ghi `staged_txt`, chạy đồng thời:
   - `verify_staged_chapter(ws_root, chapter_id, staged_txt_path=staged_txt)`
   - `validate_staged_glossary_consistency(ws_root, chapter_id, {}, staged_text, raw_path)`
   - `_find_archaic_modern_pronoun_hits(staged_text)` (chỉ khi `style.tone == "archaic"`).
2. **Điều kiện kích hoạt vá cục bộ (tối đa `1` lượt / chương):**
   - `length_ratio_ok` là `True` (không bị cụt hay sập cấu trúc nghiêm trọng).
   - Tổng số dòng lỗi duy nhất `<= 15`.
3. Gọi `llama_runner.repair_lines(...)`, áp các bản vá dòng 1-based hợp lệ (đã xác thực dòng đã vá không rỗng và nằm đúng danh sách), chạy lại `normalize_cjk_punctuation()` + `normalize_staged_chapter_header()`, rồi kiểm tra lại toàn bộ 2 cổng thật của repo (chỉ cần qua `verify_staged_chapter` + `validate_staged_glossary_consistency`; lỗi pronoun còn sót được ghi cảnh báo QA).
4. **Nếu PASS:** gọi `promote_chapter_translation()` ngay và tăng bộ đếm `local_surgical_repairs_succeeded`.
5. **Nếu vẫn FAIL** (hoặc không đủ điều kiện vá cục bộ): ghi `AttemptJournal` là failed Attempt 1, tăng `agy_chapters_routed["escalated_from_local"]`, và chuyển chương sang **`agy` Attempt 2/3** (`escalation_model` → `fallback_model`).

### 6.4. Pre-Window `agy` Glossary Mining (`--hybrid-glossary-mode <agy|local|off>`)
- **Chế độ `agy` (mặc định — tiết kiệm ~85–90% quota):**
  1. Gom các chương `pending` tiếp theo (bỏ qua chương `<= seed_chapters` và chương `> hybrid_max_local_cjk`) cho đến khi tổng `raw_cjk` đạt gần `hybrid_glossary_window_cjk` (`30,000`) hoặc đạt tối đa `10` chương (luôn bao gồm ít nhất 1 chương đầu tiên).
  2. Kiểm tra `reports/runs/<run_id>/glossary-windows.json`: nếu cửa sổ chứa chương hiện tại đã khai thác trước đó (do `--resume`), bỏ qua không khai thác lặp.
  3. Mở hoặc tái sử dụng **1 warm `AgyStreamSession` chuyên khai thác thuật ngữ** (model `translation_model`, mặc định `gemini-4-hydrogen-medium`, xoay vòng ở `120,000` token qua `AdaptiveSessionController`). Trước khi mở lượt mới, kiểm tra quota qua `UltraQuotaGuard`.
  4. Prompt chỉ yêu cầu `agy` đọc `raw/` của các chương trong cửa sổ + `glossary.yaml` + `style.yaml`, và ghi **chỉ thuật ngữ mới** (nhân vật bắt buộc kèm `narrator_pronoun` / `dialogue_pronouns`, địa danh, tông môn, pháp bảo, cảnh giới) vào `reports/runs/<run_id>/staging/glossary-window-<start>-<end>.yaml`.
  5. Parse phòng vệ & merge an toàn bằng `prepare_glossary_merge()` (không bao giờ ghi đè thuật ngữ canonical đã khóa). Nếu file rỗng hoặc lỗi cú pháp YAML: ghi cảnh báo vào `hybrid_summary` và **tiếp tục dịch** bằng `glossary.yaml` hiện có.
  6. Lưu dải `[start_ch, end_ch]` và số thuật ngữ mới merge vào `reports/runs/<run_id>/glossary-windows.json`.
- **Chế độ `local` (0% quota `agy`):** sau khi mỗi chương local promote thành công, gọi `llama_runner.extract_glossary_local()` và merge phòng vệ qua `prepare_glossary_merge()` (lỗi/rỗng không làm fail chương).
- **Chế độ `off`:** không khai thác thêm; chỉ dùng glossary từ seed `Ch.1..3` và các chương `agy` escalate.

---

## 7. Telemetry, Xử Lý Ngoại Lệ & Kế Hoạch Kiểm Thử

### 7.1. Telemetry tách bạch trong `RunSummary` (`run_summary.json`)
Thêm trường tùy chọn `hybrid_summary: dict[str, Any] = Field(default_factory=dict)` vào `RunSummary` (luôn rỗng `{}` cho phiên thuần `agy` chưa từng chuyển sang `hybrid`):
- `engine`: `"agy"` | `"hybrid"`
- `engine_switches`: danh sách các lần đổi chế độ khi `--resume` (`timestamp`, `from_engine`, `to_engine`, `completed_chapters`, `overrides`)
- `local_chapters_promoted`: `{"single_shot": int, "chunked": int}`
- `local_surgical_repairs`: `{"attempted": int, "succeeded": int}`
- `agy_chapters_routed`: `{"seed": int, "extreme_length": int, "escalated_from_local": int}`
- `glossary_windows_mined`: `{"windows": int, "terms_added": int, "warnings": int}`
- `local_avg_decode_tok_per_s`, `local_avg_wall_seconds`, `local_total_completion_tokens`

Mỗi lượt gọi `llama-server` (`translate`, `chunk`, `local_repair`, `local_glossary`) đều ghi vào `invocations` với `backend: "llama_server"` và cập nhật `AttemptJournal`.

### 7.2. Xử lý ngoại lệ & bảo vệ tài nguyên / quota
1. **Giải phóng VRAM trước khi chờ quota `agy` hoặc pause:** Khi `UltraQuotaGuard` yêu cầu ngủ chờ 5h hoặc pause tuần (`exit code 2`), thoát context `LlamaServerManager` ngay để tắt tiến trình do orchestrator spawn; tự khởi chạy lại khi tiếp tục pha dịch.
2. **Circuit breaker chống âm thầm đốt quota `agy`:** Nếu `llama-server` crash giữa chừng (khi `owned_process=True`), tự `restart()` tối đa **1 lần** và thử lại đúng chương/chunk đó. Nếu có **`3` lỗi kết nối/crash server liên tiếp** (`max_consecutive_local_crashes = 3`), dừng run sạch với `status="blocked"`, `error_code="llama_server_repeated_crash"` (thay vì lặng lẽ đổ toàn bộ sách sang `agy`).
3. **Cách ly tuyệt đối chế độ thuần `agy`:** Khi `--engine agy` (mặc định), không import hay khởi tạo `LlamaServerManager`, không yêu cầu `llama-server.exe` hoặc model GGUF trên máy.

### 7.3. Kế hoạch kiểm thử & nghiệm thu
1. **Unit & Integration Tests hoàn toàn offline:**
   - `tests/test_llama_server_runner.py`: loopback guard (`127.0.0.1|localhost|::1`, `trust_env=False`, chặn URL ngoài), Attach-or-Spawn + đầy đủ cờ (`--n-cpu-moe`, `--spec-type draft-mtp`, `--load-mode none`, `--reasoning off`), phát hiện crash sớm, dọn tiến trình khi thoát, `translate_text` (`is_continuation`), `repair_lines` JSON patch, `extract_glossary_local`.
   - `tests/test_hybrid_orchestrator.py`:
     - Công tắc `--engine <agy|hybrid>` + CLI validation + `RunPolicy` qua `--resume`.
     - **Chuyển đổi 2 chiều khi Pause/Resume:** `agy` paused → `--resume --engine hybrid` (gồm cả trường hợp `--hybrid-glossary-mode local|off` khi quota `agy` đang chạm ngưỡng) và `hybrid` paused → `--resume --engine agy`; xác nhận `engine_switches` và tính liên tục `state.yaml` / `prev_tail` / `glossary.yaml`.
     - Ma trận định tuyến (`seed` → `agy`, `<=6500` → 1 lượt, `6501..14000` → Balanced Semantic Chunking kèm gọt header lặp & `prev_tail`/`glossary` riêng từng chunk, `>14000` → `agy`).
     - Local Surgical Repair vá đúng dòng sót chữ Hán -> promote 0 quota `agy`; escalate sang `agy` khi repair vẫn fail hoặc `length_ratio_ok=False`.
     - Circuit breaker `3` crash liên tiếp -> `blocked` (`llama_server_repeated_crash`).
     - Pre-Window `agy` Glossary Mining + `glossary-windows.json` chống lặp khi resume + merge lỗi YAML không chặn dịch + mode `local`/`off`.
   - `tests/test_version_sync.py`: kiểm chứng `tools/sync_harness_adapters.py --check` xác thực đồng bộ `pyproject.toml` ↔ `ARCHITECTURE.md` ↔ `.harness/source/guides/shared-main-agent.md` ↔ `AGENTS.md`/`CLAUDE.md` và phát hiện lỗi khi giả lập lệch phiên bản.
2. **Quality gates toàn repo:**
   ```powershell
   $env:PYTHONUTF8=1
   $env:UV_CACHE_DIR="$PWD\.uv-cache"
   uv lock --check --offline
   uv run python -m pytest -q
   uv run ruff check src tests tools/local_benchmark main.py tools/sync_harness_adapters.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
   uv run ruff format --check src tests tools/local_benchmark main.py tools/sync_harness_adapters.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
   uv run python tools/sync_harness_adapters.py --check
   ```
3. **Nghiệm thu thực tế sau khi cài SSD & triển khai:** Chạy thử `--engine hybrid` trên bản clone lát cắt siêu dài **`Ch.84..85`** (`9,031` & `9,210` CJK) của `books/kiem-lai` để kiểm chứng **Semantic Chunking + Local Surgical Repair + Pre-Window `agy` Glossary Mining** đạt **`2/2 PASS`** sạch lỗi và cải thiện điểm Blind Judge so với lượt dịch đơn lượt trước đó (`0/2`, `7.38`).

### 7.4. Phạm vi không bao gồm (Non-Goals)
- Không thay đổi định dạng lưu trữ `books/*`, `state.yaml`, `chapters.yaml`, `glossary.yaml`, hay pipeline export EPUB/PDF.
- Không gỡ bỏ hoặc nới lỏng lệnh cấm cloud external LLM API trong `check_external_llm.py`.
- Không tự động tải model hoặc chỉnh sửa `%USERPROFILE%\.cache\lm-studio\settings.json`.
- Không tích hợp engine `ExLlamaV3` / `TabbyAPI` trong phiên bản `v2.11`.
