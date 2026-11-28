# Thiết Kế Kiến Trúc v2.9.0: Zero-Config Adaptive Session, Zero-Redundancy Context & Kindle Typography Polish

- **Ngày:** 2026-11-28
- **Phiên bản mục tiêu:** `2.9.0` (`Architecture v2.9` — `ADR-0010`)
- **Nền tảng kế thừa:** `v2.8.0` (`UltraQuotaGuard`, `AgyStreamSession`, `Gemini 4` tiered routing, Pronoun-Anchored Glossary)
- **Mục tiêu cốt lõi:** Tự động co giãn kích thước phiên dịch ấm `AgyStreamSession` theo ngân sách token/ngữ cảnh thực tế của từng truyện (loại bỏ cấu hình cứng theo số chương), khử hoàn toàn dữ liệu đọc thừa ở các lượt ấm (`Turn 2..K`), và chuẩn hóa đồng bộ typography cho EPUB/Kindle (`.azw3`) bằng xử lý tất định 0-token.

---

## 1. Bối Cảnh & Động Lực Thực Nghiệm

Qua dữ liệu đo thực tế trên 15 kho truyện trong `books/` và log telemetry `run_summary.json` từ `v2.8.0` (*Tiên Phủ Trường Sinh*, *Tiên Công Khai Vật*, *Vạn Cổ Đệ Nhất Thần*, *Kiếm Đạo Đệ Nhất Tiên*), kiến trúc batch cố định theo số chương (`batch_size=5`) bộc lộ 3 điểm chưa tối ưu:

1. **Độ dài chương biến thiên cực mạnh cả giữa các truyện lẫn trong cùng một truyện:**
   - `quan-zhi-fa-shi`: trung bình `~2,221` chữ Hán (`9.4 KB` tiếng Việt/chương).
   - `kiem-dao-de-nhat-tien`: trung bình `~3,181` chữ Hán (`15.9 KB` tiếng Việt/chương).
   - `van-co-de-nhat-than`: `2,783–5,640` chữ Hán (`19.9 KB` tiếng Việt/chương).
   - `gou-zai-chu-sheng-mo-men-dang-ren-cai`: dao động từ **`26` chữ Hán** (thông báo ngắn) tới **`8,309` chữ Hán** (`41.4 KB` tiếng Việt).
   - `mo-ri-zhang-lang`: `1,372–8,618` chữ Hán (`44.2 KB` tiếng Việt).
   - `shu-shi-shou-ce`: trung bình `3,208` chữ Hán, nhưng có đại chương tới **`13,667` chữ Hán** (`61.9 KB` tiếng Việt — 1 chương nặng bằng 6 chương thường).
2. **Dư địa ngữ cảnh Gemini 4 lớn hơn nhiều so với tải hiện tại:**
   Telemetry *Kiếm Đạo Đệ Nhất Tiên* cho thấy cuối batch 5 chương, độ sâu ngữ cảnh thực của phiên mới đạt `~85k–95k` tokens (chưa tới 10% cửa sổ 1M+ của Gemini 4), trong khi **Lượt 1 mở phiên mới** tốn **`48k–53k` uncached input** và **`5,400–9,750` thinking tokens** (`50s–64s`), còn **Lượt 2..5 phiên ấm** chỉ tốn **`13.8k–17.3k` input** và **`531–1,274` thinking tokens** (`32s–42s`).
   Ngược lại, tại `Ch.25` ghi nhận một lần trượt cache cục bộ (`input` tăng lên `115.5k`, cache còn `61.4%`), chứng minh cần **khung ngân sách ngữ cảnh an toàn (`~120k` tokens)** thay vì kéo phiên vô hạn.
3. **Trùng lặp đọc ngữ cảnh ở Lượt 2..K & khác biệt dấu câu giữa hai tier model:**
   - Ở `Turn 2..K`, agent vẫn phải `view_file(prev_tail_path)` (đọc lại 1,800 ký tự mà chính phiên đó vừa viết ra cách đó vài giây trong KV-cache) và `view_file(chuong-NNNN-glossary-context.yaml)` (nạp lại hàng chục thuật ngữ đã xuất hiện từ chương trước).
   - Ch.1–5 dùng ngoặc kép cong `“...”` và `…`, trong khi từ Ch.6 trở đi `gemini-4-hydrogen-medium` lại xuất ngoặc kép thẳng ASCII `"..."` và `...`, kèm các dòng phân cách mồ côi sau khi cắt lời tác giả.

### Nguyên tắc thiết kế cốt lõi (First Principles & YAGNI)

- **Tận dụng Context ở Chiều Đọc (Prefix Cache), giữ nguyên 1 chương / 1 lượt ở Chiều Viết:** Không gộp nhiều chương vào 1 lần sinh `output` vì trần sinh văn học tự nhiên là `5k–8k` output tokens/chương; gộp output gây hiện tượng nén/tóm tắt (*lazy compression*) và tăng bán kính lỗi retry.
- **Không bổ sung bước LLM Arc Audit cho mục đích đọc giải trí cá nhân:** Toàn bộ lỗi ảnh hưởng trải nghiệm đọc (sót chữ Hán, lệch đại từ hiện đại, xung đột tên nhân vật chính, mất cân đối dấu ngoặc) đã được khóa sạch bằng quy tắc tất định + Pronoun-Anchored Glossary với `0` chi phí LLM phụ.
- **Zero-Config Mặc Định:** Loại bỏ `DICH_TRUYEN_TRANSLATION_BATCH_SIZE` khỏi `.env` / `.env.example`, không thêm biến đếm chương mới (`DICH_TRUYEN_SESSION_MAX_CHAPTERS`). Mọi cơ chế điều phối tự thích nghi bằng dữ liệu vật lý thực tế.

---

## 2. Thành Phần 1 — Zero-Config `AdaptiveSessionController`

Đặt tại module mới `src/dich_truyen_agent/orchestrator/session_budget.py`.

### 2.1. Công thức ước lượng & hiệu chỉnh theo Telemetry thật

Các hằng số chuẩn hiệu chỉnh cho **Gemini 4 (`Neon` + `Hydrogen`)** trên `agy 1.5.18`:

| Hằng số | Giá trị | Ý nghĩa vật lý |
| --- | :---: | --- |
| `BASE_SESSION_OVERHEAD_TOKENS` | `16_000` | Nền cố định Lượt 1 (`translator.md`, `style.yaml`, `session-glossary-context.yaml`, system rules) |
| `FIXED_TURN_FRAMING_TOKENS` | `2_200` | Chi phí khung tool-call tối thiểu mỗi lượt (`view_file`, `write_to_file`, JSON output). Bảo đảm chuỗi chương siêu ngắn (`50–200` chữ) không bao giờ tích lũy vô hạn |
| `CJK_TOKEN_WEIGHT` | `2.8` | Tổng trọng số tiêu chuẩn trên mỗi ký tự Hán của `raw` (bao gồm input chữ Hán + output tiếng Việt sinh ra + lịch sử hội thoại giữ lại cho lượt kế tiếp) |
| `TARGET_SESSION_CONTEXT_TOKENS` | `120_000` | Ngưỡng ngân sách ngữ cảnh tối đa trước khi chủ động xoay sang phiên ấm mới |
| `TIGHT_QUOTA_HEADROOM` | `0.08` | Biên an toàn so với sàn quota (`remaining - floor < 0.08`) kích hoạt probe giữa phiên |
| `MAX_UNPROBED_WALL_SECONDS` | `420.0` | Giới hạn thời gian chạy giữa hai lần probe `/usage` trong một phiên kéo dài |

Hàm ước lượng chi phí tăng thêm cho một chương:
```python
def count_cjk_chars(text: str) -> int:
    return len(CJK_IDEOGRAPH_RE.findall(text))

def estimate_chapter_cost(raw_cjk_chars: int) -> int:
    return FIXED_TURN_FRAMING_TOKENS + int(max(0, raw_cjk_chars) * CJK_TOKEN_WEIGHT)
```

Sau mỗi lượt dịch thành công (khi có `AgyStreamSession` telemetry), `AdaptiveSessionController` tự hiệu chỉnh độ sâu ngữ cảnh đang mở:
```python
rounds = max(1, (res.step_count or 9) // 3)
telemetry_depth = (input_tokens + cache_read_tokens) // rounds
active_context_tokens = max(est_cumulative, telemetry_depth)
```
*(Ghi chú: phép chia `rounds` khử phần `cache_read` bị tính dồn qua các sub-turn gọi tool bên trong cùng 1 chương, giữ con số phản ánh đúng kích thước ngữ cảnh thực tại thời điểm kết thúc chương.)*

### 2.2. Quy tắc xoay phiên & Checkpoint LangGraph

1. Ở trạng thái khởi tạo phiên (`session_turns == 0`), `active_context_tokens = BASE_SESSION_OVERHEAD_TOKENS`.
2. **Luôn cho phép dịch tối thiểu `1` chương trong mỗi phiên**, kể cả khi một siêu đại chương đơn lẻ có `estimate_chapter_cost(cjk) > 120_000` (chỉ áp dụng điều kiện ngắt từ chương thứ 2 trở đi: `session_turns >= 1`).
3. Trước khi khởi chạy chương kế tiếp:
   - Nếu chế độ cố định tường minh được truyền (`explicit_batch_size is not None`): dừng batch khi `translated_in_batch >= explicit_batch_size`.
   - Nếu ở chế độ **Adaptive mặc định** (`batch_size is None`): đọc nhanh `raw` chương kế tiếp (hoặc `0` nếu là trạng thái kết thúc) để tính `next_cost = estimate_chapter_cost(next_cjk)`. Nếu `active_context_tokens + next_cost > TARGET_SESSION_CONTEXT_TOKENS`:
     - Đóng `AgyStreamSession` hiện tại (`_close_session()`).
     - Thoát `translate_node` để LangGraph ghi checkpoint `checkpoint.sqlite` (`durability="sync"`) và vòng lặp ngoài sẵn sàng probe quota + mở phiên mới cho batch kế tiếp.

**Hành vi thích nghi dự kiến trên các bộ truyện thực tế:**
- Chương ngắn (`~2,200` CJK): `2,200 + 6,160 ≈ 8,360` tok/ch → **~11–12 chương/phiên**.
- Chương vừa (`~3,200` CJK): `2,200 + 8,960 ≈ 11,160` tok/ch → **~8–9 chương/phiên**.
- Chương dài (`~4,500` CJK): `2,200 + 12,600 ≈ 14,800` tok/ch → **~6–7 chương/phiên**.
- Đại chương (`~13,600` CJK): `2,200 + 38,080 ≈ 40,280` tok/ch → **~2 chương/phiên**.

### 2.3. Mid-Session Zero-Token Quota Guard (Không làm gián đoạn phiên ấm)

Vì `agy -p "/usage" --output-format json` chạy độc lập với `0` token và không ảnh hưởng tới tiến trình `AgyStreamSession` đang mở:
- Đầu mỗi batch luôn probe `/usage` 1 lần và ghi nhận `last_probe_monotonic` + snapshot gần nhất (`last_five_hour_rem`, `last_weekly_rem`).
- Trước mỗi chương tiếp theo ngay **bên trong phiên ấm**, kiểm tra:
  - `is_tight_5h = last_five_hour_rem is not None and (last_five_hour_rem - quota_floor_5h) < TIGHT_QUOTA_HEADROOM`
  - `is_tight_weekly = last_weekly_rem is not None and (last_weekly_rem - quota_floor_weekly) < TIGHT_QUOTA_HEADROOM`
  - `is_wall_expired = (monotonic() - last_probe_monotonic) >= MAX_UNPROBED_WALL_SECONDS`
- Nếu một trong 3 điều kiện đúng → gọi `_check_quota_gate("translate")`. Nếu quota vẫn vượt sàn → **giữ nguyên phiên ấm chạy tiếp**; nếu chạm sàn → đóng phiên sạch và chuyển `quota_wait_5h` / `quota_weekly_floor`.

### 2.4. Tương thích ngược cấu hình & CLI

- **`.env` và `.env.example`:** Gỡ `DICH_TRUYEN_TRANSLATION_BATCH_SIZE` khỏi template mặc định (giảm tối đa cấu hình thừa).
- **`src/dich_truyen_agent/models.py`:** `TranslationSettings.batch_size: int | None = Field(default=None, ge=1)`. `cli.py` `show-translation-settings` xuất `"batch_mode": "adaptive" if settings.batch_size is None else "fixed"` cùng `"batch_size": settings.batch_size`.
- **`src/dich_truyen_agent/orchestrator/models.py`:**
  - `OrchestratorConfig.batch_size: int | None = Field(default=None, ge=1)`
  - `RunPolicy.batch_size: int | None = Field(default=None, ge=1)`
  - `OrchestratorConfig.resolve_batch_size(explicit_batch_size=None, env_file=None) -> int | None`: trả về `int` nếu được truyền tường minh qua CLI `--batch-size`, OS env, hoặc `.env` cũ; trả về `None` nếu không cấu hình (kích hoạt chế độ Adaptive).
- **`RunSummary` telemetry:** Bổ sung trường tùy chọn không phá schema cũ nếu cần hoặc dùng các trường hiện có trong `invocations` + `session_mode` / `adaptive` trong `run_policy`.

---

## 3. Thành Phần 2 — Zero-Redundancy Warm Context (`Lookahead + Delta`)

Đặt logic dựng context vào `src/dich_truyen_agent/glossary.py` và điều phối tại `translate_node` trong `src/dich_truyen_agent/orchestrator/graph.py`.

### 3.1. Cửa sổ Lookahead & Session Baseline (`Turn 1` / Cold-Start)

Khi mở phiên mới (`session_turns == 0`, hoặc `not supports_stream` khi chạy one-shot):

1. **Dự phóng cửa sổ chương cùng model (`plan_session_window`):**
   Quét tuần tự từ `chapter_id` trở đi các chương `PENDING` kế tiếp có **cùng model phân giải** (ví dụ cùng `gemini-4-hydrogen-medium` hoặc cùng `gemini-4-neon-medium` ở đoạn seed `1..3`) cho tới khi tổng ngân sách ước lượng vượt `TARGET_SESSION_CONTEXT_TOKENS` (hoặc tối đa `explicit_batch_size` chương nếu có). Kết quả là danh sách `window_raw_paths: list[Path]` (ví dụ `[Ch.6..Ch.14]`).
2. **Ghi Session Glossary (`write_session_glossary_context`):**
   - Quét toàn bộ text của `window_raw_paths` (gồm cả `raw_path` của chương đầu phiên).
   - Trích mọi term trong `glossary.yaml` xuất hiện ở bất kỳ chương nào trong cửa sổ `window_raw_paths` (kèm `narrator_pronoun`, `dialogue_pronouns`, `rejected_aliases`).
   - Ghi ra file riêng `staging/chuong-{chapter_id:04d}-session-glossary-context.yaml` (fallback dùng `GlossaryContext` chuẩn nếu rỗng vẫn ghi hợp lệ để Turn 1 đọc 1 lần và ghim vào Prefix Cache).
   - Lưu lại bản chụp `session_glossary_baseline: dict[str, tuple[str, str | None, str | None, str | None, tuple[str, ...]]]` ánh xạ `term -> (translation, narrator_pronoun, dialogue_pronouns, note, tuple(rejected_aliases))` trong bộ nhớ của lần mở phiên này.
3. **Nối mạch đầu phiên (`prev_tail_path`):**
   Với `chapter_id > 1`, giữ nguyên việc cấp `prev_tail_path` mở rộng tối đa **`3,000` ký tự** cuối của chương `N-1`.

### 3.2. Ngữ cảnh Tinh gọn Tuyệt đối ở Lượt Ấm (`Turn 2..K`)

Từ lượt thứ 2 trở đi trong **cùng phiên ấm đang mở** (`supports_stream and session_turns >= 1`):

1. **`prev_tail_path = None` (`null` trong prompt):**
   Toàn bộ 100% văn bản tiếng Việt của Chương `N-1` đã nằm trực tiếp trong lịch sử `write_to_file` ở lượt liền trước (đã được cache sẵn). Bỏ `prev_tail_path` ở `Turn 2..K` loại bỏ hoàn toàn 1 lệnh `view_file` và tránh nạp lặp `1,800` ký tự đã có.
2. **Delta Glossary (`write_delta_glossary_context`):**
   - Gọi `build_chapter_glossary_context(workspace_root, chapter_id, raw_text)` cho chương `N`.
   - Lọc giữ lại **CHỈ những term** thỏa một trong hai điều kiện so với `session_glossary_baseline`:
     - Term chưa từng có trong `session_glossary_baseline` (mới sinh từ đầu phiên đến `N-1`, hoặc xuất hiện ở chương nằm ngoài cửa sổ lookahead ban đầu); HOẶC
     - Giá trị tuple `(translation, narrator_pronoun, dialogue_pronouns, note, tuple(rejected_aliases))` vừa được cập nhật / backfill / thêm `rejected_aliases` so với lúc nạp đầu phiên.
   - Nếu tập delta **không rỗng**: ghi `staging/chuong-{chapter_id:04d}-delta-glossary-context.yaml`, cập nhật `session_glossary_baseline` với các bản ghi mới/cập nhật này, và truyền đường dẫn file delta làm `glossary_context_path`.
   - Nếu tập delta **rỗng**: **không tạo file**, truyền `glossary_context_path: null`! Khi đó prompt ở Lượt `2..K` chỉ còn đúng 1 tệp đầu vào (`raw_path`).
3. **Dọn dẹp rác Staging (`workspace.py`):**
   `promote_chapter_translation()` dọn sạch các file `*-session-glossary-context.yaml` và `*-delta-glossary-context.yaml` cùng với `*-glossary-context.yaml`, `*-prev-tail.txt`, và `attempt-*` sau khi promote thành công (và khi đóng phiên nếu còn file session chưa promote).

### 3.3. Quyền `--settings` & Hướng dẫn Translator (`.harness/source/agents/translator.md`)

- **Kiểm tra `--settings` (`runners/agy.py`):** `read_file({ws_read})` đã cho phép đọc toàn bộ các file context trong `staging/`, không cần nới rộng quyền ghi.
- **Cập nhật `.harness/source/agents/translator.md` & `_build_translation_prompt()` (`graph.py`):**
  - Cho phép `glossary_context_path` mang giá trị `null` ở Lượt `2..K`: *"Skip `view_file` on any input field whose value is `null` (reusing the session glossary and prior translated chapter already in your conversation history)."*
  - Khi `glossary_context_path` không `null` ở Lượt `2..K`, giải thích rõ đây là các thuật ngữ **bổ sung/cập nhật (delta)** cần áp dụng kết hợp cùng bảng glossary đầu phiên.
  - Giữ nguyên tuyệt đối các ràng buộc test trong `tests/test_harness_source_contract.py` (không chứa chuỗi cấm `glossary_path` hoặc `Step 9 - Self-review`, giữ đủ các marker bắt buộc).

---

## 4. Thành Phần 3 — Deterministic Kindle/EPUB Typography Polish (`text_norm.py`)

Bổ sung hoàn thiện chuẩn trình bày xuất bản ngay trong `normalize_cjk_punctuation()` tại `src/dich_truyen_agent/text_norm.py` (chạy tự động trước khi tính SHA-256 lúc `promote_chapter_translation()`):

1. **Chuẩn hóa dấu chấm lửng (Unicode Ellipsis):**
   - Ánh xạ `……` (`\u2026\u2026`), chuỗi `…{2,}`, và chuỗi ba chấm ASCII `\.{3,}` (sau khi đã tách/bảo vệ URL `http(s)://...`) về ký tự đơn `…` (`\u2026`).
   - Bảo đảm khoảng trắng chuẩn sau `…` nếu liền sau là chữ cái/số mà không phải dấu đóng ngoặc hay kết câu.
2. **Chuẩn hóa ngoặc kép thẳng sang ngoặc cong xuất bản theo từng dòng (`"..."` → `“...”`):**
   - Xử lý độc lập **trên từng dòng** (bỏ qua dòng 1 tiêu đề `# ...` và URL đã stash).
   - Chỉ chuyển đổi khi số lượng dấu `"` còn lại trên dòng đó là **số chẵn `>= 2`** (tuyệt đối không chuyển trên dòng có số lượng dấu `"` lẻ để tránh đảo ngược dấu mở/đóng dây chuyền sang các đoạn sau).
   - Ghép theo cặp thứ tự chẵn/lẻ: dấu thứ 1 → `“`, dấu thứ 2 → `”`, v.v.
3. **Chuẩn hóa ngoặc đơn thẳng sang ngoặc đơn cong (`'...'` → `‘...’`) mà không làm hỏng apostrophe:**
   - Trước khi đếm cặp `'`, che bảo vệ mọi apostrophe nằm giữa ký tự chữ (`(?<=\w)'(?=\w)`, ví dụ `O'Connor`, `H'Mông`, `rock'n'roll`, `It's`).
   - Với các dấu `'` còn lại trên dòng: nếu tổng số lượng là **số chẵn `>= 2`**, ghép cặp theo thứ tự chẵn/lẻ (`‘`, `’`); nếu lẻ → giữ nguyên dòng đó an toàn.
   - Khôi phục nguyên vẹn các apostrophe đã che.
4. **Dọn dòng phân cách mồ côi cuối chương:**
   - Sau khi chuẩn hóa từng dòng và ghép thành văn bản, kiểm tra các dòng không rỗng ở **cuối phần thân chương** (tức chỉ các dòng cuối cùng của file, không đụng phần phân cảnh giữa chương).
   - Xóa các dòng cuối chỉ chứa dấu phân cách trơ trọi khớp regex `^\s*(?:[….\-*=~_—]{2,}|…|\(\s*\))\s*$`, giữ lại kết thúc văn bản gọn gàng bằng 1 ký tự `\n`.

---

## 5. Phạm Vi Thay Đổi File & Version `2.9.0`

| Tệp | Hành động | Nội dung chính |
| --- | --- | --- |
| `pyproject.toml`, `src/dich_truyen_agent/__init__.py`, `uv.lock` | Sửa | Nâng version lên `2.9.0` (`CrawlSettings.user_agent` tự động cập nhật `dich-truyen-agent/2.9.0`) |
| `.env.example`, `.env` | Sửa | Bỏ `DICH_TRUYEN_TRANSLATION_BATCH_SIZE` khỏi cấu hình mặc định (chuyển sang Zero-Config Adaptive) |
| `src/dich_truyen_agent/models.py`, `orchestrator/models.py`, `cli.py` | Sửa | `batch_size: int | None = None` mặc định, `resolve_batch_size()` giữ override tùy chọn cho `--batch-size`/env cũ |
| `src/dich_truyen_agent/orchestrator/session_budget.py` | Tạo mới | `AdaptiveSessionController`, `count_cjk_chars`, `estimate_chapter_cost`, hiệu chỉnh telemetry, `plan_session_window`, điều kiện probe mid-session |
| `src/dich_truyen_agent/glossary.py`, `workspace.py` | Sửa | `write_session_glossary_context()`, `write_delta_glossary_context()`, dọn file session/delta staging |
| `src/dich_truyen_agent/orchestrator/graph.py` | Sửa | Tích hợp `AdaptiveSessionController` vào `translate_node`, mid-session quota probe không đóng phiên, Lookahead + Delta glossary, `prev_tail_path = null` ở `Turn 2..K` |
| `.harness/source/agents/translator.md`, `.harness/source/**`, adapters | Sửa | Hỗ trợ `glossary_context_path: null` và `prev_tail_path: null` ở `Turn 2..K`; chạy `tools/sync_harness_adapters.py` |
| `src/dich_truyen_agent/text_norm.py` | Sửa | Chuẩn hóa `…`, cặp `"..."` → `“...”`, `'...'` → `‘...’` bảo toàn apostrophe, dọn dòng phân cách cuối chương |
| `ARCHITECTURE.md`, `README.md` | Sửa | Tài liệu hóa `v2.9` + `ADR-0010` và hướng dẫn vận hành Zero-Config |

---

## 6. Kế Hoạch Kiểm Thử & Tiêu Chí Nghiệm Thu

1. **Unit Tests (100% offline):**
   - `tests/test_session_budget.py`: kiểm tra `estimate_chapter_cost` cho chương thông báo `50` chữ vs đại chương `13,600` chữ, hiệu chỉnh từ `telemetry_depth`, ngưỡng `120_000` xoay phiên, quy tắc luôn chạy tối thiểu 1 chương với siêu đại chương `> 40,000` chữ, mid-session probe triggers (`headroom < 0.08` hoặc `wall >= 420s`), và fallback khi `explicit_batch_size` được truyền.
   - `tests/test_glossary.py`: kiểm tra `write_session_glossary_context` quét gộp qua nhiều chương tương lai, `write_delta_glossary_context` trả `None` khi không có thay đổi và chỉ trả term mới/backfill khi có phát sinh từ đầu phiên.
   - `tests/test_translation.py`: kiểm tra `normalize_cjk_punctuation()` đồng bộ `...` / `……` → `…`, `"..."` → `“...”` (giữ nguyên dòng lẻ ngoặc), `'...'` → `‘...’` (bảo toàn `O'Connor`, `H'Mông`), cắt bỏ dòng `…` / `---` cuối chương nhưng giữ phân cảnh giữa chương, và dọn file `session-glossary-context` / `delta-glossary-context` sau promote.
   - `tests/test_orchestrator_translation_graph.py`: kiểm tra tích hợp `translate_node` mở 1 phiên cho cửa sổ lookahead, gửi `prev_tail_path: null` + delta/null `glossary_context_path` ở `Turn 2..K`, probe `/usage` giữa phiên mà không đóng session khi sát sàn, và vẫn hỗ trợ `batch_size=1,2,5` tường minh trong các bài test hiện hữu.
2. **Quality Gates:**
   - `uv lock --check`, `uv run ruff check ...`, `uv run ruff format --check ...`, `uv run python tools/sync_harness_adapters.py --check`, và `uv run python -m pytest -q` pass 100% (không làm hỏng `books/*` hiện có).
3. **Kiểm chứng thực tế cuối cùng (tùy chọn sau khi code xong):**
   - Chạy thử trên 1 khúc truyện chương dài/biến thiên (như 10–15 chương đầu `shu-shi-shou-ce` hoặc clone test) để xác nhận `cache_hit_ratio`, kích thước phiên tự co giãn đúng dự kiến, `Turn 2..K` truyền `prev_tail_path: null` & `delta/null`, và toàn bộ văn bản xuất bản dùng thống nhất `“...”` và `…`.
