# Thiết Kế Kiến Trúc v2.9.0: Zero-Config Adaptive Session, Zero-Redundancy Context, Typography & Unattended `-y` Gates

- **Ngày:** 2026-11-28
- **Phiên bản mục tiêu:** `2.9.0` (`Architecture v2.9` — `ADR-0010`)
- **Nền tảng kế thừa:** `v2.8.0` (`UltraQuotaGuard`, `AgyStreamSession`, `Gemini 4` tiered routing, Pronoun-Anchored Glossary)
- **Mục tiêu cốt lõi:** Tự động co giãn kích thước phiên dịch ấm `AgyStreamSession` theo ngân sách token/ngữ cảnh thực tế của từng truyện (loại bỏ cấu hình cứng theo số chương), khử hoàn toàn dữ liệu đọc thừa ở các lượt ấm (`Turn 2..K`), phân tầng glossary cho truyện nghìn chương, chuẩn hóa đồng bộ typography cho EPUB/Kindle (`.azw3`), và mở thông luồng chạy `-y` không bị dừng giả trên dữ liệu sạch thực tế.

---

## 1. Bối Cảnh & Động Lực Thực Nghiệm

Qua dữ liệu đo thực tế trên 15 kho truyện trong `books/` và log telemetry `run_summary.json` từ `v2.8.0` (*Tiên Phủ Trường Sinh*, *Tiên Công Khai Vật*, *Vạn Cổ Đệ Nhất Thần*, *Kiếm Đạo Đệ Nhất Tiên*), kiến trúc batch cố định theo số chương (`batch_size=5`) và các cổng `-y` hiện tại bộc lộ 4 điểm cần nâng cấp:

1. **Độ dài chương biến thiên cực mạnh cả giữa các truyện lẫn trong cùng một truyện:**
   - `quan-zhi-fa-shi`: trung bình `~2,221` chữ Hán (`9.4 KB` tiếng Việt/chương).
   - `kiem-dao-de-nhat-tien`: trung bình `~3,181` chữ Hán (`15.9 KB` tiếng Việt/chương).
   - `van-co-de-nhat-than`: `2,783–5,640` chữ Hán (`19.9 KB` tiếng Việt/chương).
   - `gou-zai-chu-sheng-mo-men-dang-ren-cai`: dao động từ **`26` chữ Hán** (thông báo ngắn) tới **`8,309` chữ Hán** (`41.4 KB` tiếng Việt).
   - `mo-ri-zhang-lang`: `1,372–8,618` chữ Hán (`44.2 KB` tiếng Việt).
   - `shu-shi-shou-ce`: trung bình `3,208` chữ Hán, nhưng có đại chương tới **`13,667` chữ Hán** (`61.9 KB` tiếng Việt — 1 chương nặng bằng 6 chương thường).
2. **Dư địa ngữ cảnh Gemini 4 lớn hơn nhiều so với tải hiện tại:**
   Telemetry *Kiếm Đạo Đệ Nhất Tiên* cho thấy cuối batch 5 chương, độ sâu ngữ cảnh thực của phiên mới đạt `~85k–95k` tokens (chưa tới 10% cửa sổ 1M+ của Gemini 4), trong khi **Lượt 1 mở phiên mới** tốn **`48k–53k` uncached input** và **`5,400–9,750` thinking tokens** (`50s–64s`), còn **Lượt 2..5 phiên ấm** chỉ tốn **`13.8k–17.3k` input** và **`531–1,274` thinking tokens** (`32s–42s`).
   Ngược lại, tại `Ch.25` ghi nhận một lần trượt cache cục bộ (`input` tăng lên `115.5k`, cache còn `61.4%`), và ở `Ch.12` ghi nhận một lượt vọt `13` steps làm `cache_read` tích lũy lên `268k` rồi `Ch.13` trở lại `190k` — chứng minh cần dùng **ngân sách ngữ cảnh an toàn (`~120k` tokens)** với công thức **hiệu chỉnh theo từng lượt (`per-turn`)** thay vì kéo phiên vô hạn hay ghim trần `max` vĩnh viễn theo 1 lượt ngoại lệ.
3. **Trùng lặp đọc ngữ cảnh ở Lượt 2..K & khác biệt dấu câu giữa hai tier model:**
   - Ở `Turn 2..K`, agent vẫn phải `view_file(prev_tail_path)` (đọc lại 1,800 ký tự mà chính phiên đó vừa viết ra cách đó vài giây trong KV-cache) và `view_file(chuong-NNNN-glossary-context.yaml)` (nạp lại hàng chục thuật ngữ đã xuất hiện từ chương trước). Khi truyện dài `1,000–2,000+` chương (`2,500–4,000+` thuật ngữ), cần phân tầng session glossary ở Lượt 1 để không làm phình ngữ cảnh mở đầu.
   - Kiểm chứng trên toàn bộ `70` chương dịch thật (`2,332` dòng hội thoại) cho thấy **`0 / 2,332` dòng bị lẻ dấu `"` hoặc `'`**. Tuy nhiên Ch.1–5 dùng `“...”` và `…`, còn từ Ch.6 trở đi `gemini-4-hydrogen-medium` xuất `"..."` và `...`, kèm các dòng phân cách mồ côi cuối chương.
4. **Cảnh báo giả chặn cờ `-y` trên truyện thực tế:**
   Cả 3 bộ truyện chạy thực tế hôm nay (*Tiên Công Khai Vật*, *Vạn Cổ Đệ Nhất Thần*, *Kiếm Đạo Đệ Nhất Tiên*) đều bị dừng ở `crawl_approval` khi chạy `-y` chỉ vì tác giả gõ trùng số chương hoặc thêm ngoại truyện ngoài phạm vi `--limit N`, hoặc vì chương thông báo ngắn/dòng ngày tháng cuối chương không có dấu chấm câu dù bản gốc cũng vậy.

### Nguyên tắc thiết kế cốt lõi (First Principles & YAGNI)

- **Tận dụng Context ở Chiều Đọc (Prefix Cache), giữ nguyên 1 chương / 1 lượt ở Chiều Viết:** Không gộp nhiều chương vào 1 lần sinh `output` vì trần sinh văn học tự nhiên là `5k–8k` output tokens/chương; gộp output gây nén/tóm tắt (*lazy compression*) và tăng bán kính lỗi retry.
- **Không bổ sung bước LLM Arc Audit cho mục đích đọc giải trí cá nhân:** Toàn bộ lỗi ảnh hưởng trải nghiệm đọc (sót chữ Hán, lệch đại từ hiện đại, xung đột tên nhân vật chính, mất cân đối dấu ngoặc) đã được khóa sạch bằng quy tắc tất định + Pronoun-Anchored Glossary với `0` chi phí LLM phụ.
- **Giữ `seed_chapters = 3` (`gemini-4-neon-medium`) làm mặc định:** Chấp nhận chậm hơn ~3 phút đúng 1 lần duy nhất lúc mở sách để neo chắc dàn nhân vật, `narrator_pronoun`, `dialogue_pronouns`, và giọng văn gốc trước khi chuyển sang các phiên ấm `gemini-4-hydrogen-medium` dài suốt bộ truyện.
- **Zero-Config Mặc Định:** Loại bỏ `DICH_TRUYEN_TRANSLATION_BATCH_SIZE` khỏi `.env` / `.env.example`, không thêm biến đếm chương mới (`DICH_TRUYEN_SESSION_MAX_CHAPTERS`). Mọi cơ chế điều phối tự thích nghi bằng dữ liệu vật lý thực tế.

---

## 2. Thành Phần 1 — Zero-Config `AdaptiveSessionController`

Đặt tại module mới `src/dich_truyen_agent/orchestrator/session_budget.py`.

### 2.1. Công thức ước lượng động & hiệu chỉnh Per-Turn theo Telemetry thật

Các hằng số chuẩn hiệu chỉnh cho **Gemini 4 (`Neon` + `Hydrogen`)** trên `agy 1.5.18`:

| Hằng số | Giá trị | Ý nghĩa vật lý |
| --- | :---: | --- |
| `BASE_SESSION_FIXED_TOKENS` | `14_000` | Nền cố định Lượt 1 (`translator.md`, `style.yaml`, system rules) không tính glossary |
| `FIXED_TURN_FRAMING_TOKENS` | `2_200` | Chi phí khung tool-call tối thiểu mỗi lượt (`view_file`, `write_to_file`, JSON output). Bảo đảm chuỗi chương siêu ngắn (`50–200` chữ) không bao giờ lặp vô hạn |
| `CJK_TOKEN_WEIGHT` | `2.8` | Trọng số tiêu chuẩn trên mỗi ký tự Hán của `raw` (bao gồm input + output tiếng Việt + lịch sử giữ lại) |
| `TARGET_SESSION_CONTEXT_TOKENS` | `120_000` | Ngưỡng ngân sách ngữ cảnh tối đa trước khi chủ động xoay sang phiên ấm mới |
| `TIGHT_QUOTA_HEADROOM` | `0.08` | Biên an toàn so với sàn quota (`remaining - floor < 0.08`) kích hoạt probe giữa phiên |
| `MAX_UNPROBED_WALL_SECONDS` | `420.0` | Giới hạn thời gian chạy giữa hai lần probe `/usage` trong một phiên kéo dài |

Khởi tạo nền động ở Lượt 1 dựa trên kích thước thực của `session-glossary-context.yaml`:
```python
def compute_base_session_overhead(session_glossary_chars: int = 0) -> int:
    return BASE_SESSION_FIXED_TOKENS + (max(0, session_glossary_chars) // 3)

def count_cjk_chars(text: str) -> int:
    return len(CJK_IDEOGRAPH_RE.findall(text))

def estimate_chapter_cost(raw_cjk_chars: int) -> int:
    return FIXED_TURN_FRAMING_TOKENS + int(max(0, raw_cjk_chars) * CJK_TOKEN_WEIGHT)
```

Sau mỗi lượt dịch thành công (khi có `AgyStreamSession` telemetry — nhớ dùng **delta usage** của riêng lượt hiện tại vì `agy` trả delta đã quy chuẩn trên `HarnessRunResult.usage`), hiệu chỉnh độ sâu ngữ cảnh **cho riêng lượt hiện tại** (tránh một lượt ngoại lệ nhiều tool steps như `Ch.12` đẩy trần vĩnh viễn cho các lượt sau):
```python
rounds = max(2, round((res.step_count or 9) / 3))
current_turn_depth = (delta_input_tokens + delta_cache_read_tokens) // rounds
est_cumulative += current_chapter_est_cost
effective_context_tokens = max(est_cumulative, current_turn_depth)
```
*(So với `est_cumulative` từng bước: nếu `agy` ở lượt kế tiếp trở lại nhịp `rounds` bình thường, `current_turn_depth` tự hạ về thực tế và `effective_context_tokens` không bị khóa cứng ở đỉnh ngoại lệ cũ.)*

### 2.2. Quy tắc xoay phiên & Checkpoint LangGraph

1. Ở trạng thái khởi tạo phiên (`session_turns == 0`), `est_cumulative = compute_base_session_overhead(glossary_chars)` và `effective_context_tokens = est_cumulative`.
2. **Luôn cho phép dịch tối thiểu `1` chương trong mỗi phiên**, kể cả khi một siêu đại chương đơn lẻ có `estimate_chapter_cost(cjk) > 120_000` (chỉ áp dụng điều kiện ngắt từ chương thứ 2 trở đi: `session_turns >= 1`).
3. Trước khi khởi chạy chương kế tiếp:
   - Nếu chế độ cố định tường minh được truyền (`explicit_batch_size is not None`): dừng batch khi `translated_in_batch >= explicit_batch_size`.
   - Nếu ở chế độ **Adaptive mặc định** (`batch_size is None`): đọc nhanh `raw` chương kế tiếp (hoặc `0` nếu là trạng thái kết thúc) để tính `next_cost = estimate_chapter_cost(next_cjk)`. Nếu `effective_context_tokens + next_cost > TARGET_SESSION_CONTEXT_TOKENS`:
     - Đóng `AgyStreamSession` hiện tại (`_close_session()`, đồng thời xóa sạch `session_glossary_baseline`).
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

---

## 3. Thành Phần 2 — Zero-Redundancy Warm Context (`Tiered Lookahead + Delta`)

Đặt logic dựng context vào `src/dich_truyen_agent/glossary.py` và điều phối tại `translate_node` trong `src/dich_truyen_agent/orchestrator/graph.py`.

### 3.1. Cửa sổ Lookahead & Phân tầng Session Glossary (`Turn 1` / Cold-Start)

Khi mở phiên mới (`session_turns == 0`, hoặc `not supports_stream` khi chạy one-shot):

1. **Dự phóng cửa sổ chương cùng model (`plan_session_window`):**
   Quét tuần tự từ `chapter_id` trở đi các chương `PENDING` kế tiếp có **cùng model phân giải** (ví dụ cùng `gemini-4-hydrogen-medium` hoặc cùng `gemini-4-neon-medium` ở đoạn seed `1..3`) cho tới khi tổng ngân sách ước lượng vượt `TARGET_SESSION_CONTEXT_TOKENS` (hoặc tối đa `explicit_batch_size` chương nếu có). Kết quả là danh sách `window_raw_paths: list[Path]` (ví dụ `[Ch.6..Ch.14]`).
2. **Ghi Session Glossary phân tầng (`write_session_glossary_context`, trần `MAX_SESSION_GLOSSARY_TERMS = 120`):**
   Để bảo đảm không phình ngữ cảnh khi truyện lên tới chương `500–2,000+` (`2,500–4,000+` thuật ngữ trong `glossary.yaml`):
   - **Nhóm bắt buộc (Priority 1):** Mọi term xuất hiện trong `raw` của **chương mở đầu phiên `c_1`** — luôn nạp đầy đủ 100%, không bị cắt bớt.
   - **Nhóm cốt lõi cửa sổ (Priority 2, lấp đầy tối đa tới `120` mục cho phần còn lại `[c_2..c_k]`):** Xếp hạng và chọn các term xuất hiện trong `[c_2..c_k]` theo thứ tự ưu tiên:
     1. `is_canonical == True`
     2. `category == "character"` (giữ sẵn mạch nhân vật và `narrator_pronoun` / `dialogue_pronouns`)
     3. Tần suất xuất hiện nhiều chương nhất trong `[c_2..c_k]` (ưu tiên lặp `>= 2` chương, giảm dần theo số chương)
   - Những thuật ngữ phụ/vật phẩm lẻ chỉ xuất hiện 1 lần ở `c_2..c_k` (nếu vượt trần `120` mục) **không bị bỏ sót** — chúng sẽ tự động chảy qua `delta-glossary` đúng tại lượt dịch chương có chứa nó.
   - Ghi ra file `staging/chuong-{chapter_id:04d}-session-glossary-context.yaml` (dùng cùng schema `GlossaryContext` chuẩn) và tính `glossary_chars` để cập nhật `compute_base_session_overhead(glossary_chars)`.
   - Lưu lại bản chụp `session_glossary_baseline: dict[str, tuple[str, str | None, str | None, str | None, tuple[str, ...]]]` **chỉ gồm đúng các term đã được nạp vào file session glossary** (ánh xạ `term -> (translation, narrator_pronoun, dialogue_pronouns, note, tuple(rejected_aliases))`).
3. **Nối mạch đầu phiên (`prev_tail_path`):**
   Với `chapter_id > 1`, giữ nguyên việc cấp `prev_tail_path` mở rộng tối đa **`3,000` ký tự** cuối của chương `N-1`.

### 3.2. Ngữ cảnh Tinh gọn Tuyệt đối ở Lượt Ấm (`Turn 2..K`) & Reset An Toàn

Từ lượt thứ 2 trở đi trong **cùng phiên ấm đang mở** (`supports_stream and session_turns >= 1`):

1. **`prev_tail_path = None` (`null` trong prompt):**
   Toàn bộ 100% văn bản tiếng Việt của Chương `N-1` đã nằm trực tiếp trong lịch sử `write_to_file` ở lượt liền trước (đã được cache sẵn). Bỏ `prev_tail_path` ở `Turn 2..K` loại bỏ hoàn toàn 1 lệnh `view_file` và tránh nạp lặp `1,800` ký tự đã có.
2. **Delta Glossary (`write_delta_glossary_context`):**
   - Gọi `build_chapter_glossary_context(workspace_root, chapter_id, raw_text)` cho chương `N`.
   - Lọc giữ lại **CHỈ những term** thỏa một trong hai điều kiện so với `session_glossary_baseline`:
     - Term chưa từng có trong `session_glossary_baseline` (mới sinh/backfill từ đầu phiên tới `N-1`, hoặc term phụ chưa nằm trong 120 mục cốt lõi lúc mở phiên); HOẶC
     - Giá trị tuple `(translation, narrator_pronoun, dialogue_pronouns, note, tuple(rejected_aliases))` vừa được cập nhật / backfill / thêm `rejected_aliases` so với lúc nạp đầu phiên.
   - Nếu tập delta **không rỗng**: ghi `staging/chuong-{chapter_id:04d}-delta-glossary-context.yaml`, cập nhật `session_glossary_baseline` với các bản ghi mới/cập nhật này, và truyền đường dẫn file delta làm `glossary_context_path`.
   - Nếu tập delta **rỗng**: **không tạo file**, truyền `glossary_context_path: null`! Khi đó prompt ở Lượt `2..K` chỉ còn đúng 1 tệp đầu vào (`raw_path`).
3. **Reset `session_glossary_baseline` trong `_close_session()` & Bảo toàn kiểm tra `rejected_aliases`:**
   - Bất kỳ lúc nào phiên đóng (`_close_session()` khi xoay phiên, hết batch, đổi model tier ở Ch.4, hay gặp lỗi/retry `attempt >= 2`), `session_glossary_baseline` và `active_session_glossary_paths` bắt buộc phải được reset về rỗng để phiên kế tiếp dựng lại từ đầu chính xác.
   - Kiểm tra `rejected_aliases` nội bộ trong `promote_chapter_translation()` (`validate_staged_glossary_consistency()` ở `glossary.py`) vẫn chạy độc lập dựa trên `build_chapter_glossary_context()` toàn phần nên không bị ảnh hưởng khi agent nhận `glossary_context_path: null` hoặc file delta.
4. **Dọn dẹp rác Staging (`workspace.py`):**
   `promote_chapter_translation()` dọn sạch `*-session-glossary-context.yaml` và `*-delta-glossary-context.yaml` cùng với `*-glossary-context.yaml`, `*-prev-tail.txt`, và `attempt-*` sau khi promote thành công (và dọn các file session còn sót khi đóng phiên).

### 3.3. Quyền `--settings` & Hướng dẫn Translator (`.harness/source/agents/translator.md`)

- **Kiểm tra `--settings` (`runners/agy.py`):** `read_file({ws_read})` đã cho phép đọc toàn bộ các file context trong `staging/`, không cần nới rộng quyền ghi.
- **Cập nhật `.harness/source/agents/translator.md` & `_build_translation_prompt()` (`graph.py`):**
  - Cho phép `glossary_context_path` mang giá trị `null` ở Lượt `2..K`: *"Skip `view_file` on any input field whose value is `null` (reusing the session glossary and prior translated chapter already in your conversation history)."*
  - Khi `glossary_context_path` không `null` ở Lượt `2..K`, giải thích rõ đây là các thuật ngữ **bổ sung/cập nhật (delta)** cần áp dụng kết hợp cùng bảng glossary đầu phiên.
  - Giữ nguyên tuyệt đối các ràng buộc test trong `tests/test_harness_source_contract.py` (không chứa chuỗi cấm `glossary_path` hoặc `Step 9 - Self-review`, giữ đủ các marker bắt buộc).

---

## 4. Thành Phần 3 — Deterministic Kindle/EPUB Typography Polish (`text_norm.py` & `qa.py`)

Bổ sung hoàn thiện chuẩn trình bày xuất bản ngay trong `normalize_cjk_punctuation()` tại `src/dich_truyen_agent/text_norm.py` (chạy tất định trước khi tính SHA-256 lúc `promote_chapter_translation()`):

1. **Chuẩn hóa dấu chấm lửng (Unicode Ellipsis):**
   - Ánh xạ `……` (`\u2026\u2026`), chuỗi `…{2,}`, và chuỗi ba chấm ASCII `\.{3,}` (sau khi đã stash URL `http(s)://...`) về ký tự đơn `…` (`\u2026`).
   - Bảo đảm khoảng trắng chuẩn sau `…` nếu liền sau là chữ cái/số mà không phải dấu đóng ngoặc hay kết câu.
2. **Chuẩn hóa ngoặc kép thẳng sang ngoặc cong xuất bản theo từng dòng (`"..."` → `“...”`):**
   - Xử lý độc lập **trên từng dòng** (bỏ qua dòng 1 tiêu đề `# ...` và URL đã stash).
   - Chỉ chuyển đổi khi số lượng dấu `"` còn lại trên dòng đó là **số chẵn `>= 2`** (tuyệt đối không chuyển trên dòng có số lượng dấu `"` lẻ để tránh đảo ngược dấu mở/đóng dây chuyền; thực tế đo trên `2,332` dòng hội thoại qua 70 chương cho tỷ lệ chẵn `100%`).
   - Ghép theo cặp thứ tự chẵn/lẻ: dấu thứ 1 → `“`, dấu thứ 2 → `”`, v.v.
3. **Chuẩn hóa ngoặc đơn thẳng sang ngoặc đơn cong (`'...'` → `‘...’`) mà không làm hỏng apostrophe:**
   - Trước khi đếm cặp `'`, che bảo vệ mọi apostrophe nằm giữa ký tự chữ (`(?<=\w)'(?=\w)`, ví dụ `O'Connor`, `H'Mông`, `rock'n'roll`, `It's`).
   - Với các dấu `'` còn lại trên dòng: nếu tổng số lượng là **số chẵn `>= 2`**, ghép cặp theo thứ tự chẵn/lẻ (`‘`, `’`); nếu lẻ → giữ nguyên dòng đó an toàn.
   - Khôi phục nguyên vẹn các apostrophe đã che.
4. **Dọn dòng phân cách mồ côi cuối chương:**
   - Sau khi chuẩn hóa từng dòng và ghép thành văn bản, cắt bỏ các dòng không rỗng ở **cuối phần thân chương** (tuyệt đối không đụng các dòng phân cảnh nằm giữa chương) khớp regex `^\s*(?:[….\-*=~_—]{2,}|…|\(\s*\))\s*$`, giữ kết thúc văn bản gọn gàng bằng 1 ký tự `\n`.
5. **Kiểm tra cân đối ngoặc cong trong `qa.py`:**
   - Bổ sung kiểm tra `“ vs ”` và `‘ vs ’` (bỏ qua apostrophe nội từ `(?<=\w)’(?=\w)`) vào mục `# D. Completeness: unbalanced quotes and brackets` của `run_qa_check()` bên cạnh `""`, `「」`, `『』`, `()`.

---

## 5. Thành Phần 4 — Tinh Chỉnh Cổng `-y` Chạy Thông Suốt Bộ Truyện Lớn (`crawl_reports.py`, `qa.py`, `models.py`)

Mục tiêu: Giữ nguyên toàn bộ **blockers thật** (lỗi tải, mất trang, anti-bot/HTML rác, đứt chương thiếu file, sót chữ Hán, xung đột glossary, lỗi độ dài bất thường), đồng thời loại bỏ 3 cảnh báo giả từng làm `-y` dừng vô ích trên dữ liệu sạch thực tế.

### 5.1. `CrawlReport.catalog_notes` & Phân loại cảnh báo ở `build_crawl_report()`

1. **Mở rộng model `CrawlReport` (`src/dich_truyen_agent/models.py`):**
   - Thêm trường `catalog_notes: list[str] = Field(default_factory=list)` (tương thích ngược với file `crawl.yaml` cũ).
2. **Bảo toàn tuyệt đối hợp đồng `blockers` trong `crawler.py`, `scope.py`, `crawl_batch.py`:**
   - Không sửa logic trả về `blockers` của `validate_discovered_catalog()` (`duplicate source URL`, `duplicate source ID`, `clear numeric chapter gaps` không đi kèm duplicate, hay `zero chapters`). Các test trong `tests/test_crawler.py` và `tests/test_scoped_crawl.py` giữ nguyên `100%`.
3. **Định tuyến thông tin tham khảo ở `build_crawl_report()` (`src/dich_truyen_agent/crawl_reports.py`):**
   - Các lệch đánh số tiêu đề từ tác giả/web nguồn (cả ở `full_source_val` lẫn `cat_val`):
     - `duplicate chapter ordinal: ...`
     - `clear numeric chapter gaps: ...` (khi nằm ở `warnings`, tức đã phân loại non-blocking kèm duplicate)
     - `chapter ordinals are not strictly increasing`
     - `... chapters do not have parsed ordinals`
     → Được ghi vào `CrawlReport.catalog_notes` (không đưa vào `CrawlReport.warnings` để tránh chặn `-y` trên cả chạy `--limit N` lẫn chạy full bộ 1.500 chương).
   - **Chương ngắn hợp lệ (`0 < char_len < 300`):**
     - Nếu `char_len >= active_profile.validation.min_chapter_characters` VÀ `residue == []` (ví dụ thông báo 163 ký tự đã vượt ngưỡng hợp lệ của `crawl-profile.yaml` và sạch HTML/anti-bot): ghi `f"Chapter {tc.chapter_id} short author note ({char_len} chars)"` vào `CrawlReport.catalog_notes` thay vì `warnings`.
     - Nếu `char_len < active_profile.validation.min_chapter_characters` hoặc `residue` khác rỗng: **vẫn giữ trong `CrawlReport.warnings`** để `-y` dừng kiểm tra.

### 5.2. QA Dấu Kết Câu Theo Bản Gốc (`src/dich_truyen_agent/qa.py`)

Trong mục `# E. Completeness: missing terminal punctuation` của `run_qa_check()`:
- Thay vì gắn warning mù mọi chương không kết bằng `. ! ? …` (gây dừng giả ở chương kết bằng ngày tháng `22/4/2024` hoặc danh sách độc giả `325. ...`), kiểm tra đối chiếu với bản `raw_text` gốc (nếu đọc được):
  - Bỏ qua các dấu đóng ngoặc cuối chuỗi ở cả `vi_text` lẫn `raw_text` (`"`, `”`, `’`, `'`, `」`, `』`, `》`, `〉`, `)`, `]`, `}`).
  - Chỉ phát warning `"Chapter translation is missing terminal punctuation..."` khi:
    1. Không có `raw_text` (`raw_text is None`); HOẶC
    2. Bản gốc `raw_text` **có kết thúc bằng dấu kết câu** (`.`, `!`, `?`, `…`, `。`, `！`, `？`, `~`, `～`); HOẶC
    3. Bản dịch đồng thời bị hụt tỷ lệ độ dài bất thường (`cjk_chars >= 100` và `ratio < 1.8`).
- Nếu bản gốc tự thân không có dấu kết câu (như chữ ký/ngày tháng/danh sách vinh danh) và bản dịch giữ trọn độ dài → không phát warning giả.

---

## 6. Phạm Vi Thay Đổi File & Version `2.9.0`

| Tệp | Hành động | Nội dung chính |
| --- | --- | --- |
| `pyproject.toml`, `src/dich_truyen_agent/__init__.py`, `uv.lock` | Sửa | Nâng version lên `2.9.0` (`CrawlSettings.user_agent` tự động cập nhật `dich-truyen-agent/2.9.0`) |
| `.env.example`, `.env` | Sửa | Bỏ `DICH_TRUYEN_TRANSLATION_BATCH_SIZE` khỏi cấu hình mặc định (chuyển sang Zero-Config Adaptive) |
| `src/dich_truyen_agent/models.py`, `orchestrator/models.py`, `cli.py` | Sửa | `batch_size: int | None = None` mặc định, `resolve_batch_size()`, và `CrawlReport.catalog_notes` |
| `src/dich_truyen_agent/orchestrator/session_budget.py` | Tạo mới | `AdaptiveSessionController`, `compute_base_session_overhead`, `estimate_chapter_cost`, hiệu chỉnh per-turn telemetry, `plan_session_window`, mid-session probe triggers |
| `src/dich_truyen_agent/glossary.py`, `workspace.py` | Sửa | `write_session_glossary_context()` (phân tầng trần `120` mục), `write_delta_glossary_context()`, dọn file session/delta staging |
| `src/dich_truyen_agent/orchestrator/graph.py` | Sửa | Tích hợp `AdaptiveSessionController`, mid-session quota probe không đóng phiên, Lookahead + Delta glossary, `prev_tail_path = null` ở `Turn 2..K`, reset `session_glossary_baseline` trong `_close_session()` |
| `.harness/source/agents/translator.md`, `.harness/source/**`, adapters | Sửa | Hỗ trợ `glossary_context_path: null` và `prev_tail_path: null` ở `Turn 2..K`; chạy `tools/sync_harness_adapters.py` |
| `src/dich_truyen_agent/text_norm.py` | Sửa | Chuẩn hóa `…`, cặp `"..."` → `“...”`, `'...'` → `‘...’` bảo toàn apostrophe, dọn dòng phân cách cuối chương |
| `src/dich_truyen_agent/crawl_reports.py`, `src/dich_truyen_agent/qa.py` | Sửa | `CrawlReport.catalog_notes` cho lệch ordinal ngoài/trong scope & chương ngắn đạt chuẩn profile; QA cân bằng `“”` / `‘’` và đối chiếu dấu kết câu theo bản `raw` gốc |
| `ARCHITECTURE.md`, `README.md` | Sửa | Tài liệu hóa `v2.9` + `ADR-0010` và hướng dẫn vận hành Zero-Config |

---

## 7. Kế Hoạch Kiểm Thử & Tiêu Chí Nghiệm Thu

1. **Unit Tests (100% offline):**
   - `tests/test_session_budget.py`: kiểm tra `estimate_chapter_cost` cho chương thông báo `50` chữ vs đại chương `13,600` chữ, `compute_base_session_overhead`, hiệu chỉnh per-turn `current_turn_depth` (đảm bảo một lượt nhiều steps không ghim trần sai cho lượt sau), ngưỡng `120_000` xoay phiên, quy tắc luôn chạy tối thiểu 1 chương với siêu đại chương `> 40,000` chữ, mid-session probe triggers (`headroom < 0.08` hoặc `wall >= 420s`), và fallback khi `explicit_batch_size` được truyền.
   - `tests/test_glossary.py`: kiểm tra `write_session_glossary_context` ưu tiên term của chương mở đầu + `is_canonical` + `character` + lặp `>= 2` chương với trần `120` mục, và `write_delta_glossary_context` trả `None` khi không có thay đổi mới hoặc tự động phát các term phụ/backfill đúng tại chương dùng tới nó.
   - `tests/test_translation.py`: kiểm tra `normalize_cjk_punctuation()` đồng bộ `...` / `……` → `…`, `"..."` → `“...”` (giữ nguyên dòng lẻ ngoặc), `'...'` → `‘...’` (bảo toàn `O'Connor`, `H'Mông`), cắt bỏ dòng `…` / `---` cuối chương nhưng giữ phân cảnh giữa chương, và dọn file `session-glossary-context` / `delta-glossary-context` sau promote.
   - `tests/test_crawl_reports.py` & `tests/test_qa.py`: kiểm tra `CrawlReport.catalog_notes` chứa lệch ordinal & chương ngắn `>= min_chapter_characters` sạch rác (còn `warnings` giữ chương `< min_chapter_characters` hoặc dính residue); kiểm tra QA cảnh báo `“”`/`‘’` lệch và đối chiếu dấu kết câu theo bản gốc (không cảnh báo ngày tháng/danh sách khi bản gốc không có dấu kết câu, nhưng vẫn cảnh báo nếu bản gốc có dấu kết câu mà bản dịch bị thiếu).
   - `tests/test_orchestrator_translation_graph.py`: kiểm tra tích hợp `translate_node` mở 1 phiên cho cửa sổ lookahead, gửi `prev_tail_path: null` + delta/null `glossary_context_path` ở `Turn 2..K`, reset `session_glossary_baseline` trong `_close_session()`, probe `/usage` giữa phiên mà không đóng session khi sát sàn, và vẫn hỗ trợ `batch_size=1,2,5` tường minh trong các bài test hiện hữu.
2. **Quality Gates:**
   - `uv lock --check`, `uv run ruff check ...`, `uv run ruff format --check ...`, `uv run python tools/sync_harness_adapters.py --check`, và `uv run python -m pytest -q` pass 100% (không làm hỏng `books/*` hiện có).
3. **Kiểm chứng thực tế cuối cùng (tùy chọn sau khi code xong):**
   - Chạy thử 1 lệnh `-y` trực tiếp từ URL nguồn mới trên `piaotia` (hoặc khúc truyện dài biến thiên độ dài chương) để xác nhận: `-y` tự duyệt thông suốt qua cả `crawl_approval` lẫn `qa_approval`, kích thước phiên tự co giãn đúng theo độ dài chương, `Turn 2..K` truyền `prev_tail_path: null` & `delta/null`, và toàn bộ văn bản xuất bản dùng thống nhất `“...”` và `…`.
