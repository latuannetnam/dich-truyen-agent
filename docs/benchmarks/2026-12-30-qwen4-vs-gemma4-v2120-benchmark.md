# Đánh giá đối chứng Qwen4-35B-A3B vs Gemma-4-26B-A4B QAT trên `v2.12.0` (`easy-v1`)

**Ngày đo thật:** `2026-12-30`
**Nhánh thử nghiệm:** `feat/qwen4-experiment` (commits `7343db5`, `892bab6`, `9c4da28`)
**Baseline đối chứng:** `books/long-tang-clean-60` (Gemma-4-26B-A4B-it QAT, `v2.12.0`, `c1bb003`)
**Kết luận:** **DỪNG trước Gate 2** theo đúng ngưỡng Go/No-Go — **giữ nguyên `Gemma-4-26B-A4B-it QAT` làm model local chuẩn** cho `v2.12+`. Trên 5 chương chấm mù thuần local (`4, 6, 10, 15, 18`), Qwen4 đạt **`7,08/10`** so với Gemma 4 **`8,11/10`** (**`-1,03` điểm**, riêng văn phong `Prose` kém **`-1,56` điểm**), và tốc độ decode chậm hơn **`1,56x`** (`68,44` vs `107,09 tok/s`).

---

## 1. Bối cảnh & Thiết kế đối chứng công bằng

| Hạng mục | Gemma-4-26B-A4B QAT (Baseline) | Qwen4-35B-A3B UD-Q4_K_XL (Thử nghiệm) |
|---|---|---|
| Phần cứng | `RTX 4070 SUPER 12 GB VRAM` + `64 GB RAM` | `RTX 4070 SUPER 12 GB VRAM` + `64 GB RAM` |
| Backend | `llama-server v1.2.0-dev (build 13689)` | `llama-server v1.2.0-dev (build 13689)` |
| Kiến trúc GGUF | `gemma4` (`26B` / `4B` active) | `qwen4exp` (`35B` / `3B` active + `20B` Engram + built-in MTP) |
| Dung lượng tệp | `13,27 GiB` + `0,23 GiB` MTP rời | `23,37 GiB` (shard 1) + `10,73 GiB` Engram `IQ4_NL` (shard 2) = `34,10 GiB` |
| Tokenizer | `gemma4` (SentencePiece) | `gpt2` (byte-level BPE) |
| Cờ runtime chính | `-ngl 99 --load-mode none --moe-cache-fit -md mtp-... --spec-type draft-mtp` | `--lazy-mode on --no-reasoning-preserve --moe-cache-fit --moe-cache-cpu-share 0.90 --spec-type draft-mtp --spec-draft-n-max 2` |
| Sampling | `EASY_SAMPLING` (`temp=0.2, top_p=0.95, top_k=64, min_p=0.05`) | `EASY_SAMPLING` (giữ nguyên, không bật `presence_penalty=1.5`) |

- **Thiết kế Gate 1 cô lập biến số (`.tmp-bench/long-tang-qwen4-20`):**
  - Sao chép read-only 20 chương raw đầu tiên của ***Long Tạng* (*龙藏*)** (`style: tien_hiep`, giữ nguyên bất biến `books/long-tang-clean-60`).
  - Kế thừa đúng **3 chương seed `1..3` và 23 thuật ngữ seed** sau chương 3 để triệt tiêu nhiễu từ cloud seed.
  - Chạy luồng `easy-v1` đầy đủ (`--engine hybrid --hybrid-quality-profile easy --hybrid-qa-mode selective --qa-repair auto --llama-mtp-model builtin -y`) cho 17 chương `4..20` (`41.951` ký tự raw) + `final_qa`.
- **SHA-256 tệp model Qwen4 đã kiểm chứng** tại `%USERPROFILE%\.local\llama-server\models\Qwen4-35B-A3B-UD-Q4_K_XL\`:
  - Shard 1 (`25.096.552.544` bytes): `a890a0e126b81d9718d67d35f848c6e92d63d25e34984d4d2d663cedb40fd9ce`
  - Shard 2 (`11.520.258.240` bytes): `419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4`

---

## 2. Phát hiện kỹ thuật từ Gate 0 & các bản vá hạ tầng

Trong quá trình chạy Gate 0 smoke test với `Qwen4-35B-A3B`, hai lỗi tương thích quan trọng đã được phát hiện và khắc phục triệt để trước khi vào Gate 1:

1. **Giải mã GPT-2 byte-level BPE cho `cjk_logit_bias` (`9c4da28`):**
   - Lần chạy đầu trả `CJK_BIAS_TOKENS=0` và làm rò `少年` ngay trên câu thử nghiệm ngắn vì tokenizer `gpt2` của Qwen4 lưu byte UTF-8 qua bảng ánh xạ Latin (`bytes_to_unicode()`).
   - **Giải pháp:** Giải mã ngược bảng GPT-2 trong `gguf_vocab.py` (bỏ qua token đơn byte `< 2` bytes để không chặn nhầm dấu/ký tự UTF-8), nâng số token bị chặn từ **`0 → 65.695`**. Kết quả: **`0` chữ Hán rò rỉ trên toàn bộ 17 chương Gate 1**.
2. **Gỡ xung đột `-ngl 99 / -ot` với `--moe-cache-fit` trên `12 GB VRAM` (`9c4da28`):**
   - Truyền đồng thời `-ngl 99 --load-mode mmap -ot per_layer_token_embd=CPU` cùng `--moe-cache-fit` khiến `common_moe_cache_fit` báo `the devices have no room for a MoE cache` và hủy tự động cân chỉnh, đẩy một phần trọng số sang shared memory và tụt tốc độ decode xuống **`5,92 tok/s`**.
   - Ngoài ra, `--chat-template-kwargs '{"enable_thinking":false}'` đã deprecated trên `llama-server v1.2.0-dev` (thay bằng `--reasoning off --reasoning-budget 0 --no-reasoning-preserve`).
   - **Giải pháp:** Khi `has_ple_engram=True` và dùng chế độ auto `--moe-cache-fit` (`>= 48 GiB` RAM), bỏ `-ngl 99`, `--load-mode`, `-ot` và chỉ truyền `--lazy-mode on --no-reasoning-preserve --moe-cache-fit --moe-cache-cpu-share 0.90`. `llama-server` tự chọn `-cmoe --moe-cache-mib 4749 -lm dio -ub 8192 -b 8192 --spec-draft-n-ubatch 512`, nâng tốc độ decode Gate 0 từ **`5,92 → 59,10 tok/s` (`10x`)** và đạt trung bình **`68,44 tok/s`** trong Gate 1 (`VRAM: 11.312 MiB used / 686 MiB free`).

---

## 3. Đối chiếu định lượng Gate 1 (`Ch. 4..20`, `41.951` ký tự raw)

| Chỉ số | Gemma-4-26B-A4B QAT (`clean-60`) | Qwen4-35B-A3B (`long-tang-qwen4-20`) |
|---|---|---|
| Trạng thái chạy | Dừng sạch tại `qa_approval` | Dừng sạch tại `qa_approval` (`17m 27s`, `NO_LLAMA_SERVER`) |
| Crash / lỗi kết nối | `0` | `0` |
| Phân luồng `ch. 4..20` | `16` single-shot, `1` escalated (`ch. 17`) | **`17/17` single-shot, `0` escalated (`0,0%`)** |
| Local surgical repair | `11/13` (`84,6%`, toàn bộ 60 ch) · ch `4, 8` trong lát cắt | `4/5` (`80,0%`) · ch `4, 11, 14, 16` |
| Cảnh báo glossary adherence | `9` (toàn bộ 60 ch; `6/9` do bug cũ đã vá ở `c1bb003`) | **`0`** |
| Local glossary mining | `6` cửa sổ: `109` chấp nhận / `389` loại (toàn bộ 60 ch) | **`2` cửa sổ: `93` chấp nhận / `144` loại (`total=116`, `warnings=0`)** |
| Tốc độ decode trung bình | **`107,09 tok/s`** (`23,08s/ch`, toàn bộ 60 ch) | `68,44 tok/s` (`31,09s/ch`, `+34,7%` thời gian/chương) |
| MTP draft acceptance | *(external MTP file rời)* | **`56,8%` (`23.770 / 41.858`)** |
| `local_prompt_cache_hit_ratio` | **`21,95%`** | `0,57%` |
| `cjk_logit_bias_tokens` | `28.815` (SentencePiece) | `65.695` (GPT-2 BPE decoded) |
| `final_qa` revisions (`4..20`) | `16/17` chương được rà/vá | `16/17` chương (`9` batch + `1` pronoun follow-up) |
| Token Cloud (`final_qa` Gate 1) | *(tính chung 60 ch: `1,14M` no-cache)* | `427.101` (`386.902` in / `40.199` out, `cache_hit: 7,11%`) |
| `qa-report.yaml` | `error_count: 0`, `0` `modern_pronoun` | `error_count: 0`, **`1` `modern_pronoun` (`ch. 4`, `'ông ta'` x2)** |
| Tỷ lệ độ dài Việt / Trung (`4..20`) | `3,72x – 4,10x` (`avg 3,82x`) | `3,53x – 3,78x` (`avg 3,65x`) |

---

## 4. Kết quả chấm mù văn học 5 chương thuần local (`Ch. 4, 6, 10, 15, 18`)

Các chương được chấm mù bởi subagent độc lập (xáo trộn `Draft_A` / `Draft_B` theo từng chương, thang điểm `0–10` theo 4 tiêu chí `Fidelity`, `Prose`, `Register`, `Consistency`). Tất cả 5 chương đều được cả hai model dịch trực tiếp bằng **single-shot local**:

| Chương | Model | Fidelity | Prose | Register | Consistency | Trung bình |
|---|---|---:|---:|---:|---:|---:|
| Ch. 4 | **Gemma 4** | 8,6 | 8,7 | 8,8 | 8,7 | **8,70** |
| Ch. 4 | Qwen4 | 6,8 | 5,9 | 6,0 | 7,5 | 6,55 |
| Ch. 6 | **Gemma 4** | 8,2 | 8,0 | 7,5 | 8,1 | **7,95** |
| Ch. 6 | Qwen4 | 7,0 | 5,8 | 6,8 | 5,6 | 6,30 |
| Ch. 10 | **Gemma 4** | 8,2 | 8,1 | 8,0 | 7,9 | **8,05** |
| Ch. 10 | Qwen4 | 7,9 | 7,3 | 8,2 | 8,6 | 8,00 |
| Ch. 15 | Gemma 4 | 7,0 | 6,9 | 7,1 | 7,4 | 7,10 |
| Ch. 15 | **Qwen4** | 8,4 | 8,0 | 8,2 | 8,6 | **8,30** |
| Ch. 18 | **Gemma 4** | 8,6 | 8,7 | 8,7 | 8,9 | **8,72** |
| Ch. 18 | Qwen4 | 5,8 | 5,6 | 6,8 | 6,9 | 6,28 |
| **TB 3 ch Gate 1 (`4, 10, 18`)** | **Gemma 4** | **8,47** | **8,50** | **8,50** | **8,50** | **8,49** |
| **TB 3 ch Gate 1 (`4, 10, 18`)** | Qwen4 | 6,83 | 6,27 | 7,00 | 7,67 | 6,94 (`-1,55`) |
| **TB 5 ch (`4, 6, 10, 15, 18`)** | **Gemma 4** | **8,12** | **8,08** | **8,02** | **8,20** | **8,11** |
| **TB 5 ch (`4, 6, 10, 15, 18`)** | Qwen4 | 7,18 | 6,52 | 7,20 | 7,44 | 7,08 (`-1,03`) |

### Phân tích lỗi ngôn ngữ & nguyên nhân kiến trúc

- **Điểm yếu cốt lõi của Qwen4-35B-A3B (`Prose: 6,52` vs `8,08`):**
  - **Văn convert cứng & lặp từ Hán-Việt:** `bất quá` xuất hiện `9` lần trong 3 chương (`4, 10, 18`) so với `0` ở Gemma 4; bám mặt chữ thô như `"tương đối liệt trận"` (`相对列阵`), `"nhanh như chạy ngựa"`, lặp `"nữ hài"`.
  - **Đọc nhầm mặt chữ Hán / tên riêng & thành ngữ:** `"Bảo Nghệ"` thay vì `Bảo Vân` (`宝芸` — không có trong glossary Qwen4), `"Hương Dã Danh Mạn"` (`名骂`), `"gà trống chó trộm"`, `"giờ Ngọ"` cho `下午`, `"Ta ném lôi lão mẫu…"`; riêng Ch. 6 phát sinh lỗi chính tả/nhầm chữ dày (`xá xá` cho `寮舍`, `Tháng Đế`, `Án gia` vs `Yến Gia`, `Băng Lý`, `gập gẫy`).
  - **Lọt đại từ hiện đại & lệch vai vế:** `ch. 4` lọt `"ông ta"` x2; Vệ Uyên xưng `"đệ"`/`"ta"` với sư phụ thay vì `"con"`/`"đệ tử"`.
- **Điểm sáng của Qwen4 & điểm yếu của Gemma 4:**
  - Cả hai đều đạt **`0` chữ Hán rò rỉ** và ngoặc kép cong chuẩn (chứng tỏ bộ lọc GPT-2 BPE `logit_bias` hoạt động chính xác).
  - Qwen4 có biên độ dao động cao theo chương: vượt trội Gemma 4 rõ rệt ở **Ch. 15 (`8,30` vs `7,10`)** nhờ giữ thuật ngữ võ học sạch hơn và tránh lỗi `bất quá` (2×) / từ hiện đại (`suất tuyển dụng`, `khai mạc`) / `cẩm y` (`劲装`) mà Gemma 4 mắc phải ở chương đó.
- **Lý giải nguyên nhân kiến trúc & huấn luyện:**
  - `Gemma-4-26B-A4B-it QAT` (`4B` active params, huấn luyện QAT đa ngôn ngữ mạnh văn xuôi) vừa cho chất lượng tiếng Việt tự nhiên hơn, vừa tái sử dụng KV prefix cache tốt hơn (**`21,95%` vs `0,57%`**) và chạy nhanh hơn **`1,56x`** trên `12 GB VRAM`.
  - `Qwen4-35B-A3B` (`3B` active params, tối ưu cho agentic coding & reasoning dài) lại có bảng Engram `10,73 GiB` và kiến trúc lai `3:1` Gated DeltaNet làm giảm mạnh hiệu suất prefix cache hit trong luồng dịch tuần tự (`0,57%`), đồng thời ở chế độ non-thinking + `EASY_SAMPLING` (`temp=0.2`) chất lượng văn học tiếng Việt không ổn định bằng Gemma 4.

---

## 5. Quyết định & Khuyến nghị

1. **Dừng trước Gate 2 (tiết kiệm ~50 phút GPU và quota cloud):** Gate 1 không đạt 3 ngưỡng Go/No-Go đã chốt (điểm mù `6,94 < 7,5`, kém Gemma 4 `-1,55 > -1,0`, và còn `1` cảnh báo `modern_pronoun` ở ch. 4).
2. **Giữ nguyên `Gemma-4-26B-A4B-it QAT` làm model local chuẩn** cho `v2.12+` và các lượt đánh giá `v2.13` sắp tới.
3. **Giá trị hạ tầng tái sử dụng từ nhánh `feat/qwen4-experiment`:** Hai commit `892bab6` và `9c4da28` hoàn toàn tương thích ngược với Gemma 4 (`0` thay đổi lệnh khởi chạy Gemma 4), bổ sung:
   - Đọc đặc tính header GGUF (`GgufModelCapabilities`, `inspect_gguf_capabilities`, kiểm tra đủ shard split GGUF, chặn ghép nhầm MTP khác kiến trúc).
   - Hỗ trợ `--llama-mtp-model builtin` (ghi đè `.env` sạch sẽ).
   - Giải mã GPT-2 byte-level BPE cho `cjk_logit_bias` và auto-unblock `--moe-cache-fit` cho các model có PLE/Engram trong tương lai.
   - *(Khuyến nghị cân nhắc: giữ hoặc merge phần hạ tầng này vào `main` để sẵn sàng thử nghiệm nhanh các model Qwen/Llama/DeepSeek thế hệ sau; xóa thư mục model Qwen4 `34,10 GiB` nếu không còn nhu cầu giữ trên ổ `C:`.)*
