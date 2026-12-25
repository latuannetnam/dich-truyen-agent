# Benchmark Shortlist Local LLM — `books/kiem-lai` (`Ch.84..85`)

- **Run ID:** `gemma4-long-ch84-85`
- **Nguồn:** `books/kiem-lai` (`Ch.84..85`)
- **Blind Judge:** Đã chấm (`agy_baseline` = `8.35`)

## 1. Bảng tổng hợp Tier 1 & Phán quyết

| Model | Adapter | Status | Attempt-1 Pass | Est. Quota Saved | Avg s/ch | Est. min/100ch | tok/s | CJK Res | Glossary Conflicts | Pronoun Warn | VRAM Peak (MB) | RAM Peak (GB) | Blind Score | Delta vs agy | Verdict |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| `Gemma-4-26B-A4B QAT-UD-Q4_K_XL (llama-server 32k)` | `general_novel` | `completed` | 0/2 (0%) | 0% | 198.7 | 331.2 | 57.7 | 4 | 0 | 0 | 10162 | 34.7 | 7.38 | +0.97 | **REJECT** |

## 2. Chi tiết độ dài & thuật ngữ

| Model | Avg Expansion Ratio | Baseline Ratio | Thinking Leaked | Curly Quote Warn | Terminal Punct Warn | New Glossary Terms |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `Gemma-4-26B-A4B QAT-UD-Q4_K_XL (llama-server 32k)` | 4.10 | 4.28 | 0 | 0 | 0 | 0 |

## 3. Điểm Blind Judge chi tiết (5 tiêu chí)

| Ứng viên | Ngữ nghĩa (25%) | Độ mượt (25%) | Tiên hiệp (20%) | Xưng hô (15%) | Ngữ pháp (15%) | Tổng | Nhận xét |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| `agy_baseline` | 8.5 | 8.0 | 8.0 | 8.5 | 9.0 | **8.35** | Bám sát nguyên tác, sạch lỗi chính tả/dấu câu và không sót chữ Hán; diễn đạt đoạn tả cảnh và đối thoại tự nhiên, giàu cảm xúc. Điểm trừ nhỏ là vài chỗ dịch cứng theo Hán-Việt ('cẩn thận kinh doanh', 'tâng bốc giết', 'nỡ mặt dày') và dùng từ hơi hiện đại ('ná cao su', 'cô bé'). |
| `g4-llama-qat-xl` | 7.0 | 7.5 | 7.5 | 8.5 | 6.5 | **7.38** | Văn phong trôi chảy và giữ được xưng hô cổ phong, nhưng có nhiều lỗi nghĩa đáng chú ý (dịch nhầm 'Thanh Ngưu Bối' thành 'Ngõ Kỵ Long', sót 'dây câu', sót chủ ngữ 'hoàng đế Đại Ly', dịch 'tấm tắc' thành 'tạch tạch') cùng lỗi kỹ thuật rõ rệt (sót chữ Hán '渊', đảo dấu ngoặc kép '”dưới đèn tối thui“', lặp từ 'năm năm tuổi', viết tắt 'v. v.'). |
