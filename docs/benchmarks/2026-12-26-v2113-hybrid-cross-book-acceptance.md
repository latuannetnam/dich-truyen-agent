# Nghiệm thu v2.11.3 — Hybrid Balanced Quality (Kiếm Lai & Cẩu Tại)

**Ngày thực hiện:** `2026-12-28` (`L0`/`A`: `2026-12-26`, `B1`: `2026-12-27`, `B2 screen`, `selected` & chấm mù `kl_dev`: `2026-12-28`)
**Quyết định phát hành:** **`fail` — chỉ phát hành dạng tùy chọn (`opt-in`: `--hybrid-quality-profile balanced`)**
**Đổi mặc định (Task 20):** **Bỏ qua.** Giữ nguyên `--engine agy` và `--hybrid-quality-profile legacy`.
**Trạng thái tập độc lập (22 chương):** **`kl_eval` (12 chương) và `gz_eval` (10 chương) tiếp tục ĐÓNG.**

---

## 1. Mốc mã nguồn và mã băm đối chứng

| Thành phần | Commit / Digest |
|---|---|
| Base nhánh (`main`) | `50fc6d4f2cdb52a01cef2471ad0c2d4837f51da0` |
| Đối chứng `L0` & `A` | `2daafde5c5b9d0a307662dc9e23cb6ec6e13de20` |
| Chẩn đoán `B1` (`incomplete`) | `cd38da90a7817004e38365dc0aa7c5d00fec8f6a` |
| Ứng viên `selected` (`balanced-v1`) | `ba96f7ded055e9f610597fecbaebce3140eae943` |
| `manifest_digest` | `2cec1d1ea48b8d371b4b23815d32bfa6db20932019f29e4b6d6dc958b8bba472` |
| `prepared_digest` | `4c3f1266f76ee556d48ad432c33632eee4ad7a4a66673298e68cc3d01f26fbb2` |
| `parity_digest` (`ba96f7d`) | `cb67fa9e91801da72f1d55bc4cccdf27cc3abbd6e1eac745fbccc46e729a2664` |
| `review_digest` (`kl_dev`) | `80304735629dba1dcdf2c22821696a1683de95c21cf7a6ef2c566e23dacbbe62` |

### Phân biệt trạng thái bằng chứng

- **Đo thật hoàn chỉnh (GPU + `agy` native cô lập):**
  - `kl_dev` 17 chương (`173.726` CJK) cho `L0` (`2daafde`), `A` (`2daafde`), `selected` (`ba96f7d`).
  - Sàng lọc `B2` 33 lượt (`B2a`, `B2b`, `B2c`, `B2d` trên chương `5, 84, 1081`) tại `ba96f7d`.
  - Chấm mù độc lập `kl_dev` (17×2 lượt độc lập + 11 lượt phân xử `judge`).
- **Đo thật nhưng chưa đủ mẫu số (`incomplete`):**
  - `B1` tại `cd38da9` hoàn tất 13/17 chương (bị chặn ở chương `1081` do lỗi giả dương dấu phân cảnh trang trí cuối chương trước bản vá `6ce0607`). Chỉ dùng chẩn đoán, không đưa vào so sánh tỷ lệ toàn bộ.
- **Kiểm chứng CPU / fixture:**
  - `verified_legacy_parity` đối chiếu `3044d0d`, `2daafde` và `ba96f7d`.
  - Bộ kiểm thử offline: `1359 passed, 1 skipped` (lock, Ruff check/format, adapter sync, privacy, `git diff --check` đều trả `0`).
- **Chưa mở (đóng theo cổng nghiệm thu Mục 9):**
  - `kl_eval`: 12 chương (`74–77`, `90–93`, `1092–1095`).
  - `gz_eval`: 10 chương (`1500–1504`, `1515–1519`). Nhãn `author_note` của `1515` và `1519` đã khóa trước từ nguyên tác nhưng chưa chạy dịch thử bất kỳ nhánh nào.

---

## 2. Các bản sửa phát sinh trong quá trình đo `kl_dev`

Trước khi chạy đủ 17 chương `selected`, các lượt sàng lọc phát hiện và sửa triệt để 3 lỗi thực tế (theo TDD, giữ nguyên hành vi `legacy`):

1. **`dee5803`** — `fix(hybrid): enforce json_object for balanced repair and include finding details`
   - Gửi `"response_format": {"type": "json_object"}` khi `strict_json=True` trong `LlamaServerRunner._chat_complete`. Trước đó, **0/6 (0%)** lượt sửa `balanced` áp dụng được bản vá (2 lượt ở `B1` + 4 lượt ở `B2a` đầu tiên) do JSON bị bọc markdown/wrapper.
   - Bổ sung chi tiết không nhạy cảm (`modern_pronoun:<phrase>`, `rejected_alias:<alias>=><expected>`, `cjk_residue:<char>`) vào `repair_targets()` và `_Rejected`.
   - Hiệu quả đo thật: tỷ lệ sửa local thành công đạt **14/14 (100%)** ở B2 screen và **2/2 (100%)** ở `selected` 17 chương.
2. **`6ce0607`** — `fix(hybrid): allow omitting trailing ornamental dividers before paratext`
   - Kiểm tra cấu trúc cô lập ở chương `1081` xác nhận dòng cuối (32 ký tự) là lời quảng bá website trong ngoặc đơn sau hai dòng `————` liên tiếp; thân truyện `L1–L427` không có dấu phân cảnh nào và cả `L0`, `A`, `B1`, `B2a` đều giữ đủ 100% văn xuôi.
   - Đồng bộ `hybrid_policy.py` với `text_norm.py` (`_strip_orphan_trailing_dividers`) và `translator.md` (loại bỏ dấu trang trí cuối chương trước paratext trong ngoặc `（…）`/`(…)` hoặc orphan trailer cuối chương). Giữ nguyên kiểm tra nghiêm ngặt cho dấu phân cảnh giữa truyện và `【…】`.
3. **`ba96f7d`** — `fix(benchmark): allow deterministic pre-generation split parents in paired screen`
   - Cho phép các node cha `action="split"` xác định trước khi sinh (do `terms.overflow` ở chương glossary lớn như `1081`) trong `screen.py:_paired_complete()`, vẫn bắt buộc có ít nhất 1 chunk lá trả về bằng chứng cặp đầy đủ.

---

## 3. Sàng lọc B2 (`screen-edd46e18872f4ef1a7a211dd12100bde`)

Chạy trên `ba96f7d`, tổng thời gian **`1h22m0s`**, **33/33 lượt hoàn tất (`exit 0`)**, **33/33 `local_status=complete`**, **0 escalation**, **14/14 lượt sửa local thành công (100%)**:

| Nhánh | Biến thể thắng | Bằng chứng định lượng trên chương `5, 84, 1081` |
|---|---|---|
| `B2a` (vị trí glossary) | `after` | `ch84`: nhanh hơn (`138,0s` vs `144,8s`), ít sửa hơn (`1` vs `2`), cache hit cao hơn (`21,9%` vs `21,1%`); `ch5`/`ch1081` ngang nhau (`21,2%` / `39,1%`). |
| `B2b` (chọn tên/note/style) | `craft` | `ch1081`: `names` giảm prompt `40.078 → 35.673` và nâng cache `32,7% → 36,7%`; `craft` nâng tiếp cache lên **`39,1%`** (`ch5` `21,2%`, `ch84` `21,9%`). |
| `B2c` (chia đoạn) | `adaptive` | `ch84`: nhanh hơn (`137,4s`, 1 repair, `21,9%` cache) so với `legacy` (`154,2s`, 2 repair, `8,8%` cache); `ch1081`: gọn hơn (`11/16` region vs `12/21`). |
| `B2d` (mining tên hiếm) | `extras` | Hoạt động đúng không phát sinh thêm batch/turn: `ch5` (`0/21`), `ch84` (`1/59`, `181.235` tok), `ch1081` (`1/103`, `307.541` tok). |

Tổ hợp thắng cuộc trùng đúng cấu hình `balanced-v1` mặc định tại `ba96f7d`; không cần sửa thêm mã trước khi chạy đủ 17 chương `selected`.

---

## 4. Số liệu vận hành `kl_dev` (17 chương, `173.726` CJK)

Cả 9 receipt (`L0`, `selected`, `A` × 3 lát cắt) đều qua `evidence.validate_receipt()` và khớp `input_digest` từng lát cắt (`kiem_lai_seed`: `7919cd414e43`, `kiem_lai_mid`: `722cb6c03119`, `kiem_lai_long`: `83603b636ed9`).

| Lát cắt | Nhánh | Ch | Local đủ | Replayed | Raw CJK | Active (s) | Wait (s) | Replay (s) | CJK/s | % vs `L0` | Token `agy` | % vs `A` | QA warn | QA err |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `kiem_lai_seed` (4–8) | `L0` | 5 | 5/5 | 0 | 19.782 | 456,0 | 0,0 | 0,0 | 43,38 | 100,0% | 277.520 | 23,0% | 0 | 0 |
| `kiem_lai_seed` (4–8) | `selected` | 5 | 5/5 | 0 | 19.782 | 329,9 | 0,0 | 0,0 | 59,96 | **138,2%** | 282.453 | 23,5% | 4 | 0 |
| `kiem_lai_seed` (4–8) | `A` | 5 | 0/5 | 0 | 19.782 | 219,1 | 0,0 | 0,0 | 90,29 | 208,1% | 1.204.327 | 100,0% | 0 | 0 |
| `kiem_lai_mid` (84–85) | `L0` | 2 | 2/2 | 0 | 18.241 | 359,9 | 0,0 | 0,0 | 50,68 | 100,0% | 166.867 | 43,5% | 0 | 0 |
| `kiem_lai_mid` (84–85) | `selected` | 2 | 2/2 | 0 | 18.241 | 308,0 | 0,0 | 0,0 | 59,23 | **116,9%** | 230.021 | 60,0% | 2 | 0 |
| `kiem_lai_mid` (84–85) | `A` | 2 | 0/2 | 0 | 18.241 | 136,8 | 0,0 | 0,0 | 133,30 | 263,0% | 383.284 | 100,0% | 1 | 0 |
| `kiem_lai_long` (1075–1084) | `L0` | 10 | 9/10 | 3 | 135.703 | 3.000,0 | 0,0 | 664,6 | 45,23 | 100,0% | 1.608.039 | 37,6% | 10 | 0 |
| `kiem_lai_long` (1075–1084) | `selected` | 10 | 10/10 | 0 | 135.703 | 2.185,6 | 0,0 | 0,0 | 62,09 | **137,3%** | 1.348.002 | 31,5% | 199 | 0 |
| `kiem_lai_long` (1075–1084) | `A` | 10 | 0/10 | 0 | 135.703 | 1.314,8 | 0,0 | 0,0 | 103,21 | 228,2% | 4.276.385 | 100,0% | 0 | 0 |
| **Tổng `kl_dev`** | **`L0`** | **17** | **16/17** | **3** | **173.726** | **3.815,9** | **0,0** | **664,6** | **45,53** | **100,0%** | **2.052.426** | **35,0%** | **10** | **0** |
| **Tổng `kl_dev`** | **`selected`** | **17** | **17/17** | **0** | **173.726** | **2.823,5** | **0,0** | **0,0** | **61,53** | **135,1%** | **1.860.476** | **31,7%** | **205** | **0** |
| **Tổng `kl_dev`** | **`A`** | **17** | **0/17** | **0** | **173.726** | **1.670,7** | **0,0** | **0,0** | **103,98** | **228,4%** | **5.863.996** | **100,0%** | **1** | **0** |

### Chi phí token `agy`, độ phủ và cảnh báo `-y` của `selected`

- **100,0% token `agy` của `selected` (`1.860.476`) đến từ `glossary_mining`**; chi phí dịch/escalation/fallback = **`0` token**.
  - `kiem_lai_seed`: `64.343` uncached in + `212.639` cache read + `5.471` out = `282.453` (`106` ứng viên, `7` accepted, `88` rejected, `0` extra).
  - `kiem_lai_mid`: `33.067` uncached in + `190.378` cache read + `6.576` out = `230.021` (`118` ứng viên, `14` accepted, `91` rejected, `3` extra / `1` accepted / `1` rejected).
  - `kiem_lai_long`: `189.713` uncached in + `1.126.978` cache read + `31.311` out = `1.348.002` (`724` ứng viên, `39` accepted, `659` rejected, `12` extra / `0` accepted / `5` rejected).
- **Tổng chunk & sửa local:** `107` chunk (`13 + 10 + 84`), **`0` escalation**, **`2/2` repair resolved** (chương `84`).
- **Tỷ lệ chương có cảnh báo làm `-y` tạm dừng:** **`16/17` (`94,1%`)**, tổng `205` cảnh báo (`186` `glossary_adherence_missing`, `14` `source_unbalanced_quotes`, `5` `ambiguous_term`), **`0` lỗi QA**. Mức cảnh báo tăng mạnh so với `L0` (`10`) do `balanced` ghi nhận toàn bộ nghi vấn thiếu tên (`n_expected / n_src < 0.5` hoặc `0`) và ngoặc nguồn không cân bằng sang `hybrid-quality-warnings.yaml` thay vì bỏ qua.

---

## 5. Kết quả chấm mù độc lập `kl_dev`

Thực hiện qua giao thức `tools/hybrid_benchmark/grading.py`: 17 bundle × 2 phiên `research` độc lập (`first`, `second`), cộng **11 phiên phân xử độc lập (`judge`)** cho các bundle có bất đồng (`review_digest`: `80304735629dba1dcdf2c22821696a1683de95c21cf7a6ef2c566e23dacbbe62`). Trọng số: ngữ nghĩa 25%, độ mượt 25%, giọng tiên hiệp 20%, xưng hô 15%, ngữ pháp/ngoặc 15%.

### Tổng hợp theo lát cắt và nhóm đối chiếu lịch sử

| Nhóm | `L0/final` (std, err) | `selected/norm` (err) | `selected/local` (err) | `selected/final` (std, err, err/1k CJK) | `A/final` (std, err) | `sel − L0` | `A − sel` | W/T/L (`sel` vs `L0`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `kiem_lai_seed` (5) | 6,54 (0,48; 7) | 6,72 (6) | 6,72 (6) | 6,72 (0,37; 6; 0,30) | 9,03 (0,14; 0) | +0,19 | +2,31 | 3/0/2 |
| `kiem_lai_mid` (2) | 6,62 (1,10; 4) | 6,39 (5) | 6,48 (5) | 6,48 (0,08; 5; 0,27) | 9,04 (0,06; 0) | −0,14 | +2,56 | 1/0/1 |
| `kiem_lai_long` (10) | 6,59 (0,47; 24) | 6,61 (23) | 6,61 (23) | 6,61 (0,45; 23; 0,17) | 9,01 (0,14; 1) | +0,02 | +2,41 | 5/0/5 |
| **Lịch sử 6 chương** (`1075,1077,1078,1080,1083,1084`) | 6,62 (0,37; 14) | 6,73 (14) | 6,73 (14) | 6,73 (0,53; 14; 0,16) | 9,03 (0,15; 0) | +0,11 | +2,29 | 4/0/2 |
| **Tổng `kl_dev` (17)** | **6,58 (0,59; 35)** | **6,62 (34)** | **6,63 (34)** | **6,63 (0,40; 34; 0,20)** | **9,02 (0,13; 1)** | **+0,05** | **+2,40** | **9/0/8** |

*(Độ lệch chuẩn hiệu `selected − A` trên 17 chương: `0,431`; W/T/L `selected` vs `A`: `0/0/17`.)*

### Chi tiết từng chương (`kl_dev`)

| Ch | Raw CJK | `L0` (err) | `sel/norm` (err) | `sel/local` (err) | `sel/final` (err) | `A` (err) | `sel − L0` | `A − sel` |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 4 | 4.107 | 7,25 (2) | 7,04 (1) | 7,04 (1) | 7,04 (1) | 8,90 (0) | −0,21 | +1,86 |
| 5 | 2.448 | 6,34 (1) | 6,16 (1) | 6,16 (1) | 6,16 (1) | 9,04 (0) | −0,18 | +2,88 |
| 6 | 3.121 | 6,95 (1) | 7,20 (1) | 7,20 (1) | 7,20 (1) | 8,96 (0) | +0,25 | +1,76 |
| 7 | 5.738 | 6,15 (1) | 6,66 (2) | 6,66 (2) | 6,66 (2) | 8,96 (0) | +0,51 | +2,30 |
| 8 | 4.368 | 5,99 (2) | 6,56 (1) | 6,56 (1) | 6,56 (1) | 9,29 (0) | +0,58 | +2,73 |
| 84 | 9.031 | 7,72 (2) | 6,21 (3) | 6,40 (3) | 6,40 (3) | 9,10 (0) | −1,32 | +2,70 |
| 85 | 9.210 | 5,53 (2) | 6,57 (2) | 6,57 (2) | 6,57 (2) | 8,98 (0) | +1,04 | +2,42 |
| 1075 | 14.247 | 6,35 (2) | 5,78 (2) | 5,78 (2) | 5,78 (2) | 8,85 (0) | −0,57 | +3,07 |
| 1076 | 11.298 | 6,90 (2) | 6,62 (2) | 6,62 (2) | 6,62 (2) | 8,88 (0) | −0,28 | +2,25 |
| 1077 | 15.927 | 6,62 (2) | 7,58 (2) | 7,58 (2) | 7,58 (2) | 8,91 (0) | +0,96 | +1,34 |
| 1078 | 16.377 | 6,88 (3) | 6,88 (2) | 6,88 (2) | 6,88 (2) | 9,18 (0) | +0,00 | +2,30 |
| 1079 | 12.575 | 7,00 (2) | 6,35 (2) | 6,35 (2) | 6,35 (2) | 9,13 (0) | −0,65 | +2,78 |
| 1080 | 15.396 | 6,11 (3) | 6,80 (3) | 6,80 (3) | 6,80 (3) | 8,96 (0) | +0,69 | +2,16 |
| 1081 | 10.483 | 5,53 (3) | 6,24 (3) | 6,24 (3) | 6,24 (3) | 9,07 (1) | +0,71 | +2,84 |
| 1082 | 13.401 | 6,72 (3) | 6,45 (2) | 6,45 (2) | 6,45 (2) | 8,89 (0) | −0,27 | +2,44 |
| 1083 | 15.161 | 6,50 (2) | 6,71 (2) | 6,71 (2) | 6,71 (2) | 9,27 (0) | +0,21 | +2,56 |
| 1084 | 10.838 | 7,25 (2) | 6,66 (3) | 6,66 (3) | 6,66 (3) | 8,98 (0) | −0,59 | +2,32 |

### Phân loại lỗi nghiêm trọng đã xác nhận (`final`)

| Nhánh | Tổng lỗi | Chi tiết loại lỗi |
|---|---:|---|
| `L0` | 35 | `severe_mistranslation`: 17, `wrong_name`: 13, `major_omission`: 3, `hallucination`: 2 |
| `selected` | 34 | `severe_mistranslation`: 17, `wrong_name`: 12, `broken_structure`: 3, `modern_pronoun`: 2 (**0 `hallucination`, 0 `major_omission`**) |
| `A` | 1 | `wrong_name`: 1 (chương `1081`) |

*(Sửa local ở chương `84` nâng điểm từ `6,21` sau chuẩn hóa lên `6,40` sau sửa.)*

---

## 6. Đối chiếu cổng nghiệm thu Mục 9

| Phép kiểm | Ngưỡng | `kl_dev` (17 ch) | `kl_eval` (12 ch) | `gz_eval` (10 ch) |
|---|---|---|---|---|
| Đủ kết quả hợp lệ mỗi nhánh bắt buộc | 17 / 12 / 10 | **Đạt** (17/17; `B1` phụ `13/17` thiếu) | Đóng | Đóng |
| Điểm local sau sửa / hybrid cuối | ≥ 7,5 / ≥ 8,0 | **Trượt** (`6,63` / `6,63`) | Đóng | Đóng |
| Điểm `A` trừ điểm hybrid | ≤ 1,0 | **Trượt** (`2,40`) | Đóng | Đóng |
| Token `agy` hybrid / token `A` thuần | ≤ 15% | **Trượt** (`31,7%` từ `glossary_mining`) | Đóng | Đóng |
| CJK/giây so với `L0` | ≥ 80% / ≥ 80% / ≥ 90% | **Đạt** (`135,1%`) | Đóng | Đóng |
| Lỗi nghiêm trọng trên bản cuối | 0 | **Trượt** (`34` lỗi; `0,20`/1k CJK) | Đóng | Đóng |

---

## 7. Kết luận và hướng tiếp theo

- **Phát hành v2.11.3 dạng `opt-in`:** Hạ tầng `balanced-v1` đã chứng minh cải thiện rõ về độ ổn định (`17/17` local hoàn chỉnh, `0` escalation, `0` replay, sửa JSON `100%`), tốc độ (`+35,1%` so với `L0`), và loại bỏ hoàn toàn `hallucination` lẫn `major_omission`.
- **Giữ `legacy` mặc định (không chạy Task 20):** Khoảng cách văn học `2,40` điểm so với `agy` thuần (`6,63` vs `9,02`) và `34` lỗi nghiêm trọng cho thấy tối ưu prompt/chunking/policy không fine-tuning đã chạm trần của mô hình Gemma 4 26B A4B QAT hiện tại trên văn phong cổ điển *Kiếm Lai*. Đồng thời chi phí `glossary_mining` (`31,7%` token `A`) vượt xa ngưỡng `15%`.
- **Định hướng `v2.12.0` (đợt 3+):** tập trung vào (1) fine-tuning/LoRA chất lượng cao hơn trên dữ liệu song ngữ sạch, (2) gióng đoạn song ngữ & semantic audit để bắt `severe_mistranslation` và `wrong_name`, (3) giảm chi phí `glossary_mining` bằng lọc cục bộ/tái sử dụng cửa sổ hoặc mining local.
- **Đường quay lại:** Dùng `--hybrid-quality-profile legacy` cho lượt mới hoặc khi resume hợp lệ. Không đổi mặc định giữa lượt đang chạy, không sửa dữ liệu đã promote.
