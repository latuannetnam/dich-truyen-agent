# Nghiệm Thu Thực Tế Kiến Trúc Hybrid `v2.11.0` (`agy` + `llama-server`)

- **Ngày thực hiện:** 2026-12-25
- **Nhánh code:** `feat/v211-hybrid-llama-server` (commit kiểm chứng cuối: `9420e91`)
- **Môi trường:** Windows 11 · i7-14700F · 64 GB DDR4-3600 · RTX 4070 SUPER 12 GB VRAM · SSD `%USERPROFILE%\.local\llama-server\`
- **Stack local:** `llama-server b13689` (CUDA 12.4) + `gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf` + `mtp-gemma-4-26B-A4B-it.gguf` (`-c 16384 --n-cpu-moe 13 --spec-type draft-mtp --load-mode none --reasoning off`)
- **Shadow workspaces (đã cô lập, không đụng `books/kiem-lai`):**
  - `Ch.84–85`: `18,241` CJK (`9,031` & `9,210`), `6` chunk cân bằng
  - `Ch.1075–1084`: `135,703` CJK (`10,483`–`16,377`/chương, glossary `5,532` mục), `38` chunk cân bằng
- **Model `agy` dùng trong lượt chạy nghiệm thu:** `gemini-4-hydrogen-medium` (trước khi đổi mặc định toàn dự án sang `gemini-helium-medium`).

---

## 1. Kết Quả Lượt Nghiệm Thu Cuối (`9420e91`)

| Tiêu chí | Mục tiêu | `Ch.84–85` (`6` chunks) | `Ch.1075–1084` (`38` chunks) | Gộp (`44` chunks) | Trạng thái |
| :--- | :--- | ---: | ---: | ---: | :--- |
| **QA Hard Errors** | `0` | **`0`** (`passed: True`, `2` warn mới) | **`0`** (`passed: True`, `4` adherence warn, `0` quote warn) | **`0`** | **ĐẠT** |
| **Tốc độ decode local** | — | **`82.95 tok/s`** (`38.10s/chunk`, `22,052` out tok) | **`81.98 tok/s`** (`45.29s/chunk`, `180,556` out tok) | **`~82.1 tok/s`** | **ĐẠT** (nhanh hơn `1.42×` so với `57.7 tok/s` trước khi chuyển SSD/chunking) |
| **Local Surgical Repair** | — | `3/3` (`100%`) | `19/28` (`67.9%`) | **`22/31` (`71.0%`)** | **TỐT** |
| **Tỉ lệ Chunk Escalate lên `agy`** | `<= 20%` | **`1/6` (`16.7%`)** | `12/38` (`31.6%`, `6/10` ch thuần chunked, `4` ch Bước 4 `chapter_escalated`) | **`13/44` (`29.5%`)** | **Cần tinh chỉnh thêm** (`Ch.84–85` đạt, `Ch.1075–1084` chưa đạt `<= 20%`) |
| **Blind Judge (`hybrid` vs `agy_baseline`)** | `gap <= 1.0` | `7.30` vs `9.00` (**`gap +1.70`**) | **`8.78` vs `8.55` (`gap -0.23`, thắng baseline!)** | TB `8.04` vs `8.78` (**`+0.74`**) | **Trung bình đạt** (`Ch.1075–1084` thắng; `Ch.84–85` cục bộ còn lệch nghĩa) |

### 1.1. Chi tiết Blind Judge lượt cuối (5 tiêu chí)

| Lát cắt | Ứng viên | Ngữ nghĩa (25%) | Độ mượt (25%) | Tiên hiệp (20%) | Xưng hô (15%) | Ngữ pháp/Ngoặc (15%) | Tổng | Nhận xét tóm tắt |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| `Ch.84–85` | `agy_baseline` | 9.0 | 9.0 | 9.0 | 9.0 | 9.0 | **9.00** | Bám sát ẩn dụ/câu phức, văn phong cổ trang mượt. |
| `Ch.84–85` | `hybrid_final` | 7.0 | 7.0 | 7.0 | 8.0 | 8.0 | **7.30** | Đã hết lỗi đảo ngoặc (`grammar_typography: 6 → 8`); còn một số lỗi nghĩa câu phức (`dây cước`, `Tống Tập Tân/hoàng đế Đại Ly`) và lặp `'năm năm tuổi'`. |
| `Ch.1075–1084` | `hybrid_final` | 8.5 | 9.0 | 8.5 | 8.5 | 9.5 | **8.78** | Văn phong mượt, chính tả/dấu câu rất sạch (`9.5`); hơi yếu vài chỗ cổ văn `Ch.1078`. |
| `Ch.1075–1084` | `agy_baseline` | 9.0 | 8.0 | 8.0 | 9.0 | 9.0 | **8.55** | Bám sát cổ văn `Ch.1078` tốt, nhưng `Ch.1083` còn Hán-Việt cứng và khẩu ngữ hiện đại. |

---

## 2. Tiến Trình Tối Ưu Trong Quá Trình Nghiệm Thu

| Giai đoạn / Commit | Phát hiện thực chứng | Kết quả trước → sau |
| :--- | :--- | :--- |
| **Pass 1 ban đầu (`aaa442c`)** — `Ch.1075–1077` | Trên glossary `5,532` mục, so khớp substring ngây thơ với từ 2 chữ `is_canonical=False` tạo **11–22 dương tính giả/chương** ngay cả trên bản dịch chuẩn `agy` (`辛苦`, `滑稽`, `美酒`, `瀑布`, `风驰电掣`). | `Ch.1075–1077` escalate **`6/10 (60.0%)` → `3/11 (27.3%)`** sau khi thêm longest-first masking + `jieba.posseg` proper-noun (`nr/ns/nz/nt`) ở `0dda045` + `77ccf58`. |
| **Pass 1 đầy đủ (`77ccf58`)** — `Ch.84–85` & `Ch.1075–1084` | (1) `LlamaServerRunner._format_style_block` thiếu `examples`/`genre_register` từ `style.yaml`; (2) `text_norm` bỏ sót ngoặc kép trộn/đảo; (3) cụm `>= 3` chữ đảo danh từ loại (`huyện Hòe Hoàng`, `cảnh giới Động Phủ`). | `Ch.84–85`: **`6.75 → 7.25 → 7.30`**. `Ch.1075–1084`: escalate **`15/38 (39.5%)` → `12/38 (31.6%)`**; surgical repair **`18/28 (64.3%)` → `19/28 (67.9%)`**; `Ch.1081` quote warning **`1 → 0`**; Blind **`8.57 → 8.78`**. |
| **Sửa ngoặc lồng (`9420e91`)** | Gemma xuất ngoặc kép lồng (`“... “inner” ...”`) bị `normalize_chunk_quotes` làm phẳng thành `”inner“`. | `Ch.84–85` `grammar_typography`: **`6 → 8`**; `Ch.1075–1084` `grammar_typography`: **`9.5`**, **`0` cảnh báo ngoặc kép**. |

---

## 3. Khai Thác Thuật Ngữ & Cách Ly Telemetry

- **Pre-Window Glossary Mining (`--hybrid-glossary-mode agy`, lượt Pass 1):**
  - `Ch.84–85`: `104` candidate → **`8` thuật ngữ mới**, `96` loại vào stop-list, `0` cảnh báo.
  - `Ch.1075–1084`: `695` candidate → **`31` thuật ngữ mới**, `664` loại vào stop-list, `0` cảnh báo.
  - Các lượt sau tái sử dụng stop-list & glossary đã khai thác (`candidates_sent = 0`).
- **Cách ly token `agy` vs local (`ActivityTracer`):**
  - `Ch.84–85`: `agy` `36,816` tokens (`cache_hit_ratio: 0.7468`) | local `22,052` completion tokens.
  - `Ch.1075–1084`: `agy` `1,184,031` tokens (`cache_hit_ratio: 0.7988`) | local `180,556` completion tokens (tỷ lệ `agy` cao do `4` chương `Ch.1077/1078/1081/1083` chạy Bước 4 `chapter_escalated`).

---

## 4. Chi Tiết Từng Chương (`Ch.1075–1084`, Lượt Cuối `9420e91`)

| Chương | CJK | Tuyến xử lý | Chunks | Repaired | Escalated | Adherence Warn |
| ---: | ---: | :--- | ---: | ---: | ---: | ---: |
| `1075` | 14,247 | `chunked` | 4 | 2 | 2 | 0 |
| `1076` | 11,298 | `chunked` | 3 | 2 | 1 | 1 |
| `1077` | 15,927 | `chapter_escalated` | — | — | — | — |
| `1078` | 16,377 | `chapter_escalated` | — | — | — | — |
| `1079` | 12,575 | `chunked` | 4 | 3 | 0 | 1 |
| `1080` | 15,396 | `chunked` | 4 | 2 | 1 | 3 |
| `1081` | 10,483 | `chapter_escalated` | — | — | — | — |
| `1082` | 13,401 | `chunked` | 4 | 2 | 1 | 0 |
| `1083` | 15,161 | `chapter_escalated` | — | — | — | — |
| `1084` | 10,838 | `chunked` | 3 | 1 | 1 | 1 |

---

## 5. Đề Xuất Hạng Mục Tối Ưu Tiếp Theo (`v2.11.1`)

1. **Giảm `chapter_escalated` ở `Ch.1075+` (`4/10` chương):** Kiểm tra trước header `# Chương <id>` của chunk 0 trước khi ghép chương và nới so khớp chính tả `i/y` tiếng Việt trong `validate_staged_glossary_consistency` (đã ghi nhận lỗi retry `'Lý Hi Thánh'` vs `'Lý Hy Thánh'` ở `Ch.1078`).
2. **Nâng chất lượng cục bộ của model `26B` trên câu cổ văn/ẩn dụ dài (`Ch.84–85`):** `Gemma-4-26B-A4B Q4_K_XL` đạt ổn định ~`7.25–7.38` vs `agy` `8.35–9.00` (`gap ~1.0–1.7` trên chương 100% local); khi chuyển sang quy mô toàn truyện dài có thể tăng hiệu quả bằng cách route thêm chương cổ văn mật độ cao hoặc thử nghiệm bản fine-tune Trung-Việt mới hơn trên `llama-server`.
3. **Chuyển mặc định `translation_model` sang `gemini-helium-medium`:** Đã áp dụng theo yêu cầu người dùng sau khi hoàn tất lượt nghiệm thu này.
