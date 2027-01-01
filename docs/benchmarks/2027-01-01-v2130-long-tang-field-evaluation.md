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

## 4. Đánh giá mù đối đầu văn phong: 15 chương mẫu (`v2.13.0` vs `v2.12.0`)

Sử dụng trực tiếp `_grade_single_blind` của repo (`2` reviewer độc lập: `gemini-4-neon-medium` + `gemini-4-neon-high`, tự động phân xử bằng `gemini-4-neon-high` khi bất đồng, tráo nhãn mù theo seed `20270101 + chapter_id`, `glossary_text=""` để không thiên vị bộ từ điển riêng của từng run, `"useG1Credits": false`, chạy 39 lời gọi trong `1.016,1s` / `16m56s`).

Mẫu gồm **15 chương `prose`** (cùng SHA-256 nguyên tác, loại bỏ `ch. 1–3` seed và `ch. 17, 24` escalate ở cả hai bản):
- **Nhóm `outlier` (`9` ch):** toàn bộ 9 chương kích hoạt Pass-2 `final_qa_outlier_polish` ở `v2.13.0` (`22, 32, 37, 44, 48, 52, 55, 56, 57`; lưu ý riêng `ch. 32` ở `v2.12.0` đã escalate sang `agy`).
- **Nhóm `regular` (`6` ch):** 6 chương local thường phân tầng không qua Pass-2 (`10, 15, 20, 29, 41, 50`).

### 4.1 Tổng hợp theo nhóm

| Nhóm | Số ch | `v2.12.0` mean | `v2.13.0` mean | Chênh lệch | W/T/L (`±0,05` & exact) | Lỗi nghiêm trọng (`v12 → v13`) | `brackets_ok` | Dòng vá `qa-revisions` (`v12 → v13`) |
|---|---|---|---|---|---|---|---|---|
| **Toàn bộ mẫu** | `15` | `7,973` | `7,886` | `-0,087` | `6W/0T/9L` | `8 → 10` | `15/15` vs `15/15` | `51 → 77` |
| **Pass-2 outlier (tất cả)** | `9` | `7,802` | **`8,070`** | **`+0,268`** | **`6W/0T/3L`** | **`6 → 4`** | `9/9` vs `9/9` | `36 → 67` |
| **Pass-2 outlier *(local vs local, trừ ch.32)*** | `8` | `7,626` | **`8,067`** | **`+0,441`** | **`6W/0T/2L`** | **`6 → 4`** | `8/8` vs `8/8` | `35 → 61` |
| **Local thường (không Pass-2)** | `6` | **`8,230`** | `7,610` | **`-0,619`** | **`0W/0T/6L`** | **`2 → 6`** | `6/6` vs `6/6` | **`15 → 10`** |

### 4.2 Chi tiết từng chương

| Ch | Nhóm | Ghi chú | `v2.12.0` (lỗi / dòng vá) | `v2.13.0` (lỗi / dòng vá) | Delta | Mã lỗi nổi bật ở bản thấp hơn |
|---|---|---|---|---|---|---|
| `10` | `regular` | local vs local | **`8,26`** (`0` / `2`) | `6,80` (`3` / `1`) | `-1,46` | `v2.13`: 3× `major_mistranslation` (`碧空白云`, `钟鼎`, `还没考试`) |
| `15` | `regular` | local vs local | **`8,53`** (`1` / `2`) | `7,90` (`1` / `3`) | `-0,63` | Cả 2: 1× `major_mistranslation@s8` (chủ ngữ ẩn luật xử thua) |
| `20` | `regular` | local vs local | **`8,16`** (`0` / `1`) | `8,10` (`0` / `1`) | `-0,06` | `0` lỗi cả hai bản |
| `29` | `regular` | local vs local | **`8,01`** (`0` / `5`) | `7,89` (`0` / `3`) | `-0,13` | `0` lỗi cả hai bản |
| `41` | `regular` | local vs local | **`8,59`** (`0` / `2`) | `7,53` (`0` / `1`) | `-1,07` | `0` lỗi (phân xử `adj=True` chênh độ mượt/văn phong) |
| `50` | `regular` | local vs local | **`7,83`** (`1` / `3`) | `7,45` (`2` / `1`) | `-0,38` | `v2.13`: 2× `major_mistranslation` (`筋肉铸炼`, `吞吐月华`) |
| `22` | `outlier` | local + Pass-2 | **`8,08`** (`0` / `9`) | `7,44` (`1` / `6`) | `-0,64` | `v2.13`: 1× `negation_flip@s38` (`否则…`) |
| `32` | `outlier` | `v2.12`=`agy`, `v2.13`=local+Pass-2 | **`9,21`** (`0` / `1`) | `8,10` (`0` / `6`) | `-1,11` | `0` lỗi cả 2 *(so local+Pass-2 với `agy`)* |
| `37` | `outlier` | local + Pass-2 | `7,55` (`2` / `4`) | **`8,50`** (`0` / `6`) | **`+0,95`** | `v2.12`: 2× `major_mistranslation` (`新弟子谷`, `六部通用功诀`) |
| `44` | `outlier` | local + Pass-2 | `7,03` (`0` / `11`) | **`8,10`** (`1` / `10`) | **`+1,08`** | `v2.13`: 1× `major_mistranslation@s24` (`省下来`) |
| `48` | `outlier` | local + Pass-2 | **`8,04`** (`0` / `5`) | `7,90` (`0` / `11`) | `-0,13` | `0` lỗi cả hai bản |
| `52` | `outlier` | local + Pass-2 | `6,90` (`3` / `1`) | **`7,90`** (`2` / `3`) | **`+1,00`** | `v2.12`: 3 lỗi; `v2.13` sửa được `s25`, còn `s51, s54` |
| `55` | `outlier` | local + Pass-2 | `7,68` (`1` / `1`) | **`7,89`** (`0` / `6`) | **`+0,21`** | `v2.12`: `wrong_canonical_name@s22` (`徐杜 → Từ Du`) |
| `56` | `outlier` | local + Pass-2 | `7,80` (`0` / `1`) | **`8,66`** (`0` / `10`) | **`+0,86`** | `0` lỗi cả hai bản |
| `57` | `outlier` | local + Pass-2 | `7,95` (`0` / `3`) | **`8,15`** (`0` / `9`) | **`+0,20`** | `0` lỗi cả hai bản |

*(Tất cả `15/15` chương đạt `brackets_ok = true` ở cả hai phiên bản.)*

### 4.3 Phát hiện quan trọng nhất từ đánh giá mù

1. **Pass-2 outlier polish tạo bước nhảy rất rõ:** Trên `8` chương local-vs-local được Pass-2 đánh bóng, `v2.13.0` vá nhiều gần gấp đôi (`35 → 61` dòng), **thắng `6W/0T/2L`, tăng `+0,441` điểm (`7,626 → 8,067`)**, giảm lỗi nghiêm trọng **`6 → 4`**.
2. **Đánh đổi thực sự nằm ở nhóm chương local thường (`0W/0T/6L`, `-0,619` điểm):** Ở `6` chương dưới ngưỡng `OUTLIER_DEFECT_THRESHOLD = 6`, **`v2.13.0` Pass-1 chỉ vá `10` dòng so với `15` dòng của `v2.12.0` (`-33%`)**, để lọt một số lỗi `major_mistranslation` (`ch. 10`: 3 lỗi, `ch. 50`: 2 lỗi). Dù cỡ mẫu `n = 6` còn nhỏ, sự tách đôi rõ rệt theo đúng ranh giới Pass-2 (`+0,441` ở `OUT` vs `-0,619` ở `REG`) là tín hiệu thật cần tối ưu ở bước tiếp theo.

---

## 5. Điểm cải tiến thực chiến rõ rệt & quan sát cần lưu ý

### Cải tiến đã kiểm chứng
1. **Chạy trọn vẹn `auto → export` chỉ bằng 1 lệnh mặc định:** `v2.13.0` hoàn tất toàn bộ `crawl → translate (Streaming QA) → qa → export` (`.epub` + `.azw3`) với **`0` lỗi, `0` warning**, không còn phải dừng duyệt tay như `9` warning của `v2.12.0`.
2. **Tiết kiệm `-24,7%` cloud token no-cache ngay cả khi có thêm Pass-2 outlier polish:** Cache-hit tăng từ **`58,17%` → `72,58%`** (`+14,41 pp`). Riêng `final_qa_batched_bilingual` giảm `-26,7%`, và ngay cả khi cộng thêm `9` lượt `final_qa_outlier_polish` (`90.801` token), tổng chi phí `qa` vẫn giảm **`-14,7%`**.
3. **Single-Writer Streaming QA hoạt động đúng thiết kế:** Toàn bộ `54/54` chương `easy-v2` được chụp snapshot, audit và commit nguyên tử trong lúc dịch (`27` rev, `49/54` chương, `159` dòng vá); khi chuyển sang `qa_node` chỉ mất `3s` với **`rounds: 0, revisions: 0`** (**`0` lần gọi cloud trùng lặp**). Tổng thời gian thực giảm từ `52m33s` (chưa export) xuống **`48m11s` (đã export cả `.epub` và `.azw3`)**.
4. **Độ sạch glossary & chất lượng đầu vào ổn định hơn:** `glossary.yaml` giảm từ `145` xuống `106` thuật ngữ sạch (`0` `龙藏`, `0` chữ Hán lẫn trong bản dịch, `0` `glossary_adherence_warnings`). Cả 2 mốc `easy_monitor` (`ch.25` và `ch.46`) đều đạt ngay lần đầu (`streak: 0`), và không cần lượt `final_qa_pronoun_followup`.
5. **Pass-2 outlier polish nâng chất lượng rõ trên các chương yếu (`+0,441`, `6W/0T/2L`).**

### Điểm lưu ý / hướng cải tiến tiếp theo
1. **Độ phủ Pass-1 & ngưỡng Pass-2 trên chương thường:** Kết quả blind `0W/0T/6L` (`-0,619`) ở `6` chương local thường cho thấy tiết kiệm `-26,7%` token ở `final_qa_batched_bilingual` đi kèm **ít dòng vá hơn (`10` vs `15`)** và để lọt một vài `major_mistranslation`. Nên thử nghiệm ở `v2.13.x`:
   - Hạ `OUTLIER_DEFECT_THRESHOLD` (ví dụ `6 → 4` hoặc thêm điều kiện kích hoạt khi phát hiện lỗi `major_mistranslation` / `negation_flip`), hoặc
   - Rà soát prompt Pass-1 `final_qa_batched_bilingual` để bắt sát hơn các lỗi dịch sai cụm Hán-Việt/mốc thời gian mà không làm phồng chi phí.
2. **Thời gian thực (`48m11s`) chủ yếu vẫn do GPU local:** `local_translate` chiếm `1.798,3s` (`~31,6s/ch`), `agy` dịch 6 chương seed/escalate chiếm `466,4s`, `local_glossary` chiếm `105,1s`. Do bản `clean-60` trước đó đã bật sẵn MTP (`107,09 tok/s`), `v2.13.0` (`105,33 tok/s`) không rút ngắn thêm đáng kể thời gian decode GPU mà hưởng lợi chủ yếu từ việc **ẩn thời gian QA sau lúc dịch** và **giảm `-24,7%` token cloud**.
3. **`local_glossary` batch 80 giảm số call nhưng tăng nhẹ thời gian:** Giảm từ `14 → 9` call nhưng tổng thời gian tăng `84,6s → 105,1s` (`+20,5s`), đổi lại kết quả lọc chặt hơn (`66` vs `109` thuật ngữ chấp nhận, `0` cảnh báo).
4. **`chapter_escalated` giữ ở `3/57` (`5,3%`):** Vẫn ổn định ở đúng ngưỡng thấp (`ch. 17, 24, 33`). Chưa ghi nhận `author_note` retry hay `has_severe_bracket_collapse` trên 60 chương *Long Tàng* (do đây là truyện tiên hiệp ít bảng hệ thống).

---

## 6. Kết luận

- **Về vận hành & chi phí:** `v2.13.0` vượt trội rõ rệt so với `v2.12.0` — thông suốt 1 lệnh mặc định tới tận `export` (`.epub` + `.azw3`), **`0` warning / `0` lỗi**, **giảm `-24,7%` cloud token no-cache**, **`0` call QA trùng lặp**, và **nhanh hơn `4m22s`**.
- **Về chất lượng văn phong (chấm mù 15 chương):** Tổng thể **tương đương nhẹ nghiêng về `v2.12.0`** (`7,886` vs `7,973`, `-0,087`, `6W/0T/9L`, lỗi `10` vs `8`), nhưng **phân hóa cực rõ theo Pass-2**: `v2.13.0` **thắng mạnh ở chương outlier có Pass-2** (`+0,441`, `6W/0T/2L` trên 8 ch local-vs-local) và **kém hơn ở chương thường không qua Pass-2** (`-0,619`, `0W/0T/6L` trên 6 ch).
- **Khuyến nghị thực tế:** `v2.13.0` vẫn rất phù hợp làm mặc định cho đọc giải trí nhờ vận hành mượt và tiết kiệm chi phí; **điểm ưu tiên cao nhất nếu muốn nâng chất lượng đều hơn nữa là tối ưu ngưỡng Pass-2 / độ nhạy Pass-1 `final_qa`** (giữ nguyên lợi thế Streaming QA và glossary sạch).
- **Lưu giữ:** Cả `books/long-tang-clean-60` (`v2.12.0`) và `books/long-tang-v213-60` (`v2.13.0`) đều còn nguyên cục bộ.
