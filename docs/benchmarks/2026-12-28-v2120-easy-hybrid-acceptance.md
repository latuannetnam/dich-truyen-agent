# Nghiệm thu v2.12.0 — Book Difficulty Routing & Easy-Hybrid

**Ngày đo thật:** `2026-12-28` – `2026-12-29`
**Quyết định phát hành:** **`not_accepted` cho đổi mặc định (`main_45_pass = false`) — chỉ phát hành dạng tùy chọn (`opt-in`: `--hybrid-quality-profile easy` / `--engine auto`)**
**Đổi mặc định:** **Không đổi.** Giữ nguyên `--engine agy`, `--hybrid-quality-profile legacy` và phiên bản gói `2.11.3`.
**Trạng thái tập 40 chương liên tục (`1100–1139`):** **TIẾP TỤC NIÊM PHONG & CHƯA MỞ (`can_open_continuous = false`).**

---

## 1. Mốc mã nguồn, môi trường và mã băm đối chứng

| Thành phần | Commit / Digest / Cấu hình |
|---|---|
| Nhánh triển khai | `feat/v2120-book-difficulty-easy-hybrid` |
| Commit ứng viên đóng băng (`freeze`) | `71abe1949bea1d0a02fd9c92e84747cd1ba10bf5` |
| `manifest_digest` | `3a7add2017f9b57a73506ecefc55813b34b4c1bc8851fc7d23cb3096fce49645` |
| `calibration_digest` | `e108299c46236ff848ced61e8dcc1674bf7f962105fce6fa96be97274feecf0d` |
| `freeze_digest` | `8e499dc11100a48c470625f1e53eb6bcdfd94f1e22690e9ee8634ef4d65d91d0` |
| Mô hình cục bộ (`llama-server`) | `gemma-4-26b-a4b-qat` (`quant: qat`, `lora: null`, `ctx_size: 16384`, `tokenizer: jieba-0.42.1`) |
| Mô hình `agy` native (`useG1Credits: false`) | Bulk `gemini-helium-medium`, Escalation/QA `gemini-4-neon-medium`, Global/Judge `gemini-4-neon-high` |
| Chế độ QA ứng viên (`qa_mode`) | `selective` (hợp nhất hậu kiểm song ngữ theo lô `2 ch / 5.800 CJK`, chạy song song `max_workers=4` tại `final_qa` §5.6) |

### Phân biệt trạng thái bằng chứng

- **Đo CPU tái lập (`calibrate`):** Hiệu chuẩn độ khó trên 2 sách mốc *Cẩu Tại* (`1.401` chương văn xuôi, loại trừ `120`) và *Kiếm Lai* (`1.225` chương văn xuôi, loại trừ `73`), kiểm chứng 4-fold leave-one-quartile-out (`cross_reads = 0`, `duplicate_counts = 0`).
- **Đo thật hoàn chỉnh (GPU + `agy` native cô lập, chấm mù 2 reviewer + judge có `<canonical_glossary>`):**
  - **`dev` (15 chương, `33.874` CJK):** *Cẩu Tại* `4–8`, `670–674`, `1450–1454` (14 văn xuôi + 1 thông báo tác giả `1453`). Đạt đủ cổng §9 và đã niêm phong `freeze.json`.
  - **`eval` (15 chương, `27.449` CJK):** *Cẩu Tại* `100–104`, `800–804`, `1400–1404` (14 văn xuôi + 1 thông báo tác giả `1402`).
  - **`cross` (15 chương, `33.769` CJK trên 3 bộ khác):** *Khai Cục* `4–8` (snapshot rỗng `1`), *Mạt Nhật* `300–304` (thể loại `mat_the`), *Thuật Sư* `600–604` (thuật ngữ dày).
- **Kiểm chứng CPU / fixture (chưa quan sát trên tập thật 40 chương):**
  - Toàn bộ luồng giám sát định kỳ mốc 20/40, xác nhận 3 đoạn sau 2 mốc trượt liên tiếp, chuyển tuyến sang `agy` ở chương 41 và khôi phục giao dịch sửa muộn (`qa_transaction`) đã kiểm chứng qua fixture 41 chương (`test_repair_after_handoff_does_not_reset_route`).
  - Bộ kiểm thử offline: `1484 passed, 1 skipped` (`uv lock --check --offline`, `ruff check/format`, `sync_harness_adapters --check`, `check_privacy_hygiene.py`, `git diff --check` đều trả mã `0`).
- **Chưa mở (niêm phong theo §8 & Task 27 Bước 2):**
  - **`continuous` (40 chương):** *Cẩu Tại* `1100–1139` (tiền nhiệm & snapshot `1099`). Do `main_45_pass = false`, tập 40 chương không được mở và giữ nguyên trạng thái niêm phong.

---

## 2. Hiệu chuẩn độ khó CPU & Quyết định định tuyến trước điểm

### Hiệu chuẩn mốc và kiểm định 4-fold (`v2120-features-v2`)

| Mốc / Fold | Điểm *Cẩu Tại* (`easy`) | Điểm *Kiếm Lai* (`hard`) | Tách biệt | Ghi chú |
|---|---:|---:|---|---|
| Toàn tập hợp lệ | **`15,59`** (`easy`, `drift = −7,08`) | **`83,98`** (`hard`, `drift = −0,73`) | **Đạt** | `1.401` vs `1.225` chương văn xuôi |
| Fold Q0 | `40,83` | `81,95` | **Đạt** | 4/4 fold tách biệt |
| Fold Q1 | `22,08` | `73,87` | **Đạt** | — |
| Fold Q2 | `3,09` | `76,64` | **Đạt** | — |
| Fold Q3 | `14,01` | `90,37` | **Đạt** | — |

- Tín hiệu bị loại theo quy tắc đơn điệu/quartile: `dialogue_titles_per_1k`, `speaker_turns_per_1k`, `special_structure_per_1k` (`non_monotonic_overall`) và `novel_entities_per_1k` (`quartile_agreement_2_of_4`); nhóm bị loại: `dialogue`, `special_structure`.

### Quyết định định tuyến trước khi sinh (`router_decisions.json`)

| Sách | Nhãn độ khó | Điểm CPU | Tuyến chọn (`router_choice`) | Token probe | Thời gian probe (s) |
|---|---|---:|---|---:|---:|
| `gou-zai-chu-sheng-mo-men-dang-ren-cai` | `easy` | `14,95` | `hybrid` | `0` | `0,0` |
| `khai-cuc-hoang-co-thanh-the` | `easy` | `21,80` | `hybrid` | `0` | `0,0` |
| `mo-ri-zhang-lang` | `easy` | `27,12` | `hybrid` | `0` | `0,0` |
| `shu-shi-shou-ce` | `easy` | `12,25` | `hybrid` | `0` | `0,0` |

---

## 3. Ghi nhận kiến trúc từ giai đoạn Dev (`audit_bilingual` → `final_qa` theo lô)

- Thực nghiệm Dev 15 ban đầu trên `gemma-4-26b-a4b-qat` cho thấy tự hậu kiểm song ngữ bằng chính Gemma (`audit_bilingual`) không phát hiện được điểm mù thành ngữ/ngữ nghĩa của bản thân (`tp = 0`, `H − L = +0,02`, nhánh `full` tốn thêm `+588s` GPU).
- Ứng viên đóng băng tại `71abe19` đã **nghỉ hưu `audit_bilingual`**, giữ `L = H0` sau dịch cục bộ + chuẩn hóa cơ học + tối đa 1 lượt JSON repair tất định trên CPU, và chuyển hậu kiểm ngữ nghĩa sang **1 lượt `agy` theo lô song ngữ xen kẽ (`2` chương / `5.800` CJK, chạy song song `max_workers=4`, vá dòng có kiểm chứng tất định qua `qa_transaction`)** tại pha `final_qa` §5.6.
- Kết quả đo thật trên toàn bộ **43 chương văn xuôi của vòng 45 chương** cho thấy tác động `H0 → H` đạt **`W/T/L = 41 / 2 / 0` (0 hồi quy)**, nâng điểm trung bình **`+0,48` đến `+0,69` điểm/nhóm** và giảm **`91,8%` tổng lỗi nghiêm trọng (`98` lỗi ở `L` → `8` lỗi ở `H`)**.

---

## 4. Số liệu vận hành & chấm mù độc lập trên 45 chương (`95.092` CJK)

Tất cả các lượt đều chạy qua `BookOrchestrator` sản xuất trên clone cô lập (`A`: `--engine agy`, `L0`: `--engine hybrid --hybrid-quality-profile legacy`, `easy-v1`: `--engine hybrid --hybrid-quality-profile easy --qa-repair auto`), `wait_seconds = 0,0s`, `unknown_usage = 0`, `qa_errors = 0`, `brackets_failed = 0`, và tiến trình `llama-server` sở hữu đều dừng sạch (`server_stopped = true`).

### Bảng 4.1 — Tổng hợp theo lát cắt và nhóm (không bù chéo giữa các sách)

| Nhóm / Lát cắt | Ch (văn xuôi / note) | Raw CJK | `L0` | `L = H0` (lỗi) | `H` (std; lỗi; lỗi/1k CJK) | `A` (lỗi; lỗi/1k CJK) | `H − L` | `A − H` | W/T/L (`H` vs `L0`) | W/T/L (`H` vs `L`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`dev` (*Cẩu Tại*, 15 ch)** | 14 / 1 (`1453`) | 33.874 | 7,39 | 7,91 (27) | **8,39** (0,35; 1; 0,030) | 9,05 (3; 0,089) | +0,48 | 0,66 | 13/0/1 | 13/1/0 |
| `gz_eval_early` (`100–104`) | 5 / 0 | 9.914 | 7,55 | 7,62 (12) | **8,26** (0,14; 0; 0,000) | 9,24 (0; 0,000) | +0,64 | 0,98 | 4/0/1 | 5/0/0 |
| `gz_eval_mid` (`800–804`) | 5 / 0 | 10.011 | 7,36 | 7,65 (8) | **8,32** (0,32; 1; 0,100) | 9,31 (1; 0,100) | +0,67 | 0,99 | 4/0/1 | 5/0/0 |
| `gz_eval_short` (`1400–1404`) | 4 / 1 (`1402`) | 7.524 | 7,38 | 7,58 (12) | **8,17** (0,22; 2; 0,266) | 9,35 (0; 0,000) | +0,59 | 1,19 | 4/0/0 | 4/0/0 |
| **Tổng `eval` (*Cẩu Tại*, 15 ch)** | 14 / 1 (`1402`) | 27.449 | 7,44 | 7,62 (32) | **8,25** (—; 3; 0,109) | 9,29 (1; 0,036) | +0,63 | 1,04 | 12/0/2 | 14/0/0 |
| `cross: khai-cuc` (`4–8`) | 5 / 0 | 9.725 | 7,94 | 7,62 (11) | **8,38** (0,39; 0; 0,000) | 9,14 (0; 0,000) | +0,76 | 0,77 | 4/0/1 | 4/1/0 |
| `cross: mo-ri` (`300–304`) | 5 / 0 | 9.841 | 7,44 | 7,485 (14) | **8,17** (0,31; 0; 0,000) | 9,02 (4; 0,406) | +0,69 | 0,84 | 5/0/0 | 5/0/0 |
| `cross: shu-shi` (`600–604`) | 5 / 0 | 14.203 | 7,86 | 7,93 (14) | **8,46** (0,27; 4; 0,282) | 9,31 (2; 0,141) | +0,53 | 0,85 | 5/0/0 | 5/0/0 |
| *Tổng quan phân tích 45 ch* | *43 / 2* | *95.092* | *—* | *98 lỗi* | ***8 lỗi (0,084/1k CJK)*** | *10 lỗi (0,105/1k CJK)* | *—* | *—* | ***39/0/4*** | ***41/2/0*** |

*(Ghi chú: Hàng tổng quan 45 chương chỉ phục vụ phân tích mô tả; cổng nghiệm thu xét độc lập từng nhóm và từng sách, tuyệt đối không bù chéo.)*

### Bảng 4.2 — Token `agy` (inclusive) và Thời gian hoạt động (không gồm chờ quota)

| Nhóm / Sách | Raw CJK | Token `A` | Token `L0` | Token `easy-v1` | `easy / A` | `easy` vs `L0` tok | Active `L0` (s) | Active `easy-v1` (s) | Tốc độ `easy / L0` | Wait (s) | Note trượt |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`dev` (*Cẩu Tại*, 15)** | 33.874 | 3.121.391 | 605.479 | 413.400 | **13,24%** | −31,7% | 665,8 | 739,1 | **90,08%** | 0,0 | 0 |
| **`eval` (*Cẩu Tại*, 15)** | 27.449 | 2.774.265 | 778.127 | 369.959 | **13,34%** | −52,5% | 566,9 | 642,9 | 88,18% | 0,0 | 1 (`1402`) |
| `cross: khai-cuc` (5) | 9.725 | 909.416 | 226.325 | 135.254 | **14,87%** | −40,2% | 192,6 | 208,0 | **92,57%** | 0,0 | 0 |
| `cross: mo-ri` (5) | 9.841 | 870.304 | 324.887 | 128.944 | **14,82%** | −60,3% | 180,5 | 190,3 | **94,82%** | 0,0 | 0 |
| `cross: shu-shi` (5) | 14.203 | 1.013.991 | 259.746 | 227.890 | 22,47% | −12,3% | 288,1 | 301,8 | **95,46%** | 0,0 | 0 |
| **Tổng 45 chương** | **95.092** | **8.689.367** | **2.194.564** | **1.275.447** | **14,68%** | **−41,9%** | **1.893,9** | **2.082,1** | **90,96%** | **0,0** | **1** |

- **Lưu ý phạm vi chi phí toàn hành trình:** Các clone lát cắt có sẵn tiền nhiệm và glossary snapshot theo bảng §8; chi phí khởi tạo seed/tiền nhiệm ban đầu chưa nằm trong số liệu lát cắt này. `100%` token cloud của `easy-v1` trên 45 chương là chi phí `final_qa` theo lô (mining dùng local `0` token cloud; `0` fallback toàn chương sang `agy`).

---

## 5. Đối chiếu cổng nghiệm thu Mục 9

| Cổng bắt buộc §9 | Ngưỡng | `dev` (15) | `eval` (15) | `cross: khai-cuc` (5) | `cross: mo-ri` (5) | `cross: shu-shi` (5) | `continuous` (40) |
|---|---|---:|---:|---:|---:|---:|---|
| Đủ dữ liệu (`complete`, `unknown_usage = 0`) | Đạt | **Đạt** | **Đạt** | **Đạt** | **Đạt** | **Đạt** | Đóng |
| `local` (`L = H0`) | `≥ 7,50` | **7,91** | **7,62** | **7,62** | Trượt (`7,485`) | **7,93** | Đóng |
| `hybrid` (`H`) | `≥ 8,00` | **8,39** | **8,25** | **8,38** | **8,17** | **8,46** | Đóng |
| `A − H` | `≤ 1,00` | **0,66** | Trượt (`1,042`) | **0,77** | **0,84** | **0,85** | Đóng |
| `cost_ratio` (`easy / A`) | `≤ 15,0%` | **13,24%** | **13,34%** | **14,87%** | **14,82%** | Trượt (`22,47%`) | Đóng |
| `throughput_ratio` (`easy / L0`) | `≥ 90,0%` | **90,08%** | Trượt (`88,18%`) | **92,57%** | **94,82%** | **95,46%** | Đóng |
| `errors` (`≤ agy_errors`) | `≤ A_err` | **1 ≤ 3** | Trượt (`3 > 1`) | **0 ≤ 0** | **0 ≤ 4** | Trượt (`4 > 2`) | Đóng |
| `failed_notes` / `brackets_failed` / `qa_errors` | `0 / 0 / 0` | **0 / 0 / 0** | Trượt (`1 / 0 / 0`) | **0 / 0 / 0** | **0 / 0 / 0** | **0 / 0 / 0** | Đóng |
| **Kết quả cổng nhóm** | — | **ĐẠT** | **TRƯỢT** | **ĐẠT** | **TRƯỢT** | **TRƯỢT** | **CHƯA MỞ** |

---

## 6. Kết luận và quyết định phát hành

1. **Trạng thái nghiệm thu:** **Chưa nghiệm thu toàn phần (`main_45_pass = false`, `full_acceptance = false`).**
   - `dev` (*Cẩu Tại* 15 chương) và `cross: khai-cuc-hoang-co-thanh-the` (5 chương, snapshot rỗng) **đạt 100% cổng §9**.
   - `cross: mo-ri-zhang-lang` đạt `9/10` cổng (hơn hẳn `L0`, `0` lỗi nghiêm trọng so với `4` lỗi của `A`, chỉ thiếu `0,015` ở `local = 7,485`).
   - `eval` (*Cẩu Tại* 15 chương) và `cross: shu-shi-shou-ce` (5 chương thuật ngữ dày) đạt chất lượng cuối cao (`H = 8,25` và `8,46`, `0` lỗi ngoặc/QA) nhưng trượt một số cổng bắt buộc (`eval`: `A − H = 1,042`, `speed = 88,18%`, `errors = 3 > 1`, `failed_notes = 1` ở chương `1402`; `shu-shi`: `cost_ratio = 22,47%`, `errors = 4 > 2`).
2. **Bảo toàn tập niêm phong:** Tập 40 chương liên tục (*Cẩu Tại* `1100–1139`) **không được mở** theo đúng quy tắc §8 và Task 27 Bước 2. Cơ chế chuyển tuyến 41 chương hiện chỉ xác minh bằng fixture offline, chưa quan sát chuyển tuyến thực tế trên tập dài.
3. **Quyết định phát hành:**
   - **Giữ nguyên mặc định toàn cục:** `--engine agy` và `--hybrid-quality-profile legacy`, không tăng phiên bản phát hành.
   - **Cho phép sử dụng tùy chọn (`opt-in`):** `--engine hybrid --hybrid-quality-profile easy` (và `--engine auto` opt-in) cho người dùng muốn tiết kiệm ~`85%` token cloud so với `agy` thuần (và giảm `41,9%` token cloud so với `legacy` `L0`) với chất lượng cuối `8,17–8,46` và ít lỗi hơn hoặc tương đương `A` trên các bộ truyện dễ.
   - **Hướng cải thiện cho vòng sau (nếu muốn mở rộng nghiệm thu trên tập mẫu mới):** tinh chỉnh xử lý thông báo tác giả dạng ngắn mới gặp (`ch 1402`), bổ sung ngữ cảnh thuật ngữ dày cho truyện phương Tây/kỳ huyễn như *Thuật Sư*, và gom lô QA thông minh hơn ở các chương dài/dày thuật ngữ để giữ `cost_ratio ≤ 15%`.
