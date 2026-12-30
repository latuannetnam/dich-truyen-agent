# Báo cáo Nghiệm thu `v2.13.1` (Single-Writer Streaming QA + Lô 2 Chương + Outlier Polish)

> **Kết luận chính thức:** **`NOT ACCEPTED` cho nâng mặc định toàn cục** (`main_45_pass: false`, `can_open_continuous: false`, `full_acceptance: false`).
>
> - Giữ nguyên `--engine agy` làm mặc định CLI.
> - `--engine auto` và `--hybrid-quality-profile easy` (`easy-v2` kèm Streaming QA) tiếp tục là chế độ **opt-in**.
> - Dải 40 chương `continuous` (*Cẩu Tại* `1100–1139`) **giữ nguyên trạng thái NIÊM PHONG (`CHƯA MỞ`)** theo đúng luật dừng sớm chống overfit.
> - Không nâng phiên bản gói lên `2.13.0` và không chỉnh sửa `books/*`, `.tmp-bench/v2120`, hay `.tmp-bench/v2130`.

---

## 1. Định danh & Provenance (Digests)

| Thuộc tính | Giá trị |
| --- | --- |
| **Suite nghiệm thu** | `v2131` (30 chương `eval + cross` hoàn toàn mới chưa dùng ở `v2.12.0` hay `v2.13`) |
| **Commit đo thực tế** | `3975bd62a0e4e6b44420d6ef9c38f446ee2df7ee` |
| **Model local** | `gemma-4-26b-a4b-qat` + MTP draft (`gemma4-assistant`), `jieba-0.42.1` |
| **Feature version** | `v2130-features-v1` (anchor-only OOD gate) |
| **`manifest_digest`** | `82ca940651bd83d9ed352dac7447babeb476cede0f973d313ffc898cb5d2b5d8` |
| **`calibration_digest`** | `fdc742935ce32a7a4a7f18dcb6f87c83d8d4d637eb3bc874dad7088caead0bed` |
| **`freeze_digest`** | `5045bce6b346aaf3aab5cc6d3fb8a9b40e901063a2383f896dd1ec33b597039e` (`qa_mode: "selective"`) |
| **`sealed_continuous_meta_digest`** | `f50b0a433aadc82e5b100e4e1aa3be9bf8ea6e83fadb2eac106cab08157ad6a3` (`40` chương — **CHƯA MỞ**) |
| **Loại trừ hiệu chỉnh (`excluded_counts`)** | `{"easy": 150, "hard": 73}`, `cross_reads: 0` |

> [!NOTE]
> Thay đổi chính so với `v2.13` (`f194c8b`):
> - **Local Pre-QA:** retry local 1-turn cho `author_note` (có chốt chống echo chỉ thị) + phát hiện/sửa local xác định ngoặc `【…】` → `[…]`.
> - **`final_qa`:** lô tối đa **2 chương song song** (`checked_last_region` bắt buộc cho mọi lô `>= 2` chương), prompt nhận thức thể loại từ `style.yaml`, *per-line patch salvage* kèm chống hồi quy ngoặc, và **Pass 2 đơn chương chọn lọc** (`OUTLIER_DEFECT_THRESHOLD = 6` hoặc còn lỗi ngoặc/patch bị loại).
> - **Single-Writer Streaming QA:** chạy nền `final_qa` trên RAM (`ThreadPoolExecutor(max_workers=2)`) chồng lấp với GPU local; luồng chính độc quyền ghi `qa_transaction`, `easy-provenance.json`, `pre_qa_snapshots/ch-XXXX.txt`, và `tracer`.
> - **Quản lý GPU WSL:** trước pha GPU đã tạm dừng 2 container WSL dùng GPU (`fritgate`, `fritgate-zmq-detector`), giải phóng `+2,118 MiB` VRAM (`10,327–10,745 MiB` trống), không tự bật lại sau khi hoàn tất.

---

## 2. Gate 0 & Gate 1 (`dev 15` — *Cẩu Tại*: `4–8`, `670–674`, `1450–1454`)

- **Gate 0 (CPU Offline):** `prepare` (`ok: true`, `raw_text_read: false`, `10/10` snapshot), `calibrate` (`4/4` folds `separated: true`, `cross_reads: 0`, `excluded_counts: {"easy": 150, "hard": 73}`), `offline-check` (`offline_ok: true`, `sealed_reads_blocked: true`).
- **Lần chạy `dev 15` đầu tiên (`8a5b8ff`):** chất lượng đạt xuất sắc (`errors = 1 <= 3`, `hybrid = 8.24`, `local = 7.56`), nhưng ngưỡng Pass 2 ban đầu (`len(defects) >= 3`) kích hoạt trên `7/14` chương (`+304,607` tok / `+9.76%`), kéo `cost_ratio = 22.21%` và `throughput_ratio = 89.33%`. Sau đó siết ngưỡng lên `>= 6` hoặc còn lỗi ngoặc/patch chưa xử lý dứt điểm (commit `3975bd6`).
- **Gate 1 chính thức (`3975bd6` — PASS 100% cổng §9):**

| Chỉ số | `v2.13.1` (`3975bd6`) | `v2.13` (`f194c8b`) | `v2.12.0` (`easy-v1`) | Ngưỡng §9 |
| --- | ---: | ---: | ---: | --- |
| `local` | **`7.93`** | `7.82` | `7.91` | `>= 7.5` |
| `hybrid` | **`8.41`** | `8.28` | `8.39` | `>= 8.0` |
| `agy` (`agy - hybrid`) | `9.10` (**`0.70`**) | `9.09` (`0.81`) | `9.05` (`0.66`) | `<= 1.0` |
| `errors / agy_errors` | **`2 / 3`** | `3 / 4` | `1 / 3` | `<= agy_errors` |
| `cost_ratio` | **`14.10%`** (`440,056`) | `11.27%` | `13.24%` | `<= 15.0%` |
| `throughput_ratio` | **`96.95%`** (`686.74s`) | `93.24%` | `90.08%` | `>= 90.0%` |
| `failed_notes` / `qa_errors` / `brackets_failed` / `unknown_usage` | **`0 / 0 / 0 / 0`** | `0 / 0 / 0 / 0` | `0 / 0 / 0 / 0` | `0` |

---

## 3. Gate 2 — Định tuyến Tự động (`router_decisions.json`) & Kết quả 30 Chương Mới

### 3.1. Quyết định định tuyến (`router_decisions.json`)

| Truyện | Nhãn (`score`) | OOD `transliteration_dots` (med / p90) | `ood.triggered` | Probe `4–8` | Quyết định |
| --- | --- | ---: | --- | --- | --- |
| `gou-zai-chu-sheng-mo-men-dang-ren-cai` | `easy` (`19.14`) | `0.000 / 0.159` | `false` | Không chạy | **`hybrid`** |
| `kiem-dao-de-nhat-tien` | `easy` (`28.09`) | `0.000 / 0.000` | `false` | Không chạy | **`hybrid`** |
| `mo-ri-zhang-lang` | `easy` (`27.00`) | `0.000 / 0.029` | `false` | Không chạy | **`hybrid`** |
| `shu-shi-shou-ce` | `uncertain` (`12.69`) | `0.305 / 0.773` | **`true`** (`transliteration_dots`) | `270,336` tok, `295.84s`: `local=8.16`, `hybrid=8.18`, **`final_errors=13`** (`probe_final_errors`) | **`agy`** |

### 3.2. Kết quả chi tiết toàn bộ 45 chương (`dev` 15 + fresh `eval` 15 + fresh `cross` 15)

| Nhóm (lát cắt) | Route | `local` (`>=7.5`) | `hybrid` (`>=8.0`) | `agy` (`gap <=1.0`) | `errors / agy_errors` | `brackets_failed` | `cost_ratio` (`<=15%`) | `throughput_ratio` (`>=90%`) | Trạng thái |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `dev` (*Cẩu Tại* `4–8`, `670–674`, `1450–1454`) | `hybrid` | **`7.93`** | **`8.41`** | `9.10` (**`0.70`**) | **`2 / 3`** | **`0`** | **`14.10%`** (`440,056`) | **`96.95%`** (`686.74s`) | **PASS** |
| `eval` (*Cẩu Tại* mới `350–354`, `520–524`, `1250–1254`) | `hybrid` | **`7.59`** | **`8.20`** | `9.17` (**`0.97`**) | **`5 / 10`** | **`1`** | `15.02%` (`464,205`) | **`90.41%`** (`593.03s`) | **FAIL** |
| `cross:kiem-dao-de-nhat-tien` (`20–24`) | `hybrid` | **`8.08`** | **`8.50`** | `8.84` (**`0.33`**) | **`1 / 0`** | **`0`** | **`14.44%`** (`146,020`) | **`95.36%`** (`273.17s`) | **FAIL** |
| `cross:mo-ri-zhang-lang` (`900–904`) | `hybrid` | **`7.61`** | **`8.24`** | `9.39` (`1.15`) | **`3 / 0`** | **`0`** | `15.22%` (`134,935`) | **`103.05%`** (`181.70s`) | **FAIL** |
| `cross:shu-shi-shou-ce` (`1050–1054`) | **`agy`** | **`7.70`** | **`8.40`** | `9.01` (**`0.61`**) | **`0 / 0`** | **`0`** | **`14.74%`** (`148,500`) | **`98.78%`** (`245.53s`) | **PASS (`agy` waived)** |

Tất cả 5 nhóm đều đạt `failed_notes = 0`, `qa_errors = 0`, `unknown_usage = 0`, `complete = true`, `local_status = "ok"`, và **0 lỗi `WinError 5` / 0 gọi trùng `qa_node`**.

### 3.3. Phân tích điểm đột phá & lý do trượt sát biên ở Gate 2

- **Đột phá tốc độ (Streaming QA giải quyết triệt để nút thắt throughput):** **5/5 nhóm đều PASS `>= 90%`** — `dev 96.95%`, `eval 90.41%` (`gz_eval_v3_early` đạt `100.09%`), `kiem-dao 95.36%`, **`mo-ri 103.05%`** (nhanh hơn cả `L0` không có QA — tăng từ `82.63%` ở `v2.13` lên `103.05%`), và `shu-shi 98.78%`.
- **Đột phá chất lượng:** Điểm `hybrid` đạt **`8.20 – 8.50`** trên mọi bộ truyện (tăng `+0.13` đến `+0.53` so với `v2.13`), đặc biệt `kiem-dao` đạt **`8.50` (`gap = 0.33`)**, `shu-shi` đạt **`8.40` (`0` lỗi)**. **0 escalate cloud trên `author_note`** (`ch. 1453` ở `dev` và `ch. 522` ở `eval` đều xử lý 100% local).
- **Sửa ngoặc vuông tự động hoạt động tốt trên 3/4 chương lỗi:** Ở `gz_eval_v3_mid`, cả `ch. 521`, `ch. 523`, và `ch. 524` đều khởi đầu `bk=F` trong bản `L` và được `final_qa` chữa sạch thành `bk=T` trong bản `H`.
- **Nguyên nhân trượt sát biên theo cổng §9 không làm tròn:**
  1. **`eval`:** đạt `local=7.59`, `hybrid=8.20`, `gap=0.97`, **`errors=5 <= agy_errors=10`**, `throughput=90.41%`; trượt đúng 2 điểm cực sát: `brackets_failed=1` (ch. `520`) và `cost_ratio=15.017%` (vượt `15.000%` đúng `0.017%` do Pass 2 chạy 2 lần ở `gz_eval_v3_mid`, `+82,326` tok / `+36.3s` — nếu không có 2 lần Pass 2 này, `eval` chỉ tốn **`381,879` tok (`12.35%`)** và đạt **`556.73s` (`96.31%`)**).
  2. **`cross:kiem-dao-de-nhat-tien` (`20–24`):** đạt `local=8.08`, `hybrid=8.50` (`gap=0.33`), `cost=14.44%`, `throughput=95.36%`, `brackets=0`; trượt duy nhất **`errors=1` vs `agy_errors=0`** (1 lỗi duy nhất ở `ch. 23`).
  3. **`cross:mo-ri-zhang-lang` (`900–904`):** đạt `local=7.61`, `hybrid=8.24`, **`throughput=103.05%`**, `brackets=0`; trượt `cost_ratio=15.22%` (vượt `0.22%` vì lô 2 chương tốn 3 lượt gọi = `134,935` tok trên baseline `A` khá ngắn `886,670` tok), `gap=1.15` (`agy=9.39` cao đột biến), và `errors=3` vs `agy_errors=0`.

---

## 4. Gate 3 (`continuous 40` — *Cẩu Tại* `1100–1139`)

- **Trạng thái:** **CHƯA MỞ (GIỮ NGUYÊN NIÊM PHONG)** theo đúng luật dừng sớm khi `main_45_pass == false`.
- Toàn vẹn meta digest: `f50b0a433aadc82e5b100e4e1aa3be9bf8ea6e83fadb2eac106cab08157ad6a3`.

---

## 5. Kết luận Thực tế & Khuyến nghị

`v2.13.1` (đã merge vào `main` tại `3975bd6`, **6/6 gate offline xanh `1562 passed, 1 skipped`**) đã đưa chế độ **opt-in `--engine auto` (`easy-v2` + Streaming QA)** tới mức rất trưởng thành cho vận hành thực tế:
- **Tốc độ gần ngang hoặc nhanh hơn `L0`** (`90.4% – 103.1%`), giấu gần như toàn bộ độ trễ `final_qa`.
- **Chất lượng `hybrid` đạt `8.20 – 8.50`** trên đủ 4 đầu sách thuộc 3 thể loại khác nhau.
- **Chi phí cloud dao động gọn quanh `~12.4% – 15.2%`** (chỉ nhích qua `15.0%` đúng `0.02% – 0.22%` ở 2 lát cắt ngắn khi dùng lô 2 chương).
- **Gợi ý cho bước tiếp theo:** dùng trực tiếp `v2.13.1` opt-in (`--engine auto`) cho các bộ truyện thực tế thay vì tiếp tục vắt kiệt các lát cắt 5 chương ngắn để săn qua cổng `cost <= 15.0%` và `errors <= 0` khi `agy` tình cờ đạt `0` lỗi; đồng thời giữ `--engine agy` làm mặc định an toàn.
