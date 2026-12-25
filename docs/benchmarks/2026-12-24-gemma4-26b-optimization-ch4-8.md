# Benchmark Shortlist Local LLM — `books/kiem-lai` (`Ch.4..8`)

- **Run ID:** `gemma4-opt-ch4-8`
- **Nguồn:** `books/kiem-lai` (`Ch.4..8`)
- **Blind Judge:** Đã chấm (`agy_baseline` = `8.45`)

## 1. Bảng tổng hợp Tier 1 & Phán quyết

| Model | Adapter | Status | Attempt-1 Pass | Est. Quota Saved | Avg s/ch | Est. min/100ch | tok/s | CJK Res | Glossary Conflicts | Pronoun Warn | VRAM Peak (MB) | RAM Peak (GB) | Blind Score | Delta vs agy | Verdict |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| `Gemma-4-26B-A4B HauhauCS-QAT-Balanced (llama-server)` | `general_novel` | `completed` | 1/5 (20%) | 20% | 108.1 | 180.2 | 50.1 | 8 | 0 | 0 | 10942 | 37.1 | 6.65 | +1.80 | **REJECT** |
| `Gemma-4-26B-A4B QAT-UD-Q4_K_XL (llama-server)` | `general_novel` | `completed` | 4/5 (80%) | 80% | 84.5 | 140.8 | 61.5 | 5 | 0 | 0 | 11197 | 35.2 | 7.75 | +0.70 | **PASS** |
| `Gemma-4-26B-A4B UD-Q4_K_M (LMS opt: no-mmproj, p=1, mt=12k)` | `general_novel` | `completed` | 5/5 (100%) | 100% | 419.9 | 699.8 | 18.2 | 0 | 0 | 0 | 10847 | 47.5 | 7.40 | +1.05 | **CONDITIONAL** |

## 2. Chi tiết độ dài & thuật ngữ

| Model | Avg Expansion Ratio | Baseline Ratio | Thinking Leaked | Curly Quote Warn | Terminal Punct Warn | New Glossary Terms |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `Gemma-4-26B-A4B HauhauCS-QAT-Balanced (llama-server)` | 4.27 | 4.51 | 0 | 0 | 0 | 0 |
| `Gemma-4-26B-A4B QAT-UD-Q4_K_XL (llama-server)` | 4.27 | 4.51 | 0 | 0 | 0 | 0 |
| `Gemma-4-26B-A4B UD-Q4_K_M (LMS opt: no-mmproj, p=1, mt=12k)` | 4.33 | 4.51 | 0 | 0 | 1 | 0 |

## 3. Điểm Blind Judge chi tiết (5 tiêu chí)

| Ứng viên | Ngữ nghĩa (25%) | Độ mượt (25%) | Tiên hiệp (20%) | Xưng hô (15%) | Ngữ pháp (15%) | Tổng | Nhận xét |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| `agy_baseline` | 9 | 9 | 7 | 8 | 9 | **8.45** | Sát nghĩa và mượt nhất, xử lý rất tốt lỗi gốc ('hai bên'), 'trục quay giếng nước' và thành ngữ 'ống tre đổ đậu'. Điểm trừ nhỏ là sắc thái hơi thuần Việt/dân gian hiện đại ('đàn ông con trai', 'đầu cua tai nheo', 'tiên sinh kể chuyện'). |
| `g4-llama-qat-xl` | 7 | 8 | 8 | 8 | 8 | **7.75** | Văn phong mượt, cân bằng tốt giữa cổ phong và độ tự nhiên. Còn vài lỗi nghĩa nhỏ: 'đã qua hai lần', 'lôi xềnh xệch vào trong phòng' (dù cửa đang khóa), nhầm trục quay giếng thành 'guồng nước'. |
| `g4-lms-opt` | 6 | 7 | 8 | 9 | 8 | **7.40** | Giữ cổ phong và xưng hô tốt (nhất là cách đứa trẻ gọi 'lão'), nhưng dịch máy móc lỗi gốc '两遍' thành 'đã qua hai lần', nhầm '晦气话' thành 'xú uế', bỏ sót thành ngữ '竹筒倒豆子' và lặp nghĩa 'bạo tử... mà chết'. |
| `g4-llama-hauhau-qat` | 6 | 6 | 7 | 8 | 7 | **6.65** | Còn nhiều vết dịch sát/Hán-Việt cứng ('đến qua', 'tinh bì lực tận', 'thất khiếu lưu huyết'), câu dài ngắt phẩy nhiều ở đoạn 3. Dịch sai 'đã qua hai lần', dịch ngược '竹筒倒豆子' thành 'rót đậu vào ống tre', sót từ 'lôi thôi'. |
