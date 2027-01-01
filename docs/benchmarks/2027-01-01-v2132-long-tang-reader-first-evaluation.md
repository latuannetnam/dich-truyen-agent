# Đánh giá thực chiến 3 chiều: `v2.12.0` vs `v2.13.0` vs `v2.13.0 Reader-First` trên *Long Tàng* (*龙藏*)

**Ngày đo thật:** `2027-01-01`
**Mốc mã nguồn (Phương án A — Reader-First):** `f415b4d`
**Workspaces đối chứng (gitignored):**
- `books/long-tang-clean-60`: `v2.12.0` (`easy-v1`, báo cáo [2026-12-30-v2120-long-tang-field-evaluation.md](2026-12-30-v2120-long-tang-field-evaluation.md))
- `books/long-tang-v213-60`: `v2.13.0` (`easy-v2` + 2-ch Streaming QA, báo cáo [2027-01-01-v2130-long-tang-field-evaluation.md](2027-01-01-v2130-long-tang-field-evaluation.md))
- `books/long-tang-v2132-60`: `v2.13.0 Reader-First` (`easy-v2` + 1-ch Reader-First Streaming QA + Cloud-Light `gemini-helium-medium` glossary + anti-calque prompt, `run_id: ac2b4e1e-626d-4381-bfac-cd11ac0c609b`)

---

## 1. Bối cảnh & Kiểm chứng 2 bước

Sau phát hiện ở báo cáo `v2.13.0` (nhóm chương `regular` không qua Pass-2 bị tụt `0W/0T/6L`, `-0,619` điểm do prompt cũ cấm sửa chọn từ phong cách và gộp 2 chương/lượt), nhánh Phương án A (`f415b4d`) thực hiện 4 nâng cấp:
1. **Cởi trói prompt `final_qa` sang chế độ biên tập đọc giải trí:** gỡ bỏ lệnh cấm sửa chọn từ phong cách, bắt cả cụm ghép chữ nghĩa đen (calque), thuật ngữ tu luyện, phạm vi bổ nghĩa, `否则` tách dấu phẩy, `还没 + V`, và câu word-by-word gượng gạo (chốt chặn mềm ~15 dòng/chương).
2. **Hạ ngưỡng gộp lô xuống `3.600` CJK** (mọi chương `>= 1.800` CJK được soi 1-1 độc lập), kiểm tra `checked_last_region` trên cả lô 1 chương, và đổi Pass-2 sang **cứu hộ thực chất** (chỉ gọi khi thiếu ngoặc hoặc rớt/loại patch).
3. **Cloud-light pre-window glossary mining** (`gemini-helium-medium` 1-turn JSON không tool, tự động fallback về local sub-batch `40` khi offline/quota/parse lỗi).
4. **4 dòng nhắc chống ghép chữ nghĩa đen** trong `easy_prompt.py` cho bản nháp local.

### Kết quả Bước 1 — Smoke test 6 chương `regular` cũ (không tốn GPU, `438,4s`)

Chạy trực tiếp bộ `final_qa` 1-1 Reader-First mới lên 6 bản nháp `pre_qa_snapshots` của `books/long-tang-v213-60` (`ch. 10, 15, 20, 29, 41, 50`) rồi chấm mù đối đầu `v2.12.0`:

| Chỉ số (6 chương `regular`) | `v2.13.0` cũ | `v2.12.0` | **`v2.13.0` Reader-First (`f415b4d`)** |
|---|---|---|---|
| Điểm trung bình | `7,610` | `8,177` | **`8,863` (`+0,686` vs `v2.12`, `+1,253` vs cũ)** |
| W/T/L (`±0,05`) | `0W/0T/6L` | — | **`6W/0T/0L`** |
| Lỗi nghiêm trọng | `6` | `3` | **`0`** |
| Dòng biên tập vá | `10` | `15` | **`49` (`8,2`/ch, Pass-2 = `0`)** |
| `brackets_ok` | `6/6` | `6/6` | **`6/6`** |

Chi tiết từng chương Bước 1: `ch. 10: 9,07 (+0,85)` · `ch. 15: 8,71 (+0,23)` · `ch. 20: 8,81 (+0,82)` · `ch. 29: 8,79 (+0,58)` · `ch. 41: 8,84 (+0,48)` · `ch. 50: 8,96 (+1,17)`. Qua cổng (`stage1_gate_pass: true`) nên tự động chạy tiếp Bước 2 (60 chương GPU độc lập).

---

## 2. Đối chiếu vận hành & chi phí 3 chiều (60 chương đầu *Long Tàng*)

```powershell
uv run python main.py orchestrate `
  --url "https://www.piaotia.com/html/15/15687/index.html" `
  --slug long-tang-v2132-60 --style tien_hiep --limit 60 -y
```

| Chỉ số | `v2.12.0` (`clean-60`) | `v2.13.0` (`v213-60`) | **`v2.13.0` Reader-First (`v2132-60`)** |
|---|---|---|---|
| **Kết thúc (`-y`)** | `paused` (`9` warning, chưa export) | `completed` (`epub` + `azw3`) | **`completed` (`epub` + `azw3`)** |
| **Thời gian end-to-end** | `52m33s` *(mới tới `qa-report`)* | **`48m11s`** (`2.891,0s`) | `54m30s` (`3.270,2s`) |
| **Phân bổ `routing_span`** | `2.631,1s` (`43m51s`) | `2.588,0s` (`43m08s`) | `2.968,6s` (`49m29s`) |
| **`qa-report.yaml`** | `0` lỗi / `9` warning | **`0` lỗi / `0` warning** | **`0` lỗi / `0` warning** |
| **`glossary.yaml` / cảnh báo** | `145` (`2` lẫn Hán) / `9` warn | `106` (`0` lẫn Hán) / `0` warn | **`121` (`0` lẫn Hán) / `0` warn** |
| **Mining glossary** | Local `14` call (`84,6s`) | Local `9` call (`105,1s`) | **Cloud `helium` `6` call (`86,5s`, `0s` GPU)** |
| **Tốc độ GPU local** | `107,09 tok/s` (`23,08s` decode) | `105,33 tok/s` (`24,67s` decode) | `101,73 tok/s` (`24,13s` decode) |
| **Local prompt cache hit** | `21,95%` | `27,87%` | **`33,76%`** |
| **Local surgical repair** | `11/13` (`84,6%`) | `9/12` (`75,0%`) | `14/18` (`77,8%`) |
| **`chapter_escalated` (`agy`)** | `3/57` (`17, 24, 32`) | `3/57` (`17, 24, 33`) | `6/57` (`11, 21, 25, 26, 42, 47`) |
| **`easy_monitor` mốc 20 & 40** | Mốc 20 trượt, 40 đạt (`streak: 0`) | **Cả 2 đạt (`streak: 0`)** | Mốc 20/40 trượt → 3-đoạn xác nhận ĐẠT (`streak: 0`) |
| **Streaming QA (`qa_audited`)** | Post-translate | `54/54` (`rounds: 0`) | **`51/51` (`rounds: 0`, `0` call trùng)** |
| **Pass-2 / retry / pronoun follow-up** | `0` / `0` / `1` | `9` / `0` / `0` | **`0` / `0` / `0`** |
| **Tổng dòng vá (`qa-revisions`)** | `159` (`31` rev, `57` target) | `159` (`27` rev, `49` target) | **`435` (`50` rev, `51` target — `8,5`/ch)** |
| **Cloud `total_tokens` (no-cache)** | `1.144.194` | **`861.602`** | `2.053.281` |
| **Cloud `input` / `output` / `thinking`** | `947.879` / `196.315` / `140.990` | **`671.824` / `189.778` / `133.481`** | `1.493.330` / `559.951` / `452.553` |
| **Cloud `cache_read` / hit ratio** | `1.318.043` (`58,17%`) | `1.778.167` (`72,58%`) | `2.232.642` (`59,92%`) |
| **Xuất ebook (`exports/`)** | *(chưa xuất)* | `.epub` (`322 KB`) + `.azw3` (`518 KB`) | `.epub` (`323 KB`) + `.azw3` (`518 KB`) |

### Phân rã token cloud của `long-tang-v2132-60` (so với `v2.13.0`)

| Hạng mục | `v2.13.0` (no-cache) | **`v2.13.0` Reader-First (no-cache)** | Ghi chú |
|---|---|---|---|
| `metadata_translation` | `32.454` | `32.527` | Tương đương |
| `glossary_mining` (`helium`, `6` cửa sổ) | `0` *(local GPU)* | `204.570` | `~34k`/cửa sổ do cold-start 6 phiên riêng |
| `chapter_translation` (`agy`) | `192.045` *(6 ch)* | `591.545` *(9 ch, gồm `ch. 26` retry)* | Tăng do `6` escalate thay vì `3` |
| `easy_monitor` (+ `confirm`) | `19.003` *(2 call)* | `29.231` *(3 call)* | Đã chạy xác nhận 3 đoạn an toàn |
| `final_qa_batched_bilingual` (Pass-1) | `527.299` *(27 lô 2-ch)* | `1.195.408` *(50 lô 1-ch)* | Chiếm `58%` tổng token (`452k` thinking toàn run) |
| `final_qa_outlier_polish` (Pass-2) | `90.801` *(9 call)* | **`0`** | Không cần gọi thêm |
| **Tổng cộng** | **`861.602`** | **`2.053.281`** | `+138%` vs `v2.13.0`, `+79%` vs `v2.12.0` |

*(Tài nguyên sau khi chạy xong: không còn tiến trình `llama-server`, GPU RTX 4070 SUPER hạ về `1.284 MiB` đang dùng / `10.714 MiB` trống.)*

---

## 3. Đánh giá mù đối đầu 15 chương: `v2.13.0 Reader-First` vs `v2.12.0`

Dùng cùng giao thức `_grade_single_blind` (`gemini-4-neon-medium` + `gemini-4-neon-high`, tự động phân xử khi bất đồng, `glossary_text=""`, 35 lời gọi trong `697,8s` / `11m38s`) trên đúng cùng tập **15 chương** của báo cáo trước (`seed = 20270103 + chapter_id`).

### 3.1 Bảng tổng hợp 3 chiều theo nhóm

| Nhóm | Số ch | `v2.12.0` | `v2.13.0` *(đợt trước vs `v2.12`)* | **`v2.13.0` Reader-First *(vs `v2.12`)*** |
|---|---|---|---|---|
| **Toàn bộ mẫu** | `15` | `7,978` (`13` lỗi) | `7,886` (`-0,087`, `6W/0T/9L`, `10` lỗi) | **`8,784` (`+0,806`, `13W/1T/1L`, `0` lỗi!)** |
| **Outlier (tất cả)** | `9` | `7,896` (`11` lỗi) | `8,070` (`+0,268`, `6W/0T/3L`, `4` lỗi) | **`8,764` (`+0,868`, `8W/0T/1L`, `0` lỗi!)** |
| **Outlier *(local vs local, trừ ch.32)*** | `8` | `7,731` (`11` lỗi) | `8,067` (`+0,441`, `6W/0T/2L`, `4` lỗi) | **`8,793` (`+1,063`, `8W/0T/0L`, `0` lỗi!)** |
| **Local thường (`regular`)** | `6` | `8,102` (`2` lỗi) | `7,610` (`-0,619`, `0W/0T/6L`, `6` lỗi) | **`8,813` (`+0,712`, `5W/1T/0L`, `0` lỗi!)** |
| **`adjudicated` (bất đồng reviewer)** | `15` | `5` | `6` | **`0` (đồng thuận tuyệt đối 15/15!)** |
| **`brackets_ok`** | `15` | `15/15` | `15/15` | **`15/15`** |

### 3.2 Chi tiết từng chương (`v2.13.0` Reader-First vs `v2.12.0`)

| Ch | Nhóm | `v2.12.0` (lỗi) | **`v2.13.0` Reader-First (lỗi)** | Delta | Ghi chú lỗi ở `v2.12.0` |
|---|---|---|---|---|---|
| `10` | `regular` | `7,68` (`0`) | **`8,67` (`0`)** | **`+0,99`** | — |
| `15` | `regular` | `8,45` (`1`) | **`8,49` (`0`)** | `+0,04` *(hòa)* | `v2.12`: `major_mistranslation@s8` |
| `20` | `regular` | `7,92` (`0`) | **`9,08` (`0`)** | **`+1,16`** | — |
| `29` | `regular` | `8,12` (`0`) | **`8,66` (`0`)** | **`+0,54`** | — |
| `41` | `regular` | `8,42` (`0`) | **`9,03` (`0`)** | **`+0,61`** | — |
| `50` | `regular` | `8,03` (`1`) | **`8,97` (`0`)** | **`+0,95`** | `v2.12`: `吞吐月华` dịch thô |
| `22` | `outlier` | `8,03` (`0`) | **`8,84` (`0`)** | **`+0,81`** | — |
| `32` | `outlier` *(v12=`agy`)* | **`9,22` (`0`)** | `8,53` (`0`) | `-0,69` | Trận thua duy nhất (`v2.12` escalate `agy`) |
| `37` | `outlier` | `7,31` (`4`) | **`8,89` (`0`)** | **`+1,58`** | `v2.12`: 4 lỗi (`新弟子谷`, `六部功诀`...) |
| `44` | `outlier` | `7,94` (`0`) | **`8,83` (`0`)** | **`+0,89`** | — |
| `48` | `outlier` | `8,13` (`0`) | **`8,71` (`0`)** | **`+0,59`** | — |
| `52` | `outlier` | `7,43` (`2`) | **`8,74` (`0`)** | **`+1,31`** | `v2.12`: `毫无所觉`, `金主` |
| `55` | `outlier` | `7,13` (`2`) | **`8,43` (`0`)** | **`+1,30`** | `v2.12`: `徐杜→Từ Du`, `role_reversal@s33` |
| `56` | `outlier` | `7,75` (`3`) | **`9,06` (`0`)** | **`+1,31`** | `v2.12`: `徐杜→Từ Du`, `撷`, `羞耻心` |
| `57` | `outlier` | `8,14` (`0`) | **`8,87` (`0`)** | **`+0,73`** | — |

---

## 4. Kết luận & Đường cong Chất lượng – Chi phí (Pareto)

1. **Bước nhảy chất lượng mang tính đột phá:** `v2.13.0 Reader-First` đạt điểm trung bình **`8,784 / 10`** trên 15 chương chấm mù — **`0` lỗi nghiêm trọng** (giảm từ `13` ở `v2.12.0` và `10` ở `v2.13.0`), **`13W / 1T / 0L`** trên toàn bộ `14` chương local-vs-local, **không chương nào dưới `8,43`**, và **hai reviewer độc lập đồng thuận `15/15` (`adjudicated: 0`)**. Trận thua duy nhất là `ch. 32` nơi `v2.12.0` escalate lên thuần cloud `agy` (`9,22` vs `8,53`).
2. **Đánh đổi chi phí rõ ràng, đo được chính xác:**
   - **Siêu tiết kiệm (`v2.13.0` cũ, 2-ch QA chặt):** `0,86M` token/60 ch · `48m11s` · blind `7,89` (`10` lỗi).
   - **Trung bình (`v2.12.0`, `easy-v1`):** `1,14M` token/60 ch · `52m33s` *(pause `9` warn)* · blind `7,98` (`13` lỗi).
   - **Chất lượng đọc cao nhất (`v2.13.0` Reader-First, hiện tại):** **`2,05M` token/60 ch** · `54m30s` *(tới `export`)* · blind **`8,78` (`0` lỗi)**.
3. **Cơ hội tối ưu chi phí tiếp theo (giữ chất lượng `~8,6–8,8` mà giảm được ~`35%–45%` token):**
   - Giữ nguyên **warm session** cho `glossary_mining` `helium-medium` (thay vì 6 cold-start tốn `205k` → xuống còn `~60k`).
   - Thử nghiệm prompt Reader-First mới **trên batch 2 chương** (để cắt `final_qa` từ `1,20M` xuống `~0,70–0,80M`) nếu bạn ưu tiên tiết kiệm quota hơn là tối đa hóa độ mượt `8,78`.
4. **Trạng thái lưu giữ:** Cả 3 workspace (`books/long-tang-clean-60`, `books/long-tang-v213-60`, `books/long-tang-v2132-60`) đều còn nguyên cục bộ cùng file `.epub`/`.azw3`.
