# Micro-Benchmark Pha 1: Tối Ưu `llama-server b13689` Cho `gemma-4-26B-A4B` (`books/kiem-lai` `Ch.5` & `Ch.84`)

- **Ngày thực hiện:** 2026-12-25 (`01:03–01:20 UTC`, tổng thời lượng `16m42s`)
- **Mục tiêu:** Kiểm chứng A/B độc lập 5 giả thuyết tối ưu Pha 1 từ [báo cáo nghiên cứu](../research/2026-12-25-gemma4-26b-hardware-model-optimization.md) trước khi quyết định đưa vào bản nâng cấp sau khi worktree `feat/v211-hybrid-llama-server` merge xong.
- **Tách biệt an toàn:** Chạy trên port riêng `1239`, dùng bản sao binary `llama-cpp` tạm trên SSD scratch và shadow workspace cô lập (tuyệt đối không chạm `books/*`, `.tmp/*`, hay đặc tả [v2.11](../superpowers/specs/2026-12-24-hybrid-llama-server-architecture-design.md)).

---

## 1. Môi Trường & Baseline Thực Đo

- **Phần cứng:** Windows 11 · Intel Core i7-14700F (`8P/16T + 12E/12T`, AVX2 + AVX-VNNI) · `64 GB` DDR4-3600 CL18 · NVIDIA RTX 4070 SUPER `12 GB` GDDR6X (`12,282 MiB`, Driver `617.42`, CUDA `13.4`).
- **Trạng thái nền lúc bắt đầu test:** VRAM desktop WDDM đã dùng **`1,955 MiB`**, GPU `38°C`, RAM hệ thống `31.54 GB` (tải thực tế khi đang mở đầy đủ ứng dụng desktop & worktree song song — phản ánh đúng điều kiện dùng hàng ngày).
- **Engine & Model:** `ggml-org/llama.cpp b13689` (`commit 3eb48dc7e`, đi kèm `ggml-cpu-alderlake.dll` hỗ trợ AVX-VNNI động) · `gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf` (`13.27 GiB`) + `mtp-gemma-4-26B-A4B-it.gguf` (`0.235 GiB`).
- **Tập thử nghiệm (2 chương từng **FAIL** Attempt-1 ở các benchmark trước):**
  - **`Ch.5` (`2,448` CJK):** Từng fail vì sót `5` chữ Hán (`魑魅魍魉`...). Dùng cho toàn bộ ma trận tách biến Phần A & Phần B1.
  - **`Ch.84` (`9,031` CJK):** Từng fail single-shot `32k` (`191.3s`, `58.62 tok/s`, sót chữ `渊`). Chia làm **3 chunk cân bằng** (`3,007` + `3,003` + `3,021` CJK, khớp `v2.11 §6.2`) dùng cho Phần B2 kiểm chứng Prefix KV-Cache & SWA.
- **Prompt thử nghiệm:** Chuẩn thuần văn bản `v2.11 §5.3` (không `GLOSSARY_YAML`), tách `chapter_id` khỏi `system_prompt` và đặt `Glossary Context` vào cuối `system` tĩnh.

---

## 2. Bảng 1 — Phần A: Tách Biến Cờ Server & Phần Cứng Trên `Ch.5` (`2,448` CJK)

Toàn bộ các lượt Phần A dùng cùng prompt thuần văn bản, `temperature = 0.2`, `top_p = 0.9`, **chưa bật `logit_bias`** để cô lập 100% hiệu năng engine:

| Cấu hình | Cờ thay đổi so với `A0` | Decode (`tok/s`) | Delta vs `A0` | Prompt (`tok/s`) | Wall (`s`) | MTP Accepted (`%`) | VRAM Peak (`MiB`) | GPU Util (`%`) | RAM Peak (`GB`) | CJK Sót | Kết quả |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| **`A0_v211_baseline`** | Chuẩn `v2.11 §5.2` (`--n-cpu-moe 13`, `-t` mặc định, `draft-mtp`) | `62.72` | `—` | `1,480.6` | `52.41` | `1584/4479` (`35.4%`) | `11,355` | `39.3%` | `38.90` | `4` | Baseline |
| **`A1_pcore_pin`** | `+ -t 8 --cpu-mask 0x5555 --cpu-strict 1 -tb 20 --cpu-mask-batch 0xFFF5555 --prio 2` | `31.93` | **`-49.1%`** | `1,606.7` | `100.53` | `1597/4548` (`35.1%`) | `11,355` | `20.6%` | `39.19` | `4` | **LOẠI** |
| **`A2a_mtp_n3_pmin075`** | `+ --spec-draft-n-max 3 --spec-draft-p-min 0.75` | `60.17` | `-4.1%` | `1,643.3` | `54.64` | `1400/2157` (`64.9%`) | `11,355` | `38.7%` | `39.01` | `4` | **LOẠI** |
| **`A2b_mtp_n2_pmin075`** | `+ --spec-draft-n-max 2 --spec-draft-p-min 0.75` | `60.83` | `-3.0%` | `1,691.3` | `53.66` | `1293/1874` (`69.0%`) | `11,355` | `39.0%` | `36.80` | `4` | **LOẠI** |
| **`A2c_mtp_n4_ngram`** | `+ --spec-type draft-mtp,ngram-mod --spec-draft-n-max 4 --spec-draft-p-min 0.75` | `59.27` | `-5.5%` | `1,741.5` | `54.62` | `1401/2293` (`61.1%`) | `11,305` | `38.7%` | `37.50` | `4` | **LOẠI** |
| **`A3b_ncmoe_11`** | Đổi `--n-cpu-moe 13` → **`11`** (tĩnh) | `66.39` | `+5.9%` | `1,512.0` | `49.44` | `1569/4494` (`34.9%`) | `11,591` | `43.3%` | `36.25` | `6` | Tốt nhẹ |
| **`A3a_moe_cache_fit`** | Đổi `--n-cpu-moe 13` → **`--moe-cache-fit --moe-cache-cpu-share 0.90`** | **`80.56`** | **`+28.4%`** | `1,473.8` *(lạnh)* → **`2,551+`** *(nóng)* | **`41.86`** | `1590/4545` (`35.0%`) | `11,580` | **`77.5%`** | `45.34` | `4` | **THẮNG TUYỆT ĐỐI** |

### Phân tích kỹ thuật 3 phát hiện đắt giá từ Phần A

1. **Tại sao `A3a_moe_cache_fit` bỏ xa mọi cấu hình tĩnh (`+28.4%` ở `Ch.5`, đỉnh `90.4 tok/s` trong log 3 giây):**
   Log khởi động của `llama-server b13689` ghi rõ cấu hình mà `--moe-cache-fit` tự tính toán cho RTX 4070 SUPER 12 GB + i7-14700F:
   ```text
   common_moe_cache_fit: same as: -cmoe --moe-cache-mib 4616 --moe-cache-cpu-share 0.90 -lm none -t 20 -tb 20 -ub 8192 -b 8192 --spec-draft-n-ubatch 512
   (2668 MiB compute buffers on GPU; cache keeps +2392 MiB of experts in them during generation)
   ```
   Tổng cộng trong pha sinh token, GPU giữ tới **`4,616 + 2,392 = 7,008 MiB` LRU expert cache** (~`2,197 / 3,840` chuyên gia = **~57% toàn bộ chuyên gia nóng trải đều trên cả 30 tầng**, thay vì cố định 17 tầng GPU / 13 tầng CPU chết cứng!). Nhờ đó tải GPU tăng gấp đôi từ **`39.3% → 77.5%`**, và càng dịch dài (như sang `Ch.84`) tốc độ càng tăng lên **`81.4–84.1 tok/s`**! Đánh đổi duy nhất là RAM peak tăng từ `38.9 GB → 45.3 GB` (hoàn toàn an toàn trên máy `64 GB`).
2. **Tại sao `A1_pcore_pin` (`-t 8 --cpu-mask 0x5555 --cpu-strict 1 --prio 2`) sụt gần 50% tốc độ:**
   Log cho thấy tốc độ dao động mạnh từ `49.4 → 8.4 tok/s` do ghim cứng 8 luồng mức ưu tiên cao tranh chấp với tiến trình điều phối CUDA/Windows trên 8 P-core, đồng thời cắt mất 12 nhân vật lý so với mặc định **`-t 20`** mà `llama.cpp b13689` tự nhận diện tối ưu.
3. **Tại sao `--spec-draft-p-min 0.75` làm giảm tốc độ thực dù tăng mạnh `%` chấp nhận:**
   Mặc định `p-min 0.00` sinh `4,479` token nháp và khớp được **`1,584` token** (`mean len = 2.05`), trong khi `p-min 0.75` cắt nháp quá sớm khiến tổng token khớp giảm còn **`1,293–1,401`**, làm giảm tốc độ thực tế `3.0%–5.5%`. **Giữ nguyên mặc định `--spec-type draft-mtp` (`n-max 3, p-min 0.00`) là nhanh nhất.**

---

## 3. Bảng 2 — Phần B1 & B2a: Kiểm Soát Giải Mã (`20,572` Token CJK `logit_bias` + Sampler) Trên `Ch.5` & `Ch.84`

Chạy trực tiếp trên server thắng cuộc **`A3a_moe_cache_fit`** (không đổi server để loại trừ sai số load):

| Lượt thử | Chương & Chế độ | Payload giải mã | Decode (`tok/s`) | Prompt (`tok/s`) | Wall (`s`) | MTP Accepted (`%`) | CJK Sót | `verify_ok` | Adherence Missing | QA Warn (`pro/curly/punct`) |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | :---: | :---: | :---: |
| `A3a` *(đối chứng)* | `Ch.5` (1 lượt) | `temp=0.2, top_p=0.9`, **không `logit_bias`** | `80.56` | `1,473.8` | `41.86` | `34.98%` | **`4`** (`魑魅魍魉`) | `False` | `1/7` | `0 / 0 / 0` |
| **`B1a_ch5_cjk_logit_bias`** | `Ch.5` (1 lượt) | `temp=0.2, top_p=0.9` + **`logit_bias` (`20,572` token = `-100`)** | **`80.54`** | **`2,551.4`** | **`41.54`** | **`35.10%`** | **`0`** | **`True`** | **`0/7`** | `0 / 0 / 1` |
| **`B1b_ch5_logit_bias_plus_samplers`** | `Ch.5` (1 lượt) | `B1a` + `temp=0.3, top_k=64, top_p=0.95, min_p=0.05, DRY=0.6` | `78.59` | `2,752.8` | `41.76` | `34.61%` | **`0`** | **`True`** | **`0/7`** | **`0 / 0 / 0`** |
| **`B2a_ch84_3chunk_default_swa`** | **`Ch.84` (`9,031` CJK → 3 chunk ghép)** | Giống `B1b` + **`"cache_prompt": true`** | **`71.5 / 81.4 / 84.1`** | **`2,853–3,007`** | **`145.96`** *(vs `191.3s` gốc)* | **`39.3–42.4%`** | **`0`** *(vs `1` gốc)* | **`True`** | **`1/52`** *(<=2 PASS)* | `1 / 0 / 0` |

### Nhận xét thực tế từ Phần B1 & B2a

- **`20,572`-token CJK `logit_bias` có chi phí tốc độ bằng `0%`:** So sánh trực tiếp `A3a` (`80.56 tok/s`, MTP `34.98%`) vs `B1a` (`80.54 tok/s`, MTP `35.10%`) xác nhận việc truyền bảng chặn `20,572` token chữ Hán qua loopback `127.0.0.1` **không làm chậm decode và không giảm tỉ lệ khớp MTP**, đồng thời xóa sạch `100%` lỗi sót chữ Hán trên tất cả 7/7 lượt gọi (cả `Ch.5` lẫn toàn bộ 3 chunk của `Ch.84`) mà không bị lách qua byte-fallback UTF-8!
- **So sánh `B1a` (`temp=0.2`) vs `B1b` (`temp=0.3 + DRY 0.6`):** `B1b` sạch 100% QA (`0/0/0`), nhưng chậm hơn `2.4%` (`78.59` vs `80.54 tok/s`) và ở trích đoạn dòng 5 `Ch.5` xuất hiện lệch âm nhẹ tại `temp=0.3` (`"...ngăn chặn lũ si mị mộng lượng gây họa nhân gian…”` thay vì `"võng lượng"`). Do đó khuyến nghị giữ **`temperature = 0.2` (hoặc `0.25`) + `top_k = 64` + `min_p = 0.05` + CJK `logit_bias`**, và chỉ bật `DRY` nhẹ (`0.4–0.5`) nếu phát sinh lặp cụm từ.
- **Sức mạnh cộng hưởng của `v2.11` Chunking + `--moe-cache-fit` + CJK `logit_bias` trên chương dài `Ch.84`:** So với vòng benchmark `gemma4-long-ch84-85` trước đây (`191.3s`, `58.62 tok/s`, `REJECT` vì sót chữ `渊`), `B2a` hoàn tất toàn bộ `Ch.84` (`9,031` CJK, `37,054` ký tự Việt, tỉ lệ giãn nở `4.10`) chỉ trong **`145.96s` (`-23.7%` thời gian)**, đạt **`84.14 tok/s`** ở Chunk 2, **`0` sót chữ Hán**, `0` lỗi ngoặc kép, `0` lỗi dấu câu kết, `51/52` thuật ngữ glossary khớp (chỉ sót đúng 1 địa danh `青牛背 => Thanh Ngưu Bối` — nằm gọn trong ngưỡng `<= 2` của `v2.11 §6.4` và sẽ được Local Surgical Repair vá sạch).

---

## 4. Bảng 3 — Phần B2a vs B2b: Prefix KV-Cache & Bẫy SWA (`window = 1024`) Qua Các Chunk Của `Ch.84`

| Chế độ SWA | Chunk | `raw_cjk` | `prompt_tokens` | `tokens_cached` | `prompt_n` (tính mới) | `prompt_ms` | Decode (`tok/s`) | VRAM Peak (`MiB`) |
| :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **`B2a`: Mặc định (`--swa-full false`, `-ctxcp 32 -cram 8192`, `--moe-cache-fit`)** | Chunk 0 | `3,007` | `9,395` | **`1,293`** *(từ `Ch.5`!)* | `8,102` | `2,694.8 ms` | `71.48` | `11,639` |
| **`B2a`: Mặc định (`--swa-full false`)** | Chunk 1 | `3,003` | `9,434` | **`6,179` (`65.5%`)** | `3,255` | **`1,140.8 ms`** (`-57.7%`) | **`81.38`** | `11,639` |
| **`B2a`: Mặc định (`--swa-full false`)** | Chunk 2 | `3,021` | `9,509` | **`6,178` (`65.0%`)** | `3,331` | **`1,144.0 ms`** (`-57.5%`) | **`84.14`** | `11,639` |
| **`B2b`: Bật `--swa-full` (`-c 12288`, `--n-cpu-moe 14`)** | Chunk 0 | `3,007` | `9,395` | `0` | `9,395` | `7,141.3 ms` | `45.77` | `11,480` |
| **`B2b`: Bật `--swa-full` (`-c 12288`, `--n-cpu-moe 14`)** | Chunk 1 | `3,003` | `9,413` | `6,179` (`65.6%`) | `3,234` | `2,468.8 ms` | **`45.11`** (`-44.6%`) | `11,480` |

**Kết luận dứt khoát về SWA & Prefix Cache:**
- Cơ chế RAM Context Checkpoints mặc định của `b13689` (`-ctxcp 32 -cram 8192`) hoạt động **hoàn hảo** khi đặt `style_block` (không chứa `chapter_id`) + `Glossary Context` vào `system` message tĩnh: Chunk 1 và Chunk 2 tái sử dụng chính xác **`6,179` token** (bằng hệt `--swa-full`) mà **không tốn 1 MiB VRAM nào**, rút thời gian prefill xuống còn `1.14 giây/chunk`!
- **Tuyệt đối không bật `--swa-full` trên GPU 12 GB** vì nó chiếm hết ngân sách VRAM của `--moe-cache-fit` và làm giảm tốc độ decode gần một nửa (`81.38 → 45.11 tok/s`).

---

## 5. Khuyến Nghị Hành Động Cụ Thể Sau Khi `v2.11` Merge (Bản Nâng Cấp `v2.11.1`)

Khi worktree `feat/v211-hybrid-llama-server` hoàn tất và merge về `main`, đề xuất áp dụng ngay gói nâng cấp gọn **`v2.11.1`** dựa hoàn toàn trên số liệu thực đo này:

1. **Trong `LlamaServerManager` (`§5.2`):**
   - Dùng **`--moe-cache-fit --moe-cache-cpu-share 0.90`** làm chế độ mặc định (thay `--n-cpu-moe 13`; giữ cờ `--llama-n-cpu-moe` làm fallback thủ công cho máy `<48 GB` RAM).
   - **Giữ nguyên** `-t` tự động (không pin `0x5555`), `--load-mode none`, `--swa-full false` mặc định, và `-md <mtp> --spec-type draft-mtp` (không set `--spec-draft-p-min 0.75`).
2. **Trong `LlamaServerRunner.translate_text()` (`§5.3`):**
   - Đọc 1 lần danh sách **`20,572` token ID chứa chữ Hán** từ header GGUF lúc khởi tạo runner và gắn `logit_bias` (`-100.0`) vào mọi lượt gọi `translate_text()` (tắt hoàn toàn trên `extract_glossary_local()` và `repair_lines()` nếu cần đối chiếu chữ Hán).
   - Giữ `system_prompt` **tĩnh 100%** (tách `chapter_id` sang `user`, đưa Glossary chương vào cuối `system`) và bật `"cache_prompt": true` để hưởng trọn `65.5%` prefix cache trên mọi chương chia chunk (`69.3%` số chương của `books/kiem-lai`).
   - Đặt sampler `temperature: 0.2`, `top_k: 64`, `top_p: 0.95`, `min_p: 0.05`.
3. **Định hướng bước tiếp theo sau `v2.11.1`:**
   - Với `80–84 tok/s` (~`41s`/chương ngắn, ~`146s`/chương 9k chữ) và `0` lỗi sót chữ Hán, nút thắt lớn tiếp theo **không còn là tốc độ nữa mà là chất lượng ngữ nghĩa** (`7.75` vs `8.45`, ví dụ sót 1 địa danh nhỏ `Thanh Ngưu Bối`). Vì vậy sau `v2.11.1`, **Pha 3 (LoRA/DPO nhẹ từ kho chương `agy`)** sẽ mang lại giá trị cảm nhận cho người đọc cao hơn trước khi cân nhắc **Pha 2 (REAP `128 → 88/96` experts cho `>120 tok/s`)**.
