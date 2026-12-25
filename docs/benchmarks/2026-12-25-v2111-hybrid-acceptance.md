# Nghiệm Thu Thực Tế & Đối Chứng A/B Kiến Trúc Hybrid `v2.11.1` vs `v2.11.0`

- **Ngày thực hiện:** 2026-12-25
- **Nhánh code:** `feat/v2111-hybrid-phase1` (commit code: `25dd627`, version `2.11.1`)
- **Môi trường:** Windows 11 · Intel Core i7-14700F · `63.82 GiB` DDR4-3600 · RTX 4070 SUPER `12 GB` GDDR6X · SSD `%USERPROFILE%\.local\llama-server\`
- **Stack local (`v2.11.1` auto-config):** `llama-server b13689` + `gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf` + `mtp-gemma-4-26B-A4B-it.gguf` · **`--moe-cache-fit --moe-cache-cpu-share 0.90`** (`4,616 + 2,392 = 7,008 MiB` GPU expert cache, `-t 20 -tb 20 -ub 8192 -b 8192`) · **`20,572`-token CJK `logit_bias`** (`242.3 ms` load) · static chapter `system_prompt` (`<= 18,000` chars) · `temperature=0.2, top_p=0.95, top_k=64, min_p=0.05` · `cache_prompt=true`
- **Model `agy` mặc định:** `gemini-helium-medium`
- **Shadow workspaces cô lập (không chạm `books/kiem-lai`):**
  - `Ch.84–85`: `18,241` CJK (`9,031` & `9,210`), `6` chunk cân bằng, glossary snapshot `chapter-0050.yaml` (`147` mục)
  - `Ch.1075–1084`: `135,703` CJK (`10,483`–`16,377`/chương), `38` chunk cân bằng, glossary snapshot `chapter-1050.yaml` (`5,261` mục)

---

## 1. Bảng Đối Chứng A/B (`v2.11.0` vs `v2.11.1`)

| Chỉ số | `v2.11.0` (`9420e91`) `Ch.84–85` | `v2.11.1` `Ch.84–85` | `v2.11.0` (`9420e91`) `Ch.1075–1084` | `v2.11.1` `Ch.1075–1084` | Đánh giá mục tiêu |
| :--- | ---: | ---: | ---: | ---: | :--- |
| **QA Hard Errors** | `0` | **`0`** (`0` warn trên Ch.84–85) | `0` | **`0`** (`8` warn trên Ch.1075–1084) | **ĐẠT** |
| **Decode `tok/s` (`local_avg_decode_tok_per_s`)** | `82.95` | **`102.62`** *(gồm repair 162 tok/s)* | `81.98` | **`92.12`** | **ĐẠT** |
| **Decode `tok/s` (riêng chunk `>=500` tok)** | — | **`84.37`** *(đỉnh `91.72`)* | — | **`73.92`** *(prompt `9.4k–13.2k`)* | Tốt dưới tải desktop WDDM |
| **`cjk_logit_bias_tokens`** | `0` | **`20,572`** (`0` CJK sót) | `0` | **`20,572`** (`0` CJK sót) | **ĐẠT** |
| **`local_prompt_cache_hit_ratio`** | Chưa đo | **`31.26%`** *(continuation: **`51.09%`**)* | Chưa đo | **`4.25%`** *(fallback `user` >18k)* | Đạt ở chương vừa; giảm ở glossary `>5k` mục |
| **Local Surgical Repair** | `3/3` (`100%`) | **`2/2` (`100%`)** | `19/28` (`67.9%`) | **`15/23` (`65.2%`)** | Ổn định |
| **`chunk_escalated` (`escalated_to_agy`)** | `1/6` (`16.7%`) | **`0/6` (`0.0%`)** | `12/38` (`31.6%`) | **`11/38` (`28.9%`)** | Giảm (`13/44` `29.5%` → `11/44` `25.0%`) |
| **`chapter_escalated` (Bước 4)** | `0/2` | **`0/2`** | `4/10` (`40%`) | **`1/10` (`10%`)** *(chỉ `Ch.1081`)* | **ĐẠT XUẤT SẮC** (`-75%`) |
| **Token `agy` — Dịch/Escalate** | `36,816` *(1/6 chunk esc, 0 mining)* | **`0`** (`87,091` chỉ mining) | `1,184,031` *(tổng)* | **`569,980`** *(**`-51.9%`** vs tổng cũ)* | **ĐẠT** (gồm mining lượt đầu: `913,027`, `-22.9%`) |
| **Blind Judge (`hybrid` vs `agy_baseline`)** | `7.30` vs `9.00` (`gap -1.70`) | **`6.58` vs `8.79`** (`gap -2.21`) | `8.78` vs `8.55` (`gap +0.23`) | **`6.07` vs `9.00`** (`gap -2.93`) | **CẢNH BÁO CHẤT LƯỢNG** *(xem §3)* |

*(Ghi chú: `Ch.1075–1084` có `8` cảnh báo QA cấp chương = `7` cảnh báo adherence gộp `18` thuật ngữ thiếu + `1` cảnh báo ngoặc đơn `‘/’` ở `Ch.1079`. Về token `agy`: `glossary_mining` lượt đầu `343,047` token cho `712` candidate → `71` thuật ngữ mới, `641` loại vào stop-list; `chunk_escalation` `463,159` token; `chapter_translation` riêng `Ch.1081` `106,821` token. Trên `Ch.84–85`: `glossary_mining` `87,091` token cho `115` candidate → `19` thuật ngữ mới, `96` loại.)*

---

## 2. Chi Tiết Blind Judge (Ẩn Danh, Đảo Nhãn `A/B` Giữa Hai Lát Cắt)

| Lát cắt | Ứng viên | Ngữ nghĩa (25%) | Độ mượt (25%) | Tiên hiệp (20%) | Xưng hô (15%) | Ngữ pháp / Ngoặc (15%) | Tổng |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `Ch.84–85` *(2 ch, 100% local)* | `agy_baseline` *(B)* | 8.80 | 8.60 | 8.70 | 8.80 | 9.20 | **8.79** |
| `Ch.84–85` *(2 ch, 100% local)* | `v2.11.1 hybrid` *(A)* | 6.00 | 6.80 | 7.00 | 6.50 | 6.70 | **6.58** |
| `Ch.1075–1084` *(6 ch mẫu, đọc trọn)* | `agy_baseline` *(A)* | 9.00 | 9.00 | 9.00 | 8.60 | 9.40 | **9.00** |
| `Ch.1075–1084` *(6 ch mẫu, đọc trọn)* | `v2.11.1 hybrid` *(B)* | 5.80 | 6.20 | 6.50 | 5.50 | 6.30 | **6.07** |

*(Mẫu chấm `Ch.1075–1084` gồm đúng 3 chương trước đây bị `chapter_escalated` là `Ch.1077, 1078, 1083` cùng `Ch.1075, 1080, 1084`.)*

### Chi tiết từng chương `Ch.1075–1084` (`v2.11.1`)

| Chương | CJK | Tuyến xử lý (`v2.11.0` → `v2.11.1`) | Chunks | Repaired | Escalated | Adherence Warn |
| ---: | ---: | :--- | ---: | ---: | ---: | ---: |
| `1075` | 14,247 | `chunked` → `chunked` | 4 | 2 | 2 | 4 |
| `1076` | 11,298 | `chunked` → `chunked` | 3 | 1 | 1 | 4 |
| `1077` | 15,927 | `chapter_escalated` → **`chunked`** | 4 | 2 | 1 | 1 |
| `1078` | 16,377 | `chapter_escalated` → **`chunked`** | 5 | 2 | 0 | 4 |
| `1079` | 12,575 | `chunked` → `chunked` | 4 | 2 | 0 | 2 |
| `1080` | 15,396 | `chunked` → `chunked` | 4 | 1 | 2 | 0 |
| `1081` | 10,483 | `chapter_escalated` → `chapter_escalated` | *(3)* | — | *(2)* | — |
| `1082` | 13,401 | `chunked` → `chunked` | 4 | 1 | 2 | 0 |
| `1083` | 15,161 | `chapter_escalated` → **`chunked`** | 4 | 3 | 1 | 2 |
| `1084` | 10,838 | `chunked` → `chunked` | 3 | 1 | 0 | 1 |

*(Số `3` chunk / `2` chunk escalated trong ngoặc của `Ch.1081` là phần chạy trước khi fallback sang Bước 4, đối khớp tổng `38` chunk / `11` escalated ở §1.)*

---

## 3. Phân Tích Chẩn Đoán & Ý Nghĩa Quyết Định Cho Bước 3.0 (Fine-Tuning LoRA/DPO)

### 3.1. Tại sao điểm Blind Judge `v2.11.1` giảm mạnh dù kỹ thuật hạ tầng thắng lớn?
- Ở `v2.11.0`, **`4/10` chương (`Ch.1077, 1078, 1081, 1083`) và `1/6` chunk `Ch.84–85` được `agy` dịch thay**, che đi chất lượng thực sự của `Gemma-4-26B-A4B Q4_K_XL` thuần local. *(Lưu ý biến nhiễu: `v2.11.0` dùng `gemini-4-hydrogen-medium` cho `agy`, còn `v2.11.1` dùng `gemini-helium-medium`; dù vậy riêng `Ch.84–85` ở `v2.11.1` là 100% local `0` token dịch `agy`.)*
- Khi `v2.11.1` loại bỏ hoàn toàn các lỗi hạ tầng (CJK sót = `0`, ngoặc kép cong cân bằng `100%`, header & `i/y` chuẩn hóa, `chapter_escalated` giảm `4/10 → 1/10`), **nó phơi bày đúng khoảng cách chất lượng thực của model `26B` chưa fine-tune**:
  - `Ch.84–85` (100% local, `0/6` escalate): **`6.58` vs `8.79` (`gap -2.21`)** — sai tên riêng (`Thôi Trác`, `Lý Châu`, `Tề tiên sinh`), đảo chủ–tân, bỏ sót chi tiết nhỏ, trôi vai xưng hô (`muội → ngươi`, gọi bé gái là `nàng` 31 lần), rơi dấu phân cảnh `————`.
  - `Ch.1075–1084` (90% local, `1/10` `chapter_escalated`): **`6.07` vs `9.00` (`gap -2.93`)** — sai nghĩa cổ văn/điển cố, mất câu/đoạn, sai tên (`Ngụy Bấn` ×17, `Vương Tể`), **sai giới tính xưng hô** (`Chung Thiến` → `nàng`, `Khương Thượng Chân` → `bà`, `Tạ Cẩu` → `gã`), văn phong convert/lẫn từ hiện đại (`cán bộ triều đình`, `ngoài vòng pháp luật`), và **rò rỉ 1 token Hangul (`숙`) + 1 mảnh tiếng Anh (`el`)** do `logit_bias` mới chỉ chặn chữ Hán.

### 3.2. Hai điểm tinh chỉnh kỹ thuật nhỏ phát hiện từ dữ liệu thực
1. **Nguyên nhân duy nhất khiến `Ch.1081` còn bị `chapter_escalated`:** `prompt_tokens` trên các chunk `Ch.1081` đạt **`12,238–13,167`** trong cửa sổ `-c 16384`, khiến bộ kẹp `max_tokens` hạ đầu ra xuống **`2,048` token** và làm cụt các chunk `3.5k` CJK. Với sách glossary `> 5,000` mục, nên giảm `hybrid_chunk_target_cjk` (hoặc giảm ngưỡng `STATIC_SYSTEM_GLOSSARY_MAX_CHARS` / nâng `-c` lên `20480` nếu còn VRAM).
2. **Mở rộng `logit_bias` ngoài chữ Hán:** Rò rỉ Hangul `숙` ở `Ch.1077` gợi ý có thể mở rộng bộ lọc `gguf_vocab.py` để chặn luôn khối **Hangul (`\uAC00-\uD7AF`, `\u1100-\u11FF`, `\u3130-\u318F`)** và **Kana (`\u3040-\u30FF`)** với chi phí tốc độ gần như `0%`.

### 3.3. Kết luận cho việc đánh giá Bước 3.0 (Fine-Tuning LoRA/DPO)
- **Tầng hạ tầng (`v2.11.1`) đã sẵn sàng và đạt độ chín rất cao:** tốc độ bền vững, `0` lỗi CJK, `0` lỗi ngoặc kép, giảm **`51.9%`** token `agy` dịch thuật (`-75%` `chapter_escalated`).
- **Tầng chất lượng model local (`6.07–6.58` vs `8.79–9.00`) đang có khoảng cách thực sự lớn (`2.2–2.9` điểm)** — đặc biệt về **hiểu cổ văn, giới tính/xưng hô nhân vật, và độ mượt văn học**. Điều này cho thấy:
  - Dữ liệu `rejected` sinh từ `v2.11.1` giờ đây **cực kỳ sạch** (`0` chữ Hán sót) nên rất lý tưởng làm đầu vào DPO.
  - Tuy nhiên **trước khi chạy job Vertex AI `A100 40GB` Spot**, cần thực hiện nghiêm túc **Bước 3.0** (`--lora` local smoke-test + kiểm chứng cây module Gemma 4 + đánh giá xem **QLoRA `r=16` chỉ trên Attention + Shared Dense FFN** có đủ khả năng kéo chất lượng từ `~6.3` lên `>= 8.0` hay cần kết hợp định tuyến chọn lọc `agy` cho chương cổ văn dày đặc).
