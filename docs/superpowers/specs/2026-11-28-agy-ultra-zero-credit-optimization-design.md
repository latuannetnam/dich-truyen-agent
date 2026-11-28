# Thiết Kế Chi Tiết: Tối Ưu Hóa Agy Runner, Quản Trị Quota Gói Ultra (Zero-Credit) & Tinh Gọn Pipeline Dịch Thuật (Architecture v2.8)

- **Ngày tạo:** 2026-11-28
- **Trạng thái:** Đã duyệt chính thức (Approved); sẵn sàng triển khai
- **Phiên bản kiến trúc:** v2.8
- **Phiên bản gói phần mềm mục tiêu:** `dich-truyen-agent 2.8.0` (đồng bộ với Architecture v2.8 & ADR-0009)
- **Kế thừa từ:**
  - [2026-09-25-orchestrator-langgraph-design.md](2026-09-25-orchestrator-langgraph-design.md)
  - [2026-09-26-unified-orchestrator-cli-design.md](2026-09-26-unified-orchestrator-cli-design.md)
  - [2026-09-27-orchestrator-phase-model-selection-design.md](2026-09-27-orchestrator-phase-model-selection-design.md)

---

## 1. Bối Cảnh, Động Lực Thực Nghiệm & Các Bất Biến Cốt Lõi

### 1.1. Mốc Ngừng Hỗ Trợ Model (2026-11-30) & Ràng Buộc Gói Google AI Ultra
1. **Sunset dòng Gemini 3.8 Flash & Argon (2026-11-30):** Theo tài liệu chính thức của Google Antigravity, các model `gemini-3.8-flash-*`, `gemini-4-argon-*`, `claude-*-4-6`, và `gpt-oss-120b` sẽ bị gỡ khỏi danh sách model của Antigravity vào ngày 30/11/2026. Do `BookOrchestrator` thực hiện preflight cứng danh sách model qua `agy models` (trả mã thoát `3` / `blocked` nếu không tồn tại), các giá trị mặc định đang hardcode trong `OrchestratorConfig.resolve_models` và `.env.example` (`gemini-3.8-flash-high`, `gemini-3.8-flash-medium`) buộc phải chuyển sang hệ **Gemini 4** (`gemini-4-hydrogen-*` và `gemini-4-neon-*`).
2. **Ràng buộc Gói Google AI Ultra:** Quyền lợi quota làm mới theo chu kỳ 5 giờ và theo tuần của gói **Google AI Ultra** chỉ áp dụng khi chạy qua giao diện chính chủ Antigravity (`agy` CLI / App / IDE) đã đăng nhập bằng tài khoản Google cá nhân; gọi trực tiếp Gemini API Key (`GEMINI_API_KEY`) hoặc Vertex AI SDK đều tính phí riêng. Vì vậy, **`agy` CLI tiếp tục là runtime thực thi duy nhất** của orchestrator.

### 1.2. Chẩn Đoán Nguyên Nhân Gốc Rễ Từ Telemetry `books/` (12 Bộ Truyện)
Phân tích logs thực thi (`reports/harness/*_stdout.log`), `transcript.jsonl`, báo cáo QA và metadata của 12 bộ sách trong `books/` cho thấy 6 nút thắt lớn:
1. **Worker tự dò mã nguồn 32–82 bước mỗi chương:** Trên `agy 1.5.18` (Windows), `agy agents` trả về rỗng và cờ `--agent ag_translator` không nạp nội dung `.agent/agents/ag_translator.md` vào phiên headless `-p`. Do `translate_node` chỉ truyền danh sách đường dẫn mà không nhúng hướng dẫn từ `translator.md`, kết hợp cấu hình máy người dùng đang bật `toolPermission: "always-proceed"`, mỗi worker chạy như một coding agent tổng quát, tự gọi 15–35 lệnh `run_command`/`view_file` đọc `src/dich_truyen_agent/qa.py`, `workspace.py`, chạy `git grep` để tự suy luận format xuất file. Kết quả: một chương ~2.300 chữ Hán tiêu tốn `274K–664K` uncached input tokens, `909K–2.66M` cache read tokens, `23K–38K` output tokens và `160–359` giây. Tương tự ở pha `metadata_translation`, agent mất tới `204s` và `334K` tokens do phải tự tìm `book.yaml`.
2. **Phình to ngữ cảnh `O(N²)` ở truyện dài:** Trên các bộ 1.378–2.112 chương (`shu-shi-shou-ce`, `gou-zai-chu-sheng-mo-men-dang-ren-cai`, `mo-ri-zhang-lang`), `glossary.yaml` đạt `515–847 KB` (`2.556–4.836` thuật ngữ). Dù Python đã lọc sẵn `glossary_context_path` (`< 2 KB`), `translator.md` vẫn bắt worker đọc cả `glossary.yaml` toàn cục, đọc trọn `prev_translation_path` (`~14 KB`), và gọi thêm Step 9 đọc lại `staged_txt` vừa ghi.
3. **Lãng phí `thinking_tokens`:** `thinking_tokens` chiếm `61%–80%` tổng output tokens (với giá tính vào quota gấp 5 lần input tokens).
4. **Ngưỡng QA sai hệ quy chiếu & Xung đột Glossary giả làm tê liệt `-y` (`--auto-approve`):**
   - `qa.py` đang gắn `warning:length` khi `vi_chars / raw_chars > 2.0`, trong khi tỷ lệ giãn nở chuẩn từ tiếng Trung sang tiếng Việt là `3.4x–4.3x` (trung bình `~3.87x`), khiến 100% chương đạt chuẩn vẫn bị warning và buộc dừng ở QA gate.
   - `glossary.py` so sánh chuỗi tuyệt đối phân biệt hoa/thường (`==`), sinh ra `1.517` xung đột ở `gou-zai...` và `1.224` xung đột ở `shu-shi-shou-ce` (như `Thính U Tổ sư` vs `Thính U tổ sư`), trực tiếp chặn `promote_chapter_translation()`.
   - Sót chữ Hán chỉ được phát hiện ở QA cuối sách (`46.981` findings ở `gou-zai...`) thay vì chặn ngay khi verify từng chương.
5. **Lỗi ngầm ở Hooks & CLI Summary:**
   - `.agents/hooks.json` dùng schema top-level của Claude Code thay vì bọc dưới `<hook-name>` theo chuẩn `agy`; `.agents/hooks/check_external_llm.py` đọc `tool_call.get("arguments")` thay vì `tool_call.get("args")`.
   - `cli.py` trong `_print_paused_approval_summary` import sai `dich_truyen_agent.qa.models.QAReport` (không tồn tại) và truy cập thuộc tính sai.
6. **Phình dung lượng lưu trữ:** Ghi full copy `glossary-snapshots/chapter-NNNN.yaml` cho mọi chương có proposal tiêu tốn `385–487 MB` mỗi bộ truyện dài.

### 1.3. Các Bất Biến Bảo Toàn (Preserved Invariants)
- **Deterministic Domain Authority:** Code Python tại `src/dich_truyen_agent/` giữ toàn quyền sở hữu `book.yaml`, `chapters.yaml`, `state.yaml`, `glossary.yaml`, `evidence_hashes` SHA-256, `PromotionJournal`, `WorkspaceLock` ngoài thư mục sách, QA gate và export.
- **Sequential Continuity:** Chương `N` bắt buộc chỉ được dịch sau khi chương `N-1` đã promote thành công và khớp hash trong `state.yaml`.
- **Zero External LLM API:** Tuyệt đối không gọi API LLM ngoài (OpenAI, Anthropic, Gemini API Key trực tiếp, OpenRouter, DeepSeek).
- **Forward-Only Storage Rule:** Tuyệt đối **không** thêm lệnh dọn dẹp hay cơ chế chỉnh sửa, nén hoặc xóa dữ liệu lịch sử của 12 bộ sách hiện có trong `books/`. Toàn bộ tối ưu lưu trữ chỉ áp dụng cho các lượt chạy và promote mới kể từ bản nâng cấp này.

### 1.4. Đồng Bộ Phiên Bản `dich-truyen-agent 2.8.0`
Nâng cấp phiên bản gói phần mềm để phản ánh đồng nhất kiến trúc v2.8 trên toàn hệ thống:
- `pyproject.toml`: `version = "2.8.0"` (kèm cập nhật `uv.lock`).
- `src/dich_truyen_agent/__init__.py`: `__version__ = "2.8.0"`.
- `src/dich_truyen_agent/models.py`: `CrawlSettings.user_agent = f"dich-truyen-agent/{__version__}"` (`"dich-truyen-agent/2.8.0"`).
- `ARCHITECTURE.md`: cập nhật **Translation Orchestration Architecture v2.8** và bổ sung **ADR-0009**.

---

## 2. Quản Trị Quota Gói Ultra Tuyệt Đối Không Phát Sinh Credit (`UltraQuotaGuard`)

Module mới: `src/dich_truyen_agent/orchestrator/quota.py`.

### 2.1. Lớp 1 — Khóa Cứng Chi Tiêu Credit Cấp Phiên (`useG1Credits: false`)
- Mọi tiến trình `agy` do `AgyRunner` hoặc `AgyStreamSession` khởi chạy đều truyền cờ `--settings <inline_json>` có chứa `"useG1Credits": false`.
- Thiết lập này chỉ có hiệu lực cho phiên `agy` hiện tại, không ghi vào `~/.gemini/antigravity-cli/settings.json` của người dùng. Ngay cả khi quota cơ sở tụt về `0%` giữa chừng một lượt dịch, `agy` bị cấm tuyệt đối trừ tiền vào ví AI Credits trả thêm.

### 2.2. Lớp 2 — Thăm Dò Quota 0-Token (`agy -p "/usage" --output-format json`)
Trước mỗi batch dịch, trước `metadata_node` và trước `profile_repair_node`, `UltraQuotaGuard` chạy lệnh:

```text
agy -p "/usage" --output-format json
```

- **Bất biến lệnh thăm dò:** **Không bao giờ** truyền `--disable-slash-commands` cho lệnh `/usage`. `/usage` là slash command cục bộ của `agy` CLI trả kết quả trong `0s` với `usage.total_tokens == 0`; nếu gắn `--disable-slash-commands`, chuỗi `"/usage"` sẽ bị gửi lên LLM như một prompt thông thường.
- **Cấu trúc phân tích dữ liệu:** Đọc `command.data.groups`, tìm nhóm có `name == "Gemini Models"` và trích xuất 2 bucket theo `id`:
  - `gemini-5h` (`window == "5h"`): `remaining_fraction` (`float`, `[0.0, 1.0]`), `reset_time` (ISO-8601 UTC timestamp).
  - `gemini-weekly` (`window == "weekly"`): `remaining_fraction` (`float`, `[0.0, 1.0]`), `reset_time` (ISO-8601 UTC timestamp).
- **Schema nội bộ (`QuotaBucketStatus`, `QuotaSnapshot`, `QuotaDecision`):**
  - `QuotaSnapshot` lưu `captured_at`, `five_hour: QuotaBucketStatus | None`, `weekly: QuotaBucketStatus | None`, và `raw_available: bool`.
  - **Suy giảm an toàn (Graceful Degradation):** Nếu payload không chứa `command.data.groups` (ví dụ `MockRunner` trong test hoặc tài khoản không xuất bucket chi tiết), ghi cảnh báo vào `ActivityTracer` và trả về `QuotaDecision(action="proceed")` — Lớp 1 (`"useG1Credits": false`) vẫn đảm bảo không phát sinh credit.

### 2.3. Cấu Hình Ngưỡng Dự Phòng & Độ Ưu Tiên
Thêm 3 tùy chọn cấu hình vào `OrchestratorConfig` và khóa vào `RunPolicy` khi `--resume` (cùng độ ưu tiên: CLI flag $\rightarrow$ OS env $\rightarrow$ `.env` $\rightarrow$ mặc định):

| Tham số | Trường `OrchestratorConfig` | Biến `.env` / OS Env | Cờ CLI | Mặc định | Ràng buộc |
| --- | --- | --- | --- | --- | --- |
| Sàn quota 5 giờ | `quota_floor_5h` | `DICH_TRUYEN_QUOTA_FLOOR_5H` | `--quota-floor-5h <float>` | `0.10` | `0.0 <= v < 1.0` |
| Sàn quota Tuần | `quota_floor_weekly` | `DICH_TRUYEN_QUOTA_FLOOR_WEEKLY` | `--quota-floor-weekly <float>` | `0.10` | `0.0 <= v < 1.0` |
| Tự ngủ chờ reset 5h | `quota_auto_wait_5h` | `DICH_TRUYEN_QUOTA_AUTO_WAIT_5H` | `--no-quota-wait` (đặt `False`) | `True` | `bool` |

### 2.4. Chính Sách Định Tuyến & Ngủ Chờ Ngoài Đồ Thị (`BookOrchestrator` Outer Loop)
Để bảo đảm an toàn tuyệt đối cho kết nối `checkpoint.sqlite` trên Windows (tránh giữ file handle SQLite suốt 4–5 giờ trong lúc ngủ), **các node LangGraph tuyệt đối không ngủ (`time.sleep`) bên trong `graph.invoke(...)`**:

1. **Chạm sàn Tuần (`weekly.remaining_fraction <= quota_floor_weekly`):**
   - Node (`metadata_node`, `profile_repair_node`, hoặc `translate_node`) dừng ngay trước khi mở phiên `agy`, trả về `{"status": "paused", "error_code": "quota_weekly_floor", "error_message": ..., "quota_reset_at": weekly.reset_time}` và đi tới `END`.
   - `GraphRunner.run()` kết thúc, `BookOrchestrator` đóng `conn.close()` của SQLite, cập nhật `manifest.json` sang `"paused"`, nhả `WorkspaceLock`, và trả `RunOutcome(status="paused", error_code="quota_weekly_floor", exit_code=2, next_command="orchestrate --workspace <ws> --resume")`.
2. **Chạm sàn 5 Giờ (`five_hour.remaining_fraction <= quota_floor_5h`, trong khi tuần vẫn trên sàn):**
   - Nếu `quota_auto_wait_5h == False`: Tương tự trên, node thoát ra `END` với `status="paused"`, `error_code="quota_5h_floor"`, `exit_code=2`.
   - Nếu `quota_auto_wait_5h == True`:
     1. Node trả về `{"status": "quota_wait_5h", "error_code": "quota_5h_floor", "quota_reset_at": five_hour.reset_time}` và đi tới `END`.
     2. `GraphRunner.run()` lưu xong checkpoint (`durability="sync"`), đóng `conn.close()`, ghi `QuotaWaitEvent` vào `ActivityTracer`, và **nhả `WorkspaceLock` trước khi ngủ**.
     3. Vòng lặp ngoài trong `BookOrchestrator` tính `wait_seconds = max(30, min(18_600, int((reset_time - now).total_seconds()) + 30))` (cộng đệm 30 giây, tối đa 5 giờ 10 phút), ngủ theo nhịp `1–5` giây kiểm tra `SIGINT` / `cancel_event`. Nếu bị ngắt giữa chừng, giữ `manifest.json` ở `"paused"` và thoát sạch với `exit_code=2`.
     4. Khi hết giờ ngủ, `BookOrchestrator` **gọi lại chính luồng `self.resume(workspace_root)`** để tái chiếm `WorkspaceLock` (nếu bị tiến trình khác chiếm khóa thì trả `blocked` / `workspace_locked`), kiểm tra lại workspace, mở lại `checkpoint.sqlite`, đo lại `/usage` và tiếp tục chạy.
     5. Giới hạn tối đa `2` chu kỳ ngủ liên tiếp cho cùng một điểm chờ nếu server reset trễ; quá `2` lần vẫn `<= quota_floor_5h` thì dừng sạch về `paused` (`error_code="quota_5h_floor"`, `exit_code=2`).

### 2.5. Hợp Đồng LangGraph `1.2.12` (Persistence, 3-Branch Resume & Escape Hatch)
Kiểm chứng thực nghiệm trên môi trường dự án (`langgraph 1.2.12`, `langgraph-checkpoint 4.2.0`, `langgraph-checkpoint-sqlite 3.1.1`) xác định các quy tắc bắt buộc sau:
1. **3 Nhánh `GraphRunner.run()` khi khôi phục từ `checkpoint.sqlite`:**
   - **Nhánh 1 — Có `interrupt()` đang chờ (`is_paused == True`):** Gọi `graph.invoke(Command(resume=resume_decision), config=thread_config, durability="sync")`.
   - **Nhánh 2 — Khôi phục sau crash giữa chừng (`not is_paused` và `bool(state_snapshot.next)` khác rỗng):** Gọi `graph.invoke(None, config=thread_config, durability="sync")`.
   - **Nhánh 3 — Tiếp tục sau khi đồ thị thoát sạch tới `END` (`state_snapshot.values` không rỗng và `state_snapshot.next == ()`, ví dụ sau `quota_wait_5h` hoặc `quota_weekly_floor`):** Trên `langgraph 1.2.12`, gọi `graph.invoke(None, ...)` khi `next == ()` là NO-OP không chạy node nào. Do đó bắt buộc gọi:
     ```python
     graph.invoke(
         {
             "status": "running",
             "pending_approval": None,
             "error_code": None,
             "error_message": None,
             "quota_reset_at": None,
         },
         config=thread_config,
         durability="sync",
     )
     ```
     Thao tác này giữ nguyên `thread_id = run_id`, đưa đồ thị đi lại từ `START -> inspect_node`, đối chiếu `state.yaml` + cổng `crawl-approved` và vào thẳng `translate_node` tại chương chờ kế tiếp.
2. **Durability & SQLite Tuning:**
   - Truyền `durability="sync"` trên mọi lệnh `graph.invoke(...)` để đảm bảo checkpoint mỗi batch ghi xuống đĩa đồng bộ trước khi `conn.close()`.
   - Khi mở `checkpoint.sqlite`, cấu hình `PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000;` để tránh lỗi khóa file thoáng qua trên Windows.
   - Truyền `"recursion_limit": max(2000, total_chapters * 2 + 100)` trong `thread_config` để hỗ trợ an toàn sách 3.000+ chương ngay cả khi `--batch-size 1`.
3. **Các tính năng LangGraph 1.2 chủ đích KHÔNG dùng (YAGNI & An toàn):**
   - Không gắn node-level `RetryPolicy` (vòng retry cấp chương cần leo thang model, `AttemptJournal` và `PromotionJournal`).
   - Không dùng `SqliteSaver.prune(strategy="keep_latest")` để tránh rủi ro `DeltaChannel`; giữ nguyên thiết kế 1 DB/run kèm `prune_terminal_runs` sau 30 ngày (các bản cài đặt `langgraph>=1.2.12` và `langgraph-checkpoint-sqlite>=3.1.1` đã vá hoàn toàn `CVE-2025-67644`).
   - Giữ nguyên kiến trúc `add_conditional_edges` 14 node hiện tại, chỉ bổ sung nhánh thoát sạch cho `paused` / `quota_wait_5h`.
4. **Lối thoát hạ sàn Quota khi đang `paused` (Escape Hatch):**
   - `--resume` giữ nguyên bất biến khóa cứng `RunPolicy` (từ chối mọi cờ ghi đè).
   - Nếu người dùng muốn hạ sàn quota (ví dụ từ `0.10` xuống `0.05` để chạy nốt vài chương cuối) trên workspace đang `paused`, chạy tường minh:
     `uv run python main.py orchestrate --workspace books/<slug> --start-at translate --quota-floor-weekly 0.05`
     Khi đó run cũ được đánh dấu `superseded`, một `run_id` mới được tạo và tiếp tục từ đúng chương pending tiếp theo trong `state.yaml`.

---

## 3. Định Tuyến Model Gemini 4 Phân Tầng & Cổng Benchmark Thực Nghiệm

### 3.1. Bộ Tham Số Model Mới & Mặc Định Gemini 4
Thay thế toàn bộ mặc định `gemini-3.8-flash-*` trong `OrchestratorConfig` (`src/dich_truyen_agent/orchestrator/models.py`) và `.env.example` bằng kiến trúc **3 vai trò**:

| Vai trò | Trường `OrchestratorConfig` | Biến `.env` / OS Env | Cờ CLI | Mặc định | Mục đích |
| --- | --- | --- | --- | --- | --- |
| Global / Sửa Profile | `global_model` | `DICH_TRUYEN_GLOBAL_MODEL` | `--agy-model` | `gemini-4-neon-high` | Suy luận DOM/selector phức tạp trong `profile_repair_node` |
| Seed, Metadata & Leo thang | `escalation_model` | `DICH_TRUYEN_SEED_MODEL` | `--agy-escalation-model` | `gemini-4-neon-medium` | Dịch `metadata_translation` (1 lần/sách), dịch 3 chương đầu tạo hạt giống văn phong/glossary & chạy lại mọi lượt retry (`attempt >= 2`) |
| Dịch Hàng loạt | `translation_model` | `DICH_TRUYEN_TRANSLATION_MODEL` | `--agy-translation-model` | `gemini-4-hydrogen-low` | Dịch hàng loạt chương `> seed_chapters` ở `attempt == 1` |
| Số chương Seed | `seed_chapters` | `DICH_TRUYEN_SEED_CHAPTERS` | `--seed-chapters <int>` | `3` | `>= 0`; đặt `0` để tắt tầng seed (dùng cho A/B benchmark thuần) |

- **Ưu tiên phân giải & Tương thích ngược:**
  - `OrchestratorConfig.resolve_models(...) -> tuple[str, str]` giữ nguyên chữ ký trả về `(global_model, translation_model)` với mặc định `("gemini-4-neon-high", "gemini-4-hydrogen-low")`.
  - Bổ sung `resolve_escalation_model(...) -> str` (`"gemini-4-neon-medium"`), `resolve_seed_chapters(...) -> int` (`3`), và `resolve_quota_settings(...) -> tuple[float, float, bool]` (`(0.10, 0.10, True)`), cùng độ ưu tiên: CLI flag $\rightarrow$ OS env $\rightarrow$ `.env` $\rightarrow$ mặc định.
  - Nếu người dùng chỉ định tường minh `--agy-translation-model` mà không chỉ định `--agy-escalation-model`, các chương hàng loạt (`chapter_id > seed_chapters`, `attempt == 1`) dùng model vừa chỉ định, trong khi `escalation_model` vẫn giữ cấu hình (`gemini-4-neon-medium`).

### 3.2. Hàm Định Tuyến Tất Định (`resolve_model_for_phase`)
Mở rộng `resolve_model_for_phase(...)` trong `src/dich_truyen_agent/orchestrator/runners/base.py`:

```python
def resolve_model_for_phase(
    phase: str,
    *,
    global_model: str | None,
    translation_model: str | None,
    escalation_model: str | None = None,
    chapter_id: int | None = None,
    attempt: int = 1,
    seed_chapters: int = 3,
) -> str | None:
    if phase == "profile_repair":
        return global_model
    if phase in ("metadata", "metadata_translation"):
        return (
            escalation_model
            if escalation_model is not None
            else (global_model if global_model is not None else translation_model)
        )
    if phase in ("translate", "chapter_translation"):
        is_retry = attempt >= 2
        is_seed = chapter_id is not None and seed_chapters > 0 and chapter_id <= seed_chapters
        if (is_retry or is_seed) and escalation_model is not None:
            return escalation_model
        return translation_model if translation_model is not None else global_model
    return global_model
```

- **Quy tắc cờ `--effort`:** Các slug của `agy` (như `gemini-4-hydrogen-low`, `gemini-4-neon-medium`) đã mã hóa sẵn mức thinking budget ở hậu tố (`-low`, `-medium`, `-high`, `-xhigh`). Chỉ truyền `--effort` khi người dùng chọn slug không có hậu tố mức độ để tránh xung đột cờ trên `agy` CLI.

### 3.3. Model Preflight Validation
Trước khi khởi chạy pha có sử dụng agent (`start_at not in ("qa", "export")`), `BookOrchestrator` kiểm tra danh sách model cần thiết đối với `agy models`:
- Kiểm tra `global_model` và `translation_model`.
- Kiểm tra `escalation_model` (dùng cho `metadata_translation`, seed chapters, hoặc retries).
- Bất kỳ slug nào không có trong danh sách trả về của `agy models` sẽ chặn ngay trước khi mở run (`exit_code=3`, `error_code="invalid_model"`).

### 3.4. Cổng Kiểm Chứng Thực Nghiệm 3 Chương (`Benchmark Gate`)
Mặc định mục tiêu cho dịch hàng loạt là `gemini-4-hydrogen-low` (tiết kiệm ~35%–45% quota so với `hydrogen-medium`). Ngay sau khi hoàn tất triển khai `AgyStreamSession`, bắt buộc chạy bài kiểm chứng trên 3 chương đầu của *Tiên Phủ Trường Sinh* qua `tools/clone_book_benchmark.py` với `--seed-chapters 0` so sánh trực tiếp `gemini-4-hydrogen-low` vs `gemini-4-hydrogen-medium` bằng `tools/benchmark_metrics.py`:
- Nếu `hydrogen-low` đạt tương đương về độ sạch chữ Hán (`0`), tỷ lệ thuật ngữ khớp ($\ge 85\%$), và chất lượng xưng hô/văn phong trên 3 chương, giữ nguyên mặc định `gemini-4-hydrogen-low`.
- Nếu `hydrogen-low` bộc lộ lỗi xưng hô hội thoại hoặc sót thuật ngữ đáng kể so với `hydrogen-medium`, đổi hằng số mặc định `DICH_TRUYEN_TRANSLATION_MODEL` sang `gemini-4-hydrogen-medium` trước khi đóng đợt phát hành.

---

## 4. Phiên Ấm `AgyStreamSession` (`stream-json`), Khóa Quyền `--settings` & Đồng Bộ `.agents/`

### 4.1. Kiến Trúc `AgyStreamSession` & Giao Tiếp `AgyRunner`
- **Tệp mới:** `src/dich_truyen_agent/orchestrator/runners/agy_stream.py` cài đặt lớp `AgyStreamSession`.
- **Cập nhật:** `src/dich_truyen_agent/orchestrator/runners/agy.py` mở rộng `AgyRunner`:
  - Giữ `run_phase(...)` cho các tác vụ đơn lẻ (`metadata_translation`, `profile_repair`, hoặc fallback). `run_phase` dùng `--print`, `--output-format json`, `--mode accept-edits`, `--disable-slash-commands`, và `--settings <json>`.
  - Thêm phương thức `open_translation_session(*, workspace, model, settings_json, timeout_seconds, on_event) -> AgyStreamSession` mở tiến trình con dài hạn cho một micro-batch dịch chương:
    ```text
    agy --model <slug> --mode accept-edits --disable-slash-commands --settings <json> --input-format stream-json --output-format stream-json
    ```
  - **Chính sách `--json-schema`:** `AgyStreamSession` (`stream-json`) **không** truyền `--json-schema` (vì `agy` chỉ áp `--json-schema` lên kết quả cuối cùng khi kết thúc phiên, không áp theo từng turn). Việc xác thực từng chương dựa trên `result.status == "SUCCESS"` kết hợp kiểm tra tất định file `staged_txt`/`staged_yaml` trên đĩa. Với `run_phase` đơn lẻ (`metadata_translation`, `profile_repair`), file `book.yaml` / `profile_candidate_*.yaml` trên đĩa vẫn là nguồn sự thật duy nhất (không ép `--json-schema` nếu làm cản trở tool-calling ghi file).
  - Tất cả tiến trình con đều chạy với `cwd = project_root` (`find_project_root(workspace_root)`), `shell=False`, `PYTHONUTF8=1`, gắn `WindowsJobObject` (hoặc process group trên POSIX).
  - **Tương thích `MockRunner`:** `translate_node` kiểm tra `hasattr(runner, "open_translation_session")`; nếu là `MockRunner` (hoặc runner không hỗ trợ streaming), vẫn dùng `runner.run_phase(...)` như hiện tại để bảo toàn toàn bộ bộ test mock hiện có.

### 4.2. Chu Trình Phiên Ấm Micro-Batch & Nhúng Chỉ Dẫn Trực Tiếp Cho Cả 3 Pha Agent
```mermaid
sequenceDiagram
    participant Graph as translate_node (Python)
    participant Quota as UltraQuotaGuard
    participant Agy as AgyStreamSession (stdin/stdout NDJSON)
    participant Verify as verify_staged_chapter & promote

    Graph->>Quota: check_before_batch() [agy -p "/usage"]
    alt Weekly <= floor hoặc 5h <= floor
        Quota-->>Graph: Trả status="paused" hoặc "quota_wait_5h" -> END (đóng SQLite & nhả lock ngoài Graph)
    else Quota OK
        loop Tối đa batch_size (5) chương mỗi batch
            Graph->>Graph: next_translation_work_item() -> chapter_id, model
            alt Chưa có session hoặc model đổi (VD: Ch.3 Neon -> Ch.4 Hydrogen) hoặc attempt >= 2
                Graph->>Agy: close() phiên cũ (nếu có) & open_translation_session(model)
                Graph->>Agy: Gửi Turn 1 (Nhúng translator.md + style_path + paths Ch.N)
            else Cùng model & attempt == 1 trong batch hiện tại
                Graph->>Agy: Gửi Turn K (chỉ paths Ch.N — ăn Prefix Cache ~95%)
            end
            Agy-->>Graph: NDJSON step_update... -> event "result" (usage delta)
            Graph->>Verify: verify_staged_chapter() + promote_chapter_translation()
            alt Pass
                Verify-->>Graph: OK (đã ghi translations/ & state.yaml)
            else Fail (sót chữ Hán / YAML lỗi / alias cấm)
                Graph->>Agy: close() phiên hiện tại
                Note over Graph: Lượt tiếp theo (attempt+1) sẽ leo thang sang Neon
            end
        end
        Graph->>Agy: close() khi hết batch -> ghi SQLite checkpoint (durability="sync")
    end
```

- **Nhúng chỉ dẫn trực tiếp cho cả 3 pha (chấm dứt hoàn toàn việc mò repo):**
  1. `translate_node`: Turn 1 của `AgyStreamSession` (và mỗi lượt `run_phase` fallback) nhúng thẳng nội dung `.harness/source/agents/translator.md`.
  2. `metadata_node`: nhúng thẳng nội dung `.harness/source/agents/metadata-translator.md` vào prompt.
  3. `profile_repair_node`: nhúng thẳng cấu trúc schema YAML của `CrawlProfile` (`domain`, `index`, `chapter`, `encoding`, `validation`, `browser`) vào prompt.
- **Quy tắc ngắt phiên bắt buộc (Clean Session Boundary):**
  1. Đạt đủ `batch_size` (mặc định `5`) chương trong batch.
  2. Model phân giải cho chương kế tiếp khác model của phiên đang mở (ví dụ từ Chương 3 `gemini-4-neon-medium` chuyển sang Chương 4 `gemini-4-hydrogen-low`).
  3. Bất kỳ lượt nào trả lỗi `status != "SUCCESS"`, hết timeout, lỗi đường ống `stdout`, hoặc fail `verify_staged_chapter` / `promote_chapter_translation`.
  4. Lượt retry (`attempt >= 2`) luôn chạy trong phiên mới sạch sẽ với model leo thang và kèm `validation_feedback` (`last_err`) trong prompt.

### 4.3. Khóa Quyền Cấp Phiên Qua `--settings` (Thay Thế `--dangerously-skip-permissions`)
Thay vì dựa vào cờ `--dangerously-skip-permissions` (vốn bị tắt mặc định khiến `agy` treo chờ xác nhận ở chế độ headless), mỗi lệnh gọi `agy` tự động sinh chuỗi JSON cô lập truyền qua `--settings`:

| Pha | Quyền `allow` (đường dẫn POSIX chuẩn hóa) | Quyền `deny` | Cấu hình chung |
| --- | --- | --- | --- |
| `chapter_translation` | `read_file(books/<slug>/)`, `write_file(books/<slug>/reports/runs/<run_id>/staging/)` | `command(*)`, `mcp(*)`, `read_url(*)`, `execute_url(*)`, `write_file(books/<slug>/translations/)`, `write_file(books/<slug>/book.yaml)`, `write_file(books/<slug>/chapters.yaml)`, `write_file(books/<slug>/state.yaml)`, `write_file(books/<slug>/glossary.yaml)` | `"useG1Credits": false`, `"agentMode": "accept-edits"`, `"toolPermission": "request-review"`, `"allowNonWorkspaceAccess": false` |
| `metadata_translation` | `read_file(books/<slug>/)`, `write_file(books/<slug>/book.yaml)` | `command(*)`, `mcp(*)`, `read_url(*)`, `execute_url(*)`, `write_file(books/<slug>/chapters.yaml)`, `write_file(books/<slug>/state.yaml)` | Như trên |
| `profile_repair` | `read_file(books/<slug>/)`, `read_file(templates/crawl_profiles/)`, `read_url(*)`, `write_file(books/<slug>/reports/runs/<run_id>/)` | `command(*)`, `mcp(*)`, `execute_url(*)` | Như trên |

- Trên Windows, `permissions` của `agy` tự động bỏ ký tự ổ đĩa (`D:`) và chuyển `\` sang `/`, nên việc dùng đường dẫn tương đối tính từ `project_root` (ví dụ `books/tien-phu-truong-sinh/reports/runs/.../staging/`) đảm bảo khớp quy tắc đánh giá quyền trên mọi hệ điều hành.
- Với `--settings` đã khóa `command(*)`, worker **không thể** chạy `run_command` hay `git grep` như trước đây. Cờ `--allow-harness-permission-bypass` vẫn được giữ lại cho tương thích ngược CLI (nếu bật sẽ nối thêm `--dangerously-skip-permissions`, nhưng mặc định luôn là `False`).

### 4.4. Chuẩn Hóa Thư Mục `.agents/` & Sửa Hooks Antigravity
1. **Hợp nhất thư mục sinh ra trong `tools/sync_harness_adapters.py`:**
   - Chuyển đích sinh của harness `ag` từ `.agent/` sang chuẩn chính thức `.agents/`:
     - Skills: `.agents/skills/ag-<skill>/SKILL.md`
     - Agents: `.agents/agents/ag_<agent>.md`
   - Đưa toàn bộ đường dẫn `.agent/skills/ag-*`, `.agent/agents/ag_*.md` và thư mục `.agent/` cũ vào `OBSOLETE_GENERATED_PATHS` để tự động dọn sạch khi chạy `sync_harness_adapters.py` (và được `sync_harness_adapters.py --check` kiểm tra).
   - Cập nhật các bài test `tests/test_harness_adapter_discovery.py`, `tests/test_main_guides_generated.py`, `tests/test_ag_md_references.py`, `tests/test_hooks.py` theo đường dẫn `.agents/`.
2. **Sửa Frontmatter Agent `ag_*`:**
   ```yaml
   ---
   name: ag_translator
   description: Generated translator agent for ag.
   tools:
     - view_file
     - write_to_file
   subagent: true
   mainAgent: true
   model: inherit
   commandExecutionPolicy: off
   ---
   ```
3. **Sửa `.agents/hooks.json` & `.agents/hooks/check_external_llm.py`:**
   - Bọc cấu hình hook dưới tên định danh theo đúng spec của Antigravity (`hooks.md`):
     ```json
     {
       "external-llm-guardrail": {
         "PreToolUse": [
           {
             "matcher": "run_command",
             "hooks": [
               {
                 "type": "command",
                 "command": "python ./hooks/check_external_llm.py"
               }
             ]
           }
         ]
       }
     }
     ```
     *(Lưu ý: `agy` đặt `cwd` của hook process tại thư mục chứa `hooks.json` là `.agents/`, nên `./hooks/check_external_llm.py` chạy chính xác dù `agy` được gọi từ thư mục con).*
   - Sửa `.agents/hooks/check_external_llm.py` (được quản lý qua `sync_harness_adapters.py`) để đọc `arguments = tool_call.get("args") or tool_call.get("arguments") or {}`, đọc `cwd = payload.get("cwd") or arguments.get("Cwd", "")`, và bổ sung `"google.genai"` vào `BANNED_IMPORTS`.

---

## 5. Chế Độ Tinh Gọn Ngữ Cảnh ("Lean Context Diet")

### 5.1. Loại Bỏ `glossary_path` Toàn Cục Khỏi Prompt Dịch Chương
- Trong `translate_node` (`graph.py`) và `.harness/source/agents/translator.md`, **chỉ truyền và đọc `glossary_context_path`** (`staging/chuong-NNNN-glossary-context.yaml`, chứa duy nhất các thuật ngữ có mặt trong bản raw của chương hiện tại + `rejected_aliases`, dung lượng `< 2 KB`).
- Tuyệt đối không truyền `glossary_path` (`glossary.yaml` nặng `500–850 KB`) cho worker dịch chương.
- `next_translation_work_item().data` vẫn giữ khóa `"glossary_path"` và `"prev_translation_path"` để bảo đảm tương thích ngược cho các lệnh CLI/test độc lập, đồng thời bổ sung khóa `"prev_tail_path"`.

### 5.2. Trích Đoạn Nối Mạch Giới Hạn `prev_tail_path`
Cập nhật `prepare_translation_context()` trong `src/dich_truyen_agent/workspace.py`:
- Với `chapter_id == 1`: `prev_tail_path = None`.
- Với `chapter_id > 1`:
  1. Kiểm tra tồn tại file và SHA-256 của chương `N-1` trong `state.yaml` như hiện hành (không fallback null).
  2. Trích:
     - Dòng 1 của chương `N-1` (`# Chương N-1...`)
     - Dòng trống
     - Các dòng hoàn chỉnh tính từ cuối tệp ngược lên sao cho phần đuôi không vượt quá **`1.800` ký tự** (nếu dòng cuối đơn lẻ dài hơn 1.800 ký tự thì lấy trọn dòng cuối để không cắt ngang giữa từ).
  3. Ghi nguyên tử ra `staging/chuong-{chapter_id:04d}-prev-tail.txt` và trả về đường dẫn tuyệt đối trong `"prev_tail_path"`.

### 5.3. Quy Trình Thực Thi Đúng 2 Lượt Của Worker (`translator.md`)
Cập nhật `.harness/source/agents/translator.md`:
1. **Lượt 1 (Đọc song song):** Gọi `view_file` **đồng thời** tất cả file được cấp (`style_path` ở Turn 1 của phiên, `raw_path`, `glossary_context_path`, và `prev_tail_path` nếu khác `null`). Với Turn 2..K trong cùng phiên ấm, worker đã có `style_path` trong ngữ cảnh phiên nên chỉ đọc 3 file của chương mới.
2. **Lượt 2 (Dịch, Tự kiểm nội bộ, Ghi & Kết thúc):**
   - Áp dụng đầy đủ 2 lớp chất lượng (**Register** từ `style.yaml` + **Universal Craft**: Emotional fidelity, Prose rhythm, Natural dialogue voice, Show don't report) và quy tắc nhất quán đại từ từ `prev_tail_path` + `glossary_context_path`.
   - Chuẩn hóa tiêu đề dòng 1 thành `# Chương <chapter_id>: <Tiêu đề Hán-Việt>` với đầy đủ dấu tiếng Việt.
   - Tự kiểm nội bộ (trong đầu, **không** gọi tool đọc lại) để đảm bảo không sót chữ Hán, không rò từ tiếng Anh, đủ dấu tiếng Việt, không dùng `rejected_aliases`.
   - Gọi `write_to_file` ghi `staged_txt` (và chỉ ghi `staged_yaml` nếu có thuật ngữ mới chưa có trong `glossary_context_path`), sau đó trả về ngay JSON theo schema (`status`, `chapter_id`, `title_vi`, `character_count`, `proposals_count`).
3. **Bỏ hoàn toàn Bước 9 cũ (`Re-read staged_txt`):** Loại bỏ 1 lượt gọi model + tool thừa thãi trên mỗi chương.

---

## 6. Shift-Left QA, Chuẩn Hóa Glossary & Tiết Kiệm Lưu Trữ Forward-Only

### 6.1. Chuẩn Hóa Dấu Câu CJK Đối Xứng (`src/dich_truyen_agent/text_norm.py`)
Tạo module `src/dich_truyen_agent/text_norm.py` với hàm `normalize_cjk_punctuation(text: str) -> str`:
- Chuyển đổi các dấu câu toàn giác tiếng Trung sang chuẩn xuất bản tiếng Việt, **giữ phân cấp ngoặc lồng và tránh phá vỡ kiểm tra ngoặc `"` thẳng trong `qa.py`**:
  - `，` $\rightarrow$ `, `, `。` $\rightarrow$ `.`, `！` $\rightarrow$ `!`, `？` $\rightarrow$ `?`, `；` $\rightarrow$ `;`, `：` $\rightarrow$ `:`, `、` $\rightarrow$ `, `
  - `「` $\rightarrow$ `“`, `」` $\rightarrow$ `”` (ngoặc kép cong đối xứng cho lời thoại chính)
  - `『` $\rightarrow$ `‘`, `』` $\rightarrow$ `’` (ngoặc đơn cong đối xứng cho thoại lồng bên trong)
  - `（` $\rightarrow$ `(`, `）` $\rightarrow$ `)`
- Gộp khoảng trắng thừa trước dấu câu sau khi chuyển (ví dụ `" , "` $\rightarrow$ `", "`), giữ nguyên cấu trúc xuống dòng và dòng tiêu đề `# Chương ...`.
- Được gọi **bên trong `promote_chapter_translation()` trước bước tính `dest_after_sha`** để vừa làm sạch file đích trong `translations/`, vừa đảm bảo hash trong `state.yaml` và `PromotionJournal` khớp tuyệt đối 100%.

### 6.2. Nâng Cấp `verify_staged_chapter()` Chặn Lỗi Sớm (`workspace.py`)
Mở rộng `verify_staged_chapter()` để chặn lỗi ngay tại cổng promote (0 token):
1. **Tiêu đề dòng 1:** Chấp nhận `# Chương {chapter_id}: ...`, `# Chương {chapter_id} ...`, và giữ tương thích ngược `# Chuong {chapter_id}...`.
2. **Chặn chữ Hán rò rỉ (Zero-Tolerance Ideograph Gate):** Quét `re.compile(r"[\u4e00-\u9fff]")` trên toàn bộ `staged_txt`. Nếu tìm thấy ít nhất 1 chữ Hán, trả `OperationStatus.ERROR` kèm số dòng, ký tự lỗi và đoạn trích ngữ cảnh ngắn (`<= 40` ký tự) để `translate_node` kích hoạt retry leo thang sang `Neon`.
3. **Kiểm tra tỷ lệ độ dài bất thường sớm:** Khi `run_id is not None`, đọc `raw_path` và đếm `cjk_chars = len(CJK_IDEOGRAPH_REGEX.findall(raw_text))`. Nếu `cjk_chars >= 200`, kiểm tra `1.5 <= len(vi_text.strip()) / len(raw_text.strip()) <= 6.0`; nếu nằm ngoài dải (dịch thiếu đoạn hoặc lặp vô hạn), trả `OperationStatus.ERROR` để retry ngay.

### 6.3. Sửa Ngưỡng `qa.py` & Lỗi Import `cli.py`
1. **Trong `src/dich_truyen_agent/qa.py`:**
   - Đếm `cjk_chars = len(re.findall(r"[\u4e00-\u9fff]", raw_text))`:
     - Với văn bản tiếng Trung thực tế (`cjk_chars >= 100`): chỉ cảnh báo khi `ratio < 1.8 or ratio > 5.5` (loại bỏ 100% cảnh báo giả trên các chương dịch chuẩn `3.4x–4.3x`, đồng thời bỏ qua các chương thông báo tác giả siêu ngắn `< 100` chữ Hán).
     - Với fixture giả lập không có chữ Hán (`cjk_chars == 0`): dùng ngưỡng `(ratio < 0.6 or ratio > 5.5)` để giữ tương thích hoàn toàn với các bài test fixture tổng hợp.
2. **Trong `src/dich_truyen_agent/cli.py` (`_print_paused_approval_summary`):**
   - Sửa dòng import sai `from dich_truyen_agent.qa.models import QAReport` thành `from dich_truyen_agent.models import QAReport`.
   - Đọc đúng các trường từ `qrep.summary` (`total_chapters`, `findings_count`, `warning_count`, `error_count`) và in tối đa 5 mục đầu trong `qrep.findings[:5]`.

### 6.4. Khử Xung Đột Glossary Giả Do Hoa/Thường (`glossary.py`)
Thêm helper chuẩn hóa trong `src/dich_truyen_agent/glossary.py`:

```python
def normalize_glossary_translation(value: str) -> str:
    return " ".join(value.split()).casefold()
```

Áp dụng đồng nhất tại `find_proposal_conflicts()`, `prepare_glossary_merge()`, và `merge_glossary_proposals()`:
- Khi thuật ngữ đã tồn tại trong `glossary.terms`:
  - So sánh `normalize_glossary_translation(existing_term.translation) == normalize_glossary_translation(proposed_term.translation)`.
  - Nếu bằng nhau: coi là **trùng khớp hợp lệ**, giữ nguyên `existing_term.translation` gốc (không ghi đè casing), bổ sung `note` nếu `existing_term.note` đang trống, **không tạo `GlossaryConflict`** và **không chặn promote**.
  - Nếu khác nhau thực sự: giữ nguyên cơ chế ghi `GlossaryConflict` và chặn để bảo vệ tính nhất quán ngữ nghĩa.

### 6.5. Tiết Kiệm Lưu Trữ Forward-Only (`workspace.py` & `models.py`)
- Thêm tham số `glossary_snapshot_interval` vào `TranslationSettings` (`DICH_TRUYEN_GLOSSARY_SNAPSHOT_INTERVAL`, mặc định `50`, `ge=0`; giá trị `0` tắt ghi snapshot định kỳ) và truyền vào `promote_chapter_translation(..., snapshot_interval: int = 50)`.
- **Quy tắc ghi snapshot định kỳ:** Chỉ ghi `checkpoints/glossary-snapshots/chapter-{chapter_id:04d}.yaml` khi `proposals` khác rỗng **VÀ** `snapshot_interval > 0` **VÀ** (`chapter_id == 1` hoặc `chapter_id % snapshot_interval == 0`).
- **Tự dọn file tạm sau promote:** Ngay sau khi `promote_chapter_translation()` xác minh thành công SHA-256 toàn bộ file đích và xóa `promotion-journal-{chapter_id}.yaml`, tiến hành xóa các file nháp của đúng chương vừa promote:
  - `staging/chuong-{chapter_id:04d}-glossary-context.yaml`
  - `staging/chuong-{chapter_id:04d}-prev-tail.txt`
  - Tất cả file `chuong-{chapter_id:04d}-attempt-*` nằm trong `reports/runs/<run_id>/staging/`.
- **Bảo toàn dữ liệu cũ:** Không thêm bất kỳ thao tác ghi/xóa nào lên dữ liệu lịch sử của 12 bộ sách đang có trong `books/`.

---

## 7. Xử Lý Sự Cố, Bảo Toàn Attempt Budget & Telemetry

### 7.1. Phát Hiện Hết Quota Giữa Batch & Hoàn Trả Ngân Sách Retry
- Mở rộng `AttemptJournal` (`src/dich_truyen_agent/orchestrator/attempts.py`) với phương thức `release(run_id: str, item_id: int | str) -> None` (giảm 1 đơn vị attempt đã đặt trước khi có sự cố hạ tầng không do lỗi dịch).
- Nếu một lượt trong `AgyStreamSession` (hoặc `run_phase`) kết thúc với dấu hiệu cạn quota / giới hạn tần suất từ `agy` (ví dụ `status == "ERROR"` hoặc `exit_code != 0` kèm từ khóa `quota`, `rate limit`, `resource_exhausted`, `429`, `credit` trong `error`/`stderr`):
  1. Đóng `AgyStreamSession` ngay lập tức.
  2. Gọi `active_journal.release(run_id, f"chapter_{chapter_id}")` để chương không bị mất oan lượt thử trong tổng ngân sách 3 lần.
  3. Thăm dò lại `/usage` và định tuyến theo Mục 2.4 (`paused` nếu cạn Tuần hoặc tắt auto-wait; `quota_wait_5h` để đóng SQLite, nhả lock và ngủ chờ ở vòng ngoài `BookOrchestrator` nếu cạn chu kỳ 5h).

### 7.2. Timeout Từng Lượt, Phục Hồi Crash & Phản Hồi Sửa Lỗi
- **Per-turn Timeout trong `AgyStreamSession`:** Bộ đếm thời gian `translation_timeout_seconds` chạy độc lập cho **mỗi lượt chương** (reset khi gửi turn mới vào `stdin`). Khi quá hạn hoặc ống dẫn `stdout` đóng bất ngờ:
  1. Hủy toàn bộ cây tiến trình qua `WindowsJobObject` (hoặc `killpg`).
  2. Chạy `recover_chapter_promotion()` đối với `PromotionJournal` nếu crash xảy ra đúng lúc promote.
  3. Mở lượt retry kế tiếp ở một phiên mới sạch sẽ trên `escalation_model` (`gemini-4-neon-medium`).
- **Error Feedback Injection:** Trong `translate_node`, nếu `attempt >= 2` và `last_err` khác rỗng, chèn khối `[PREVIOUS ATTEMPT FAILED — FIX THIS ISSUE]: {last_err}` vào prompt lượt retry để model sửa trúng đích lỗi (ví dụ dòng chứa chữ Hán sót hoặc tên alias bị cấm).

### 7.3. Telemetry Delta Usage & Quota (`tracer.py` & `models.py`)
- Vì `agy --input-format stream-json` báo cáo `usage` và `duration_seconds` cộng dồn từ đầu phiên tại mỗi event `result`, `AgyStreamSession` lưu trạng thái tích lũy của lượt trước (`_cum_usage`, `_cum_duration`) và tính **delta chính xác cho từng chương**:
  - `input_tokens`, `cache_read_tokens`, `output_tokens`, `thinking_tokens`, `total_tokens`, `duration_seconds`, `step_count`, `conversation_id`, `model`, `attempt`, `status`.
- Mở rộng `RunSummary` (`models.py`) và `ActivityTracer` (`tracer.py`) lưu thêm:
  - `total_usage`: tổng hợp token từ toàn bộ `invocations`.
  - `cache_hit_ratio`: `cache_read_tokens / max(1, input_tokens + cache_read_tokens)`.
  - `quota_snapshots`: danh sách các lần đo `/usage` (đầu run, giữa các batch, cuối run).
  - `quota_wait_events`: nhật ký các lần ngủ chờ reset 5h (thời gian bắt đầu, kết thúc, thời lượng chờ).

---

## 8. Kế Hoạch Kiểm Thử & Cổng Nghiệm Thu Benchmark 3 Chương

### 8.1. Bộ Kiểm Thử Tự Động Offline (`pytest` & `ruff` — Không Gọi LLM Thật)
1. `tests/test_orchestrator_quota_guard.py` (mới):
   - Parse chuẩn payload JSON của `agy -p "/usage" --output-format json` (`gemini-5h`, `gemini-weekly`).
   - Chạm sàn tuần $\rightarrow$ `paused` (`exit_code=2`), đóng SQLite + nhả `WorkspaceLock`, và `--resume` không cần `--decision` khởi động lại từ node đầu (`next == ()` fix trên LangGraph 1.2.12).
   - Chạm sàn 5h + `quota_auto_wait_5h=True` $\rightarrow$ node trả `quota_wait_5h`, `BookOrchestrator` đóng SQLite + nhả lock trước khi ngủ (mock sleep), tái chiếm lock sau khi dậy, `resume()`, re-probe và tiếp tục batch; tối đa 2 chu kỳ chờ trước khi fallback `paused`.
   - `quota_auto_wait_5h=False` $\rightarrow$ trả `paused` ngay lập tức.
   - Xác minh mọi lệnh gọi `agy` đều có `"useG1Credits": false` trong `--settings` và `/usage` tuyệt đối **không** chứa `--disable-slash-commands`.
2. `tests/test_orchestrator_agy_stream.py` (mới):
   - Xây dựng `AgyStreamSession` với mock subprocess NDJSON: tái sử dụng 1 tiến trình cho nhiều chương cùng model trong 1 batch, ngắt phiên tại ranh giới batch hoặc khi đổi model (`Ch.3 Neon` $\rightarrow$ `Ch.4 Hydrogen`), tính đúng delta `usage`, xử lý per-turn timeout + đóng phiên sạch.
   - Lỗi quota giữa batch $\rightarrow$ gọi `AttemptJournal.release` bảo toàn budget retry.
   - Kiểm tra `--settings` JSON đúng quyền từng pha (`chapter_translation`, `metadata_translation`, `profile_repair`) và `command(*)` bị từ chối.
3. Mở rộng các suite hiện có:
   - `tests/test_model_resolution.py`: Mặc định mới (`gemini-4-neon-high`, `gemini-4-neon-medium`, `gemini-4-hydrogen-low`), `metadata_translation` dùng `escalation_model`, `seed_chapters`, `attempt >= 2` escalation, và `--seed-chapters 0`.
   - `tests/test_workspace.py` & `tests/test_translation.py`: `prev_tail_path` (`<= 1.800` chars, giữ dòng 1, trọn dòng), Shift-Left verify (chặn chữ Hán, kiểm tra tỷ lệ `[1.5, 6.0]` cho CJK `>= 200`, chuẩn hóa dấu câu CJK đối xứng `“...”`/`‘...’` trước SHA-256), snapshot mỗi 50 chương, và tự dọn `staging/` sau promote (không đụng dữ liệu lịch sử).
   - `tests/test_glossary.py`: `normalize_glossary_translation` khử conflict giả hoa/thường/khoảng trắng.
   - `tests/test_qa.py` & `tests/test_cli.py`: Ngưỡng length mới `[1.8, 5.5]` với `cjk_chars >= 100` và sửa hiển thị `QAReport` khi `paused`.
   - `tests/test_harness_adapter_discovery.py`, `tests/test_harness_source_contract.py`, `tests/test_hooks.py`: Đồng bộ `.agents/` thay `.agent/`, frontmatter YAML array, schema `hooks.json`, và `check_external_llm.py` đọc `args` + chặn `google.genai`.
4. Kiểm tra đồng bộ phiên bản & chất lượng toàn repo:
   - Xác minh `dich_truyen_agent.__version__ == "2.8.0"`, `pyproject.toml`, `CrawlSettings.user_agent == "dich-truyen-agent/2.8.0"`.
   - `uv run pytest -q`
   - `uv run ruff check src tests main.py tools/sync_harness_adapters.py`
   - `uv run ruff format --check src tests main.py tools/sync_harness_adapters.py`
   - `uv run python tools/sync_harness_adapters.py --check`

### 8.2. Cổng Nghiệm Thu Thực Nghiệm 3 Chương (Live Benchmark Gate trên `agy 1.5.18`)
Sau khi hoàn thành triển khai code và qua toàn bộ `pytest`:
1. Dùng `tools/clone_book_benchmark.py` nhân bản 3 chương đầu của `tien-phu-truong-sinh` thành 2 workspace thử nghiệm riêng biệt (không chạm workspace gốc).
2. Chạy `main.py orchestrate` ở chế độ `stream-json` với `--seed-chapters 0 -y`:
   - Bản A: `--agy-translation-model gemini-4-hydrogen-low`
   - Bản B: `--agy-translation-model gemini-4-hydrogen-medium`
3. Tiêu chí nghiệm thu bắt buộc:
   - Số bước thực thi nội bộ mỗi chương giảm từ `32–82` bước xuống **`<= 4` bước/chương**.
   - **0 AI Credit phát sinh** (`useG1Credits: false` + ghi nhận chính xác % quota trước/sau trên `/usage`).
   - Tự động vượt qua cổng QA với **0 errors, 0 warnings** dưới cờ `-y` cho tới khi xuất xong `.epub` / `.azw3`.
   - Đối chiếu bằng `tools/benchmark_metrics.py`: xác nhận giữ nguyên mặc định `gemini-4-hydrogen-low` hay nâng mặc định lên `gemini-4-hydrogen-medium` dựa trên độ khớp glossary ($\ge 85\%$), 0 sót chữ Hán và đánh giá chất lượng xưng hô/văn phong trên 3 chương.
