# v2.13.1 — Single-Writer Streaming QA, Gia cố Local Pre-QA, Pass 2 Ngoại lệ & Nghiệm thu `v2131`

**Ngày thiết kế:** `2026-12-30` · **Mốc đối chiếu:** `1c3d03f` · **Phạm vi:** Nối tiếp báo cáo nghiệm thu `v2.13` ([2026-12-30-v2130-easy-v2-acceptance.md](../../benchmarks/2026-12-30-v2130-easy-v2-acceptance.md))

---

## 1. Bối cảnh, Mục tiêu & Ranh giới Bảo toàn

### 1.1. Nguyên nhân dừng ở Gate 2 của `v2.13`

Ở đợt nghiệm thu `v2130` (commit `f194c8b`), `easy-v2` đã chứng minh:
- **Gate 1 (`dev 15`):** PASS 100% cổng §9 (`local=7.82`, `hybrid=8.28`, `agy=9.09`, `gap=0.81`, `errors=3 <= 4`, `cost_ratio=11.27%`, `throughput_ratio=93.24%`).
- **Cổng OOD (`router_decisions.json`):** `0` báo động giả trên 3 truyện Trung; chặn đúng *Thuật Sư Sổ Tay* (`transliteration_dots`: `med=0.432`, `p90=0.773`, probe `4–8` có `15` lỗi cuối → `agy`).
- **`cross:kiem-dao-de-nhat-tien` (`4–8`):** PASS 100% (`cost_ratio=11.13%`, `throughput_ratio=91.47%`).

Tuy nhiên Gate 2 chưa đạt do 2 nhóm:
1. **`eval` (*Cẩu Tại* mới `220–224`, `950–954`, `1320–1324`):**
   - `ch. 220` (`L=6.40, 6 lỗi` → `H=7.50, 2 lỗi, brackets_ok=False` — đủ `7/7` cặp `[…]` nhưng sai nội dung/số bên trong ngoặc).
   - `ch. 223` (`1 lỗi`), `ch. 1320` (`1 lỗi`), `ch. 1321` (`2 lỗi`) đẩy `errors=6 > agy_errors=1` và `gap=1.06 > 1.0`.
   - `ch. 1322` (`author_note`) bị escalate thẳng lên cloud (`+111,371` token / `+22.1s`) do `verify_author_note_fidelity` báo thiếu số `90` mà chưa thử 1 lượt sửa local trước (nếu không escalate, `eval` đạt `cost_ratio=9.44%` và `throughput_ratio=90.96%`).
2. **`cross:mo-ri-zhang-lang` (`600–604`):** `gap=1.026` (`> 1.000` đúng `0.026`) và `throughput_ratio=82.63%` vì lô 3 chương `final_qa` kéo dài `30.9s` sau khi dịch xong trong khi `L0` (không có `final_qa`) chỉ mất `14.1s` đào glossary.

Ngoài ra, rà mã nguồn phát hiện 2 lỗi âm thầm quan trọng trong `final_qa.py`:
- `validate_bilingual_patch()` đang **hủy toàn bộ patch của cả chương** (`return None`) nếu 1 dòng lẻ bị vướng `rejected_aliases` hoặc nếu chương còn sót 1 ngoặc lệch số từ bản nháp local (`src_bk_nums != tgt_bk_nums`).
- Prompt `final_qa` đang hardcode `"cho tiểu thuyết tiên hiệp"` kể cả khi dịch mạt thế (`mat_the`) hay đô thị (`do_thi`).

### 1.2. Mục tiêu của `v2.13.1` (Lựa chọn A)

Giữ nguyên revision `easy-v2` (tương thích ngược `easy-v1`), kết hợp **4 khối cải tiến độc lập**:
1. **Gia cố Local Pre-QA:** Local 1-turn retry cho `author_note` trước khi escalate cloud + kiểm tra/sửa local xác định cho cặp ngoặc `【…】` → `[…]`.
2. **Nâng chất lượng & tốc độ `final_qa`:** Quay về lô tối đa **2 chương song song** (`checked_last_region` bắt buộc cho mọi lô `>= 2` chương), prompt nhận thức thể loại theo `style.yaml`, *per-line patch salvage* kèm chống hồi quy ngoặc, và **Pass 2 đơn chương chọn lọc** (*Outlier Deep Polish*) cho chương ngoại lệ.
3. **Single-Writer Streaming QA:** Chạy nền `final_qa` trên RAM (`ThreadPoolExecutor(max_workers=2)`) ngay trong lúc GPU đang dịch các chương tiếp theo; luồng chính độc quyền ghi đĩa (`qa_transaction`, `easy-provenance.json`, `tracer`), giữ nguyên `qa_node` làm chốt vét idempotent.
4. **Nghiệm thu chống overfit `--suite v2131`:** Chạy `dev 15` → `freeze` → **30 chương `eval + cross` hoàn toàn mới** chưa từng dùng ở `v2120` hay `v2130` (giữ `1100–1139` niêm phong tới khi `main_45_pass == True`, và chỉ nâng mặc định toàn cục `2.13.0` khi `full_acceptance == True`).

### 1.3. Ranh giới bảo toàn bất biến

- **Forward-Only Storage Rule:** Tuyệt đối không sửa đổi, nén hay xóa tệp trong `books/*`.
- **Bảo toàn lịch sử:** Giữ nguyên `.tmp-bench/v2120` và `.tmp-bench/v2130`; mọi hiện vật mới nằm dưới `.tmp-bench/v2131`.
- **Không dùng External LLM API:** Mọi lượt gọi cloud qua `agy` native cô lập (`"useG1Credits": false`) và đi qua `UltraQuotaGuard` (`floor_5h = 0.10`, `floor_weekly = 0.10`).

---

## 2. Thành phần 1 — Gia cố Local Pre-QA (`easy_prompt.py` + `hybrid.py`)

### 2.1. Local 1-turn retry cho `author_note`

- Trong `src/dich_truyen_agent/orchestrator/easy_prompt.py`, thêm helper:
  ```python
  def describe_author_note_fidelity_issues(
      raw: str, vi: str, *, chapter_id: int
  ) -> tuple[list[str], str]:
  ```
  - Gọi cùng logic kiểm tra của `verify_author_note_fidelity(raw, vi, chapter_id=chapter_id)` (tái sử dụng `_CLOCK_ZERO_MIN_RE` và `_NOTE_NUM_RE`).
  - Trả `(errors, guidance_vi)` với chỉ dẫn cụ thể tiếng Việt:
    - Nếu `"missing_note_header"`: yêu cầu dòng đầu bắt buộc dạng `# Chương <chapter_id>: <Tiêu đề dịch tiếng Việt>`.
    - Nếu `"missing_note_numbers"`: liệt kê rõ `sorted(raw_nums - vi_nums)` bắt buộc xuất hiện đầy đủ trong phần thân.
    - Nếu `"truncated_note_body"`: yêu cầu dịch đầy đủ từng câu thông báo, không tóm tắt hay bỏ đoạn.
- Trong `src/dich_truyen_agent/orchestrator/hybrid.py` (nhánh `if is_note and not is_chunked:` sau kiểm tra lần đầu):
  - Khi `note_errs` khác rỗng, **chưa escalate ngay lên cloud**.
  - Thực hiện đúng **1 lượt re-draft/repair local** qua `self._call_local_with_crash_breaker(...)` (`subphase="local_repair"`, truyền nguyên tác + bản nháp vừa dịch + `guidance_vi` + `style_data`), chuẩn hóa hậu kỳ bằng `self._postprocess_chunk_text(...)` rồi kiểm tra lại `verify_author_note_fidelity(...)` và `verify_chunk_translation(...)`.
  - Chỉ escalate lên `agy` (`return [], ch_repaired, ch_warnings, True, None`) nếu sau 1 lượt sửa local vẫn còn lỗi `note_errs`, còn chữ Hán (`cjk_char_count > 0`), hoặc sai tỉ lệ độ dài (`not length_ratio_ok`).

### 2.2. Kiểm tra & sửa local xác định cho cặp ngoặc `【…】` → `[…]`

- Trong `src/dich_truyen_agent/orchestrator/easy_prompt.py`, thêm helper:
  ```python
  def find_bracket_fidelity_bad_lines(
      raw_span: str, vi_text: str
  ) -> list[dict[str, Any]]:
  ```
  - Nếu `raw_span` không chứa cặp `【…】`, trả `[]`.
  - Kiểm tra 3 nhóm lỗi trên `vi_text`:
    1. Còn sót ký tự ngoặc Trung `【` hoặc `】` trên dòng `L<n>`.
    2. Số cặp `[…]` (`len(_TGT_BK_RE.findall(vi_text))`) nhỏ hơn số cặp `【…】` (`len(_SRC_BK_RE.findall(raw_span))`).
    3. Tập con số (multiset `Counter`, đã chuẩn hóa `_CLOCK_ZERO_MIN_RE`) trong các `【…】` của `raw_span` bị thiếu ở các `[…]` của `vi_text`.
  - Trả danh sách `{"line": <1-indexed>, "reason": "<mô tả chi tiết ngoặc/số bị thiếu>", "text": "<dòng hiện tại>"}` gắn vào các dòng chứa `[`/`]`/`【`/`】` (hoặc dòng cuối có nội dung nếu bản dịch làm mất hoàn toàn ngoặc).
- Trong `src/dich_truyen_agent/orchestrator/hybrid.py`: ghép kết quả `find_bracket_fidelity_bad_lines(chunk_raw, text)` vào `bad_lines` (không trùng số dòng) trước bước `self.llama_runner.repair_lines(...)` để GPU tự sửa miễn phí trước khi promote chương.

---

## 3. Thành phần 2 — Nâng chất lượng & tốc độ `final_qa` (`final_qa.py`)

### 3.1. Lô tối đa 2 chương song song & kiểm tra `checked_last_region` bắt buộc

- `DEFAULT_QA_BATCH_MAX_CHAPTERS = 2`
- `DEFAULT_QA_BATCH_MAX_CJK = DEFAULT_QA_BATCH_PAIR_MAX_CJK` (`6_800`)
- Giữ `DEFAULT_QA_MAX_WORKERS = 5`
- Trong vòng phát hiện thiếu vùng kiểm tra ở lô nhiều chương, hạ điều kiện từ `len(batch) >= 3` xuống `len(batch) >= 2` để mọi lô 2 chương đều phải trả đúng `checked_last_region == last_r_id` cho cả hai chương; chương nào thiếu hoặc sai sẽ bị loại khỏi `ch_results` tạm và retry đơn chương.

### 3.2. Prompt nhận thức thể loại theo `style.yaml`

- Hàm `_genre_label_for_style(style_name: str, tone: str) -> str`:
  - `tien_hiep` → `"tiểu thuyết tiên hiệp / cổ trang"`
  - `mat_the` → `"tiểu thuyết mạt thế / sinh tồn"`
  - `do_thi` → `"tiểu thuyết đô thị hiện đại"`
  - mặc định → `"tiểu thuyết Trung–Việt"`
- Chỉ thêm lưu ý trợ từ cổ văn (`夫...` = `Phàm/Ấy`) và quy tắc `<archaic_pronoun_fixes_required>` / `<archaic_diction_hints>` khi `tone == "archaic"`.

### 3.3. Per-Line Patch Salvage & Chống hồi quy ngoặc

- Bổ sung:
  ```python
  def validate_bilingual_patch_with_meta(
      raw: str,
      base_vi: str,
      patches: list[dict[str, Any]],
      *,
      tone: str = "",
      rejected_aliases: set[str] | None = None,
  ) -> tuple[str | None, int]:
  ```
  (giữ wrapper tương thích `validate_bilingual_patch(...) -> str | None` gọi lại hàm trên và trả phần tử `[0]`).
- Duyệt từng phần tử patch `{line, text}` độc lập:
  - Bỏ qua riêng dòng không hợp lệ (sai kiểu `line`, ngoài biên `1..len(base_lines)`, chứa `\n`/`\r`, text rỗng, chứa `EAST_ASIAN_SCRIPT_RE`, thêm mới `rejected_aliases` chưa xuất hiện ở dòng gốc, hoặc thêm đại từ hiện đại mới khi `tone == "archaic"`), cộng `+1` vào `dropped_count`.
  - Áp toàn bộ các dòng hợp lệ còn lại bằng `_apply_line_patch`.
- Kiểm tra cấp chương theo **chống hồi quy (non-regression)**:
  - Không biến bất kỳ `[…]` nào đang có nội dung thành rỗng `[]` (nếu `before_empty == 0`, yêu cầu `after_empty == 0`; nếu đã rỗng sẵn, không tăng số ngoặc rỗng).
  - Không làm tụt số cặp `[…]`: `len(tgt_bks_after) >= min(len(src_bks), len(tgt_bks_before))`.
  - Với `src_nums = Counter(...)`, `before_nums = Counter(...)`, `after_nums = Counter(...)` (sau chuẩn hóa `_CLOCK_ZERO_MIN_RE`):
    `sum((src_nums - after_nums).values()) <= sum((src_nums - before_nums).values())`.

### 3.4. Pass 2 đơn chương chọn lọc (*Outlier Deep Polish*)

- Sau khi áp Pass 1 (và retry `checked_last_region` nếu cần), hàm `_is_outlier_chapter(raw, vi_after_p1, defects, raw_patches, validated, dropped_count) -> bool` trả `True` khi thỏa ít nhất 1 điều kiện:
  1. `len(defects) >= 3`.
  2. Có mã `"bracket_payload_error"` trong `defects` HOẶC `vi_after_p1` còn thiếu cặp `[…]` / thiếu số trong `[…]` so với `src_bks`.
  3. `dropped_count > 0` HOẶC (`bool(raw_patches)` và `validated is None`).
- Chỉ các chương đạt ngưỡng outlier (ước tính `5–15%` tổng số chương, ví dụ `ch. 220`, `ch. 1321`) được chạy song song 1 lượt kiểm tra đơn chương chuyên sâu (`subphase="final_qa_outlier_polish"`, cùng `model=escalation_model`) trên bản đã qua Pass 1 để rà lại toàn bộ ngữ nghĩa, vai nhân vật, con số, từng cặp `【…】` → `[…]`, rồi áp qua `validate_bilingual_patch_with_meta`.

### 3.5. Tách lõi kiểm toán thuần bộ nhớ `audit_easy_batch_in_memory(...)`

- Tách phần build prompt, gọi `agy_batch_call`, retry `checked_last_region`, Pass 1 salvage và Pass 2 outlier polish thành hàm `audit_easy_batch_in_memory(...)` **không đọc/ghi bất kỳ file workspace nào**.
- Cả `run_batched_bilingual_qa(...)` (trong `qa_node`) lẫn `StreamingEasyQACoordinator` (trong `streaming_qa.py`) đều gọi lại cùng 1 hàm này (DRY 100%, không nhân đôi prompt hay logic salvage).

---

## 4. Thành phần 3 — Single-Writer Streaming QA (`streaming_qa.py` + `hybrid.py` + `graph.py` + `live_runner.py`)

### 4.1. Điều kiện kích hoạt

```python
def should_enable_streaming_qa(
    config: Any,
    *,
    is_easy_managed: bool,
    agy_runner: Any,
) -> bool:
```
Chỉ trả `True` khi đồng thời thỏa:
- `is_easy_managed is True`
- `(getattr(config, "qa_repair", None) or "auto") == "auto"`
- `getattr(config, "stop_after", None) not in ("crawl", "translate")`
- `agy_runner is not None and hasattr(agy_runner, "open_translation_session")`

Khi người dùng chạy `--stop-after translate`, streaming QA **không kích hoạt**.

### 4.2. Snapshot bản nháp trước QA (`pre_qa_snapshots/`)

- Ngay khi luồng chính promote chương `cid` (có `promoted_sha256` và chuỗi `joined_vi`), ghi atomic bản nháp trước QA (`L`) vào:
  `<run_dir>/pre_qa_snapshots/ch-<cid:04d>.txt` (chỉ ghi nếu tệp chưa tồn tại; thư mục `reports/runs/` đã gitignored).

### 4.3. Kiến trúc Single-Writer trên RAM (`StreamingEasyQACoordinator`)

- **Worker nền (`ThreadPoolExecutor(max_workers=2)`):**
  - Nhận dữ liệu thuần RAM (`chapter_id`, `raw`, `vi`, `promoted_sha256`, `cjk`, `revision`, `gloss_excerpt`, `rejected_aliases`, `style_name`, `tone`).
  - Gom tối đa `2` chương prose (`max_cjk = 6_800`); khi đủ lô thì submit ngay vào pool nền để gọi `audit_easy_batch_in_memory(...)`.
  - Worker nền **tuyệt đối không đọc/ghi file workspace**, không sửa `easy-provenance.json`, không gọi `qa_transaction`, không đụng `tracer` → triệt tiêu hoàn toàn xung đột khóa file Windows (`WinError 5`) và không làm lệch `prev_tail` của GPU.
  - Nếu `agy_batch_call` trả `paused` / `quota_wait_5h`, worker đặt cờ `self._quota_stop` (dưới `threading.Lock`), đẩy kết quả có `status` tương ứng vào `completed_queue` và thoát êm.
- **Luồng chính độc quyền ghi đĩa:**
  - Giữa các chương GPU (`commit_ready_batches()`) và cuối `run_translation_loop()` (`finish_and_drain()`):
    - Rút toàn bộ `InMemoryQABatchResult` đã hoàn tất từ `completed_queue`.
    - Ghi `tracer.record_invocation(...)` cho mọi invocation trong lô.
    - Với từng chương có patch, kiểm tra `sha256_file(tf) == expected_promoted_sha256` rồi mới gọi `begin_revision(...)` / `commit_revision(...)`.
    - Đóng dấu `qa_audited_sha256 = sha256_file(tf)` vào `reports/easy-provenance.json` cho mọi chương trong `audited_cids` và gọi `store.resolve_findings(...)` cho `clean_or_repaired_cids`.
  - Khi phát hiện `quota_stop`: ngừng gửi lô mới, chờ GPU xong chương hiện tại, commit mọi lô đã xong, đóng pool (`cancel_futures=True` cho lô chưa chạy) và trả trạng thái `paused` / `quota_wait_5h` (`exit code 2`). Các chương chưa có `qa_audited_sha256` sẽ tự động được `qa_node` hoặc lần `--resume` kế tiếp vét nốt mà không gọi trùng.
- **`qa_node` trong `graph.py`:** Giữ nguyên cơ chế idempotent (`entry.get("qa_audited_sha256") == cur_sha` → bỏ qua). Với chương bình thường đã xong ở pha streaming, `qa_node` làm `0` cuộc gọi cloud trùng và chỉ chạy `run_qa_check` CPU.

### 4.4. Tích hợp benchmark `live_runner.py` (Single-Pass Pipelined `branch-easy`)

- Khi `suite_name == "v2131"`, `run_dev_15`, `_run_slices_stage`, và `run_continuous_40` chạy `branch-easy` bằng **1 lệnh `BookOrchestrator` duy nhất** (`start_at="translate", stop_after="qa"`):
  - Đo chính xác thời gian wall-clock thực tế khi GPU và `final_qa` cloud chạy chồng lấp.
  - Bản **`L` (pre-QA)** được đọc từ `<run_dir>/pre_qa_snapshots/ch-<cid:04d>.txt` (xác minh khớp `easy-provenance.json[cid]["promoted_sha256"]`, fallback sang `translations/` cho chương `author_note` không qua `final_qa`).
  - Bản **`H` (post-QA)** được đọc từ `translations/`.
- Giữ nguyên luồng 2 bước (`translate` rồi `qa`) cho `v2120` và `v2130` để bảo toàn 100% tái lập lịch sử.

---

## 5. Thành phần 4 — Ma trận Nghiệm thu Chống Overfit `--suite v2131`

### 5.1. Bảng 10 lát cắt `v2131` (85 chương)

Mọi tệp `raw`, `predecessor`, và `checkpoints/glossary-snapshots/chapter-XXXX.yaml` đã được xác minh tồn tại thực tế trên đĩa (chỉ đọc metadata, 0 đọc nội dung chương):

| Khóa | Truyện | Nhóm | Dải chương | `predecessor` | `snapshot` | `notes` |
| --- | --- | --- | --- | ---: | ---: | --- |
| `gz_dev_early` | `gou-zai-chu-sheng-mo-men-dang-ren-cai` | `dev` | `4–8` | `3` | `3` | `()` |
| `gz_dev_long` | `gou-zai-chu-sheng-mo-men-dang-ren-cai` | `dev` | `670–674` | `669` | `640` | `()` |
| `gz_dev_probe` | `gou-zai-chu-sheng-mo-men-dang-ren-cai` | `dev` | `1450–1454` | `1449` | `1420` | `(1453,)` |
| `gz_eval_v3_early` | `gou-zai-chu-sheng-mo-men-dang-ren-cai` | `eval` | `350–354` | `349` | `320` | `()` |
| `gz_eval_v3_mid` | `gou-zai-chu-sheng-mo-men-dang-ren-cai` | `eval` | `520–524` | `519` | `490` | `()` |
| `gz_eval_v3_late` | `gou-zai-chu-sheng-mo-men-dang-ren-cai` | `eval` | `1250–1254` | `1249` | `1220` | `()` |
| `kd_cross_v3` | `kiem-dao-de-nhat-tien` | `cross` | `20–24` | `19` | `1` | `()` |
| `mr_cross_v3` | `mo-ri-zhang-lang` | `cross` | `900–904` | `899` | `866` | `()` |
| `ss_cross_v3` | `shu-shi-shou-ce` | `cross` | `1050–1054` | `1049` | `1020` | `()` |
| `gz_continuous_40` | `gou-zai-chu-sheng-mo-men-dang-ren-cai` | `continuous` | `1100–1139` | `1099` | `1099` | `()` |

### 5.2. Tái hiệu chuẩn chống rò rỉ (`150` chương *Cẩu Tại*)

- `VALID_SUITES = ("v2120", "v2130", "v2131")` trong `tools/hybrid_benchmark/v2120/manifest.py`.
- `workspace.py` cho phép target dưới `.tmp-bench/v2120`, `.tmp-bench/v2130`, `.tmp-bench/v2131`.
- Tập loại trừ hợp nhất `excluded_chapters_for_book(GOU_ZAI)` = `v2120 ∪ v2130 ∪ v2131 ∪ HOLDOUT_RANGES` = **`150` chương** (`50 holdout + 15 dev + 15 eval v2120 + 15 eval v2130 + 15 eval v2131 + 40 continuous`); `KIEM_LAI` giữ nguyên `73` chương; `cross_reads = 0`.
- Cập nhật `templates/calibration/v2130-gemma4-26b-qat.json` và `BUNDLED_DEFAULT_CALIBRATION_DIGEST` trong `src/dich_truyen_agent/orchestrator/calibration.py` (không đổi tên file template để giữ tương thích `.env` / cấu hình cũ).

### 5.3. Cổng quyết định cứng (không đổi so với §9)

1. **Gate 0 (CPU):** `prepare`, `calibrate` (`4/4` folds `separated: true`, `cross_reads: 0`), `offline-check`.
2. **Gate 1 (`dev 15`):** tái dùng baseline `A`/`L0` từ `.tmp-bench/v2120`; chỉ `freeze` khi `passes(dev_metrics) == True`.
3. **Gate 2 (`eval 15 + cross 15` mới):** chỉ mở `continuous 40` (`1100–1139`) khi **`main_45_pass == True`**.
4. **Gate 3 (`continuous 40`) & Nâng mặc định:** chỉ nâng `--engine auto` + `--hybrid-quality-profile easy` làm mặc định và bump phiên bản `2.13.0` khi **`full_acceptance == True`**.

---

## 6. Rủi ro & Biện pháp kiểm soát

| Rủi ro | Biện pháp |
| --- | --- |
| Xung đột khóa file Windows (`WinError 5`) | Worker nền chỉ xử lý RAM; duy nhất luồng chính ghi đĩa (`qa_transaction`, `easy-provenance.json`). |
| Quota 5h/weekly cạn khi worker nền đang chạy | Cờ `quota_stop` dưới `Lock`, dừng nhận lô mới, commit lô đã xong, để lại chương chưa có `qa_audited_sha256` cho `qa_node` / `--resume`. |
| Streaming QA làm đội chi phí cloud do Pass 2 | Chỉ kích hoạt Pass 2 cho chương outlier (`>= 3` lỗi, `bracket_payload_error`/lệch ngoặc, hoặc có dòng patch bị loại). |
| Lệch snapshot `L` khi benchmark single-pass | Lưu atomic `pre_qa_snapshots/ch-XXXX.txt` ngay trước khi enqueue QA và kiểm khớp `promoted_sha256`. |
| Ghi nhầm đè file sau khi chương đổi ngoài luồng | Luồng chính kiểm `sha256_file(tf) == expected_promoted_sha256` trước khi gọi `begin_revision`/`commit_revision`. |
