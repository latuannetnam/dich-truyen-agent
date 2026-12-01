# Thiết Kế Kiến Trúc v2.10: Surgical In-Session Repair, Uncapped Active Glossary & Long-Novel Scale Engine

- **Ngày:** 2026-12-01
- **Phiên bản mục tiêu:** `2.10.0` (`Architecture v2.10` — `ADR-0011`)
- **Nền tảng kế thừa:** `v2.9.0` (`2457911`, `ADR-0010`) + 7 bản vá sản xuất giữa chặng (`3b45859` .. `0ed33f1`)
- **Báo cáo căn cứ thực nghiệm:** [2026-12-01-kiem-lai-1298ch-production-postmortem.md](../../benchmarks/2026-12-01-kiem-lai-1298ch-production-postmortem.md) (`d3fbcad`)

---

## 1. Bối Cảnh, Mục Đích ("Why") & Mục Tiêu Đo Lường

### 1.1. Vấn đề cần giải quyết
Qua vận hành thực tế toàn bộ `1,298` chương *Kiếm Lai* (`49.81` giờ dịch thuật, `1,459` lượt gọi `chapter_translation`, `810` phiên ấm, `6,486` mục trong `glossary.yaml`), kiến trúc `v2.9.0` đạt độ toàn vẹn đầu ra tốt (`0` chữ Hán sót, `0` lỗi tỷ lệ độ dài, `78.77%` cache hit) nhưng bộc lộ **4 điểm nghẽn chi phí & quy mô** ở nửa sau của bộ truyện dài (`Ch.786..1298`, nơi chương dài trung bình `12,923` chữ Hán và mỗi chương khớp `85–342` thuật ngữ sẵn có):

1. **Cắt trần glossary 160 từ gây tự sát promote (`86` lần `promote_failed`):**
   - `write_session_glossary_context()` hiện cắt cứng ở `MAX_OPENING_CHAPTER_GLOSSARY_TERMS = 160` và ưu tiên `character`, làm rớt hàng loạt địa danh/pháp bảo/tông môn khớp trực tiếp trong chương đang dịch (`34 / 55` xung đột là `location`).
   - Dịch giả không được cấp thuật ngữ nên đề xuất tên mới vào `staged_yaml`, lập tức bị `validate_staged_glossary_consistency()` chặn cứng: hủy trắng bản dịch 30k chữ, đóng phiên ấm (`avg_turns` tụt từ `2.13` xuống `1.49`), VÀ ghi luôn đề xuất bị từ chối đó vào `glossary-conflicts.yaml` — làm tích tụ `150` lỗi chặn QA cuối sách (`55` xung đột + `95` `rejected_alias`).
2. **Hủy cả chương & đóng phiên ấm chỉ vì lỗi cục bộ nhỏ (`74` lần `verify_failed`):**
   - Thiếu dòng trống dòng 2, sai khoảng trắng `# Chương <id>:`, hoặc chỉ sót `1–5` chữ Hán lẻ giữa chương dài đều kích hoạt `_close_session()` + dịch lại toàn bộ từ đầu bằng `gemini-4-neon-medium`, đốt `7.04 giờ` (`14.1%` tổng thời gian) và `12.58M` input + `3.29M` output tokens.
3. **Nghẽn I/O `O(N²)` & parse lặp YAML lớn + trần 120k quá chật cho đại chương:**
   - `protected_hashes` băm SHA-256 toàn bộ `translations/*.txt` 2 lần mỗi lượt (`~1.9M` lượt đọc file, `~100 GB` I/O).
   - `glossary.yaml` (`54,725` dòng / `1.96 MB`) bị parse 4–5 lần/chương (bao gồm 1 file nháp do `next_translation_work_item()` tạo rồi bị `translate_node()` xóa ngay).
   - Trần `120,000` token khiến chương `>= 10,000` chữ Hán thường xuyên xoay phiên sau đúng `1` chương (`389 / 810` phiên chỉ chạy 1 turn).
4. **Khoảng trống Telemetry & Văn phong Tiên Hiệp:**
   - `run_summary.json` chỉ lưu `status` (`verify_failed` / `promote_failed`) mà không lưu `failure_reason`.
   - Trong `65` cảnh báo QA cuối sách, `58` là đại từ hiện đại (`cậu ta` `22`, `chúng tôi` `12`) và phần lớn xung đột tên địa danh xuất phát từ lẫn lộn `đảo X` vs `X Đảo`, `sông X` vs `X Giang`, `Quan` vs `Quán`.

### 1.2. Goals, Non-Goals & Anti-Goals

| Metric | Mốc nền *Kiếm Lai* (`v2.9.0`) | Mục tiêu `v2.10` |
| --- | --- | --- |
| Tỷ lệ qua ngay lượt đầu (hoặc 1 turn vá) | `89.06%` (`1,156 / 1,298`) | **`>= 96.0%`** |
| Tỷ lệ `promote_failed` | `6.63%` (`86` lượt) | **`< 0.5%`** |
| Tỷ lệ `verify_failed` | `5.70%` (`74` lượt) | **`<= 2.0%`** |
| Tỷ trọng thời gian & token retry lãng phí | `14.1%` giờ · `14.3%` in · `13.3%` out | **`<= 4.0%`** |
| `avg_turns / session` trên chương dài (`> 10k` CJK) | `1.49` | **`>= 2.2`** |
| Lỗi QA glossary sau dịch | `150` (`55` conflicts + `95` aliases) | **`0`** |
| Chi phí CPU/I/O Python tại `1,000+` chương | `~8–10s` YAML + `O(N²)` SHA-256 | **`< 0.2s` (`O(1)` stat check + cache)** |
| Cảnh báo đại từ hiện đại (`tone: archaic`) | `58 / 1,298` (`4.47%`) | **`< 1.0%`** |

- **Non-Goals:**
  - Không gộp nhiều chương vào cùng 1 lượt sinh output.
  - Không thêm bước hậu kiểm bằng LLM khác sau dịch.
  - Không thay đổi cấu hình model mặc định (`hydrogen-medium`, `neon-medium`, `neon-high`, `claude-sonnet-5-5-medium`, `seed_chapters = 3`).
  - Không biến cảnh báo đại từ hiện đại thành lỗi chặn `promote` (giữ kiểm tra ở pha QA để tránh retry giả khi gặp ngữ cảnh đặc biệt).
- **Anti-Goals (thất bại ngay cả khi pass test):**
  - Mở rộng tool allowlist của subagent vượt quá `[view_file, write_to_file]`.
  - Làm rò văn bản gốc/bản dịch vào ngữ cảnh Main Agent hoặc `run_summary.json`.
  - Ghi đề xuất từ lượt dịch thất bại vào `glossary-conflicts.yaml`.
  - Tự động đoán/viết lại số chương trên tiêu đề khi line 1 lệch `chapter_id`.
  - Cache glossary bị cũ (*stale cache*) khi có thay đổi trên đĩa hoặc giữa các test.
  - Tiêu tốn G1 Credits (`"useG1Credits": false` vẫn bắt buộc trên mọi lệnh `agy`).

### 1.3. Ràng Buộc Kỹ Thuật (Constraints)
- Tất cả 5 harness (`ag`, `cc`, `oc`, `codex`, `cowork`) phải giữ nguyên allowlist `[view_file, write_to_file]` và đồng bộ qua `tools/sync_harness_adapters.py --check`.
- Tuyệt đối không dùng External LLM API; tương thích Windows + `PYTHONUTF8=1`.
- Giữ nguyên nguyên tắc Forward-Only Storage: không chỉnh sửa workspace `books/kiem-lai` khi benchmark; mọi benchmark phải nhân bản lát cắt qua `tools/clone_book_benchmark.py`.

---

## 2. Các Phương Án Kiến Trúc Đã Cân Nhắc (Approaches)

Trọng tâm kiến trúc của `v2.10` là **cách thức thực hiện bước vá cục bộ trong phiên ấm** khi gặp lỗi nhẹ (`1–5` chữ Hán sót hoặc lệch glossary) mà vẫn giữ kỷ luật tool của subagent:

| Phương án | Cơ chế | Đánh đổi | Quyết định |
| --- | --- | --- | --- |
| **Hướng A — JSON Line-Patch do Orchestrator áp dụng** | Orchestrator gửi đúng các dòng lỗi (kèm số dòng `1-based`) vào phiên ấm đang mở; subagent **không gọi tool file**, chỉ xuất JSON `{"status": "patched", "chapter_id": ..., "line_patches": [{"line": N, "text": "..."}]}`. Python ghép dòng vào `staged_txt`, hòa giải `staged_yaml`, rồi chạy lại `verify` + `promote`. | Thêm ~50 dòng kiểm tra & ghép dòng bằng Python; đổi lại giữ nguyên `[view_file, write_to_file]` trên cả 5 harness, phản hồi ~`200–400` tokens (`~5s`), không có rủi ro hỏng `99%` dòng khác của chương. | **Đã chọn (User Approved)** |
| **Hướng B — Cấp thêm tool `edit_file` / `Edit` cho `translator` trên 5 harness** | Cho subagent tự sửa cục bộ file `staged_txt`. | Phải sửa allowlist & tên tool riêng cho cả 5 harness; tăng bề mặt rủi ro ghi nhầm file; LLM dễ lệch khoảng trắng khi khớp chuỗi dài tiếng Việt. | Loại |
| **Hướng C — Giữ `[view_file, write_to_file]` và ghi đè lại cả `staged_txt`** | Subagent đọc/viết lại toàn bộ `staged_txt` trong phiên ấm. | Dễ code nhưng vẫn phải sinh lại `25,000–40,000` output tokens (~`2–3` phút) với mỗi lỗi 1 chữ trên chương dài. | Loại |

---

## 3. Đặc Tả Chi Tiết Từng Thành Phần

*(Ghi chú phân định: các điểm đánh dấu **[Đã chốt]** là quyết định trực tiếp từ phiên trao đổi; các điểm đánh dấu **[Architect Call]** là chi tiết thiết kế cụ thể để đội ngũ lập kế hoạch và triển khai không phải tự đoán.)*

### 3.1. Thành Phần 1 (P0.1) — Không Cắt Trần Chương Hiện Tại & Tách Bạch Xung Đột Glossary

**File:** `src/dich_truyen_agent/glossary.py`

1. **Bỏ trần cắt thuật ngữ trên chương mở phiên (`write_session_glossary_context`) [Đã chốt]:**
   - Đổi mặc định tham số `max_opening_terms: int = 0` (`<= 0` nghĩa là **không giới hạn**).
   - Toàn bộ `opening_candidates` (mọi thuật ngữ trong `glossary.terms` khớp trực tiếp trong `window_texts[0]` — nội dung `raw_path` của chương đầu phiên) **luôn được giữ 100%** trong `selected_terms`.
   - `max_terms` (`MAX_SESSION_GLOSSARY_TERMS = 120`) chỉ giới hạn phần `later_candidates` (lookahead cho các chương `2..K`): `remaining_slots = max(0, max_terms - len(selected_terms))`. (Nếu chương mở đầu đã có `>= 120` thuật ngữ khớp trực tiếp, `remaining_slots = 0` và các chương ấm kế tiếp sẽ nhận phần chênh lệch qua `write_delta_glossary_context` như hiện tại.)
2. **Không ghi `glossary-conflicts.yaml` khi chặn promote (`validate_staged_glossary_consistency`) [Đã chốt]:**
   - Xóa bỏ lời gọi `append_glossary_conflicts(workspace_root, proposal_conflicts)` trong `validate_staged_glossary_consistency()` ([glossary.py#L445](../../../src/dich_truyen_agent/glossary.py#L445)). Hàm kiểm tra staged chỉ đọc/đối chiếu (**side-effect-free** trên trạng thái kho sách). Việc ghi `glossary-conflicts.yaml` chỉ xảy ra ở đường chạy CLI tường minh hoặc merge không chặn.
   - **[Architect Call]** Mở rộng chữ ký hàm (giữ tương thích ngược):
     ```python
     def validate_staged_glossary_consistency(
         workspace_root: Path,
         chapter_id: int,
         proposals: dict[str, GlossaryTerm],
         staged_text: str,
         raw_path: Path,
         *,
         glossary: BookGlossary | None = None,
         conflict_report: GlossaryConflictReport | None = None,
         rejected_aliases: dict[str, list[str]] | None = None,
     ) -> OperationResult:
     ```
   - **[Architect Call]** Thu thập **toàn bộ** vi phạm trong chương thay vì chỉ dừng ở phần tử đầu tiên `[0]`, trả về trong `OperationResult.data`:
     - `proposal_conflicts`: danh sách dict `{term, existing_translation, proposed_translation, category, lines}` — trong đó `lines` là danh sách `{line: int, text: str}` (1-based) các dòng trong `staged_text` có chứa `proposed_translation` (khớp exact trước, fallback khớp không phân biệt hoa/thường theo ranh giới từ nếu không có exact).
     - `rejected_alias_usages`: danh sách dict `{term, expected_translation, rejected_alias, lines}` — với `lines` là các dòng 1-based trong `staged_text` chứa `rejected_alias`.
     - Nếu không phát sinh `glossary_context_path` trước đó trong phiên ấm, dùng lại `glossary` & `rejected_aliases` đã preload thay vì đọc lại `glossary.yaml` từ đĩa và KHÔNG ghi file `chuong-NNNN-glossary-context.yaml` dư thừa nếu không cần thiết (chỉ giữ tương thích cho CLI lẻ).

### 3.2. Thành Phần 2 (P0.2 & Hướng A) — Tự Chuẩn Hóa Header & Vá Cục Bộ JSON Line-Patch Trong Phiên Ấm

#### A. Chuẩn hóa an toàn Header & Dòng 2 trước khi kiểm tra (`text_norm.py`, `workspace.py`) [Đã chốt + Architect Call]
Thêm vào `src/dich_truyen_agent/text_norm.py`:
```python
def normalize_staged_chapter_header(text: str, chapter_id: int) -> str:
```
- Gỡ UTF-8 BOM (`\ufeff`) ở đầu văn bản và các dòng trống thừa đầu file (`lstrip("\r\n")`).
- Kiểm tra dòng đầu tiên bằng regex neo chặt theo đúng `chapter_id`:
  `^\s*(?:\*{1,2}|_{1,2})?\s*#*\s*(?:Chương|Chuong)\s+{chapter_id}(?:\b|(?=:))(.*)$` (khớp đúng số `chapter_id`, không bao giờ khớp nhầm số chương khác hoặc viết lại tiêu đề khi thiếu `Chương <id>`).
- Nếu dòng 1 khớp nhưng thiếu chuẩn `# Chương {chapter_id}` (ví dụ `Chương 985: ...`, `#Chương 985: ...`, `**# Chương 985: ...**`): chuẩn hóa thành `# Chương {chapter_id}{rest_cleaned}` (gỡ dấu `*`/`_` bọc tiêu đề nếu đối xứng).
- Nếu dòng 1 hiện đã bắt đầu bằng `# Chương {chapter_id}` hoặc `# Chuong {chapter_id}`, và `len(lines) >= 2 and lines[1].strip() != ""`: chèn 1 dòng trống `""` vào vị trí `lines[1]`.
- Chạy `normalize_staged_chapter_header(text, chapter_id)` ngay đầu `verify_staged_chapter()` (nếu có thay đổi, ghi atomic lại `staged_txt`) và bên trong `promote_chapter_translation()` trước `normalize_cjk_punctuation()`.

#### B. Chẩn đoán chi tiết trong `verify_staged_chapter()` (`workspace.py`) [Architect Call]
Trong `verify_staged_chapter()`:
- Bổ sung vào `OperationResult.data`:
  - `error_kind`: `"invalid_path" | "missing_or_empty" | "bad_header" | "cjk_residue" | "length_ratio" | None`
  - `cjk_char_count`: tổng số ký tự Hán khớp `CJK_IDEOGRAPH_RE` (quét toàn file thay vì dừng ở match đầu tiên).
  - `bad_lines`: danh sách tối đa 15 dòng khác nhau chứa chữ Hán: `[{"line": int, "text": str, "chars": list[str]}]`.
  - `length_ratio_ok`: `bool` (tính độc lập để `graph.py` biết bản nháp có bị cắt cụt hay không ngay cả khi còn sót chữ Hán).
- Thứ tự kiểm tra an toàn: tính cả `cjk_matches` và `length_ratio` trước khi quyết định lỗi trả về để không bao giờ nhận một chương bị tóm tắt ngắn (`ratio < 1.5`) vào nhánh vá cục bộ chỉ vì nó có 2 chữ Hán sót. Nếu `ratio < 1.5 or ratio > 6.0` (khi `raw_cjk_count >= 200`), luôn trả về `error_kind = "length_ratio"` (để đóng phiên & escalate ngay).

#### C. Mở rộng giới hạn `res.data["response"]` (`agy_stream.py`) [Architect Call]
- Trong `src/dich_truyen_agent/orchestrator/runners/agy_stream.py` dòng `391`, nâng giới hạn `response` từ `[:2000]` lên `[:16384]` để đảm bảo các JSON Line-Patch chứa `10–25` dòng tiếng Việt đầy đủ không bị cắt cụt khi quay về `graph.py`. (Đồng thời áp dụng ngưỡng tương ứng cho one-shot `agy.py` nếu cùng cắt `response`.)

#### D. Luồng Surgical Repair trong `translate_node` (`graph.py`) [Đã chốt + Architect Call]
Bên trong mỗi `attempt` (tối đa **`1` turn vá cục bộ / attempt** khi `supports_stream and session is not None` và `surgical_repairs == 0`):

1. **Thu thập gộp lỗi đủ điều kiện vá trước khi gọi LLM:**
   - Khi `verify_staged_chapter` trả về lỗi:
     - Chỉ đủ điều kiện vá nếu `error_kind == "cjk_residue"`, `1 <= cjk_char_count <= 5`, và `length_ratio_ok` là `True`.
     - Trong trường hợp này, chạy thêm pre-check `staged_yaml` + `validate_staged_glossary_consistency()` để nếu chương vừa sót 2 chữ Hán vừa lệch 1 địa danh thì gộp sửa trong **đúng 1 turn vá**.
   - Khi `verify_staged_chapter` đạt `OK`, kiểm tra parse `staged_yaml` & `validate_staged_glossary_consistency()` trước `promote_chapter_translation()` (hoặc bắt kết quả `promote_res` nếu fail vì glossary consistency):
     - Chỉ đủ điều kiện vá nếu nguyên nhân là `glossary_proposal_conflict` và/hoặc `rejected_alias` (YAML hợp lệ, không phải lỗi I/O hay thiếu file).
2. **Nếu KHÔNG đủ điều kiện vá** (ví dụ `bad_header` không khớp `chapter_id`, `length_ratio`, `cjk_char_count > 5`, YAML hỏng cú pháp, hoặc đã dùng hết `surgical_repairs == 1`):
   - Ghi invocation thất bại (`verify_failed` / `promote_failed`) kèm `failure_reason`, gọi `_close_session()`, sang `Attempt 2/3` theo thang escalation hiện hành.
3. **Nếu ĐỦ điều kiện vá:**
   - **Bước 3a (Ghi nhận lượt dịch gốc theo quy ước telemetry giữ nguyên bất biến):** Ghi lượt dịch chính bằng `_record_harness_invocation(..., status="repair_requested", failure_reason=<lý do ngắn gọn>)` và cập nhật `controller.record_turn(...)` bằng `context_tokens` / `usage` của lượt dịch gốc (nhưng chưa tăng `translated_in_batch` / `session_turns` hoàn tất cho đến khi xong vá — **[Architect Call]**: tăng `session_turns` khi send turn bình thường).
   - **Bước 3b (Dựng Surgical Repair Prompt — `[SURGICAL REPAIR — JSON PATCH ONLY]`):**
     - Ghi rõ: không gọi bất kỳ tool nào (`view_file` / `write_to_file`), giữ nguyên mọi dòng khác của bản nháp, chỉ xuất **duy nhất 1 khối JSON** theo schema:
       ```json
       {
         "status": "patched",
         "chapter_id": 995,
         "line_patches": [
           {"line": 142, "text": "<toàn bộ dòng 142 đã sửa trên một dòng, không chứa newline>"}
         ]
       }
       ```
     - Liệt kê từng dòng mục tiêu theo số dòng `1-based` kèm nguyên nhân cụ thể:
       - Nếu là lỗi CJK: `Dòng 142 (còn chữ Hán: 剑, 气): "<nguyên văn dòng 142>" -> Dịch nốt chữ Hán sang tiếng Việt hợp ngữ cảnh.`
       - Nếu là lỗi Glossary: `Dòng 88 (dùng sai "đảo Lô Hoa", bắt buộc dùng "Lô Hoa Đảo" cho 芦花岛): "<nguyên văn dòng 88>" -> Đổi sang "Lô Hoa Đảo" và chỉnh loại từ xung quanh cho tự nhiên.`
     - Nếu `proposal_conflicts` có thuật ngữ chỉ xuất hiện trong `staged_yaml` nhưng **không xuất hiện dòng nào** trong `staged_text` (`lines == []`): không cần gửi vào `line_patches`; Python sẽ tự hòa giải `staged_yaml` ở Bước 3d! (Nếu *tất cả* lỗi đều chỉ nằm trong `staged_yaml` mà `staged_text` sạch 100%, Python tự hòa giải `staged_yaml` luôn với **0 token LLM bổ sung**!)
   - **Bước 3c (Áp dụng bản vá JSON từ phiên ấm & Kiểm tra an toàn):**
     - Gọi `patch_res = session.send_turn(surgical_prompt, timeout_seconds=min(timeout, 300))`.
     - Nếu quota exhausted -> xử lý `quota_wait_5h` / `paused` như chuẩn.
     - Parse JSON trả về; kiểm tra nghiêm ngặt:
       - `status == "patched"` và `chapter_id == chapter_id` (hoặc không lệch id).
       - `line_patches` là list hợp lệ; mọi `line` nằm đúng trong tập `target_line_numbers` đã yêu cầu sửa (chặn mọi hành vi sửa trộm dòng không liên quan); mọi `text` là `str` khác rỗng và không chứa `\r`/`\n`.
     - Ghi lại `staged_txt` atomic (áp dụng `normalize_staged_chapter_header` + `normalize_cjk_punctuation`).
   - **Bước 3d (Hòa giải xác định `staged_yaml`):**
     - Với từng `term` trong `staged_yaml`: nếu `term` đã có trong `glossary.terms`, kiểm tra xem đề xuất có bổ sung thêm metadata còn thiếu (`narrator_pronoun`, `dialogue_pronouns`, `note` đang `None`/rỗng trên `glossary.terms[term]`) không:
       - Nếu có bổ sung metadata hữu ích: giữ mục đó trong `staged_yaml` nhưng gán `translation = glossary.terms[term].translation` (khớp 100% glossary chuẩn).
       - Nếu không (chỉ lặp lại hoặc đề xuất tên dịch lệch): xóa key `term` khỏi `staged_yaml`.
     - Nếu `staged_yaml` sau hòa giải rỗng (`0` keys) -> xóa file `staged_yaml` (chương không cần `staged_yaml`).
   - **Bước 3e (Verify + Promote lại sau vá):**
     - Chạy lại `verify_staged_chapter()` và `promote_chapter_translation()`.
     - Nếu **thành công**: **GIỮ NGUYÊN `session` đang mở**, cập nhật `controller.record_turn(..., usage=patch_res.usage, context_tokens=patch_res.context_tokens)`, ghi invocation vá bằng `_record_harness_invocation("chapter_translation", patch_res, model=model, chapter_id=chapter_id, attempt=attempt, status="promoted", surgical_repairs=1)`, và đi tiếp sang chương tiếp theo!
     - Nếu **vẫn thất bại** (JSON lỗi, không sửa hết chữ Hán/glossary, hoặc fail `promote`): ghi invocation lỗi với `status="verify_failed"` hoặc `"promote_failed"`, `surgical_repairs=1`, `failure_reason`, gọi `_close_session()`, và đi tiếp Attempt 2/3.

### 3.3. Thành Phần 3 (P1.1) — Trần Ngữ Cảnh Động Cho Đại Chương (`session_budget.py`)

**File:** `src/dich_truyen_agent/orchestrator/session_budget.py` [Đã chốt + Architect Call]

- Giữ nguyên các hằng số nền: `BASE_SESSION_FIXED_TOKENS = 34_000`, `TARGET_SESSION_CONTEXT_TOKENS = 120_000`.
- Bổ sung 2 hằng số:
  - `LONG_CHAPTER_CJK_THRESHOLD = 10_000`
  - `LONG_CHAPTER_TARGET_CONTEXT_TOKENS = 150_000`
- Hành vi trên `AdaptiveSessionController`:
  - Khi `AdaptiveSessionController(target_budget=None)` khởi tạo ở chế độ Adaptive mặc định: đánh dấu `_dynamic_ceiling = True`, thêm trạng thái `self.max_cjk_in_session: int = 0` (reset về `0` trong `reset()`).
  - Nếu caller truyền tường minh `target_budget=<int>`: `_dynamic_ceiling = False`, luôn dùng đúng `self.target_budget` (bảo toàn 100% các unit test đang truyền `target_budget` cố định).
  - Ở mỗi `record_turn(raw_cjk_chars, ...)`: cập nhật `self.max_cjk_in_session = max(self.max_cjk_in_session, max(0, int(raw_cjk_chars)))`.
  - Bổ sung method `effective_target_budget(next_raw_cjk_chars: int = 0) -> int`:
    - Nếu `not self._dynamic_ceiling`: trả về `self.target_budget`.
    - Nếu `max(self.max_cjk_in_session, max(0, int(next_raw_cjk_chars))) >= LONG_CHAPTER_CJK_THRESHOLD`: trả về `LONG_CHAPTER_TARGET_CONTEXT_TOKENS` (`150_000`).
    - Ngược lại: trả về `self.target_budget` (`120_000`).
  - `should_rotate_before_next()` và `plan_session_window()` đều dùng `effective_target_budget(...)` thay cho `self.target_budget` tĩnh.

### 3.4. Thành Phần 4 (P1.2) — Cache YAML Theo Stat & Kiểm Tra Bảo Vệ `translations/` Bằng `os.scandir`

#### A. Stat-Cache an toàn cho `glossary.yaml` và `glossary-conflicts.yaml` (`glossary.py`) [Đã chốt + Architect Call]
- Tạo cache nội bộ bảo vệ bởi `threading.Lock`:
  - `_GLOSSARY_CACHE: dict[Path, tuple[tuple[int, int], BookGlossary]] = {}`
  - `_CONFLICT_CACHE: dict[Path, tuple[tuple[int, int], GlossaryConflictReport]] = {}`
- Trong `_load_glossary(paths)` / `_load_conflict_report(paths)`:
  - Đọc `st = file_path.stat()` (`key_stat = (st.st_mtime_ns, st.st_size)`).
  - Nếu hit đúng `(resolved_path, key_stat)` -> **trả về `.model_copy(deep=True)`** (hoặc dùng bản đọc chỉ-đọc ở nội bộ nếu không đột biến). **[Architect Call]**: Trả bản `.model_copy(deep=True)` khi dùng ở các hàm có khả năng mutate (`prepare_glossary_merge`, `merge_glossary_proposals`, `lock_glossary_term`, `append_glossary_conflicts`), còn các vòng quét read-only (`write_session_glossary_context`, `build_chapter_glossary_context`, `find_proposal_conflicts`) đọc trực tiếp từ object cached để tốn ~`0.002s` thay vì deep-copy `6,486` object mỗi lượt!
  - Mọi điểm ghi file glossary/conflict (hoặc qua `clear_glossary_caches()`) tự động vô hiệu hóa/cập nhật ngay key tương ứng sau khi ghi xong.
  - Export `clear_glossary_caches() -> None` để phục vụ unit tests cô lập hoàn toàn khi cần.

#### B. Bỏ qua sinh file glossary nháp trong `next_translation_work_item()` (`workspace.py`, `graph.py`) [Đã chốt]
- Thêm tham số keyword-only `include_glossary_context: bool = True` cho `prepare_translation_context(...)` và `next_translation_work_item(...)`.
- Khi `include_glossary_context=False`: bỏ qua `write_chapter_glossary_context()`, đặt `"glossary_context_path": None` trong payload trả về.
- `translate_node` trong `graph.py` gọi `next_translation_work_item(workspace_root, run_id=run_id, attempt=attempt, include_glossary_context=False)` (giảm hẳn 1 lượt đọc `glossary.yaml` + 1 lượt ghi/xóa file YAML nháp trên mỗi chương). Các lệnh CLI `prepare-translation-context` và `next-translation-work-item` giữ nguyên mặc định `True`.

#### C. Thay thế vòng lặp SHA-256 `O(N²)` bằng `os.scandir` `(st_mtime_ns, st_size)` (`graph.py`) [Đã chốt + Architect Call]
- Trong `graph.py`, thêm helper `_snapshot_dir_stats(directory: Path) -> dict[str, tuple[int, int]]`:
  - Dùng `os.scandir(directory)` thu thập `entry.name -> (st.st_mtime_ns, st.st_size)` cho mọi `*.txt` (1–2 ms cho 1,300+ file, không mở bất kỳ file nào).
- Trong `translate_node`:
  - Giữ kiểm tra `sha256_file` đầy đủ cho 4 file YAML nhỏ ở root (`book.yaml`, `chapters.yaml`, `state.yaml`, `style.yaml`).
  - Đối với `translations/*.txt`: chụp `pre_stats = _snapshot_dir_stats(paths.translations)` trước turn và `post_stats = _snapshot_dir_stats(paths.translations)` sau turn.
  - Nếu `post_stats != pre_stats`: tính chính xác tập tên file bị thêm/xóa hoặc thay đổi `(st_mtime_ns, st_size)` và băm `sha256_file` kiểm tra đúng các file đó đối chiếu với hash trong `pre_sha_if_changed` (hoặc chặn ngay nếu `translations/` có file bị ghi đè/xóa/tạo lậu) — giữ `100%` khả năng phát hiện sai phạm với chi phí `O(1)` đọc file khi bình thường.

### 3.5. Thành Phần 5 (P2.1) — Chuẩn Hóa Địa Danh & Đại Từ Trong `tien_hiep`

**Files:** `templates/styles/tien_hiep.yaml`, `.harness/source/agents/translator.md`, và chạy `tools/sync_harness_adapters.py` [Đã chốt]

1. **`templates/styles/tien_hiep.yaml`:**
   - Cập nhật guideline dòng 15–16 bổ sung quy ước nhất quán địa danh/công trình cổ trang:
     - Giữ trật tự Hán-Việt chuẩn kèm hậu tố cho tên riêng đã định danh (`X Sơn`, `X Giang`, `X Hà`, `X Hồ`, `X Đảo`, `X Độ`, `X Châu`, `X Phong`, `X Cốc`, `X Hạng`, `X Phường`, `X Vương triều`); không đảo ngữ tự phát thành `đảo X`, `sông X`, `bến X`, `ngõ X` khi chưa được glossary quy ước.
     - Đạo quán (`观`) thống nhất dùng hậu tố **`Quán`** (ví dụ: `Huyền Đô Quán`, `Kim Đỉnh Quán`), phân biệt với chức danh/quan ải (`Quan`).
   - Gia cố mục cấm đại từ: nhấn mạnh thêm `cậu ta`, `cậu ấy`, `bọn tôi` (thay bằng `hắn`, `y`, `gã`, `thiếu niên`, `bọn ta` / `chúng ta`).
2. **`.harness/source/agents/translator.md` (rồi sync ra cả 5 harness qua `tools/sync_harness_adapters.py`):**
   - Trong mục 5 (*Mental self-check*, dòng 50): thêm tường minh `cậu ta`, `cậu ấy`, `bọn tôi` vào danh sách đại từ cần tự rà trước khi ghi file.
   - Bổ sung mục ngắn **Surgical Repair Mode (`[SURGICAL REPAIR — JSON PATCH ONLY]`)**: nêu rõ khi được yêu cầu vá từng dòng lỗi trong phiên ấm, **không gọi tool đọc/ghi file**, chỉ trả về JSON `{"status": "patched", "chapter_id": ..., "line_patches": [...]}` đúng theo các dòng được chỉ định.

### 3.6. Thành Phần 6 (P2.2) — Telemetry Lỗi & Tổng Kết `retry_summary` Trong `run_summary.json`

**Files:** `src/dich_truyen_agent/orchestrator/models.py`, `src/dich_truyen_agent/orchestrator/tracer.py`, `src/dich_truyen_agent/orchestrator/graph.py` [Đã chốt + Architect Call]

1. **`_record_harness_invocation()` (`graph.py`):**
   - Thêm 2 tham số keyword-only: `failure_reason: str | None = None` và `surgical_repairs: int = 0`.
   - Khi `failure_reason` có giá trị: chuẩn hóa thành 1 dòng (gộp whitespace), chạy `scrub_sensitive_text()`, loại bỏ đoạn trích văn chương nếu quá dài hoặc cắt gọn tối đa **`240` ký tự** (`failure_reason[:240]`), rồi lưu vào `inv["failure_reason"]`. Khi `surgical_repairs > 0`, lưu `inv["surgical_repairs"] = surgical_repairs`.
2. **`RunSummary` & `ActivityTracer` (`orchestrator/models.py`, `tracer.py`):**
   - Thêm trường `retry_summary: dict[str, Any] = Field(default_factory=dict)` trên `RunSummary`.
   - Thêm hàm phân loại nguyên nhân `_classify_failure_bucket(status: str, reason: str | None) -> str`:
     - Trả về 1 trong các bucket xác định: `"cjk_residue"`, `"glossary_proposal_conflict"`, `"rejected_alias"`, `"length_ratio"`, `"bad_header"`, `"missing_staged_txt"`, `"yaml_syntax"`, `"recitation"`, `"quota"`, `"timeout"`, `"other"`.
   - Mỗi khi `ActivityTracer.record_invocation()` thêm một `chapter_translation` invocation, cập nhật `self.summary.retry_summary`:
     ```python
     {
         "promoted_count": int,
         "first_try_promoted_count": int,           # attempt == 1, surgical_repairs == 0
         "surgical_repair_promoted_count": int,     # status == "promoted" and surgical_repairs > 0
         "repair_requested_count": int,             # status == "repair_requested"
         "failed_invocations": int,                 # status in {"verify_failed", "promote_failed", "failed", "quota_exhausted"}
         "by_status": dict[str, int],
         "by_reason_bucket": dict[str, int],        # đếm trên repair_requested + failed_invocations
     }
     ```
   - **Ghi chú tương thích [Architect Call]:** Để việc gom `failed_invocations` không bị ảnh hưởng khi một turn vừa kích hoạt `repair_requested`, tách rõ `repair_requested_count` khỏi `failed_invocations` (chỉ đếm lượt thất bại thật sự khiến phiên bị đóng/escalate).

---

## 4. Rủi Ro Đã Lường Trước & Biện Pháp Phòng Ngừa

1. **Rủi ro vòng lặp vô hạn hoặc sửa nhầm dòng khi JSON Line-Patch lỗi:**
   - Khóa cứng `max 1 surgical turn per attempt`; kiểm tra chặt tập `line` trả về phải là tập con của `target_line_numbers`, không có newline nhúng, và `chapter_id` khớp. Nếu lệch dù chỉ 1 điều kiện -> fallback ngay sang `Attempt 2` đóng phiên như cũ.
2. **Rủi ro đồng bộ `RunOutcome.exit_code` hoặc tổng kết `usage` bị cộng đúp khi thêm turn vá:**
   - Lượt 1 ghi nhận `usage` của lượt dịch gốc; lượt vá ghi nhận **delta `usage`** riêng của turn vá từ `AgyStreamSession._compute_turn_deltas()` -> tổng `total_usage` phản ánh chính xác 100% token thực tiêu thụ, không bao giờ cộng đúp.
3. **Rủi ro stale cache khi test hoặc khi recovery khôi phục promotion:**
   - Key cache theo `(resolved_path, st_mtime_ns, st_size)` + ép `atomic_write` sinh inode & mtime mới + `clear_glossary_caches()` cho test.
4. **Rủi ro `adapter drift` khi sửa `.harness/source/agents/translator.md`:**
   - Luôn chạy `uv run python tools/sync_harness_adapters.py` và kiểm chứng bằng `--check`.

---

## 5. Phạm Vi Kiểm Thử & Benchmark Nghiệm Thu (What's Left to the Builder)

1. **Unit & Integration Tests (TDD):**
   - `tests/test_glossary.py`: kiểm tra Turn 1 không cắt quá 160 thuật ngữ trên chương đang dịch (ví dụ 220 thuật ngữ khớp chương đầu được giữ đủ 220, trong khi lookahead vẫn bị trần 120); kiểm tra `validate_staged_glossary_consistency()` không tạo/sửa `glossary-conflicts.yaml` khi bị chặn và trả đủ danh sách dòng lệch; kiểm tra cache hit/invalidate của `_load_glossary` khi file bị sửa.
   - `tests/test_text_norm.py` & `tests/test_workspace.py`: kiểm tra `normalize_staged_chapter_header()` (bỏ BOM, thêm `# `, thêm dòng trống dòng 2, KHÔNG chạm khi lệch `chapter_id`); kiểm tra `verify_staged_chapter()` trả `bad_lines`, `cjk_char_count`, `length_ratio_ok`, `error_kind`.
   - `tests/test_session_budget.py`: kiểm tra trần động `120_000` vs `150_000` khi `raw_cjk_chars >= 10_000` và giữ cố định khi truyền tường minh `target_budget`.
   - `tests/test_agy_stream.py`: kiểm tra `res.data["response"]` giữ trọn JSON patch `> 2000` ký tự (`<= 16384`).
   - `tests/test_orchestrator_graph.py` & `tests/test_tracer.py`: kiểm tra toàn luồng in-session surgical repair thành công cho (a) `1–5` chữ Hán sót, (b) lệch glossary `staged_txt` + `staged_yaml`, (c) fallback sang Attempt 2 khi patch JSON sai hoặc `ratio < 1.5`, (d) `os.scandir` phát hiện file `translations/*.txt` bị sửa trộm giữa turn, (e) `retry_summary` & `failure_reason` trong `run_summary.json`.
   - `ruff format --check`, `ruff check`, `uv run python tools/sync_harness_adapters.py --check`, và toàn bộ `uv run python -m pytest -q`.
2. **Live Benchmark Đối Chiếu (Không chạm `books/kiem-lai` gốc):**
   - Dùng `tools/clone_book_benchmark.py` nhân bản **10 chương dài cuối truyện *Kiếm Lai*** (khuyến nghị dải `Ch.1075..1084` — nơi từng phát sinh nhiều xung đột `location`, chương dài >12k chữ và có >200 thuật ngữ khớp mỗi chương) vào workspace benchmark cô lập.
   - Chạy `orchestrate` với `v2.10`, đo qua `tools/benchmark_metrics.py` + `run_summary.json`, và lập bảng đối chiếu trực tiếp với các ngưỡng mục tiêu ở **Mục 1.2** lưu vào `docs/benchmarks/`.
