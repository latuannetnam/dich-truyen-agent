# Đánh giá thực chiến `v2.13.0` — Mặc định `--engine auto` (`easy-v2` + Streaming QA) trên *Long Tàng* (*龙藏*)

**Ngày đo thật:** `2027-01-01`
**Mốc mã nguồn:** `d67a706` (`v2.13.0`, mặc định toàn cục `--engine auto`, `--hybrid-quality-profile easy` → `easy-v2`, `qa_mode: selective`, `qa_repair: auto`, bundled `templates/calibration/v2130-gemma4-26b-qat.json`)
**Workspace chạy mới (gitignored):** `books/long-tang-v213-60` (`run_id: f5ba42d8-9ac9-4211-8702-7e74b7dbb31b`)
**Workspace đối chứng (gitignored):** `books/long-tang-clean-60` (`v2.12.0` `easy-v1`, báo cáo cũ: [2026-12-30-v2120-long-tang-field-evaluation.md](2026-12-30-v2120-long-tang-field-evaluation.md))

---

## 1. Thiết lập thực nghiệm

Chạy độc lập hoàn toàn **60 chương đầu** bộ ***Long Tàng* (*龙藏*)** (nguồn `https://www.piaotia.com/html/15/15687/index.html`, `--style tien_hiep`, `132.617` ký tự Hán gốc, cùng phạm vi với `long-tang-clean-60`) bằng **1 lệnh mặc định duy nhất của `v2.13.0`**, không truyền cờ `--engine` hay `--hybrid-quality-profile`:

```powershell
$env:PYTHONUTF8=1
$env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python main.py orchestrate `
  --url "https://www.piaotia.com/html/15/15687/index.html" `
  --slug long-tang-v213-60 `
  --style tien_hiep `
  --limit 60 `
  -y
```

- **Phần cứng:** RTX 4070 SUPER (`12.282 MiB` VRAM, trống `10.032 MiB` lúc khởi chạy; 2 container WSL Docker GPU giữ nguyên trạng thái dừng).
- **Cấu hình `.env`:** Không ghim biến calibration → tự động dùng bản bundled `templates/calibration/v2130-gemma4-26b-qat.json` (`v2130-features-v1`, anchor-only OOD gate).

---

## 2. Bảng đối chiếu định lượng: `v2.12.0` (`long-tang-clean-60`) vs `v2.13.0` (`long-tang-v213-60`)

| Chỉ số | `v2.12.0` (`easy-v1`, `clean-60`) | `v2.13.0` (`easy-v2` + Streaming QA, `v213-60`) | Chênh lệch |
|---|---|---|---|
| **Cờ CLI cần truyền** | `--engine auto --hybrid-qa-mode selective --qa-repair auto` | *(mặc định, không cần truyền)* | Đơn giản hóa tối đa |
| **Trạng thái kết thúc (`-y`)** | `paused` ở `qa_approval` (`9` warning, chưa export) | **`completed` (`exit code 0`), tự xuất `.epub` + `.azw3`** | **Thông suốt 1 lệnh** |
| **Thời gian end-to-end** | `52m33s` *(06:47:04 → 07:39:37, mới tới `qa-report`)* | **`48m11s` (`2.891,0s`, tới tận `export`)** | **`-4m22s` (`-8,3%`)** |
| **Phân bổ `routing_span`** | `2.631,1s` (`43m51s`) | `2.588,0s` (`43m08s`) | `-43,1s` (`-1,6%`) |
| **Drain sau ch.60 → `qa-report` → `export`** | Post-translate `final_qa` (`~884s` worker) | **`50s` drain + `3s` `qa_node` + `8s` export** | Ẩn gần trọn QA sau lúc dịch |
| **Điểm CPU (`difficulty.yaml`)** | `23,88` (`easy`) | `24,19` (`easy`, OOD `triggered: false`, `3` quartiles) | Ổn định |
| **Tốc độ GPU local (`Gemma-4-26B-A4B QAT` + MTP)** | `107,09 tok/s` (`23,08s` decode / `32,07s` wall) | `105,33 tok/s` (`24,67s` decode / `31,55s` wall) | Tương đương *(MTP đã bật sẵn ở `clean-60`)* |
| **Local prompt cache hit** | `21,95%` | **`27,87%`** | **`+5,92 pp`** |
| **Local glossary mining** | `6` cửa sổ / `14` call (`84,6s`), `480` ứng viên → `109` nhận / `389` loại | `6` cửa sổ / **`9` call** (`105,1s`), `491` ứng viên → `66` nhận / `399` loại | Ít call hơn (`-35,7%`), lọc chặt hơn |
| **Thuật ngữ trong `glossary.yaml`** | `145` (`0` `龙藏`, **`2` term lẫn chữ Hán**) | **`106` (`0` `龙藏`, `0` term lẫn chữ Hán)** | **Sạch hoàn toàn** |
| **Cảnh báo `glossary_adherence_warnings`** | `9` | **`0`** | **`-100%`** |
| **Tỷ lệ `chapter_escalated`** | `5,3%` (`3/57`: ch `17, 24, 32`) | `5,3%` (`3/57`: ch `17, 24, 33`) | Không đổi |
| **Local surgical repair** | `11/13` (`84,6%`) | `9/12` (`75,0%`) | Ổn định |
| **`easy_monitor` mốc 20 & 40** | Mốc 20 trượt (`streak: 1`), mốc 40 đạt (`streak: 0`) | **Mốc 20 (`ch.25`) ĐẠT, mốc 40 (`ch.46`) ĐẠT (`streak: 0`)** | **Cả 2 mốc đều đạt** |
| **`easy-provenance.json` & `pre_qa_snapshots/`** | — | **`54/54` `easy-v2`, `qa_audited: 54/54`, `54` snapshot** | Phủ `100%` |
| **`qa_node` cuối chạy lại QA?** | Có (`final_qa` chạy sau dịch, `31` rev + `1` follow-up) | **Không (`rounds: 0`, `revisions: 0`, `status: ok`)** | **`0` call trùng lặp** |
| **Chỉnh sửa giao dịch (`qa-revisions`)** | `31` rev, `57` target, `159` dòng vá | `27` rev, `49` target, `159` dòng vá (`49/54` ch) | Cùng độ sâu vá |
| **Pass-2 `final_qa_outlier_polish`** | *(không có)* | **`9/54` ch (`16,7%`: ch `22, 32, 37, 44, 48, 52, 55, 56, 57`)** | Kích hoạt có chọn lọc |
| **Follow-up đại từ cổ trang** | `1` lượt (`5.545` token) | **`0` lượt** | Sạch ngay Pass-1 |
| **`qa-report.yaml`** | `0` lỗi / **`9` warning** (`passed: true`) | **`0` lỗi / `0` warning (`passed: true`)** | **Giảm 9 → 0 warning** |
| **Tỷ lệ độ dài `len(vi) / cjk_count` *(cùng công thức)*** | `4,21x – 4,85x` (`avg 4,48x`) | `4,19x – 4,83x` (`avg 4,48x`) | Tương đương tuyệt đối |
| **Cloud `total_tokens` (no-cache)** | `1.144.194` | **`861.602`** | **`-282.592` (`-24,7%`)** |
| **Cloud `input_tokens` (no-cache)** | `947.879` | **`671.824`** | **`-276.055` (`-29,1%`)** |
| **Cloud `output_tokens` / `thinking_tokens`** | `196.315` / `140.990` | **`189.778` / `133.481`** | `-3,3%` / `-5,3%` |
| **Cloud `cache_read_tokens`** | `1.318.043` | **`1.778.167`** | `+34,9%` |
| **Cloud `cache_hit_ratio`** | `58,17%` | **`72,58%`** | **`+14,41 pp`** |
| **Xuất ebook (`exports/`)** | *(chưa xuất do pause)* | **`.epub` (`322.320 B`) + `.azw3` (`518.259 B`)** | Hoàn tất |

*(Tài nguyên sau khi chạy xong: không còn tiến trình `llama-server`, GPU RTX 4070 SUPER hạ về `1.460 MiB` đang dùng / `10.538 MiB` trống.)*

---

## 3. Phân rã chi tiết token cloud (`total_usage`)

| Hạng mục | `v2.12.0` (no-cache / cache-read) | `v2.13.0` (no-cache / cache-read) | Chênh lệch no-cache |
|---|---|---|---|
| `metadata_translation` (`1` call) | `31.480` / `48.918` | `32.454` / `50.881` | `+3,1%` |
| `chapter_translation` (`agy`: 3 seed + 3 escalate) | `336.507` / `473.487` | **`192.045`** / `631.826` | **`-42,9%`** |
| `easy_monitor` (mốc `20` & `40`) | `51.404` / `29.468` | **`19.003`** / `60.116` | **`-63,0%`** |
| `final_qa_batched_bilingual` | `719.258` / `736.702` | **`527.299`** / `762.002` | **`-26,7%`** |
| `final_qa_pronoun_followup` | `5.545` / `29.468` | **`0`** / `0` | **`-100%`** |
| `final_qa_outlier_polish` (Pass-2, `9` ch) | `0` / `0` | `90.801` / `273.342` | *(mới)* |
| **Tổng `qa`** | **`724.803`** / `766.170` | **`618.100`** / `1.035.344` | **`-14,7%`** |
| **Tổng cộng toàn run** | **`1.144.194`** / `1.318.043` | **`861.602`** / `1.778.167` | **`-24,7%`** |

> **Lưu ý về snapshot `/usage` (quota %):** Trong cả hai lượt, `quota_snapshots` chỉ được ghi đến khoảng phút thứ 29 (chưa bao phủ cuối phiên) và giá trị phần trăm còn lại dao động lên xuống theo cửa sổ trượt của dịch vụ (`84,64% → 85,40%` ở `v2.12.0`; `95,12% → 95,29%` ở `v2.13.0`). Vì vậy, bảng trên dùng **tổng token `total_usage`** làm chỉ số chi phí chính xác thay vì ngoại suy phần trăm quota từ snapshot giữa chừng.

---

## 4. Điểm cải tiến thực chiến rõ rệt & quan sát cần lưu ý

### Cải tiến đã kiểm chứng
1. **Chạy trọn vẹn `auto → export` chỉ bằng 1 lệnh mặc định:** `v2.13.0` hoàn tất toàn bộ `crawl → translate (Streaming QA) → qa → export` (`.epub` + `.azw3`) với **`0` lỗi, `0` warning**, không còn phải dừng duyệt tay như `9` warning của `v2.12.0`.
2. **Tiết kiệm `-24,7%` cloud token no-cache ngay cả khi có thêm Pass-2 outlier polish:** Cache-hit tăng từ **`58,17%` → `72,58%`** (`+14,41 pp`). Riêng `final_qa_batched_bilingual` giảm `-26,7%`, và ngay cả khi cộng thêm `9` lượt `final_qa_outlier_polish` (`90.801` token), tổng chi phí `qa` vẫn giảm **`-14,7%`**.
3. **Single-Writer Streaming QA hoạt động đúng thiết kế:** Toàn bộ `54/54` chương `easy-v2` được chụp snapshot, audit và commit nguyên tử trong lúc dịch (`27` rev, `49/54` chương, `159` dòng vá); khi chuyển sang `qa_node` chỉ mất `3s` với **`rounds: 0, revisions: 0`** (**`0` lần gọi cloud trùng lặp**). Tổng thời gian thực giảm từ `52m33s` (chưa export) xuống **`48m11s` (đã export cả `.epub` và `.azw3`)**.
4. **Độ sạch glossary & chất lượng đầu vào ổn định hơn:** `glossary.yaml` giảm từ `145` xuống `106` thuật ngữ sạch (`0` `龙藏`, `0` chữ Hán lẫn trong bản dịch, `0` `glossary_adherence_warnings`). Cả 2 mốc `easy_monitor` (`ch.25` và `ch.46`) đều đạt ngay lần đầu (`streak: 0`), và không cần lượt `final_qa_pronoun_followup`.

### Điểm lưu ý / có thể tối ưu thêm
1. **Thời gian thực (`48m11s`) chủ yếu vẫn do GPU local:** `local_translate` chiếm `1.798,3s` (`~31,6s/ch`), `agy` dịch 6 chương seed/escalate chiếm `466,4s`, `local_glossary` chiếm `105,1s`. Do bản `clean-60` trước đó đã bật sẵn MTP (`107,09 tok/s`), `v2.13.0` (`105,33 tok/s`) không rút ngắn thêm đáng kể thời gian decode GPU mà hưởng lợi chủ yếu từ việc **ẩn thời gian QA sau lúc dịch** và **giảm `-24,7%` token cloud**.
2. **`local_glossary` batch 80 giảm số call nhưng tăng nhẹ thời gian:** Giảm từ `14 → 9` call nhưng tổng thời gian tăng `84,6s → 105,1s` (`+20,5s`), đổi lại kết quả lọc chặt hơn (`66` vs `109` thuật ngữ chấp nhận, `0` cảnh báo).
3. **`chapter_escalated` giữ ở `3/57` (`5,3%`):** Vẫn ổn định ở đúng ngưỡng thấp (`ch. 17, 24, 33`). Chưa ghi nhận `author_note` retry hay `has_severe_bracket_collapse` trên 60 chương *Long Tàng* (do đây là truyện tiên hiệp ít bảng hệ thống).

---

## 5. Kết luận & bước tiếp theo gợi ý

- **`v2.13.0` vượt trội rõ rệt so với `v2.12.0` trong thực chiến:** thông suốt 1 lệnh mặc định tới tận `export`, **`0` warning / `0` lỗi**, **giảm `-24,7%` cloud token no-cache**, **`0` call QA trùng lặp**, và **nhanh hơn `4m22s`**.
- **Lưu giữ:** Cả `books/long-tang-clean-60` (`v2.12.0`) và `books/long-tang-v213-60` (`v2.13.0`) đều còn nguyên cục bộ để so sánh về sau.
- **Tùy chọn tiếp theo:** Nếu muốn kiểm chứng chất lượng văn phong đọc thật giữa hai bản, có thể chạy chấm blind đối đầu mẫu (ví dụ 10–15 chương ngẫu nhiên + 9 chương đã qua Pass-2 outlier polish `22, 32, 37, 44, 48, 52, 55, 56, 57`).
