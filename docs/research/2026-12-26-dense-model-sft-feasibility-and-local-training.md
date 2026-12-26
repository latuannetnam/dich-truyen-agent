# Đánh giá khả thi Fine-Tuning các model Dense đã benchmark & Train trực tiếp trên máy local

- **Ngày:** 2026-12-26
- **Trạng thái:** **Deferred** — tạm dừng cân nhắc fine-tuning; lưu để tham khảo và xử lý sau khi có nhu cầu.
- **Bối cảnh liên quan:** [2026-12-26-phase3-gcp-build-report-and-resume-runbook.md](2026-12-26-phase3-gcp-build-report-and-resume-runbook.md)

> **Tóm tắt điều hành:** Trong 3 model dense đã benchmark trong dự án, **chỉ duy nhất `google/gemma-4-12B-it` đáng cân nhắc fine-tune** (`7.55/10` nền, ngang `Gemma-4-26B-A4B` về điểm ngữ nghĩa, có thể thích ứng 100% trọng số Attention + MLP và merge thẳng vào GGUF không tụt tốc prefill); `Qwen3.5-9B` (`3.50`) và `HY-MT1.5-7B` (`3.55`) đều không đáng đầu tư. Trên máy local (**RTX 4070 SUPER 12 GB + 64 GB RAM + WSL2 Ubuntu 24.04**), `Gemma-4-12B-it` **không train được ở `seq=8192`** (tràn VRAM sang WDDM Shared RAM → chậm 5–15+ ngày) và chỉ **mấp mé chạy được nếu cắt ngắn dataset về `seq=4096`** (`~9.8–11.2 GiB` VRAM, mất **`26–48 giờ`** liên tục — tốn tiền điện xấp xỉ thuê A100 Cloud chạy bản đầy đủ BF16 `seq=8192` trong ~2 giờ).

---

## 1. Đánh giá 3 model Dense đã benchmark trong dự án

Dữ liệu đối chiếu từ [2026-12-24-local-llm-shortlist-kiem-lai.md](../benchmarks/2026-12-24-local-llm-shortlist-kiem-lai.md) (`books/kiem-lai`, `Ch.4..8`, chuẩn `agy_baseline = 9.15`) và tài liệu kiến trúc chính thức:

| Model Dense | Kiến trúc & Ngữ cảnh | Điểm Blind (Ngữ/Mượt/TH/Xưng/NP) | CJK sót & Lỗi chính | Tốc độ đo trên máy (`VRAM`) | Trần sau SFT (~2.5k mẫu) | Kết luận |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **`google/gemma-4-12B-it`** *(03/06/2026, Apache 2.0)* | **~11.95B dense**, `48` tầng, `H=3,840`, `256K` ctx, **encoder-free** (projector đa phương thức tuyến tính, không vision tower rời) | **`7.55`** (`7/8/7/8/8`) *(kém `26B-A4B` `-0.50`, **ngang `7/10` Ngữ nghĩa**)* | `23` chữ Hán *(chạy trước khi có CJK logit bias)*; `0` lỗi glossary/xưng hô/ngoặc; dịch `一尺→mét`, sót 1 đoạn cuối | `37.0 tok/s` (`10.86 GB`) | **`~8.2 – 8.6 / 10`** *(có thể ngang/nhỉnh `26B-A4B` bản chưa SFT về văn phong & glossary)* | **ĐÁNG CÂN NHẮC** *(ứng viên dense duy nhất)* |
| **`tencent/HY-MT1.5-7B`** | `7B` dense, `32` tầng, `H=4,096`, `33K` ctx, **thuần MT** (5 template cố định, không system prompt) | **`3.55`** (`5/4/2/2/4`) | Lọt tag `<Tiêu đề tiếng Hán-Việt>`, dịch máy cứng, từ hiện đại (`bồn cầu`, `bạn-tôi`), không hỗ trợ JSON repair / glossary động | `60.5 tok/s` (`9.85 GB`) | `~5.8 – 7.0 / 10` *(bị giới hạn bởi 7B + thiên kiến dịch máy từng câu)* | **LOẠI** |
| **`Qwen/Qwen3.5-9B`** | `9B` dense, `32` tầng (`24` Gated DeltaNet + `8` Gated GQA), `248K` vocab, `256K` ctx | **`3.50`** (`3/3/4/6/2`) | `363` chữ Hán, cắt cụt nặng (`ratio 3.30` vs `4.51`), sai nghĩa nặng; **Unsloth khuyến cáo KHÔNG dùng 4-bit QLoRA** (đòi BF16 ~`22 GB` VRAM) | `57.7 tok/s` (`10.58 GB`) | `~6.0 – 7.2 / 10` *(khoảng cách `+4.05` điểm ngữ nghĩa không lấp nổi bằng 2.5k mẫu)* | **LOẠI** |

*(Ghi chú: `Gemma-4-31B` dense chỉ được nhắc trong [2026-12-25-gemma4-26b-hardware-model-optimization.md](2026-12-25-gemma4-26b-hardware-model-optimization.md) và chưa từng benchmark vì không vừa 12 GB VRAM ở 4-bit.)*

### 1.1 Hai lợi thế cấu trúc độc nhất của `Gemma-4-12B-it` so với `Gemma-4-26B-A4B` khi fine-tune
1. **LoRA phủ 100% trọng số Transformer (vs `< 10%` trên `26B-A4B`):** Ở `26B-A4B`, `90.2%` trọng số (`11.96 GiB`) nằm trong 3D MoE experts — gắn runtime LoRA làm tụt tốc `-68.2%` ([2026-12-25-gemma4-26b-step30-lora-smoketest.md](../benchmarks/2026-12-25-gemma4-26b-step30-lora-smoketest.md)), nên Phase 3 chỉ chỉnh được `< 10%` trọng số 2D. Với `Gemma-4-12B-it`, LoRA (`q/k/v/o/gate/up/down`) chỉnh **toàn bộ 100% lớp Attention + MLP**.
2. **Merge LoRA → BF16 → Requantize GGUF (`0%` suy hao tốc độ runtime):** Không cần nạp `--lora` lúc chạy (tránh mức tụt `-34%` đến `-51%` prefill của `--lora` ở Bước 3.0) và không cần `--moe-cache-fit` / RAM offload — chạy gọn **100% trong 12 GB VRAM** (`~7.5–8.5 GB` weights + `~0.45–0.75 GB` SWA KV `q8_0`).
3. **Điểm shortlist `0/5` Pass của `12B` đã lỗi thời:** Khi benchmark cũ chạy trên LM Studio, hệ thống **chưa có** bộ lọc `28,815` token CJK+Hangul+Kana `logit_bias = -100` của `v2.11.2`. Thực tế `Gemma-4-12B-it` đạt **`0` lỗi glossary / xưng hô / ngoặc / dấu câu** — chỉ rớt Attempt-1 Pass vì đúng `23` ký tự Hán lọt ra.

### 1.2 Hai đánh đổi lớn nếu chọn `Gemma-4-12B-it` thay `Gemma-4-26B-A4B`
1. **Tốc độ dịch thực tế chậm hơn `1.5× – 2.0×`:** Dù `12B` nằm gọn 100% trong VRAM, mỗi token phải đọc `~7.5–8.5 GB` qua băng thông `504 GB/s` của RTX 4070 SUPER → trần lý thuyết `59–67 tok/s`, thực tế trên `llama-server` khoảng **`41–55 tok/s`** (LM Studio đo `37.0 tok/s`, không có MTP draft). Trong khi `26B-A4B` chỉ kích hoạt `~4B` tham số/token + cache LRU + MTP đạt **`75–87 tok/s`** ngay trên cùng phần cứng.
2. **Trần kiến thức cổ văn nhỏ hơn & chưa test chương siêu dài:** `12B` chưa từng kiểm thử trên chương dài khó (`Ch.84–85`, `Ch.1075–1084` — nơi `26B-A4B` bản chưa SFT cũng tụt từ `8.05` xuống `6.07–6.58`, xem [2026-12-25-v2111-hybrid-acceptance.md](../benchmarks/2026-12-25-v2111-hybrid-acceptance.md)). SFT ~2.5k mẫu sửa rất tốt văn phong tiên hiệp, chống từ hiện đại, tuân thủ glossary, xưng hô và JSON repair, nhưng không tự bù thêm kiến thức điển cố/thành ngữ hiếm vượt quá nền 12B.

---

## 2. Khả năng train trực tiếp trên máy local

### 2.1 Cấu hình máy đã xác minh
- **GPU:** `NVIDIA GeForce RTX 4070 SUPER` — `12,282 MiB` VRAM (`sm_89`, `504 GB/s`, `220W TDP`, dense BF16 FP32-accumulate Tensor Core dòng consumer bị giới hạn ở **`~71.0–75.8 TFLOPS`**, ~`0.23×` A100).
- **CPU / RAM / Ổ cứng / OS:** `Intel Core i7-14700F` (20C/28T) | **`63.8 GiB` RAM** | `C:` NVMe SSD **`204.7 GiB` trống** | `D:` HDD `519.8 GiB` trống | **WSL2 `Ubuntu-24.04`** + CUDA `12.9`.
- **Trần VRAM khả dụng thực tế:** Windows/browser/IDE đang chiếm **`1.91 GiB`** ([2026-12-25-gemma4-26b-phase1-microbench.md](../benchmarks/2026-12-25-gemma4-26b-phase1-microbench.md)) → còn `10.08 GiB` lúc dùng bình thường; khi đóng hết app đồ họa và chạy trong WSL2 (`/dev/dxg`), trần an toàn cứng là **`11.0 – 11.5 GiB`**.

### 2.2 Bẫy bộ nhớ logits `262K` vocab & WDDM Shared RAM
- **Cross-Entropy thường trên Gemma (`V = 262,144`):** Chỉ riêng tensor logits ở `seq=4096/8192` đã tốn `8–24 GiB` → OOM ngay lập tức. **Bắt buộc dùng Unsloth Chunked Cross-Entropy** để kéo phần logits xuống **`~0.25–0.50 GiB`**.
- **Offload activation thông minh vs WDDM spill:** `use_gradient_checkpointing="unsloth"` offload activation sang `64 GB` RAM (nhanh, hao `<5%`). Ngược lại, nếu tổng VRAM vượt `~11.2–11.5 GiB`, driver Windows WDDM âm thầm tràn sang Shared GPU Memory qua PCIe (~`24–28 GB/s` vs `504 GB/s` → **chậm 5×–20×**).

### 2.3 Bảng ước tính VRAM & thời gian chạy (`bs=1`, `gc="unsloth"`, `adamw_8bit`, Chunked CE, `r=16`)

| Kịch bản train trên RTX 4070 SUPER 12 GB | VRAM đỉnh ước tính | Tổng token (`1.5–2.0 ep`) | Tốc độ ước tính | Thời gian liên tục | Đánh giá khả thi |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **`Gemma-4-12B-it` QLoRA 4-bit — `seq=8192`** *(dataset 3.1 giữ nguyên)* | **`11.4 – 12.6+ GiB`** | `25.0M – 33.4M` | `~25 – 60 tok/s` *(dính WDDM spill)* | **5 – 15+ ngày** | **KHÔNG KHẢ THI** |
| **`Gemma-4-12B-it` QLoRA 4-bit — `seq=4096`** *(re-chunk ~1,000 CJK/chunk)* | **`~9.8 – 11.2 GiB`** *(nhẹ hơn Gemma-3 nhờ encoder-free)* | `29.0M – 40.0M` *(tăng ~15–25% do lặp prefix)* | `~250 – 340 tok/s` | **`26 – 48 giờ`** | **MẤP MÉ CHẠY ĐƯỢC** *(phải đóng desktop, tắt Sysmem Fallback, test canary 5 step trước)* |
| **`Qwen3.5-9B` BF16 LoRA** *(chuẩn Unsloth khuyến cáo)* | **`~22+ GiB`** | `25.0M – 33.4M` | — | — | **KHÔNG KHẢ THI** |
| **`7B / 8B` Dense QLoRA 4-bit — `seq=8192`** *(tham chiếu)* | `~8.2 – 10.2 GiB` | `25.0M – 33.4M` | `~400 – 650 tok/s` | `12 – 25 giờ` | **CHẠY MƯỢT** *(nhưng `HY-MT1.5-7B` nền quá yếu để dịch truyện)* |

### 2.4 So sánh chi phí thực tế: Local vs Thuê GPU Cloud ngoài
- **Local (`Gemma-4-12B-it`, `seq=4096` QLoRA 4-bit):** **`26–48 giờ`** khóa kín GPU (`280–330W` cả máy ≈ **`$1.50 – $2.20` tiền điện**), bắt buộc cắt ngữ cảnh `4K`, chịu nhiễu 4-bit QLoRA và rủi ro sát trần VRAM.
- **Thuê `1× A100 40GB/80GB` (RunPod / Vast.ai, `~1.5–2.5 giờ`, `~$1.80 – $3.50`):** Không dính quota `NOT_ENOUGH_USAGE_HISTORY` của GCP, train được **`Gemma-4-12B-it` BF16 LoRA `seq=8192`** (hoặc train thẳng **`Gemma-4-26B-A4B`** bằng pipeline sẵn có), không khóa máy cá nhân.

---

## 3. Kế hoạch triển khai nếu quay lại làm sau này

### Bước 0 — Kiểm chứng lại nền `Gemma-4-12B-it` dưới `v2.11.2` (`$0`, ~15 phút)
Chạy lại `Gemma-4-12B-it` Q4_K_XL trên `llama-server b13689` + `v2.11.2` (`28,815` CJK logit bias + chunking + compact glossary) trên `Ch.4..8` và `Ch.84–85` để đo `tok/s` thật, điểm Blind Judge sau khi sạch CJK và khả năng chịu chương dài trước khi tốn công train.

### Bước 1 — 3 chỉnh sửa nhỏ trên bộ tooling `tools/phase3_sft/` (tái sử dụng dataset Step 3.1)
1. **`tools/phase3_sft/train_sft.py`:** tham số hóa `EXPECTED_2D_TARGET_COUNT` theo `config.json` của `google/gemma-4-12B-it` (thay vì hardcode `205` của `26B-A4B`), thêm cờ `--load-in-4bit` (`False` khi train BF16 LoRA trên Cloud), đặt `r=16, lora_alpha=32, lora_dropout=0.05`, `lr=1e-4` (BF16) hoặc `1.5e-4` (QLoRA 4-bit), `epochs=2.0`, `effective_batch=16`, `packing=False`, `train_on_responses_only` giữ marker `<|turn>user\n` / `<|turn>model\n`, **loại trừ** projector đa phương thức, `embed_tokens`, `lm_head`.
2. **Xuất model (ưu tiên Merge → Requantize):** Merge LoRA vào BF16 rồi quantize sang `Q4_K_M` / `UD-Q4_K_XL` (đỉnh ổ cứng tạm trên `C:` NVMe ~`95–102 GiB`, còn `204.7 GiB` trống) để đạt `0%` suy hao `--lora`. *(Nếu dùng runtime `.lora.gguf`, sửa `tools/convert_gemma4_lora.py` đọc tự động `general.architecture` và kiểm tra lớp global `K=V`.)*
3. **`src/dich_truyen_agent/orchestrator/runners/llama_server.py`:** bỏ cờ MoE (`--moe-cache-fit`, `--n-cpu-moe`) và đặt `--llama-mtp-model none` khi chạy model dense.

### Bước 2 — Cấu hình bắt buộc nếu muốn thử train trực tiếp trên local (WSL2 Ubuntu 24.04)
- `%USERPROFILE%\.wslconfig`: đặt `memory=48GB` (mặc định WSL2 chỉ cấp 50% = 32 GB).
- **NVIDIA Control Panel → Manage 3D Settings → CUDA - Sysmem Fallback Policy = `Prefer No Sysmem Fallback`** và `PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True`.
- Lưu HF cache, dataset và checkpoint trong filesystem Linux native `~/phase3_train/` (không đặt trên `/mnt/c` hoặc `/mnt/d`).
- Giới hạn `nvidia-smi -pl 175` (~80% TDP) khi chạy dài để mát/êm (`<5%` giảm tốc).
- Re-chunk dataset về `seq <= 4096` (`sft_chunk_target_cjk ≈ 1000`, giữ nguyên holdout), đóng app desktop, chạy canary 5 step trước (`peak_vram_gib <= 10.8 GiB`, `tok/s >= 220`), checkpoint mỗi `100` step (`save_total_limit=3`).

---

## 4. Điểm chưa chắc chắn & Tài liệu tham chiếu

### Điểm cần xác minh nếu quay lại triển khai
1. **Xuất xứ file `gemma-4-12b-it` trong benchmark cũ:** `tools/local_llm_shortlist.yaml` không lưu HF repo ID hay tên file GGUF cụ thể. Cần kiểm tra `config.json` của `google/gemma-4-12B-it` (`vocab_size`, lớp global `K=V`) trước khi viết code chuyển đổi.
2. **Biên VRAM thực tế của `Gemma-4-12B-it` ở `seq=4096` (`±0.8 GiB`):** Cần xác nhận bằng canary 5 step thực tế trên `unsloth==2026.12.16`.
3. **Chưa có benchmark công khai ZH→VI tiên hiệp ở quy mô ~2.5k mẫu:** Trần `8.2–8.6` được tổng hợp từ điểm thành phần thực đo trên `books/kiem-lai` và tài liệu SFT dịch văn học (WMT Literary / Chapter-to-Chapter Translation).

### Nguồn nội bộ
- [2026-12-24-local-llm-shortlist-kiem-lai.md](../benchmarks/2026-12-24-local-llm-shortlist-kiem-lai.md)
- [2026-12-25-gemma4-26b-phase1-microbench.md](../benchmarks/2026-12-25-gemma4-26b-phase1-microbench.md)
- [2026-12-25-gemma4-26b-step30-lora-smoketest.md](../benchmarks/2026-12-25-gemma4-26b-step30-lora-smoketest.md)
- [2026-12-25-v2111-hybrid-acceptance.md](../benchmarks/2026-12-25-v2111-hybrid-acceptance.md)
- [2026-12-26-phase3-gcp-build-report-and-resume-runbook.md](2026-12-26-phase3-gcp-build-report-and-resume-runbook.md)

### Nguồn bên ngoài
- [Hugging Face `google/gemma-4-12B-it`](https://huggingface.co/google/gemma-4-12B-it)
- [Unsloth Documentation (VRAM / Gemma 4 / Qwen3.5 / Long-Context)](https://docs.unsloth.ai/)
- [Unsloth `gemma-3-12b-it-GGUF`](https://huggingface.co/unsloth/gemma-3-12b-it-GGUF)
- [Unsloth `Qwen3.5-9B-GGUF`](https://huggingface.co/unsloth/Qwen3.5-9B-GGUF)
- [Tencent `HY-MT1.5-7B` HF Model Card](https://huggingface.co/tencent/HY-MT1.5-7B)
