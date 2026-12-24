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
- **Phân bố độ dài thực tế toàn bộ `books/kiem-lai` (`1,298` chương, median `8,280` CJK, max `28,655` CJK):**
  - `0–6,500` CJK: `399` chương (`30.7%`)
  - `6,501–10,000` CJK: `470` chương (`36.2%`)
  - `10,001–14,000` CJK: `286` chương (`22.0%`)
  - `14,001–18,000` CJK: `101` chương (`7.8%`)
  - `>18,000` CJK: `42` chương (`3.2%`)
  - Median theo đoạn truyện: `Ch.1–300` = `4,803`, `Ch.301–700` = `8,249`, `Ch.701–1000` = `10,624`, `Ch.1001–1298` = `9,430`.
  - **Kết luận định tuyến:** **`69.3%` số chương >`6,500` CJK** — **Balanced Semantic Chunking là đường xử lý chính**, không phải ngoại lệ.
- **Quy mô glossary thực tế (`books/kiem-lai/glossary.yaml`):** `6,486` thuật ngữ (`character`: `2,603`, `location`: `1,603`, `item`: `1,013`, `other`: `512`, `sect`: `510`, `cultivation`: `245`), trong đó `2,601` nhân vật có `narrator_pronoun`.

### 1.2. Mục tiêu kiến trúc `v2.11.0`
1. Cho phép chuyển đổi sạch giữa chế độ **thuần `agy`** (`--engine agy`, mặc định — bảo toàn 100% hành vi `v2.10`) và chế độ **hybrid** (`--engine hybrid`, kết hợp `agy` + `llama-server`), **kể cả khi đang tạm dừng và `--resume`**.
2. Tối ưu chất lượng và tốc độ cho **mọi chương dài / siêu dài (không giới hạn trần độ dài)** bằng **Balanced Semantic Chunking** (ngưỡng `6,500`, mục tiêu `4,000` CJK/chunk, ngữ cảnh `16k`) + **Glossary Adherence Gate** tất định + **Local Surgical Repair**, và chỉ escalate **từng chunk lỗi** lên `agy`.
3. Tận dụng **`agy` Pre-Window Glossary Mining** kết hợp **tiền lọc tất định tại chỗ (`jieba` + regex hậu tố + stop-list)** để `agy` chỉ nhận candidate kèm snippet ngữ cảnh `±40` ký tự thay vì đọc toàn bộ văn bản raw, giảm đáng kể quota `agy` tiêu thụ cho khai thác thuật ngữ.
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
| `--hybrid-chunk-threshold <int>` | `DICH_TRUYEN_HYBRID_CHUNK_THRESHOLD` | `6500` | Ngưỡng `raw_cjk` bắt đầu bật Semantic Chunking (`16k` ctx) |
| `--hybrid-chunk-target <int>` | `DICH_TRUYEN_HYBRID_CHUNK_TARGET` | `4000` | Độ dài CJK mục tiêu cho mỗi chunk cân bằng |
| `--hybrid-max-local-cjk <int>` | `DICH_TRUYEN_HYBRID_MAX_LOCAL_CJK` | `0` | `0` = không giới hạn (chunk local mọi độ dài); đặt `> 0` nếu muốn ép trần cứng chuyển thẳng chương sang `agy` |
| `--hybrid-glossary-mode <agy\|local\|off>` | `DICH_TRUYEN_HYBRID_GLOSSARY_MODE` | `agy` | Chế độ khai thác thuật ngữ cho cửa sổ local |
| `--hybrid-glossary-window-chapters <int>` | `DICH_TRUYEN_HYBRID_GLOSSARY_WINDOW_CHAPTERS` | `10` | Số chương tối đa trong mỗi cửa sổ Pre-Window Glossary Mining |
| `--hybrid-glossary-batch-candidates <int>` | `DICH_TRUYEN_HYBRID_GLOSSARY_BATCH_CANDIDATES` | `150` | Số candidate tối đa gửi `agy` trong mỗi lượt (turn) mining |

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
3. **`extract_glossary_local(*, chapter_id, candidates, existing_glossary_text, max_tokens=2048) -> tuple[dict[str, GlossaryTerm], list[str], LocalCompletionResult]`:**
   - Chỉ dùng khi `--hybrid-glossary-mode local`.
   - Nhận danh sách candidate đã tiền lọc cục bộ (kèm snippet `±40` ký tự), trả về `(new_terms, rejected_surface_forms, result)` dạng JSON gồm thuật ngữ mới (nhân vật kèm `narrator_pronoun`/`dialogue_pronouns`, địa danh, tông môn, pháp bảo, cảnh giới) không trùng `existing_glossary_text`.

---

## 6. Luồng Dịch Hybrid (`hybrid.py`), Chương Siêu Dài & Pre-Window Glossary Mining

Mô-đun mới: **`src/dich_truyen_agent/orchestrator/hybrid.py`**. Trong `GraphRunner._translate_node`, khi `config.engine == "hybrid"`, gọi `HybridTranslationPipeline.run_translation_loop(...)`; khi `config.engine == "agy"`, giữ nguyên **100%** code path `v2.10`.

### 6.1. Ma trận định tuyến
| Loại tác vụ / Độ dài `raw_cjk` | Bộ xử lý | Ghi chú |
| :--- | :--- | :--- |
| Metadata, tìm tác giả, sửa crawl profile | **`agy`** | Giữ nguyên `v2.10` |
| Chương seed (`1 .. seed_chapters`) | **`agy`** (`escalation_model`) | Khóa giọng văn, xưng hô và glossary nền |
| Chương thường (`<= hybrid_chunk_threshold_cjk`, mặc định `6,500`) | **`llama-server` 1 lượt** (`16k` ctx) + Adherence Gate + Local Surgical Repair | ~`84.5s/ch`, `61.5 tok/s` |
| **Chương dài / siêu dài (`> 6,500` CJK, không giới hạn trần)** | **`llama-server` Balanced Semantic Chunking** (`16k` ctx) + per-chunk gates | Đường xử lý chính (`69.3%` chương `kiem-lai`); không cần `32k` ctx. Nếu người dùng tự đặt `--hybrid-max-local-cjk > 0`, chương vượt trần mới định tuyến thẳng sang `agy`. |
| Escalation khi chunk / chương thất bại | **Thang xử lý lỗi (§6.3)** | Ưu tiên dịch lại **riêng chunk lỗi** bằng `agy` (`hydrogen`) trước khi dịch lại cả chương |

### 6.2. Balanced Semantic Chunking (tối ưu chương dài/siêu dài)
Hàm `split_chapter_into_semantic_chunks(raw_text, target_cjk=4000) -> list[str]`:
1. Nếu `raw_cjk <= target_cjk` (hoặc `<= hybrid_chunk_threshold_cjk` ở caller), trả về `[raw_text]`.
2. Tính số chunk cân bằng `N = max(2, math.ceil(raw_cjk / target_cjk))` và mục tiêu `ideal = raw_cjk / N`.
3. Chia `raw_text` thành các đoạn theo ranh giới dòng trống `\n\n` (fallback xuống dòng đơn `\n` nếu một đoạn quá lớn `> target_cjk * 1.25`).
4. **Bảo vệ lời thoại:** Chỉ cho phép đặt điểm cắt tại ranh giới đoạn **không nằm trong cặp ngoặc thoại `“ ”` đang mở** (theo dõi độ sâu mở/đóng ngoặc `“` / `”` qua từng đoạn; nếu điểm gần `k * ideal` đang mở thoại thì dời sang ranh giới cân bằng ngoặc gần nhất).
5. Chọn `N - 1` điểm cắt cân bằng quanh `k * ideal` (`k = 1..N-1`) để mọi chunk có độ dài đồng đều (ví dụ chương `9,100` CJK → `3` chunk ~`3,030` CJK; chương `18,000` CJK → `5` chunk ~`3,600` CJK).
6. **Thực thi nối mạch & cô lập ngữ cảnh từng chunk:**
   - Với từng chunk `i` (`0..N-1`): gọi `build_chapter_glossary_context()` lọc đúng các thuật ngữ xuất hiện trong chunk `i`.
   - `i == 0`: `is_continuation=False`, giữ **tiêu đề chương duy nhất ở chunk 1**, nhận `prev_tail` **`~2,500` ký tự cuối** của chương trước đã promote (bất kể chương trước dịch bằng `agy` hay `llama-server`).
   - `i >= 1`: `is_continuation=True`, cấm sinh lại tiêu đề chương, nhận **`~1,500` ký tự cuối bản dịch chunk `i-1`** làm `prev_tail_text`.
7. **Kiểm tra 2 tầng (per-chunk + chapter-level):**
   - Từng chunk phải qua gate riêng: sót chữ Hán (residue), tỉ lệ độ dài (length ratio), cân bằng ngoặc thoại (`“ ”`), và **Glossary Adherence Gate (§6.4)**.
   - Ghép các chunk đã pass bằng `\n\n` (tự động gọt dòng đầu nếu chunk `i >= 1` lỡ lặp `^# (?:Chương|Chuong)\b`), chạy `normalize_cjk_punctuation()` và `normalize_staged_chapter_header(text, chapter_id)`, rồi chạy lại **QA toàn chương** (`verify_staged_chapter` + `validate_staged_glossary_consistency`) sau khi ghép.
8. **Tính nguyên tử cấp chương:** **Chương là đơn vị nguyên tử** — không lưu checkpoint mức chunk; khi `--resume` hoặc đổi engine, chương đang dịch dở được dịch lại từ đầu.

### 6.3. Local Surgical Repair & Thang xử lý lỗi per-chunk
Thang xử lý lỗi đầy đủ cho mỗi chunk (hoặc toàn chương khi single-shot):

1. **Bước 1 — Local dịch:** `llama_runner.translate_text(...)` rồi kiểm tra các cổng: residue CJK, length ratio, quote balance, **Glossary Adherence Gate (§6.4)**, và `_find_archaic_modern_pronoun_hits()` (khi `style.tone == "archaic"`).
2. **Bước 2 — Local Surgical Repair (tối đa `1` lượt, 0 quota `agy`):**
   - Chỉ kích hoạt khi `length_ratio_ok` là `True` **và** tổng số dòng lỗi duy nhất `<= 15` (nếu không đủ điều kiện thì bỏ qua bước này để chuyển thẳng sang Bước 3).
   - Gọi `llama_runner.repair_lines(...)` truyền các dòng lỗi (gồm cả dòng liên quan đến thuật ngữ thiếu của Adherence Gate) + 1 dòng ngữ cảnh liền trước/sau + các mục glossary khớp.
   - Áp các bản vá dòng 1-based hợp lệ, chuẩn hóa typography rồi chạy lại gate.
   - Nếu PASS (chỉ còn lỗi pronoun cảnh báo hoặc ≤`2` thiếu hụt adherence theo §6.4): chấp nhận chunk và tăng `local_surgical_repairs.succeeded`.
3. **Bước 3 — `agy` dịch lại riêng chunk lỗi:**
   - Mở **lazy** một **`AgyStreamSession` (`ag_translator`, model `gemini-4-hydrogen-medium`)** giữ ấm suốt run, xoay vòng ở `120,000` token (tách biệt hoàn toàn với session mining ở §6.5).
   - Chỉ gửi chunk lỗi kèm `prev_tail` của chunk trước + glossary lọc theo chunk, nhận bản dịch chunk thay thế rồi ghép lại vào chương.
   - Ghi nhận sự kiện `chunk_escalated_to_agy`.
4. **Bước 4 — `agy` dịch lại cả chương:**
   - Chỉ kích hoạt khi Bước 3 vẫn thất bại hoặc QA cấp chương sau khi ghép không đạt.
   - Ghi `AttemptJournal` failed và chạy lại toàn bộ chương theo retry ladder hiện có (`escalation_model` → `fallback_model`).

### 6.4. Glossary Adherence Gate (tất định)
Áp dụng cho cả **single-shot local** và **từng chunk**:

- **Định nghĩa vi phạm:** Thuật ngữ nguồn xuất hiện trong văn bản gốc của chunk, nhưng tên tiếng Việt `target` (hoặc bất kỳ `alias` hợp lệ nào trong glossary) xuất hiện **`0` lần** trong bản dịch chunk.
- **Quy tắc so khớp:** Không phân biệt chữ hoa/thường, giữ nguyên dấu tiếng Việt.
- **Loại trừ chống dương tính giả:** Bỏ qua các thuật ngữ nguồn có độ dài **`1` ký tự** và các thuật ngữ thuộc category **`other`**.
- **Xử lý vi phạm:**
  - Trước lượt vá: toàn bộ thuật ngữ thiếu được đưa vào danh sách lỗi cho **Local Surgical Repair (§6.3 Bước 2)** (kèm hướng dẫn vị trí/câu gốc chứa thuật ngữ).
  - Sau `1` lượt repair:
    - Nếu còn thiếu **`<= 2` thuật ngữ**: chấp nhận bản dịch và ghi **QA warning** (`glossary_adherence_warning`).
    - Nếu còn thiếu **`> 2` thuật ngữ**: **escalate riêng chunk đó lên `agy`** (§6.3 Bước 3).

### 6.5. Pre-Window `agy` Glossary Mining (`--hybrid-glossary-mode <agy|local|off>`)
- **Chế độ `agy` (mặc định):**
  1. **Gom cửa sổ:** Thu thập các chương `pending` tiếp theo (bỏ qua chương `<= seed_chapters` và chương vượt trần thủ công nếu `--hybrid-max-local-cjk > 0`), tối đa **`--hybrid-glossary-window-chapters` (`10`) chương/cửa sổ**. Bỏ qua nếu `reports/runs/<run_id>/glossary-windows.json` ghi nhận cửa sổ chứa chương hiện tại đã khai thác khi `--resume`.
  2. **Tiền lọc candidate tất định tại chỗ (không tốn token `agy`):**
     - Dùng **`jieba`** POS tagging lấy các token danh từ riêng (`nr`, `ns`, `nz`, `nt`) **kết hợp** regex n-gram hậu tố đặc trưng tiên hiệp/đô thị/mạt thế (`宗`, `门`, `山`, `城`, `剑`, `诀`, ...).
     - Loại bỏ mọi chuỗi đã có trong `glossary.yaml` và trong stop-list `glossary-rejected-candidates.yaml`.
     - Chỉ giữ candidate có **tần suất `>= 2` trong cửa sổ** hoặc **khớp mẫu hậu tố**.
     - Kèm **snippet ngữ cảnh `±40` ký tự** (tối đa `<= 3` snippet đại diện cho mỗi candidate).
     - *Rủi ro đã chấp nhận:* Thuật ngữ xuất hiện đúng `1` lần và không mang hậu tố đặc trưng có thể bị bỏ sót; local LLM sẽ dịch ad hoc thuật ngữ đó.
     - *Dependency mới:* Bổ sung **`jieba`** (MIT, pure Python) vào `pyproject.toml` (ghi chú: bước `uv lock` cần kết nối mạng khi triển khai).
  3. **Xác nhận & đặt tên qua `agy`:**
     - Mở hoặc tái sử dụng **1 warm `AgyStreamSession` riêng cho mining** (model **`gemini-4-hydrogen-medium`**, xoay vòng ở **`120,000` token**).
     - Chia candidate thành các lô **`<= --hybrid-glossary-batch-candidates` (`150`) candidate/turn**.
     - Đầu vào chỉ gồm candidate + snippet (nhẹ hơn nhiều so với đọc nguyên raw cửa sổ, giúp giảm đáng kể quota `agy` tiêu thụ so với cách gửi toàn văn bản gốc).
     - Trước mỗi lượt gọi `agy`, kiểm tra quota qua `UltraQuotaGuard`.
  4. **Phạm vi đầu ra & bất biến thuật ngữ cũ:**
     - `agy` **chỉ** xác nhận/loại candidate và trả về **thuật ngữ mới** (bắt buộc kèm `narrator_pronoun` / `dialogue_pronouns` cho nhân vật mới). **Thuật ngữ đã có trong `glossary.yaml` là bất biến** — không sửa qua mining.
     - Parse phòng vệ & merge an toàn bằng `prepare_glossary_merge()`. Nếu kết quả rỗng hoặc lỗi cú pháp YAML: ghi cảnh báo vào `hybrid_summary` và **tiếp tục dịch** bằng `glossary.yaml` hiện có.
  5. **Lưu stop-list chống gửi lặp:** Các candidate bị `agy` loại (từ thường, không phải tên riêng) được ghi bổ sung vào **`glossary-rejected-candidates.yaml`** nằm cạnh `glossary.yaml` trong workspace truyện (ví dụ `books/<slug>/glossary-rejected-candidates.yaml` — *chỉ ghi khi chạy pipeline thật, tuyệt đối không ghi trong dev/test*) để các cửa sổ sau không gửi lại.
  6. Ghi `[start_ch, end_ch]` cùng thống kê candidate (gửi / chấp nhận / loại) vào `reports/runs/<run_id>/glossary-windows.json`.
- **Chế độ `local` (0% quota `agy`):** Chạy cùng bước tiền lọc tất định (`jieba` + regex hậu tố − glossary − stop-list), rồi gọi `llama_runner.extract_glossary_local()` để đặt tên và merge phòng vệ qua `prepare_glossary_merge()` (lỗi/rỗng không làm fail chương).
- **Chế độ `off`:** Không khai thác thêm; chỉ dùng glossary từ seed `Ch.1..3` và các chương `agy` escalate.

### 6.6. Chất lượng Prompt & Chính sách Audit
- **Single source of truth cho prompt local:** Prompt dịch của `llama-server` được dựng từ **cùng nguồn style profile + quy tắc xưng hô/typography** với `ag_translator`, sau đó rút gọn phù hợp năng lực của Gemma 26B (bỏ chỉ thị sinh YAML và hướng dẫn tool).
- **Không audit định kỳ bằng `agy`:** Không chạy chấm mẫu định kỳ bằng `agy` cho chương local để giữ tối đa mức tiết kiệm quota; chỉ dựa vào telemetry, Adherence Gate và QA report, thực hiện audit thủ công khi người dùng cần.

---

## 7. Telemetry, Xử Lý Ngoại Lệ & Kế Hoạch Kiểm Thử

### 7.1. Telemetry tách bạch trong `RunSummary` (`run_summary.json`)
Thêm trường tùy chọn `hybrid_summary: dict[str, Any] = Field(default_factory=dict)` vào `RunSummary` (luôn rỗng `{}` cho phiên thuần `agy` chưa từng chuyển sang `hybrid`):
- `engine`: `"agy"` | `"hybrid"`
- `engine_switches`: danh sách các lần đổi chế độ khi `--resume` (`timestamp`, `from_engine`, `to_engine`, `completed_chapters`, `overrides`)
- `local_chapters_promoted`: `{"single_shot": int, "chunked": int}`
- `local_chunks`: `{"total": int, "repaired": int, "escalated_to_agy": int}`
- `local_surgical_repairs`: `{"attempted": int, "succeeded": int}`
- `glossary_adherence_warnings`: `int` (số lần chấp nhận kèm cảnh báo thiếu `<= 2` thuật ngữ sau repair)
- `agy_chapters_routed`: `{"seed": int, "extreme_length": int, "chunk_escalated": int, "chapter_escalated": int}`
- `glossary_windows_mined`: `{"windows": int, "candidates_sent": int, "terms_accepted": int, "candidates_rejected": int, "warnings": int}`
- `local_avg_decode_tok_per_s`, `local_avg_wall_seconds`, `local_total_completion_tokens`

Chi tiết tuyến xử lý từng chương/chunk (single/chunk count, repair, chunk-escalation, chapter-escalation, adherence warnings, thời gian, token) được ghi nối tiếp vào **`reports/runs/<run_id>/hybrid-chapters.jsonl`**. Mỗi lượt gọi `llama-server` (`translate`, `chunk`, `local_repair`, `local_glossary`) đều ghi vào `invocations` với `backend: "llama_server"` và cập nhật `AttemptJournal`.

### 7.2. Xử lý ngoại lệ & bảo vệ tài nguyên / quota
1. **Hành vi khi `agy` chạm quota floor 5h ở chế độ hybrid:**
   - Tiếp tục dịch local các chương **đã khai thác glossary xong**.
   - **Chỉ** ngủ chờ (`sleep`) / giải phóng VRAM khi cần gọi `agy` (đến cửa sổ mining tiếp theo hoặc cần escalate chunk/chương lên `agy`).
   - Khi phải ngủ chờ 5h hoặc pause tuần (`exit code 2`), thoát context `LlamaServerManager` ngay để tắt tiến trình do orchestrator spawn và trả sạch VRAM/RAM; tự khởi chạy lại khi tiếp tục pha dịch. Weekly floor giữ nguyên hành vi pause.
2. **Circuit breaker chống âm thầm đốt quota `agy`:** Nếu `llama-server` crash hoặc timeout giữa chừng (khi `owned_process=True`), tự `restart()` và thử lại đúng chunk đó tối đa **1 lần**. Nếu có **`3` lần crash/lỗi kết nối server liên tiếp** (`max_consecutive_local_crashes = 3`), tạm dừng run sạch với **`status="paused"`, `exit code 2`, `error_code="llama_server_repeated_crash"`** — tuyệt đối **không** tự chuyển engine sang `agy` để tránh đốt quota ngầm.
3. **Cách ly tuyệt đối chế độ thuần `agy`:** Khi `--engine agy` (mặc định), không import hay khởi tạo `LlamaServerManager`, không yêu cầu `llama-server.exe` hoặc model GGUF trên máy.

### 7.3. Kế hoạch kiểm thử & nghiệm thu
1. **Unit & Integration Tests hoàn toàn offline:**
   - `tests/test_llama_server_runner.py`: loopback guard (`127.0.0.1|localhost|::1`, `trust_env=False`, chặn URL ngoài), Attach-or-Spawn + đầy đủ cờ (`--n-cpu-moe`, `--spec-type draft-mtp`, `--load-mode none`, `--reasoning off`), phát hiện crash sớm, dọn tiến trình khi thoát, `translate_text` (`is_continuation`), `repair_lines` JSON patch, `extract_glossary_local` (trên candidate đã tiền lọc).
   - `tests/test_hybrid_orchestrator.py`:
     - Công tắc `--engine <agy|hybrid>` + CLI validation + `RunPolicy` qua `--resume`.
     - **Chuyển đổi 2 chiều khi Pause/Resume:** `agy` paused → `--resume --engine hybrid` (gồm cả trường hợp `--hybrid-glossary-mode local|off` khi quota `agy` đang chạm ngưỡng) và `hybrid` paused → `--resume --engine agy`; xác nhận `engine_switches`, tính nguyên tử cấp chương, và tính liên tục `state.yaml` / `prev_tail` / `glossary.yaml`.
     - **Chunker (`split_chapter_into_semantic_chunks`):** cắt tại ranh giới đoạn, không cắt khi đang mở ngoặc thoại `“ ”`, chia cân bằng `N = ceil(len/4000)`, gọt header lặp, cô lập `prev_tail` & glossary từng chunk.
     - **Glossary Adherence Gate:** phát hiện thiếu target/alias (giữ dấu, không phân biệt hoa thường), bỏ qua term 1 ký tự và category `other`, ngưỡng `<= 2` sau repair (QA warning) vs `> 2` (escalate chunk).
     - **Candidate Pre-filter (`jieba` + regex hậu tố + stop-list):** lọc đúng `nr`/`ns`/`nz`/`nt` + hậu tố, trừ glossary & `glossary-rejected-candidates.yaml`, tần suất `>= 2` hoặc có hậu tố, kèm snippet `±40` ký tự (`<= 3` snippet/candidate), chia lô `<= 150` candidate/turn.
     - **Thang xử lý lỗi (failure ladder):** local dịch → 1 lượt local surgical repair (khi `length_ratio_ok` và `<= 15` dòng lỗi) → `agy` (`hydrogen`) dịch lại riêng chunk → `agy` dịch lại cả chương theo retry ladder (`escalation_model` → `fallback_model`).
     - **Circuit breaker:** crash/timeout restart + retry chunk `1` lần; `3` crash liên tiếp → `paused` (`exit code 2`, `llama_server_repeated_crash`), không tự chuyển sang `agy`.
     - **Quota floor 5h ở chế độ hybrid:** vẫn dịch local hết các chương đã mining xong; chỉ sleep/pause và trả VRAM khi cần gọi `agy`.
     - **Pre-Window Glossary Mining:** `glossary-windows.json` chống lặp khi resume, merge lỗi YAML không chặn dịch, bất biến term cũ, lưu rejected candidates, mode `local`/`off`.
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
3. **Nghiệm thu thực tế sau khi cài SSD & triển khai:** Chạy thử `--engine hybrid` trên **shadow workspace bản sao trong `.tmp/`** (tuyệt đối không ghi vào `books/*`), gồm **`Ch.84–85`** (`9,031` & `9,210` CJK) **và `Ch.1075–1084`** (lát cắt chương siêu dài). Tiêu chí đạt:
   - `0` lỗi QA cứng.
   - Tỉ lệ chunk phải escalate lên `agy` **`<= 20%`**.
   - Điểm Blind Judge kém `agy` không quá **`1.0` điểm**.

### 7.4. Phạm vi không bao gồm (Non-Goals)
- Không thay đổi định dạng lưu trữ `books/*`, `state.yaml`, `chapters.yaml`, `glossary.yaml`, hay pipeline export EPUB/PDF.
- Không gỡ bỏ hoặc nới lỏng lệnh cấm cloud external LLM API trong `check_external_llm.py`.
- Không tự động tải model hoặc chỉnh sửa `%USERPROFILE%\.cache\lm-studio\settings.json`.
- Không tích hợp engine `ExLlamaV3` / `TabbyAPI` trong phiên bản `v2.11`.
- Không hỗ trợ checkpoint mức chunk (chương là đơn vị nguyên tử khi pause/resume/đổi engine).
- Không chạy audit định kỳ bằng `agy` cho chương dịch local.
- Không sửa hoặc ghi đè thuật ngữ glossary cũ thông qua bước Pre-Window Glossary Mining.
