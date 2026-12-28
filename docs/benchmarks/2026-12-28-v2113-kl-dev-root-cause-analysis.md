# Phân tích Root Cause các cổng trượt của v2.11.3 (`kl_dev`)

**Ngày phân tích:** `2026-12-28`
**Mốc mã nguồn ứng viên:** `ba96f7ded055e9f610597fecbaebce3140eae943` (đã merge vào `main` tại `f42c582`)
**Báo cáo nghiệm thu gốc:** [2026-12-26-v2113-hybrid-cross-book-acceptance.md](2026-12-26-v2113-hybrid-cross-book-acceptance.md)
**Đặc tả thiết kế:** [2026-12-26-v2113-hybrid-balanced-quality-design.md](../superpowers/specs/2026-12-26-v2113-hybrid-balanced-quality-design.md)
**Mã băm chấm mù `kl_dev` (`review_digest`):** `80304735629dba1dcdf2c22821696a1683de95c21cf7a6ef2c566e23dacbbe62`

> **Lưu ý phạm vi & bảo mật:** Phân tích thực hiện cô lập trên `kl_dev` (trọng tâm đối chiếu sâu `ch5`, `ch84`, `ch1075`, `ch1081` cùng metadata `reviews-dev` và telemetry lượt chạy). Báo cáo không trích dẫn văn bản truyện, lời thoại hay tên riêng chưa chuẩn hóa.

---

## 1. Tóm tắt các cổng trượt trên `kl_dev` (17 chương, `173.726` CJK)

| Hạng mục | `L0` (`2daafde`) | `selected` (`ba96f7d`) | `A` (`2daafde`) | Ngưỡng Mục 9 | Trạng thái |
|---|---:|---:|---:|---:|---|
| Local hoàn chỉnh | 16/17 (+3 replay) | **17/17** (0 replay, 0 esc.) | — | 17/17 | Đạt |
| Tốc độ (`CJK/s`) | 45,53 | **61,53 (`135,1%` `L0`)** | 103,98 | ≥ 80% `L0` | Đạt |
| Token `agy` / `A` | 35,0% (`2.052.426`) | **31,7% (`1.860.476`)** | 100,0% (`5.863.996`) | ≤ 15% | **Trượt** |
| Điểm chấm mù (`local` / `final`) | 6,58 | **6,63 / 6,63** (`sel − L0 = +0,05`) | **9,02** | ≥ 7,5 / ≥ 8,0 | **Trượt** |
| Chênh `A − selected` | 2,45 | **2,40** (W/T/L `0/0/17`) | — | ≤ 1,0 | **Trượt** |
| Lỗi nghiêm trọng (`final`) | 35 | **34** (`0` hallucination, `0` major_omission) | 1 | 0 | **Trượt** |
| Chương có cảnh báo làm `-y` dừng | — | **16/17 (`94,1%`, 205 cảnh báo)** | 1/17 | Chỉ số vận hành | Cao |
| Nhánh chẩn đoán `B1` (`cd38da9`) | — | 13/17 (`blocked` ở `ch1081`) | — | 17/17 | **`incomplete`** |

**Phân loại 34 lỗi nghiêm trọng ở `selected/final`:**
- `severe_mistranslation`: **17** (17/17 chương)
- `wrong_name`: **12** (0/5 `seed`, 2/2 `mid`, 10/10 `long`)
- `broken_structure`: **3** (`ch7`, `ch1080`, `ch1084`)
- `modern_pronoun`: **2** (`ch84`, `ch1081`)

---

## 2. Root Cause 1 — Chi phí `agy` `31,7%` > `15%`

**100,0% (`1.860.476` token) đến từ `glossary_mining`**; chi phí dịch, escalation và fallback đều bằng **`0` token**.

| Lát cắt | Số lượt mining (`gemini-helium-medium`) | Ứng viên gửi | Chấp nhận | Bị loại (%) | Token `agy` inclusive | Token / term nhận |
|---|---:|---:|---:|---:|---:|---:|
| `kiem_lai_seed` (4–8) | 1 | 106 | 7 | 88 (83,0%) | 282.453 | 40.350 |
| `kiem_lai_mid` (84–85) | 1 | 118 | 14 | 91 (77,1%) | 230.021 | 16.430 |
| `kiem_lai_long` (1075–1084) | 5 | 724 | 39 | **659 (91,0%)** | **1.348.002** | **34.564** |
| **Tổng `kl_dev`** | **7** | **948** | **60** | **838 (88,4%)** | **1.860.476** | **31.008** |

**Hai cơ chế cộng hưởng:**
1. **Tỷ lệ ứng viên rác rất cao (`88,4%`, riêng `long` là `91,0%`):** `extra_sent=12` ở lát cắt dài không tạo thêm được term nào (`extra_accepted=0`).
2. **Chi phí cố định mỗi lượt `AgyStreamSession` lớn:** mỗi lượt mining tuần tự (`208.004–368.836` token inclusive) phải nạp lại ngữ cảnh harness và thực hiện vòng đọc JSON/ghi YAML bên trong `send_turn`. Chỉ cần 5 lượt trên `kiem_lai_long` đã tiêu tốn `1.348.002` token (`23,0%` tổng chi phí `A` của cả 17 chương).

---

## 3. Root Cause 2 — `severe_mistranslation` (`17/17`) và khoảng cách `2,40` điểm

**Nguyên nhân cốt lõi là trần năng lực mô hình gốc (Gemma 4 26B A4B Q4_K_XL QAT) trên văn phong cổ điển *Kiếm Lai*, không phải lỗi biên chunk:**

- **Kiểm chứng trên chương ngắn sạch hoàn toàn (`ch5`):** chỉ `2.448` CJK, `0` cảnh báo QA, `0` term bị cắt, `0` `wrong_name`, `0` lỗi ngoặc nhưng vẫn chỉ đạt **`6,16/10` so với `A 9,04`**.
- **Không tập trung ở biên chunk:** độ tương đồng Jaccard so với `A` ở vùng biên (±2 đoạn) ngang bằng hoặc cao hơn giữa chunk trên cả 4 chương khảo sát (`ch5`: `0,565 vs 0,565`; `ch84`: `0,700 vs 0,640`; `ch1075`: `0,628 vs 0,625`; `ch1081`: `0,650 vs 0,617`).
- **Biểu hiện đo được xuyên suốt chương:**
  - **Không bó hẹp ở đoạn cổ văn:** tỷ lệ đoạn có độ tương đồng thấp (`Jaccard < 0,50` so với `A`) ở đoạn giàu hư từ cổ thực tế *thấp hơn* đoạn văn thường trên cả 4 chương (`ch5`: `16,7% vs 33,3%`; `ch84`: `0,0% vs 14,8%`; `ch1075`: `12,5% vs 16,7%`; `ch1081`: `7,7% vs 13,7%`).
  - **Câu lược chủ ngữ (pro-drop) chiếm ưu thế:** `89–98%` đoạn văn không có đại từ mở đầu tường minh (`ch5`: `45/48`; `ch84`: `191/207`; `ch1075`: `348/372`; `ch1081`: `205/210`).
  - **Trôi sắc thái hiện đại & calque từ nối:** xuất hiện ở `ch84`, `ch1075`, `ch1081`, đi kèm suy giảm đại từ cổ trang và lạm dụng đại từ số nhiều hiện đại (`ch1081`: `bọn họ` `20 vs A=3`, `họ` `27 vs A=8`).
  - **Biến động độ dài đoạn & sinh ngoặc kép thừa ở chương dài:** `ch1075` có `8` đoạn `< 0,8x`, `8` đoạn `> 1,25x` so với `A` và `+8` cặp ngoặc kép thừa; `ch1081` có `2` đoạn `< 0,8x`, `8` đoạn `> 1,25x` và `+6` cặp ngoặc kép thừa.
  - **Giới hạn phép đo proxy:** nếu chưa chấm ngữ nghĩa từng câu, không thể tách chính xác tỷ lệ từng lỗi thành ngữ/đảo chủ–tân bên trong khoảng cách `2,40` điểm; tuy nhiên mẫu phân bố đều toàn bộ `17/17` chương cho thấy giới hạn nhất quán ở tầng mô hình dịch.

---

## 4. Root Cause 3 — `wrong_name` (`12/17` chương: `0/5` seed, `2/2` mid, `10/10` long)

Phân tích chi tiết trên `ch5` (`0` miss), `ch84` (`0` `sel`-only miss), `ch1075` (`12` `sel`-only / `11` both), `ch1081` (`17` `sel`-only / `5` both) chỉ ra 4 cơ chế:

1. **Trần cứng `cap=600` token trong [`hybrid_prompt.py:67`](../../src/dich_truyen_agent/orchestrator/hybrid_prompt.py#L67) + đệ quy `terms.overflow` trong [`hybrid.py:1443-1448`](../../src/dich_truyen_agent/orchestrator/hybrid.py#L1443-L1448) (nguyên nhân số 1 ở `kiem_lai_long`):**
   - Chỉ nhóm `is_canonical | character | rejected_aliases | narrator_pronoun` vào `required`; các thực thể `location`, `sect`, `item`, `cultivation`, `place` chưa canonical rơi vào `others` và bị cắt khi chạm trần `600` token (`hybrid_prompt.py:114-116`).
   - **`ch1075`:** bị cắt **65** lượt term (`location: 34, sect: 18, item: 6, place: 4, cultivation: 3`) ở 4/8 chunk → chiếm **`11/17 (64,7%)`** lỗi `sel`-only.
   - **`ch1081`:** bị cắt **111** lượt term (`location: 82, cultivation: 10, item: 8, sect: 6, place: 5`) ở 9/11 chunk → chiếm **`25/26 (96,2%)`** lỗi `sel`-only (**nhóm `required` có `0/26` lỗi**).
   - **Hệ quả dây chuyền:** dù slot `16.384` còn trống **`~10.000+` token**, nhánh `if terms.overflow: split_for_budget(...)` vẫn chẻ đệ quy 5 chunk cha của `ch1081` xuống micro-chunk **`452–477` CJK**, vừa làm vụn ngữ cảnh vừa tiếp tục bỏ đói `optional` (8/11 chunk chỉ còn 2–9 dòng `optional`).
2. **Stub 4 họ trong [`hybrid_glossary.py:137`](../../src/dich_truyen_agent/orchestrator/hybrid_glossary.py#L137) (nguyên nhân chính ở `ch84`, đáng kể ở `long`):**
   - Toàn bộ term `A`-only bị sót khỏi mining đều không lọt bộ dò 4 họ (`rejected_by_miner=0`):
     - `ch84`: `15` term sót (`character: 7, location: 4, item: 3, other: 1`) → **`5` lệch** (`dropped=0`, do toàn bộ glossary của `ch84` dưới `487t`).
     - `ch1075`: `10` term sót → **`2` lệch** (gồm 1 nhân vật 3 chữ Hán xuất hiện 6 lần).
     - `ch1081`: `11` term sót → **`6` lệch** (`character: 3, location: 2, other: 1`).
   - **Sai thanh điệu/dấu Hán-Việt khi thiếu prompt:** `6/17` lỗi `sel`-only ở `ch1081` (bị cắt khỏi prompt), `1/1` item ở `ch84`, `2/2` term `A`-only ở `ch1075`, và `2/6` ở `ch1081` chỉ lệch dấu/thanh điệu.
3. **Bỏ qua/biến dạng một số term đã có trong prompt:**
   - Ở `ch1075` có `2` term `character` nằm trong `required` (có đủ `narrator_pronoun` và `dialogue_pronouns`) vẫn bị mô hình sửa lệch âm tiết giữa; ngoài ra còn `4` lỗi ở `optional` (`ch1075`) và `1` (`ch1081`).
4. **`glossary_adherence_missing` chỉ ở mức `REVIEW` thụ động ([`hybrid_policy.py:173-179`](../../src/dich_truyen_agent/orchestrator/hybrid_policy.py#L173-L179)) + nhiễu đa nghĩa 2 chữ Hán:**
   - Chương thiếu `20–26` term vẫn được promote thẳng (`escalated_chunks=0`).
   - `14/16 (87,5%)` term mà cả `selected` và `A` đều bỏ (`both_miss`) là từ 2 chữ Hán đa nghĩa trong snapshot `5.261` mục, gây `186` cảnh báo làm `-y` dừng `16/17` chương (`94,1%`).

---

## 5. Root Cause 4 — `modern_pronoun`, tụt điểm `ch84` (`−1,32` vs `L0`) và `broken_structure`

### 5.1. Tụt điểm `ch84` (`selected 6,40` vs `L0 7,72`)
Phân tích điểm phụ của `judge` xác nhận **4 trục còn lại bằng hệt `L0`**, toàn bộ mức tụt nằm ở trục xưng hô/văn phong:
- `judge selected`: `[7.0, 8.0, 7.5, **5.5**, 8.5]` (3 lỗi, có `modern_pronoun`)
- `judge L0`: `[7.0, 8.0, 7.5, **8.0**, 8.5]` (2 lỗi, không có `modern_pronoun`)

**4 nguyên nhân cụ thể:**
1. **Thiếu danh sách cấm đại từ hiện đại trong `balanced_craft()` ([`hybrid_prompt.py:130-136`](../../src/dich_truyen_agent/orchestrator/hybrid_prompt.py#L130-L136)):** bản `L0` (`llama_server.py:242-254`) liệt kê tường minh danh sách cấm (`tôi`, `chúng tôi`, `bọn tôi`, `anh ấy`, `cô ấy`, `anh ta`, `cô ta`, `cậu ta`, `cậu ấy`), còn `balanced-v1` chỉ viết hướng dẫn chung.
2. **Regex [`qa.py:32-38`](../../src/dich_truyen_agent/qa.py#L32-L38) quá hẹp:**
   - `_MODERN_PRONOUN_INITIAL_TOI_RE` chỉ bắt `Tôi` viết hoa đầu đoạn → bỏ lọt **3 chữ `tôi` viết thường giữa câu** ở `ch84` (dòng 247).
   - `_MODERN_PRONOUN_MULTI_RE` thiếu `cậu` đơn (3 lần ở `ch84` dòng 55), `ông ấy` (6 lần ở `ch84`, 1 ở `ch1081`), `bà ấy`, `ông ta`, `bà ta`, `em ấy`, `chúng mình`, `tụi mình`, `tớ`, `em`, `bác`, `mấy người`, và không cảnh báo mật độ cao của `bọn họ` (`ch1081`: `20 vs A=3`) / `họ` (`27 vs A=8`).
   - Sau khi `local_repair` vá 1 từ khớp regex hẹp, `check(text, repaired=True)` báo `PASS` dù các đại từ hiện đại khác vẫn còn nguyên.
3. **Mining gán `narrator_pronoun` từ snippet 40 ký tự:** ở `ch84`, `4/5` nhân vật mới mined nhận `narrator_pronoun` khác `A` (trong đó có `1` mục dính đại từ hiện đại).
4. **Chia đoạn quá vụn:** `103/107` chunk của `kl_dev` bị xếp `multi_speaker`; `ch84` bị chẻ thành `5` chunk `~1.800` CJK (so với `3` chunk `~3.000` CJK của `L0`). Khi căn thẳng đoạn, `L0` thắng Jaccard so với `A` trên cả 3 chunk cuối (`0,657 vs 0,642`; `0,685 vs 0,662`; `0,703 vs 0,683`).

### 5.2. `broken_structure` (`ch7`, `ch1080`, `ch1084`)
*Không đọc toàn văn 3 chương này; đối chiếu từ log vận hành và mã nguồn:*
- Cả 3 đều nhiều chunk (`ch7`: 3, `ch1080`: 9, `ch1084`: 6), `repaired_chunks=0`, `escalated_chunks=0` và **cả 3 đều dính `source_unbalanced_quotes`** rồi được promote thẳng.
- **Lỗ hổng trong [`hybrid_policy.py`](../../src/dich_truyen_agent/orchestrator/hybrid_policy.py#L381-L394):**
  1. `source_unbalanced_quotes` luôn là `REVIEW`/`review`.
  2. Khi có `source_line` và `scope != "chapter"`, `unbalanced_quotes` bị hạ cấp thành `REVIEW` (`defer`), tắt luôn bước sửa ngoặc ở biên chunk.
  3. `low_paragraph_ratio < 0.78` (`hybrid_policy.py:121-130`) chỉ lưu trong `observations`, không sinh `Finding`.
  4. Chưa có kiểm tra **tương đương số cặp ngoặc theo từng đoạn** (`raw` vs `vi`) nên các đoạn sinh thêm ngoặc cân bằng (`+8` ở `ch1075`, `+6` ở `ch1081`) không bị phát hiện.

---

## 6. Lý do không benchmark và evaluate `gz_eval` (và `kl_eval`)

- **Quy tắc chống rò rỉ holdout (Spec §4.1, §4.2, §9 & Task 19 Step 3–4):** 22 chương độc lập (`kl_eval`: 12 chương; `gz_eval`: 10 chương `1500–1504`, `1515–1519`) chỉ được mở **đúng một lần** sau khi `kl_dev` đạt đủ mọi cổng và khóa (`freeze`) một cấu hình duy nhất.
- **Chặn cứng trong mã harness (`tools/hybrid_benchmark/cli.py`, `evidence.py:check_freeze`):** mọi lệnh `run --group gz_eval` / `kl_eval` đều đòi `freeze.json` hợp lệ. `freeze` tự động từ chối vì `kl_dev` trượt chất lượng (`6,63`), chênh lệch (`2,40`), lỗi nghiêm trọng (`34`), chi phí (`31,7%`) và `B1` chưa hoàn tất (`13/17`).
- **Không được bù chéo giữa 2 truyện:** Mục 9 yêu cầu *mỗi nhóm* đạt độc lập. Chạy thêm `gz_eval` lúc này không thể đổi kết luận `opt_in_only`, mà chỉ làm tốn thêm GPU/token và làm bẩn tập holdout sạch (đặc biệt dải biên `1515–1519` có 2 `author_note`) trước vòng `v2.12.0`.

---

## 7. Đòn bẩy kỹ thuật ưu tiên cho `v2.12.0`

| Ưu tiên | Hạng mục | Tác động dự kiến |
|---:|---|---|
| **P0** | Thử model/quant/LoRA mạnh hơn (theo roadmap Mac mini M6: Qwen4-35B-A3B / Hy-MT3-30B / MLX-LM) hoặc routing chọn lọc + hậu kiểm ngữ nghĩa `agy` | Phá trần **`6,63 → ≥ 8,0`** (`severe_mistranslation: 17/17`) |
| **P1** | Thay trần cứng `cap=600` bằng ngân sách `<glossary>` động theo `slot_ctx` (`2.000–3.000t`), bỏ chẻ micro-chunk chỉ vì `terms.overflow`, ưu tiên giữ thực thể ≥3 CJK | Xóa **`65–96%`** lỗi `wrong_name` ở lát cắt dài |
| **P1** | Thay stub 4 họ trong `hybrid_glossary.py`, lọc cục bộ 91% ứng viên rác hoặc chuyển `--hybrid-glossary-mode local`, mở rộng ngữ cảnh gán `narrator_pronoun` (cấm đại từ hiện đại khi `tone=archaic`) | Kéo chi phí **`31,7% → < 15%`** và chặn sót tên mới |
| **P2** | Đưa lại danh sách cấm đại từ vào `balanced_craft()`, mở rộng regex `qa.py` (`tôi` thường giữa câu, `cậu` đơn, `ông ấy`/`bà ấy`/`em`/`bác`/`bọn họ`), quét lại toàn chunk sau sửa | Khôi phục `ch84` (`−1,32`) và chặn `modern_pronoun` |
| **P2** | Nâng ngưỡng chunk tối thiểu (`2.500–3.000` CJK / giữ nguyên chương `< 4.500` CJK), thêm kiểm tra cân bằng ngoặc/đoạn theo từng đoạn, nâng `low_paragraph_ratio` lên `REVIEW`, lọc nhiễu 2 chữ Hán ở adherence | Giảm `broken_structure` và giảm cảnh báo giả `-y` (`186` mục) |
