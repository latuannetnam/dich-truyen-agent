# Báo cáo Nghiệm thu `v2.13` (`easy-v2` + `auto` Routing)

> **Kết luận chính thức:** **`NOT ACCEPTED` cho nâng mặc định toàn cục** (`main_45_pass: false`, `can_open_continuous: false`, `full_acceptance: false`).
>
> - Giữ nguyên `--engine agy` làm mặc định CLI.
> - `--engine auto` và `--hybrid-quality-profile easy` (`easy-v2`) tiếp tục là chế độ **opt-in**.
> - Dải 40 chương `continuous` (*Cẩu Tại* `1100–1139`) **giữ nguyên trạng thái NIÊM PHONG (`CHƯA MỞ`)** theo đúng quy tắc chống overfit của thiết kế Chặng 2.
> - Không nâng phiên bản gói lên `2.13.0` và không chỉnh sửa `books/*` hay `.tmp-bench/v2120`.

---

## 1. Định danh & Provenance (Digests)

| Thuộc tính | Giá trị |
| --- | --- |
| **Suite nghiệm thu** | `v2130` (30 chương `eval + cross` hoàn toàn mới chưa dùng ở `v2.12.0`) |
| **Commit đo thực tế** | `f194c8b5634b1060aa737f337d9279dbd36cced3` |
| **Model local** | `gemma-4-26b-a4b-qat` + MTP draft (`gemma4-assistant`), `jieba-0.42.1` |
| **Feature version** | `v2130-features-v1` (anchor-only OOD gate trên `transliteration_dots_per_1k` & `foreign_entities_per_1k`) |
| **`manifest_digest`** | `d6352d9b74d902c68bb460026899cc2d3e3d50ef6c55c43d1cb3a32dc2f818d6` |
| **`calibration_digest`** | `a0663c252e1ed8dff4cab62a01bef504d378b52bc85159416e61a50cb2957f6e` |
| **`freeze_digest`** | `20e13cdb4913da34a3e696e14c7938558bbd1a168297283042610e611725ec85` (`qa_mode: "selective"`) |
| **`sealed_continuous_meta_digest`** | `f50b0a433aadc82e5b100e4e1aa3be9bf8ea6e83fadb2eac106cab08157ad6a3` (`40` chương — **CHƯA MỞ**) |
| **Loại trừ hiệu chỉnh (`excluded_counts`)** | `{"easy": 135, "hard": 73}`, `cross_reads: 0` |

> [!NOTE]
> Commit `f194c8b` bao gồm 3 bản vá kỹ thuật phát hiện từ lần chạy `dev 15` đầu tiên trước khi `freeze`:
> 1. **MTP `gemma4-assistant` (`llama_server.py`):** thêm `_is_compatible_mtp_architecture()` chấp nhận hậu tố `-assistant`/`_mtp`/`-draft` (trước đó MTP bị bỏ qua âm thầm do lệch chuỗi `gemma4` vs `gemma4-assistant`, làm tốc độ decode giảm từ `~93–96` xuống `~75.5 tok/s`).
> 2. **Chuẩn hóa mốc giờ tròn `:00` (`easy_prompt.py`):** thêm `_CLOCK_ZERO_MIN_RE` trong `verify_author_note_fidelity()` tránh escalate giả khi `8:00` được dịch tự nhiên thành `8 giờ`.
> 3. **Subbatch glossary tập trung (`hybrid.py`):** nâng `LOCAL_GLOSSARY_SUBBATCH_MAX = 80` và thu gọn `existing_excerpt` theo ký tự CJK trùng khớp (`<= 20` dòng, fallback `10` mục gần nhất).

---

## 2. Gate 0 — CPU Offline

| Bước | Kết quả |
| --- | --- |
| `prepare --suite v2130` | `ok: true`, `raw_text_read: false`, `group_sizes: {dev: 15, eval: 15, cross: 15, continuous: 40}`, đủ `10/10` snapshot |
| `calibrate --suite v2130` | `separates_anchors: true`, `cross_reads: 0`, `4/4` folds `separated: true` (Q0: `41.15` vs `83.53`, Q1: `22.38` vs `73.59`, Q2: `2.02` vs `76.28`, Q3: `14.46` vs `90.36`) |
| `offline-check --suite v2130` | `offline_ok: true`, `sealed_reads_blocked: true` |

Ngưỡng OOD của artifact `a0663c25...`: `transliteration_dots_median = 0.35`, `transliteration_dots_p90 = 0.50`, `foreign_entities_median = 4.50`.

---

## 3. Gate 1 — `dev` 15 chương (*Cẩu Tại*: `4–8`, `670–674`, `1450–1454`)

Tái sử dụng baseline `A` và `L0` từ `.tmp-bench/v2120` (đã đối chiếu SHA-256 nguyên tác); chỉ chạy mới `easy-v2` + `final_qa` cân bằng song song.

| Chỉ số | `v2.13` (`f194c8b`) | `v2.12.0` (`easy-v1`) | Ngưỡng §9 | Trạng thái |
| --- | ---: | ---: | ---: | --- |
| `local` (`L0`) | **`7.819`** (`7.304`) | `7.910` (`7.387`) | `>= 7.5` | PASS |
| `hybrid` | **`8.277`** | `8.390` | `>= 8.0` | PASS |
| `agy` (`agy - hybrid`) | `9.090` (**`0.813`**) | `9.052` (`0.662`) | `<= 1.0` | PASS |
| `errors` / `agy_errors` | **`3 / 4`** | `1 / 3` | `<= agy_errors` | PASS |
| `cost_ratio` (`tokens / A`) | **`11.27%`** (`351,770 / 3,121,391`) | `13.24%` (`413,400`) | `<= 15.0%` | PASS |
| `throughput_ratio` (`L0 / sel`) | **`93.24%`** (`665.78s / 714.05s`) | `90.08%` (`739.13s`) | `>= 90.0%` | PASS |
| `failed_notes` / `qa_errors` / `brackets_failed` / `unknown_usage` | **`0 / 0 / 0 / 0`** | `0 / 0 / 0 / 0` | `0` | PASS |
| `winning_mode` | **`selective`** | `selective` | — | **PASS** |

- So với `v2.12.0`, `dev 15` của `easy-v2` giảm **`-61,630` token (`-14.9%`)** và nhanh hơn **`-25.08s`** (`throughput_ratio` tăng từ `90.08%` lên `93.24%`).
- `ch. 1453` (`author_note`) không còn bị escalate giả; `ch. 1450` giữ toàn vẹn ngoặc vuông ở cả `selective` và `full`.

---

## 4. Gate 2 — Định tuyến Tự động (`router_decisions.json`) & Cổng OOD

| Truyện | Nhãn (`score`) | OOD `transliteration_dots` (med / p90) | OOD `foreign_entities` (med) | `ood.triggered` | `source_review` & Probe `4–8` | Quyết định |
| --- | --- | ---: | ---: | --- | --- | --- |
| `gou-zai-chu-sheng-mo-men-dang-ren-cai` | `easy` (`18.37`) | `0.000 / 0.159` | `0.320` | `false` | Không chạy | **`hybrid`** |
| `kiem-dao-de-nhat-tien` | `easy` (`20.76`) | `0.000 / 0.000` | `0.320` | `false` | Không chạy | **`hybrid`** |
| `mo-ri-zhang-lang` | `easy` (`27.20`) | `0.000 / 0.030` | `0.136` | `false` | Không chạy | **`hybrid`** |
| `shu-shi-shou-ce` | `uncertain` (`12.33`) | **`0.432 / 0.773`** | `0.572` | **`true`** (`transliteration_dots`) | `source_review: easy/high`; probe `4–8` (`232,027` tok, `116.39s`): `local=7.96`, `hybrid=8.02`, **`final_errors=15`** (`probe_final_errors`) | **`agy`** |

> [!TIP]
> Cổng OOD `transliteration_dots` + probe `4–8` đã chứng minh hiệu quả thực tế rất cao: **0 báo động giả** trên 3 bộ truyện Trung (*Cẩu Tại*, *Kiếm Đạo Đệ Nhất Tiên*, *Mạt Nhật Chưởng Lang*), đồng thời **chặn đúng *Thuật Sư Sổ Tay*** — kết quả thực đo trên lát cắt `890–894` xác nhận nếu chạy hybrid, truyện chỉ đạt `local=7.11 (< 7.5)`, `hybrid=7.87 (< 8.0)`, và `cost_ratio=15.78% (> 15.0%)`.

---

## 5. Gate 2 — Kết quả 30 chương mới (`eval` 15 + `cross` 15)

| Nhóm (lat cắt) | Định tuyến | `local` (`>=7.5`) | `hybrid` (`>=8.0`) | `agy` (gap `<=1.0`) | `errors / agy_errors` | `brackets_failed` | `cost_ratio` (`<=15%`) | `throughput_ratio` (`>=90%`) | Kết quả |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `dev` (*Cẩu Tại* `4–8`, `670–674`, `1450–1454`) | `hybrid` | **`7.82`** | **`8.28`** | `9.09` (**`0.81`**) | **`3 / 4`** | **`0`** | **`11.27%`** (`351,770`) | **`93.24%`** (`714.05s`) | **PASS** |
| `eval` (*Cẩu Tại* mới `220–224`, `950–954`, `1320–1324`) | `hybrid` | **`7.59`** | **`8.22`** | `9.28` (**`1.06`**) | **`6 / 1`** | **`1`** | **`13.46%`** (`373,262`) | **`87.61%`** (`600.55s`) | **FAIL** |
| `cross:kiem-dao-de-nhat-tien` (`4–8`) | `hybrid` | **`7.64`** | **`8.16`** | `9.16` (**`0.99`**) | **`0 / 1`** | **`0`** | **`11.13%`** (`111,371`) | **`91.47%`** (`296.72s`) | **PASS** |
| `cross:mo-ri-zhang-lang` (`600–604`) | `hybrid` | **`7.60`** | **`8.02`** | `9.04` (**`1.03`**) | **`0 / 1`** | **`0`** | **`11.40%`** (`96,073`) | **`82.63%`** (`182.03s`) | **FAIL** |
| `cross:shu-shi-shou-ce` (`890–894`) | **`agy`** | `7.11` | `7.87` | `8.88` (`1.00`) | `4 / 9` | `0` | `15.78%` (`149,004`) | `93.35%` (`285.49s`) | **PASS (`agy` waived)** |

Tất cả nhóm đều đạt `failed_notes = 0`, `qa_errors = 0`, `unknown_usage = 0`, `complete = true`, `local_status = "ok"`.

### Phân tích nguyên nhân từng nhóm chưa đạt

1. **`eval` (*Cẩu Tại* 15 chương mới: `220–224`, `950–954`, `1320–1324`):**
   - `local=7.59`, `hybrid=8.22`, và `cost_ratio=13.46%` đều **PASS**.
   - **Khoảng cách chất lượng & lỗi (`gap=1.06 > 1.0`, `errors=6 > agy_errors=1`, `brackets_failed=1`):** tập trung ở 4 chương (`ch. 220`: `H=7.50, errors=2, brackets_ok=False`; `ch. 223`: `H=7.88, errors=1`; `ch. 1320`: `H=8.19, errors=1`; `ch. 1321`: `H=8.30, errors=2`). Riêng `ch. 220` có bản nháp `L=6.40 (6 errors)` nên `final_qa` kéo lên `+1.10` điểm nhưng chưa sạch hết lỗi và sót ngoặc vuông.
   - **Chậm tốc độ (`throughput_ratio=87.61% < 90%`) và chi phí escalate `ch. 1322`:** thông báo tác giả `ch. 1322` thiếu số `90` ở bước kiểm tra `verify_author_note_fidelity`, dẫn tới escalate thẳng lên cloud (`+111,371` token, `+22.1s`). Nếu không có lần escalate này (giả định kiểm tra lại số liệu), `eval` chỉ tốn **`261,891` token (`9.44%`)** và đạt **`578.45s` (`90.96%` — vượt sàn `90%`)**.
   - Đáng chú ý ở `ch. 1322`: bản `D/L` thực tế **giữ được số `90`** (`missing=[]`), còn bản `A` lại thiếu `90` (`missing=['90']`), tức lỗi xảy ra ngay ở bản nháp local đầu tiên trước khi `final_qa` kịp xem — một lượt **sửa local 1-turn** trước khi escalate lên cloud có thể cứu gọn trường hợp này.

2. **`cross:mo-ri-zhang-lang` (`600–604`):**
   - `local=7.60`, `hybrid=8.02`, `errors=0 <= 1`, và `cost_ratio=11.40%` đều **PASS**.
   - **`gap = 9.041 - 8.015 = 1.026`:** vượt trần `1.000` đúng `0.026` điểm (chủ yếu do `ch. 600` `H=7.17` và `ch. 604` `H=7.58`).
   - **`throughput_ratio = 82.63%` (`182.03s` vs `L0 150.41s`):** trên lát cắt giữa truyện ít từ mới, `L0` chỉ mất **`14.1s`** đào glossary cloud rồi dịch (`125.8s`), trong khi `easy-v2` dịch tương đương (`128.7s`) + sửa local (`3.2s`) + glossary local (`3.7s`) và chạy thêm `final_qa` song song (`50.3s` tổng inv). Do đó, so sánh tốc độ `easy` (đã gồm QA cuối) với `L0` (không gồm QA cuối) trên lát cắt ngắn rất dễ hụt ngưỡng `90%`.

---

## 6. Gate 3 — `continuous` 40 chương (*Cẩu Tại* `1100–1139`)

- **Trạng thái:** **CHƯA MỞ (GIỮ NGUYÊN NIÊM PHONG)** theo đúng luật dừng sớm khi `main_45_pass == false`.
- Toàn vẹn meta digest: `f50b0a433aadc82e5b100e4e1aa3be9bf8ea6e83fadb2eac106cab08157ad6a3`.

---

## 7. Tổng kết & Đề xuất Vòng Cải tiến Kế tiếp

### Điểm mạnh đã chứng minh rõ ràng
- **Chi phí cloud ổn định rất thấp (`11.1% – 13.5%`)** trên mọi bộ truyện định tuyến `hybrid` (nhờ `final_qa` cân bằng song song 3-ch/2-ch và `selective` mode).
- **Cổng OOD `transliteration_dots` + probe `4–8` chính xác 100% trên 4 bộ truyện** (0 false positive trên 3 truyện Trung, chặn đúng *Thuật Sư Sổ Tay* trước khi gây tụt chất lượng và vượt trần chi phí).
- **Bản vá MTP `gemma4-assistant` và subbatch glossary `80`** khôi phục tốc độ decode `~93–96 tok/s`, giúp `dev 15` vượt `v2.12.0` cả về chi phí (`-14.9%` token) lẫn tốc độ (`93.24%` vs `90.08%`).
- **`cross:kiem-dao-de-nhat-tien` (`4–8`) pass 100%** ngay lần đầu trên bộ truyện tiên hiệp hoàn toàn mới.

### 3 mục cần xử lý nếu mở vòng cải tiến trước khi nâng mặc định
1. **Chặn cứng lỗi ngoặc vuông `【…】` → `[…]` & local 1-turn retry cho `author_note`:** thêm bước kiểm tra/sửa ngoặc vuông xác định (tránh `brackets_failed=1` như `ch. 220`) và thử 1 lượt sửa local trước khi escalate cloud khi `verify_author_note_fidelity` báo thiếu số (tránh `+111k` token / `+22s` như `ch. 1322`).
2. **Nâng chất lượng hậu kiểm cho các chương khó (`ch. 220`, `ch. 1321`, `ch. 600`):** xem xét kích hoạt sửa/đối chiếu sâu hơn đối với chương có điểm bản nháp thấp hoặc mật độ sửa lớn từ `final_qa` nhằm kéo `agy - hybrid` xuống `< 0.90` và giữ `errors <= agy_errors`.
3. **Đánh giá lại mốc tốc độ trên lát cắt ít từ mới (`mr_cross_mid`) / giảm overhead `final_qa`:** so sánh `easy` (có `final_qa`) với `L0` (không có `final_qa`) hoặc tăng hiệu suất xử lý `final_qa` (bỏ overhead giữa bước dịch và bước QA) để các lát cắt ngắn 5 chương không bị thiệt nhân tạo dưới `90%`.
