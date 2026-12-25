# Nghiên Cứu Tối Ưu Hóa `gemma-4-26B-A4B` Trên Phần Cứng Hiện Tại Cho Kiến Trúc Hybrid `v2.11`

- **Ngày tạo:** 2026-12-25
- **Phạm vi:** Tối ưu cấp độ Inference Engine / Runtime, Lượng tử hóa / Cắt tỉa cấu trúc Model, và Fine-Tuning cho model `gemma-4-26B-A4B-it` trên máy trạm hiện tại.
- **Tài liệu liên kết:**
  - Đặc tả kiến trúc (không chỉnh sửa trong phiên này do đang thực thi ở worktree `feat/v211-hybrid-llama-server`): [2026-12-24-hybrid-llama-server-architecture-design.md](../superpowers/specs/2026-12-24-hybrid-llama-server-architecture-design.md)
  - Báo cáo thực nghiệm Pha 1 (Micro-benchmark A/B): [2026-12-25-gemma4-26b-phase1-microbench.md](../benchmarks/2026-12-25-gemma4-26b-phase1-microbench.md)
  - Sẵn sàng Google Cloud & kế hoạch Pha 3 (LoRA/DPO): [2026-12-25-gemma4-26b-phase3-gcp-finetuning-readiness.md](./2026-12-25-gemma4-26b-phase3-gcp-finetuning-readiness.md)
  - Các vòng benchmark trước đó: [2026-12-24-gemma4-26b-optimization-ch4-8.md](../benchmarks/2026-12-24-gemma4-26b-optimization-ch4-8.md) · [2026-12-24-gemma4-26b-long-chapters-ch84-85.md](../benchmarks/2026-12-24-gemma4-26b-long-chapters-ch84-85.md)

> **Tóm tắt điều hành (Top-line Summary):** Trên cấu hình hiện tại (**RTX 4070 SUPER 12 GB GDDR6X + Intel Core i7-14700F + 64 GB DDR4-3600**), **`ggml-org/llama.cpp` (`b13689+`) chạy Windows CUDA native là engine tối ưu nhất**, và micro-benchmark thực tế đã xác nhận **3 đòn bẩy Pha 1 mang lại hiệu quả tức thì mà không cần sửa model**: bật **`--moe-cache-fit --moe-cache-cpu-share 0.90`** đẩy tốc độ sinh từ `62.7 → 80.6–84.1 tok/s` (`+28.4%` đến `+43.5%`, GPU Util `39% → 77.5%`), **`logit_bias` chặn `20,572` token chữ Hán** triệt tiêu `100%` lỗi sót chữ Hán với **0% suy giảm tốc độ** (`80.56 → 80.54 tok/s`), và **đặt Glossary trong `system` tĩnh** giúp SWA RAM Checkpoints mặc định cache lại `65.5%` prompt qua các chunk ở `0 MiB` VRAM phụ trội. Ở cấp độ chỉnh sửa model (Pha 2–3), **không nên hạ xuống 3-bit MoE đại trà** (tăng mạnh KLD ở ngôn ngữ phi-Latin Trung–Việt); hướng có ROI cao nhất là **REAP Domain Expert Pruning (`128 → 96` hoặc `88` chuyên gia/tầng)** để nhét **100% chuẩn QAT 4-bit vào 12 GB VRAM (`--n-cpu-moe 0`)**, tiếp nối bằng **LoRA/DPO nhẹ** huấn luyện trên kho chương chuẩn `agy` sẵn có.

---

## 1. Giải Phẫu Phần Cứng & Cấu Trúc Nhị Phân GGUF Cục Bộ

### 1.1. Bảng thông số phần cứng & nút thắt băng thông `11×`

| Thành phần | Thông số đo thực tế trên máy | Băng thông / Dung lượng khả dụng | Tác động trực tiếp lên `gemma-4-26B-A4B` |
| :--- | :--- | :--- | :--- |
| **GPU** | NVIDIA RTX 4070 SUPER (`sm_89`, Ada Lovelace) · Driver `617.42` (CUDA `13.4`) | `12,282 MiB` GDDR6X · **`504 GB/s`** · 48 MB L2 | Desktop Windows WDDM chiếm nền **`~1.74–1.96 GiB`** (Edge, Steam, Discord, Overlay...) → còn **`~10.3–10.8 GiB`** trống. |
| **CPU** | Intel Core i7-14700F (`8` P-core/`16T` + `12` E-core/`12T`, không iGPU) | **AVX2 + AVX-VNNI** (không AVX-512, không AMX) | Bản `b13689` cục bộ **đã đi kèm `ggml-cpu-alderlake.dll`** tự động nạp `AVX2 + AVX-VNNI` lúc chạy — **không cần biên dịch C++ chỉ để lấy AVX-VNNI**. |
| **RAM** | `64 GB` (`4 × 16 GB` Kingston `KF3600C18D4/16GX` DDR4-3600 CL18, 2-channel) | Lý thuyết `57.6 GB/s`, thực tế bền **`~44–48 GB/s`** | **Chậm hơn GDDR6X ~`11×`**. Với `--n-cpu-moe 13` tĩnh, GPU chỉ đạt `~39%` tải vì liên tục chờ 13 tầng MoE đọc qua DDR4. |
| **Ổ cứng** | `C:` Kingston `SNV2S1000G` NVMe SSD (`210 GiB` trống) vs `D:`/`E:` SATA HDD | NVMe ~`3.5 GB/s` | Di chuyển binary & model sang `C:` SSD (theo `§4` của `v2.11`) rút thời gian nạp từ ~60s xuống ~5–15s. |

### 1.2. Giải phẫu chính xác từng MiB của `gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf`

Đọc trực tiếp 658 tensor từ header file GGUF cục bộ (`13.27 GiB` / `13,589 MiB`, `general.name: Gemma-4 26B-A4B IT (smart Q4_0, QAT-lossless)`):

- **Hybrid Attention (`25` SWA + `5` Global):** `25` tầng Sliding Window (`window = 1024`, `8` KV heads × `256` dim) và chỉ **`5` tầng Global** (`blk.5, 11, 17, 23, 29`, `2` KV heads × `512` dim, **không có `attn_v.weight` riêng** vì dùng chung `K = V`). Nhờ đó KV cache ở `16k q8_0` cực nhẹ.
- **Song song Shared Dense FFN + 128 Routed Experts trên mỗi tầng (`30` tầng):**
  - **Toàn bộ trọng số phi-chuyên-gia** (`token_embd` tied `396.0 MiB` + 30 tầng Attention `595.9 MiB` + 30 tầng Shared Dense FFN `d_ff=2112` & FP32 Router `329.0 MiB` + norms/scales `16.7 MiB`) = **chỉ `1,337.6 MiB` (`1.31 GiB`)**.
  - **Riêng 128 chuyên gia MoE** (`ffn_gate_up_exps` `272.25 MiB` + `ffn_down_exps` `136.12 MiB` = **`408.37 MiB/tầng`** × 30 tầng, `top-8` active) = **`12,251.3 MiB` (`11.96 GiB`)** — chiếm **90.2%** dung lượng model.
  - **MTP Draft Model (`mtp-gemma-4-26B-A4B-it.gguf`):** `240.2 MiB` (`0.235 GiB`), `gemma4-assistant`, `4` tầng (`nextn_predict_layers = 4`, `d_model = 1024 → 2816`).
- **Tỉ lệ token chữ Hán trong bộ từ vựng:** `20,572 / 262,144` token (`7.85%`) chứa ký tự Hán (`U+3400–4DBF`, `U+4E00–9FFF`, `U+F900–FAFF`), thêm `374` token dấu câu fullwidth.

```mermaid
flowchart LR
    A["Gemma-4-26B QAT-Q4_0 (13.27 GiB)"] --> B["Phi-chuyên-gia: Emb + 30 Attn + Shared FFN + Router (1.31 GiB)"]
    A --> C["30 tầng × 128 Routed Experts (11.96 GiB, 408.4 MiB/tầng)"]
    B --> D["Luôn trên RTX 4070 SUPER GDDR6X (504 GB/s)"]
    C -->|"Baseline v2.11: --n-cpu-moe 13 (39% GPU Util, 62.7 tok/s)"| E["DDR4-3600 (~45 GB/s, chậm hơn 11×)"]
    C -->|"Pha 1 (ĐÃ ĐO): --moe-cache-fit (~7 GiB LRU cache, 77.5% GPU Util, 80.6–84.1 tok/s)"| D
    C -.->|"Pha 2 (Đột phá Model): REAP 128 → 96/88 experts (-25%..-31%)"| F["100% QAT 4-bit vừa khít 12 GB VRAM (9.5–10.3 GiB)"]
```

---

## 2. Nhóm Giải Pháp 1 — So Sánh Inference Engine & Kết Quả Kiểm Chứng `llama-server b13689`

### 2.1. Đánh giá các Inference Engine thay thế

| Engine | Hỗ trợ `gemma4` & MTP (`gemma4-assistant`) | Phù hợp với `RTX 4070S 12 GB + i7-14700F DDR4` | Khuyến nghị |
| :--- | :--- | :--- | :--- |
| **`ggml-org/llama.cpp` (`b13689+`, Windows CUDA native)** | **Đầy đủ & chính thức** (`gemma4`, `draft-mtp` PR `#23398`, `--moe-cache-fit`, `-ctxcp`, `ggml-cpu-alderlake.dll` AVX-VNNI) ([PR #23398](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQEY4iab0WvSm1YQbMzb67keMI32cjNrLPwzm2Tefr3_hPEPecLbLObAfCYzR8BSr-LoiuOna5UjEKNVis-eQOTqa6BcPP6OW8kU9mJL7TJDaWR2JqmSxc3p_zFkSUz4DMw_SI42J7rrLg==)) | **Tốt nhất** — đã đo đạt **`80.5–84.1 tok/s`** khi bật `--moe-cache-fit`. | **GIỮ LÀM ENGINE CHÍNH** |
| **`ik_llama.cpp`** | Đang tích hợp `gemma4` & MTP nhưng vẫn còn theo dõi lỗi cache/RAM với MTP ([ik_llama.cpp MTP](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQGDEvTLjS_nJmMAIJU9AenRGXB3wCvHpXMlsU__5jpUswiMJQQaOhO97apbzZEOYQg9bLT_RTPiZ_BpR6AQTa935BlDMZDTHkI4lflRbgs6_adSJp2wUR-YFJUCB_78ZfHM3YKahQpruNmF5A==), [issue cache](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQHZbsPpq5gzyG324KUli8w2mBFOvyl7usAtViqTLEt_EH760O3rBd1Md8jzMQwCQdWWQtuPYctbcT0kkcHdAh4kTQDkVCOkaDDPMVnJPYROv5lnVmoB8DY5JhQdiJdLWa2MF4K-aMPzx6qMPA==)) | Có `-fmoe` và quant IQ riêng, nhưng thiếu tính năng `--moe-cache-fit` tương đương và chưa ổn định MTP cho Gemma 4. | **CHƯA CHUYỂN** |
| **`ExLlamaV3` / `TabbyAPI`** | Hỗ trợ `gemma-4-26B-A4B` EXL3 (~`150–170 tok/s` trên RTX 4090 24 GB ở 4 bpw) ([RTX 4090](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQFeITlWdt3gUMw_4Hfpkm-eRDr1hQ57bD8N_gPZxRcRXulXQpCUtcg6U59UMUE4pjbjsm12lyNL1KpaMbK0KwtOgLPPIhMNpuEZQPryh2dWITIH40goq5XgVe1Np0gZxlv19A3XxgSHzximNSOldtC0OJaU)) | Bản 4 bpw nặng `14–16 GB` trọng số ([EXL3 VRAM](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQFAb6bLlPzKmQNX4MdAUSZQ9w_TuDAYiXGDWlUuG3wZLAyEKmBIHtITlFf8ZY4lEkaPh8jIn6AvwVpM0Ut48MMNMAaTCA7oJC43StDoWl4P5Ceoq2H_vrnqWwiWGvE7ERhyc-tRxT8PQTXzNxW1GSbifBqQor3aF2UQo7-4o95AZVSaiw==)); nhét vào `10.3 GiB` buộc hạ `≤3.0 bpw` làm sụt chất lượng dịch Trung–Việt. | **KHÔNG DÙNG** |
| **`KTransformers` / `vLLM` / `SGLang` (WSL2)** | Tối ưu cho máy chủ Xeon **AMX / AVX-512** + DDR5 đa kênh ([AMX vs AVX2](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQHfNB5g4EX7JvKmZlEII-TecC5VEcJ0qrlaB2u0tMJS_UJyRNi8-9oOPl2G28_V22A2OyRpSnMRPV44Qltjsh_iKDwnQ_0pUHDXUZ2jK0YwRdl83NbwCtRYIGL4-fLWOQOFQY7XtTFFE3NM)). | **WSL2 CUDA vẫn đi qua Windows WDDM** ([WSL2 WDDM](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQESVekH2FF37OMde2XFtDogA7GqeX5rDD-1MPTlqFJ0tIyML9sLg8mvCYEpSKdGgG6WQ9Gr004WIAqa-qdqLEdyMtcavYqsbYuXlTrV-bqeOKsru13bZlq0ADO0brX4kdrrAsrIG2ESjw==)) nên không lấy lại được ~`1.8 GiB` VRAM desktop, còn i7-14700F không có AMX/AVX-512. | **KHÔNG DÙNG** (chỉ dual-boot Linux thuần mới giải phóng VRAM WDDM) |

### 2.2. Tổng kết thực nghiệm Pha 1 trên `llama-server b13689` (Chi tiết xem [báo cáo micro-benchmark](../benchmarks/2026-12-25-gemma4-26b-phase1-microbench.md))

Thử nghiệm A/B trực tiếp trên `books/kiem-lai` (`Ch.5` và `Ch.84`) đã **xác thực 3 tối ưu thắng lớn** và **bác bỏ 3 giả thuyết gây giảm hiệu năng** (rất quan trọng để không đưa sai cờ vào `v2.11.1`):

- **THẮNG LỚN #1 — `--moe-cache-fit --moe-cache-cpu-share 0.90` (thay cho `--n-cpu-moe 13`):**
  - Tự động ánh xạ sang `-cmoe --moe-cache-mib 4616 --moe-cache-cpu-share 0.90 -lm none -t 20 -tb 20 -ub 8192 -b 8192 --spec-draft-n-ubatch 512`, tận dụng **`4,616 + 2,392 = 7,008 MiB` GDDR6X** lúc decode để cache động **~2,197/3,840 (~57%) chuyên gia nóng** trải đều cả 30 tầng!
  - Kết quả đo: `Ch.5` tăng **`62.72 → 80.56 tok/s` (`+28.4%`)**, `GPU Util` tăng gấp đôi **`39.3% → 77.5%`**; `Ch.84` (3 chunk) vọt lên **`81.38–84.14 tok/s`** khi cache nóng (`145.96s` toàn chương so với `191.3s` single-shot `32k`), `prompt_tok_per_s` tăng gấp đôi lên **`2,551–3,007 tok/s`**. Đánh đổi duy nhất là RAM peak `45–45.8 GB` (rất thoải mái trên `64 GB`).
- **THẮNG LỚN #2 — `logit_bias` chặn `20,572` token chữ Hán (`-100.0`) trên `translate_text()`:**
  - Chi phí tốc độ: **`80.56 → 80.54 tok/s` (`-0.02 tok/s`, bằng `0%`)**, tỉ lệ chấp nhận MTP giữ nguyên (`34.98% → 35.10%`).
  - Hiệu quả chất lượng: `Ch.5` giảm sót chữ Hán từ **`4` (`FAIL`) → `0` (`PASS`)**; `Ch.84` 3 chunk giảm từ **`1` (`FAIL`) → `0` (`PASS`)**, không hề bị lách qua byte-fallback UTF-8.
- **THẮNG LỚN #3 — Giữ `system_prompt` tĩnh (tách `chapter_id`, đặt Glossary vào `system`) + dùng SWA RAM Checkpoints mặc định (`--swa-full false`):**
  - Mặc định `b13689` (`-ctxcp 32 -cram 8192`, `0 MiB` VRAM thêm) đã **cache thành công `6,179 / 9,434` token (`65.5%`)** ở Chunk 1 và Chunk 2 của `Ch.84`, cắt `prompt_ms` từ **`2,695 ms → 1,141 ms` (`-57.7%`)**!
- **3 GIẢ THUYẾT BỊ BÁC BỎ QUA THỰC NGHIỆM (TUYỆT ĐỐI KHÔNG ÁP DỤNG):**
  1. **Pin 8 P-core (`-t 8 --cpu-mask 0x5555 --cpu-strict 1 --prio 2`):** Làm sụt tốc độ gần một nửa (**`62.72 → 31.93 tok/s`, `-49.1%`**) do thiếu luồng và tranh chấp lịch biểu Windows/CUDA. Giữ mặc định **`-t 20`** do `llama-server` / `--moe-cache-fit` tự chọn!
  2. **Tăng `--spec-draft-p-min` lên `0.75` (`n-max 2/3/4 + ngram-mod`):** Dù đẩy % chấp nhận từ `35.4% → 69.0%`, nhưng giảm tổng số token nháp được chấp nhận (`1,584 → 1,293–1,401`), làm tốc độ thực tế **chậm hơn `3.0%–5.5%`** (`59.3–60.8` vs `62.7 tok/s`). Giữ mặc định **`--spec-type draft-mtp`** (`n-max 3, p-min 0.00`)!
  3. **Bật `--swa-full`:** Không tăng thêm token cache (`6,179` y hệt mặc định) nhưng ngốn VRAM đến mức mất `--moe-cache-fit`, làm tụt tốc độ xuống **`45.1 tok/s` (`-44.6%`)**!

---

## 3. Nhóm Giải Pháp 2 — Chỉnh Sửa Cấu Trúc & Lượng Tử Hóa Model (Nhét 100% Vào 12 GB VRAM)

Vì 100% trọng số phi-chuyên-gia chỉ nặng **`1.31 GiB`**, mục tiêu của Pha 2 là thu gọn phần **`11.96 GiB`** chuyên gia MoE xuống còn **`~8.2–9.0 GiB`** để đạt **100% GDDR6X (`--n-cpu-moe 0`, kỳ vọng `120–160+ tok/s`)** mà không hy sinh chất lượng văn chương.

### 3.1. Phương án 2A: Lượng tử hóa 3-bit MoE + Bilingual `imatrix` (Rủi ro chất lượng cao)

- **Tại sao bản QAT `UD-Q4_K_XL` hiện tại rất khó bị đánh bại bởi 3-bit:** Bản gốc Google QAT huấn luyện riêng cho lưới INT4 `Q4_0`; Unsloth giữ toàn bộ router/norms/scales ở `F32` giúp khôi phục độ chính xác từ `70.2%` (naive `Q4_0`) lên `85.6%` ([Unsloth Gemma 4 QAT](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQFA115lKr-SO-lpAP_HqbDXJrCKlF1Z6fOC778e7xjSYLnlUnZ_ImVKadLy9Rpoar6WgTRKdRA0oN_jYSfSHSmPFWNQ7L65PO87pXn7Dlcqvm-NlUSc29-X2WnEQQ-2-l4=)).
- **Nhược điểm 3-bit cho dịch Trung–Việt:** Đánh giá KL-Divergence (KLD) cho thấy MoE `26B-A4B` nhạy với nén thấp bit hơn bản dense 31B, và **nhóm ngôn ngữ phi-Latin (CJK/đa ngữ) chịu mức tăng đột biến KLD nặng nhất ở 3-bit (`Q3`/`IQ3`)** ([KLD non-Latin](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQF4bRxT6URcco6Gwws89MMUoFtgoWl0kIOs0U9tD8PDdkjHhcOa5UlpHFS4uE6MSTk1B9aQv7N10U5zlanHxbmy9Z4wdQArmtUQx7bnRusUXyQH9LHvu3BzhgCVbCsuSE1gTJLU5YhGD1Fx0M4J3NwjrShJzRX0_aw-CQwU2IA=)).
- **Toán học dung lượng (giữ `1.31 GiB` phi-chuyên-gia ở độ chính xác cao, chỉ nén `ffn_*_exps` từ bản gốc BF16 — tuyệt đối không re-quantize từ GGUF 4-bit):**

| Mức nén riêng `ffn_*_exps` | bpw (experts) | Dung lượng Experts | Tổng Model (`+1.31 GiB`) | Vừa `10.5` / `11.5 GiB`? | Đánh giá cho dịch Trung–Việt |
| :--- | ---: | ---: | ---: | :--- | :--- |
| **QAT `UD-Q4_K_XL` (`Q4_0`, hiện tại)** | `4.50` | `11.96 GiB` | **`13.27 GiB`** | Không (dùng `--moe-cache-fit` đạt `80–84 tok/s`) | **Chuẩn vàng** |
| `IQ4_XS` + imatrix ZH-VI | `4.25` | `11.30 GiB` | **`12.61 GiB`** | Không | Giảm nhẹ bộ nhớ nhưng chưa đủ 100% VRAM |
| `IQ3_S` / `Q3_K_S` + imatrix ZH-VI | `3.44` | `9.14 GiB` | **`10.45 GiB`** | Sát trần / Vừa | Tăng rủi ro lỗi ngữ nghĩa & Hán-Việt |
| `IQ3_XXS` + imatrix ZH-VI | `3.06` | `8.14 GiB` | **`9.45 GiB`** | Vừa / Thoải mái | Rủi ro KLD phi-Latin cao nhất |

### 3.2. Phương án 2B (Đột phá nhất): Cắt Tỉa Chuyên Gia MoE Theo Miền Bằng **REAP** (`128 → 96` hoặc `88` chuyên gia/tầng)

- **Cơ chế & Bằng chứng học thuật:** **REAP** (*Router-weighted Expert Activation Pruning*, Cerebras Research & Univ. of Calgary, [arXiv:2510.13999](https://arxiv.org/abs/2510.13999), [CerebrasResearch/reap](https://github.com/CerebrasResearch/reap)) chứng minh **cắt bỏ hẳn chuyên gia (pruning) vượt trội hoàn toàn so với gộp chuyên gia (merging)** (vì merging gây *"functional subspace collapse"* trên tác vụ sinh văn bản). REAP tính điểm 1 lượt không cần train lại bằng $\text{score} = \text{router\_gate} \times \|\text{expert\_output}\|_2$ trên tập hiệu chuẩn, giữ **`>96%`** chất lượng sinh văn bản khi cắt `25%–50%` chuyên gia trên các MoE lớn.
- **Lợi thế tuyệt đối cho dịch truyện Trung–Việt:** `128` chuyên gia của Gemma 4 phải gánh code, toán, và hàng chục ngôn ngữ khác. Hiệu chuẩn REAP trực tiếp trên corpus **`books/kiem-lai` Trung–Việt + glossary** loại bỏ `25%–31%` chuyên gia không bao giờ kích hoạt, **giữ nguyên toàn bộ chuyên gia Hán–Việt ở chuẩn QAT 4-bit lossless**:

| Số chuyên gia giữ lại / tầng | Tỉ lệ cắt | Routed Experts (`Q4_0` QAT) | Tổng Model (`+1.31 GiB`) | VRAM dư ở `10.5` / `11.5 GiB` |
| :--- | ---: | ---: | ---: | :--- |
| `128` (gốc) | `0%` | `11.96 GiB` | `13.27 GiB` | Phải dùng `--moe-cache-fit` (`80–84 tok/s`) |
| **`96` chuyên gia** | **`-25.0%`** | **`8.97 GiB`** | **`10.28 GiB`** | `+0.22 GiB` / **`+1.22 GiB`** (100% GPU khi đóng app nền) |
| **`88` chuyên gia** | **`-31.25%`** | **`8.23 GiB`** | **`9.53 GiB`** | **`+0.97 GiB` / `+1.97 GiB`** (100% GPU kể cả khi mở desktop!) |

- **3 yêu cầu triển khai bắt buộc:** (1) Cắt **đồng đều mọi tầng** (GGUF chỉ có 1 scalar `gemma4.expert_count` chung) trên toàn bộ tensor chỉ mục chuyên gia (`ffn_gate_inp.weight`, `ffn_gate_up_exps.weight`, `ffn_down_exps.weight`, `ffn_down_exps.scale`) và giữ nguyên Shared Dense FFN; (2) **Tương thích cấu trúc với `mtp-gemma-4-26B-A4B-it.gguf`** vì MTP chỉ đọc `embedding_length = 2816` và vocab `262,144`; (3) Kiểm tra adapter `Gemma4` trong `CerebrasResearch/reap` & xuất bằng `convert_hf_to_gguf.py` (`transformers >= 5.5`).

---

## 4. Nhóm Giải Pháp 3 — Huấn Luyện Thích Nghi Miền (`LoRA` / `DPO`) Từ Kho Bản Dịch `agy`

Dự án có tài sản dữ liệu cực hiếm: **hàng trăm chương `books/kiem-lai` do `agy` dịch chuẩn (Blind `8.35–9.15`) + tập `failed_drafts`** để tạo cặp huấn luyện SFT và DPO/ORPO.

- **Phần cứng huấn luyện:** Unsloth khuyến nghị **16-bit LoRA (`load_in_4bit = False`)** cho `gemma-4-26B-A4B-it` (tránh lỗi/suy giảm QLoRA 4-bit trên MoE routing & packed experts), cần **`>40–48 GB` VRAM** (1× L40S 48 GB hoặc A100/H100 80 GB thuê ngắn hạn cloud vài giờ, ước tính dưới ~$10 cho 500–2,000 đoạn dịch) ([Unsloth Gemma 4](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQGgm5Ik89YZ_aYEtzkefnQ6rP5ukE9ih_FwEeJ2JWGAjaRqVwHGMF0yxYnTEUm_o-FWlhVu7HZoRL6P3pz8JF-PRSdX4ng7A7JMWdOa8ZiLCjWDtkB68l-1mV5UhWhAPLwh), [VRAM guide](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQFyAhSkfK_efHWWrvQtvrQKsuB9oddPmxHTRtaoM8gJddbIw28CNIPehqoY7lhST_OyTN6oyV_UYaDUsLd29tGaBSqn0YVdVlFkBIL2ggHlTNdsDsTNujVinbJFD9UvfKmg)).
- **Hai hướng triển khai lên `llama-server`:**
  1. **Nạp runtime `--lora adapter.gguf` lên `QAT-UD-Q4_K_XL`:** Chỉ nhắm `target_modules` vào **Attention (`q/k/v/o_proj`) + Shared Dense FFN (`gate/up/down_proj`)** (không đụng 128 routed experts để tránh lỗi `convert_lora_to_gguf.py` trên tensor 3D `ffn_*_exps`, khóa router) ([MoE LoRA issue](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQFdDP4uRRFa6lX-Jpbm1Jn7dXsMP3jawz0__AKrbTX0hZ3zHA_jHd459NiiNB0Ric34cGAbazF0Ndc5ubKx2XvYNIpr3EIGLf3PLl9PZ7vDwvo7jiz_8WaaCv9jreZbsXuLehWHsg==)). Ưu điểm: **giữ 100% QAT-lossless**, dễ đổi LoRA theo từng thể loại (`tien_hiep`, `do_thi`, `mat_the`). Cần kiểm chứng trước độ ổn định của `--lora` đi kèm `--spec-type draft-mtp` và `--moe-cache-fit` trên `b13689`.
  2. **Merge LoRA vào BF16 rồi cắt tỉa REAP (Pha 2B) + quantize:** 0% chi phí LoRA runtime; ưu tiên **SFT hạng thấp (`r=8..16`, 1–2 epoch) + DPO/ORPO** để giữ độ lệch phân phối KL nhỏ nhất, bảo toàn tỉ lệ chấp nhận của model nháp MTP đóng băng ([MTP drift](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQEuKUMyuxY8ffdZcSaACkhcIN9IldiX6DcoTc0H70wEg3rzjBv5oVSx_wRH8ImmeHWmO9_28pL2JMK7sIbx-t6dI-mVfO9tu-a5pJ3lCFgU3X0VJcJyK0a6ZoC36Eit8SUOl2V17Wn3xw==)).

---

## 5. Lộ Trình Khuyến Nghị Sau Khi Worktree `v2.11` Merge Xong

| Ưu tiên | Pha | Nội dung cụ thể | Độ khó | Hiệu quả đã đo / kỳ vọng |
| :---: | :--- | :--- | :--- | :--- |
| **1** | **Pha 1 (`v2.11.1` ngay sau merge)** | Đổi mặc định `LlamaServerManager` sang **`--moe-cache-fit --moe-cache-cpu-share 0.90`** (có fallback `--n-cpu-moe` nếu RAM `<48 GB`), thêm **`logit_bias` chặn `20,572` token chữ Hán** vào `translate_text()`, tách `chapter_id` khỏi `system_prompt` và đặt Glossary trong `system` (`cache_prompt: true`, giữ `--swa-full false`), giữ mặc định `-t` tự động & `--spec-type draft-mtp` (`p-min 0.00`). | Rất thấp (~1–2 giờ sửa + test) | **ĐÃ ĐO THỰC TẾ:** `62.7 → 80.6–84.1 tok/s` (`+28%..+43%`), prefill `-57.7%`, `0` lỗi sót chữ Hán trên cả `Ch.5` và `Ch.84`! |
| **2** | **Pha 3 (Chất lượng — nếu muốn tiệm cận `agy` `8.3–8.5`)** | Huấn luyện 1 adapter **LoRA/DPO nhẹ** (Unsloth, 1 phiên cloud A100/H100 ngắn) trên `books/kiem-lai` chuẩn `agy` + `failed_drafts`. | Trung bình | Khép khoảng cách Blind Score từ `-0.70..-0.97` về `~-0.2..-0.4` (xử lý lỗi ngữ nghĩa nhỏ như `Thanh Ngưu Bối`, thành ngữ). |
| **3** | **Pha 2 (Tốc độ tối đa — nếu muốn `>120 tok/s`)** | Thử nghiệm **REAP Domain Expert Pruning (`128 → 88/96` chuyên gia)** trên checkpoint QAT BF16 để nhét 100% vào 12 GB VRAM (`--n-cpu-moe 0`). | Trung bình–Cao | Kỳ vọng `110–150+ tok/s` (nhanh thêm `~1.5–1.8×` so với `80–84 tok/s` của Pha 1), giữ chuẩn QAT 4-bit. |

---

## 6. Điểm Còn Mở (Cần Kiểm Chứng Khi Triển Khai Pha 2 / Pha 3)

1. **Đánh giá Blind Judge giữa `B1a` (`temp=0.2`) vs `B1b` (`temp=0.3, top_k=64, min_p=0.05, DRY=0.6`):** Micro-benchmark Pha 1 ghi nhận ở `Ch.5` dòng 5, `B1b` dịch sạch chữ Hán thành `"si mị mộng lượng"` (hơi lệch âm nhẹ từ `"võng lượng"` tại `temp=0.3`) và chậm hơn `2.4%` do DRY trên CPU; cần cân nhắc giữ **`temperature=0.2, top_k=64, min_p=0.05`** (không cần DRY hoặc chỉ bật DRY nhẹ `0.4` nếu gặp lặp từ thực tế).
2. **Tương thích runtime `--lora` + `--moe-cache-fit` + `--spec-type draft-mtp` trên `b13689`:** Chưa có benchmark công bố cho tổ hợp cả 3 tính năng này chạy đồng thời; cần test một LoRA r=8 mẫu trước khi chọn nạp runtime hay merge BF16 ở Pha 3.
3. **Adapter `Gemma4` trong `CerebrasResearch/reap` & `convert_hf_to_gguf.py` với `expert_count = 88/96`:** Cần kiểm tra mã nguồn trực tiếp khi bắt tay vào Pha 2 để đảm bảo không có assertion cứng `128` chuyên gia và đo thực tế tỉ lệ chấp nhận MTP sau khi cắt tỉa.
