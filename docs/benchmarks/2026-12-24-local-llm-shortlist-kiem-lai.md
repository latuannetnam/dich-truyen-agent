# Benchmark Shortlist Local LLM — `books/kiem-lai` (`Ch.4..8`)

- **Run ID:** `kiem-lai-shortlist-01`
- **Nguồn:** `books/kiem-lai` (`Ch.4..8`)
- **Blind Judge:** Đã chấm (`agy_baseline` = `9.15`)

## 1. Bảng tổng hợp Tier 1 & Phán quyết

| Model | Adapter | Status | Attempt-1 Pass | Est. Quota Saved | Avg s/ch | Est. min/100ch | tok/s | CJK Res | Glossary Conflicts | Pronoun Warn | VRAM Peak (MB) | RAM Peak (GB) | Blind Score | Delta vs agy | Verdict |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| `Gemma-4-12B-it` | `general_novel` | `completed` | 0/5 (0%) | 0% | 187.1 | 311.8 | 37.0 | 23 | 0 | 0 | 10861 | 40.3 | 7.55 | +1.60 | **REJECT** |
| `Gemma-4-26B-A4B` | `general_novel` | `completed` | 5/5 (100%) | 100% | 492.3 | 820.5 | 15.0 | 0 | 0 | 0 | 11365 | 48.0 | 8.05 | +1.10 | **CONDITIONAL** |
| `HY-MT1.5-7B` | `hy_mt_terminology` | `completed` | 4/5 (80%) | 80% | 142.6 | 237.6 | 60.5 | 2 | 0 | 4 | 9846 | 38.6 | 3.55 | +5.60 | **REJECT** |
| `Qwen3.5-35B-A3B` | `general_novel` | `completed` | 0/5 (0%) | 0% | 410.9 | 684.9 | 19.9 | 177 | 0 | 0 | 11358 | 49.2 | 4.25 | +4.90 | **REJECT** |
| `Qwen3.5-9B` | `general_novel` | `completed` | 0/5 (0%) | 0% | 130.2 | 216.9 | 57.7 | 363 | 0 | 0 | 10575 | 39.0 | 3.50 | +5.65 | **REJECT** |

## 2. Chi tiết độ dài & thuật ngữ

| Model | Avg Expansion Ratio | Baseline Ratio | Thinking Leaked | Curly Quote Warn | Terminal Punct Warn | New Glossary Terms |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `Gemma-4-12B-it` | 4.25 | 4.51 | 0 | 0 | 0 | 0 |
| `Gemma-4-26B-A4B` | 4.25 | 4.51 | 0 | 0 | 1 | 0 |
| `HY-MT1.5-7B` | 4.29 | 4.51 | 0 | 0 | 0 | N/A (MT-only) |
| `Qwen3.5-35B-A3B` | 2.63 | 4.51 | 0 | 0 | 0 | 0 |
| `Qwen3.5-9B` | 3.30 | 4.51 | 0 | 0 | 0 | 0 |

## 3. Điểm Blind Judge chi tiết (5 tiêu chí)

| Ứng viên | Ngữ nghĩa (25%) | Độ mượt (25%) | Tiên hiệp (20%) | Xưng hô (15%) | Ngữ pháp (15%) | Tổng | Nhận xét |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| `agy_baseline` | 9 | 9 | 9 | 9 | 10 | **9.15** | Xuất sắc nhất: dịch trọn vẹn không sót đoạn nào, xử lý chuẩn các thành ngữ và ngữ cảnh ('hai bên', 'đầu cua tai nheo', 'ống tre đổ đậu'), văn phong cổ phong tự nhiên, xưng hô nhất quán và trình bày chuẩn mực. |
| `gemma-4-26b-a4b` | 7 | 8 | 8 | 9 | 9 | **8.05** | Văn phong mượt mà, giữ tốt sắc thái cổ phong và xưng hô tự nhiên; trừ điểm do dịch ngược nghĩa ở trích đoạn 1 ('chưa thể chạm tới'), dịch sát lỗi gốc 'đã qua hai lần' và bỏ sót đoạn cuối trích đoạn 3. |
| `gemma-4-12b-it` | 7 | 8 | 7 | 8 | 8 | **7.55** | Hành văn mượt, xưng hô nhất quán, sạch lỗi chữ Hán; tuy nhiên bỏ sót đoạn cuối trích đoạn 3, dịch '一尺' thành đơn vị hiện đại 'mét', dính cụm lỗi 'bạo tị tại sàng' và bịa 'hai lần tô vẽ'. |
| `qwen3.5-35b-a3b` | 3 | 4 | 5 | 7 | 3 | **4.25** | Lọt nhiều chữ Hán (院, 压低, 僻, 窍, 小镇, 疲力), bỏ sót khối lượng lớn nội dung ở cả 3 trích đoạn và lệch đoạn mở đầu trích đoạn 2, diễn đạt nặng mùi convert (hủn hoản, bạo tuyệt). |
| `hy-mt1.5-7b` | 5 | 4 | 2 | 2 | 4 | **3.55** | Lọt thẻ mẫu '<Tiêu đề tiếng Hán-Việt>', dịch máy cứng nhắc, lọt dày đặc đại từ và từ vựng hiện đại (bạn-tôi, cậu, anh ta, bồn cầu, Kiếm đến: Chim vàng), sai nhiều chi tiết ở trích đoạn 1 và 2. |
| `qwen3.5-9b` | 3 | 3 | 4 | 6 | 2 | **3.50** | Lọt nhiều chữ Hán chưa dịch (邋遢, 咧嘴, 参差不齐, 嘿嘿, 棍, 赖账, 抬着, 條不紊), dịch sai nghĩa nghiêm trọng (tay chân thiếu thốn, vị dị thư, đến lượt ông xem) và bỏ sót 3 đoạn cuối trích đoạn 3. |
