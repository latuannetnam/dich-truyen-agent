# Design: Phase 3 — Pipeline Dựng Dataset SFT Tiên Hiệp Chuẩn `v2.11.2` (Bước 3.1) & Huấn Luyện 2D Dense QLoRA Trên Vertex AI `1 × A100 40GB` Spot (Bước 3.2)

- **Ngày tạo:** 2026-12-25
- **Tác giả:** Antigravity / Pair Programming
- **Trạng thái:** Chờ phê duyệt đặc tả (Pending Spec Review)
- **Nền tảng runtime tương thích:** `v2.11.2` (toàn bộ công cụ offline đặt tách biệt dưới `tools/phase3_sft/`, **không** sửa kiến trúc runtime `src/dich_truyen_agent/`; nếu sau nghiệm thu cần đổi cấu hình mặc định runtime thì mới nâng đồng bộ `pyproject.toml`, `src/dich_truyen_agent/__init__.py`, `ARCHITECTURE.md`, và `.harness/source/` lên `v2.11.3`)
- **Tài liệu liên kết:**
  - Đặc tả `v2.11.2` & Step 3.0: [2026-12-25-v2112-mechanical-hardening-and-step30-lora-gate-design.md](./2026-12-25-v2112-mechanical-hardening-and-step30-lora-gate-design.md)
  - Báo cáo Step 3.0 & `Ch.1081` (`v2.11.2`): [2026-12-25-gemma4-26b-step30-lora-smoketest.md](../../benchmarks/2026-12-25-gemma4-26b-step30-lora-smoketest.md)
  - Báo cáo nghiệm thu `v2.11.1`: [2026-12-25-v2111-hybrid-acceptance.md](../../benchmarks/2026-12-25-v2111-hybrid-acceptance.md)
  - Báo cáo sẵn sàng Google Cloud Pha 3: [2026-12-25-gemma4-26b-phase3-gcp-finetuning-readiness.md](../../research/2026-12-25-gemma4-26b-phase3-gcp-finetuning-readiness.md)

---

## 1. Bối Cảnh Thực Chứng & Mục Tiêu

Các kết quả đo đạc sau `v2.11.1`, `v2.11.2` và **Step 3.0 (`GO`)** đã khóa cứng bức tranh kỹ thuật trước khi chi bất kỳ khoản credit Google Cloud nào:

- **Phần cơ học & runtime LoRA đã giải quyết (`$0`):**
  - `v2.11.2` trên `Ch.1081`: `cjk_logit_bias_tokens = 28,815`, `tr_cjk = 0`, `tr_foreign_ea = 0`, `prompt_tokens = 10,872 / 10,685 / 10,627` (`0` chunk bị clamp `2048`), continuation KV-cache **`63.18% / 63.53%`** (tổng `34.52%`), `chapter_escalated = 0`, `chunk_escalated = 0`.
  - Step 3.0 (`llama-server b13689`, `--moe-cache-fit --moe-cache-cpu-share 0.90`, `n_ctx = 16384`): **2D Dense LoRA `r=64`** (`205` target tensors, `141.8 MB`) đạt **`87.22 tok/s`** decode (ngang baseline `86.95 tok/s`); **MTP OFF (`--llama-mtp-model none`)** giữ **`84.54 tok/s`** (`+375 MiB` MoE cache, prefill `+75.9%`); **3D MoE Experts (`r=8`)** tụt còn **`27.68 tok/s`** (`-68.2%`) nên bị loại hoàn toàn khỏi nhánh runtime `--lora`.
- **Khoảng cách duy nhất còn lại:** Điểm **Blind Judge** của model base (`6.58` ở `Ch.84–85`, `6.07` ở `Ch.1075–1084` so với `8.79–9.00` của `agy`) đến từ chất lượng văn phong văn học (câu còn sát chữ Hán, suy luận chủ ngữ/đại từ ẩn cổ phong, xử lý thành ngữ).

**Mục tiêu kép của đặc tả này (Bước 3.1 + Bước 3.2):**
1. **Bước 3.1 (Local, `$0`):** Dựng tập dữ liệu SFT chuyên biệt **Tiên hiệp / Cổ phong** (`~2,520` mẫu: `~1,200` single-shot + `~1,200` multi-chunk `kiem-lai` + `~120` mẫu `repair_lines` JSON) bám đúng định dạng prompt `v2.11.2`, có **khóa chống rò rỉ Holdout tuyệt đối** và gióng đoạn có kiểm chứng độ tin cậy.
2. **Bước 3.2 (Vertex AI `1 × A100 40GB` Spot + Nghiệm thu A/B Local):** Đóng gói container Unsloth Gemma 4 ghim phiên bản qua **Cloud Build**, qua **cổng Canary `10` steps** (đo `peak_vram_gib`, chốt `r=64` hay `r=32`, kiểm chứng lưu/đọc GCS và chuyển đổi vòng khép kín qua `tools/convert_gemma4_lora.py` → `llama-server --lora`), sau đó chạy Full SFT tự khôi phục Spot và nghiệm thu A/B trên 3 lát cắt Holdout sạch tại local.

*(Lưu ý: Bước 3.3 DPO on-policy chỉ được mở có điều kiện dựa trên ngưỡng điểm Blind Judge của Bước 3.2 — xem §5.)*

---

## 2. Cấu Trúc Mô-đun (`tools/phase3_sft/`)

Toàn bộ công cụ Phase 3 được tách thành mô-đun offline độc lập dưới `tools/phase3_sft/`, tái sử dụng các hàm định dạng/kiểm định từ `src/dich_truyen_agent/` (không thay đổi logic runtime):

| Đường dẫn | Trách nhiệm chính |
| :--- | :--- |
| `tools/phase3_sft/__init__.py` | Package marker và hằng số dùng chung (`HOLD_OUT_SEED = 20261225`, `MAX_SAMPLE_EST_TOKENS = 7900`). |
| `tools/phase3_sft/holdout.py` | Định nghĩa vùng cấm Holdout cứng, xác thực chống rò rỉ (kể cả qua `prev_tail`), và chia `train`/`val` theo nhóm nguyên chương (`chapter-grouped split`). |
| `tools/phase3_sft/glossary_slice.py` | Tra cứu snapshot glossary gần nhất `<= chapter_id` từ `checkpoints/glossary-snapshots/chapter-NNNN.yaml` (fallback `glossary.yaml` nếu bộ ngắn chỉ có 1 snapshot) và xuất `_format_local_glossary_compact`. |
| `tools/phase3_sft/aligner.py` | Thuật toán gióng đoạn đơn điệu bằng quy hoạch động (**Monotonic DP Paragraph Aligner**) khớp biên chunk `raw` của `kiem-lai` với các đoạn văn bản dịch tương ứng. |
| `tools/phase3_sft/repair_synth.py` | Sinh `~120` mẫu `repair_lines` JSON (`~5%`) bằng cách tiêm lỗi thực tế có kiểm soát và xác thực vòng khép kín bằng `_apply_line_patches` + `verify_chunk_translation`. |
| `tools/phase3_sft/build_dataset.py` | CLI chính của Bước 3.1: đọc chỉ-đọc `books/*`, áp bộ lọc chất lượng, xuất `.tmp/phase3_sft/train.jsonl`, `.tmp/phase3_sft/val.jsonl`, và `.tmp/phase3_sft/manifest.json`. |
| `tools/phase3_sft/docker/Dockerfile` | Image container ghim phiên bản `torch`, `unsloth`, `transformers`, `peft`, `trl`, `bitsandbytes`, `safetensors` hỗ trợ Gemma 4, build trên Cloud Build. |
| `tools/phase3_sft/train_sft.py` | Script huấn luyện Unsloth QLoRA chạy bên trong Vertex AI (`--mode canary` / `--mode full`), khóa chính xác `205` module 2D Dense, bật `train_on_responses_only`, tự khôi phục checkpoint Spot từ GCS. |
| `tools/phase3_sft/submit_vertex_job.py` | CLI điều phối Cloud Build, upload dataset lên GCS cùng vùng, nộp job Vertex AI (`SPOT` + `timeout` cứng), và `--pull-and-convert` tải checkpoint về gọi `tools/convert_gemma4_lora.py`. |
| `tools/phase3_sft/eval_holdout_ab.py` | CLI nghiệm thu A/B local trên 3 lát cắt Holdout (`--hybrid-glossary-mode off`), đo QA/tốc độ/MTP acceptance và chuẩn bị bundle Blind Judge. |

---

## 3. Chi Tiết Bước 3.1 — Dataset Builder, Gióng Đoạn, `repair_lines` & Khóa Holdout (`$0` Local)

### 3.1. Vùng cấm Holdout cứng (Hard Exclusion Zones)
- **Nguyên tắc Forward-Only:** `books/*` chỉ mở chế độ đọc (`read-only`). Toàn bộ dataset đầu ra chỉ ghi vào `.tmp/phase3_sft/` (đã gitignored).
- **Danh sách chương cấm tuyệt đối (áp cho cả `raw`, `assistant`, lẫn `prev_tail`):**
  - `books/kiem-lai`: cấm **`Ch.1–20`**, **`Ch.74–95`**, **`Ch.1065–1095`** (`73` chương: `20 + 22 + 31`, bao trọn `Ch.4–8`, `Ch.84–85`, `Ch.1075–1084` cùng vùng đệm `±10` chương).
  - `books/gou-zai-chu-sheng-mo-men-dang-ren-cai`: cấm **`Ch.1494–1543`** (`50` chương cuối làm tập kiểm chứng ngoại suy ngoài `kiem-lai`).
- **Chống trùng lặp:** Loại trừ `books/khai-cuc-hoang-co-thanh-the-v29-exact` (chỉ đọc bản `books/khai-cuc-hoang-co-thanh-the`).
- Hàm `assert_no_holdout_leak(records)` trong `holdout.py` kiểm tra toàn bộ `train.jsonl` và `val.jsonl` trước khi ghi đĩa; phát hiện bất kỳ `(book, chapter_id)` hoặc nguồn `prev_tail` nào nằm trong vùng cấm thì dừng ngay (`ValueError`).

### 3.2. Định dạng mẫu ChatML & Kỷ luật prompt `v2.11.2`
Mỗi dòng trong `train.jsonl` và `val.jsonl` là 1 object JSON theo schema:
```json
{
  "id": "kiem-lai:ch0123:c1",
  "task": "translate_single | translate_chunk0 | translate_cont | repair_json",
  "book": "kiem-lai",
  "chapter_id": 123,
  "chunk_idx": 1,
  "est_total_tokens": 6420,
  "messages": [
    {"role": "system", "content": "..."},
    {"role": "user", "content": "..."},
    {"role": "assistant", "content": "..."}
  ]
}
```
- **Khớp tuyệt đối runtime `v2.11.2`:**
  - Tái sử dụng `_format_style_block`, `_format_local_glossary_compact`, khối `YÊU CẦU ĐỊNH DẠNG`, và ngưỡng `STATIC_SYSTEM_GLOSSARY_MAX_CHARS = 18_000` từ `src/dich_truyen_agent/orchestrator/runners/llama_server.py` và `hybrid.py`.
  - Khi độ dài compact glossary `<= 18,000` ký tự: đặt `### Glossary Context` trong `system` (khớp cache prefix tĩnh). Khi `> 18,000`: chuyển xuống `user`.
  - Với `task == "repair_json"`: dùng đúng `system_prompt` và `user_content` của `LlamaServerRunner.repair_lines`.
- **Snapshot glossary theo thời điểm:** `glossary_slice.py` tìm file `checkpoints/glossary-snapshots/chapter-NNNN.yaml` có số chương lớn nhất **`<= chapter_id`**, sau đó lọc theo thuật ngữ thực sự xuất hiện trong `raw` của chương/chunk để không nhồi thuật ngữ tương lai. Với các bộ ngắn chỉ có `chapter-0001.yaml`, fallback sang `glossary.yaml` của bộ đó.
- **Trần độ dài token:** Tính `est_total_tokens = _estimate_prompt_tokens(system + user + assistant)`; chỉ giữ các mẫu có **`est_total_tokens <= 7,900`** (chừa dư địa an toàn dưới `max_seq_length = 8,192`).

### 3.3. Nhánh Single-shot 1–1 (`~1,200` mẫu)
- **Nguồn:** `gou-zai-chu-sheng-mo-men-dang-ren-cai` (`Ch.1–1493`) và 4 bộ Tiên hiệp ngắn (`khai-cuc-hoang-co-thanh-the`, `kiem-dao-de-nhat-tien`, `tien-cong-khai-vat`, `van-co-de-nhat-than` — `100` chương).
- **Điều kiện lọc cứng:**
  1. `800 <= raw_cjk <= 4,000`.
  2. `0` ký tự Đông Á sót trong bản dịch (`FOREIGN_EAST_ASIAN_RE`).
  3. `2.50 <= vi_body_chars / raw_cjk <= 5.80`.
  4. Ngoặc kép cong `“...”` cân bằng (`quote_unbalanced == False`).
  5. `rejected_alias_count == 0`.
  6. Dòng 1 bản dịch khớp `# Chương <chapter_id>: <tiêu đề>` và dòng 2 trống.
- **`prev_tail`:** Lấy `2,500` ký tự cuối của chương `N - 1` (khi chương `N - 1` tồn tại, hợp lệ và **không** thuộc vùng Holdout); với xác suất cố định **`20%`** (theo `random.Random(20261225)`), đặt `prev_tail = ""` để model học vững cả trạng thái mở đầu không có ngữ cảnh trước.
- Nếu số chương đạt chuẩn của `gou-zai` + 4 bộ ngắn vượt `1,200`, lấy mẫu phân tầng đều theo vị trí chương (đầu/giữa/cuối truyện, giữ toàn bộ mẫu hợp lệ từ 4 bộ ngắn để đa dạng giọng văn).

### 3.4. Nhánh Multi-chunk `kiem-lai` & Monotonic DP Paragraph Aligner (`~1,200` mẫu)
- **Tỷ lệ mục tiêu:** `~40%` `translate_chunk0` (`~480` mẫu) + `~60%` `translate_cont` (`~720` mẫu).
- **Bước chia `raw`:** Dùng trực tiếp `split_chapter_into_semantic_chunks(raw_text, target_cjk=3500)` để khớp đúng biên chunk runtime `v2.11.2`.
- **Thuật toán Monotonic DP Paragraph Aligner (`aligner.py`):**
  - Tách `raw_paras` (`P` đoạn sau khi bỏ dòng tiêu đề gốc trùng ở dòng đầu) và `vi_paras` (`Q` đoạn sau dòng tiêu đề `# Chương ...`). Loại chương ngay nếu `Q < K * 3` (`K` là số chunk `raw`).
  - Với `K` chunk `raw` có biên đoạn tích lũy `0 = p_0 < p_1 < ... < p_{K-1} < p_K = P`, tìm chuỗi biên đoạn Việt đơn điệu `0 = q_0 < q_1 < ... < q_{K-1} < q_K = Q` cực đại hóa:
    - **Điểm neo tại mỗi biên `(p_m, q_m)`:**
      - `+4.0` nếu cả hai phía ngay sát biên (`raw_paras[p_m - 1]` / `vi_paras[q_m - 1]` hoặc đoạn ngay sau biên) đều là dòng phân cảnh `————`.
      - `+0.0 .. +3.0` theo tỷ lệ Jaccard/recall của các cặp thuật ngữ glossary (`raw_term` ↔ `vi_translation`) xuất hiện ở đoạn cuối chunk `m` và đoạn đầu chunk `m + 1`.
      - `+1.0` nếu trạng thái mở thoại (`“` / `「`) ở `raw_paras[p_m]` khớp với `vi_paras[q_m]`.
    - **Điểm tương thích tỷ lệ chunk `m`:** Phạt `-w * ((r_m - mu_chapter) / mu_chapter)^2` với `r_m = vi_chunk_chars / raw_chunk_cjk`, `mu_chapter = vi_total_chars / raw_total_cjk`, `w = 6.0`.
- **Cổng từ chối chunk không chắc chắn:** Loại bỏ riêng chunk `m` nếu bất kỳ điều kiện nào sai:
  1. `r_m` nằm ngoài `[2.60, 5.80]` hoặc lệch **`> 30%`** so với `mu_chapter`.
  2. `FOREIGN_EAST_ASIAN_RE` trong chunk `> 0`.
  3. Ngoặc kép cong không cân bằng (`quote_unbalanced == True`).
  4. `rejected_alias_count > 0` hoặc `len(missing_terms) > 1`.
  5. `est_total_tokens > 7,900`.
- **Định dạng đầu ra:**
  - `m == 0` (`translate_chunk0`): `is_continuation = False`, `assistant` mở đầu bằng `# Chương <cid>: <Tiêu đề>` + dòng trống + nội dung chunk `0`; `prev_tail = 2,500` ký tự cuối chương `cid - 1` (hoặc `""` với tỷ lệ `20%` / khi `cid - 1` thuộc Holdout).
  - `m > 0` (`translate_cont`): `is_continuation = True`, `assistant` **không** lặp tiêu đề chương; `prev_tail = 1,500` ký tự cuối của chunk Việt `m - 1`.

### 3.5. Nhánh `repair_lines` JSON (`~120` mẫu, `~5%` tổng tập)
- **Mục tiêu:** Vì `llama-server` dùng chung 1 slot LoRA cho cả `translate_text` lẫn `repair_lines`, trộn `~5%` mẫu JSON bảo vệ khả năng tự vá lỗi (từng cứu `2/3` chunk `Ch.1081`).
- **4 dạng lỗi tiêm tất định** (`~30` mẫu mỗi dạng, rút từ các chương/chunk sạch ngoài Holdout, `random.Random(20261225)`):
  1. **Mất/lệch ngoặc kép:** xóa `”` cuối dòng thoại hoặc thay `“...”` bằng `"..."`.
  2. **Lỗi từ cấm / đại từ hiện đại:** thay 1 thuật ngữ chuẩn bằng `rejected_aliases` hoặc chèn 1 đại từ hiện đại (`tôi`, `anh ấy`, `cô ta`) vào lời thoại/tự sự.
  3. **Sót Hán tự:** thay ngược 1 thuật ngữ Việt trong dòng về dạng chữ Hán gốc.
  4. **Thiếu thuật ngữ (`missing_terms`):** thay 1 bản dịch thuật ngữ glossary bằng cụm mô tả chung để kích hoạt nhánh `candidate_line_nos`.
- **Định dạng & xác thực vòng khép kín:**
  - Dựng đúng `system_prompt` và `user_content` của `LlamaServerRunner.repair_lines`.
  - Nhãn `assistant`: `json.dumps({"patches": [{"line": <int>, "text": "<dòng sạch>"}]}, ensure_ascii=False)`.
  - Trước khi chấp nhận mẫu: bắt buộc áp `_apply_line_patches(broken, patches)` phải khôi phục chính xác bản dịch sạch và vượt `verify_chunk_translation` (`0` lỗi).

### 3.6. Tách `train.jsonl` / `val.jsonl`
- Tách **`~100` mẫu** vào `val.jsonl` theo **nhóm nguyên chương (chapter-grouped split)** (`seed = 20261225`) sao cho mọi chunk của cùng một `(book, chapter_id)` chỉ thuộc duy nhất `train` hoặc `val`.
- Giữ tỷ lệ tương đồng giữa `train` (`~2,420` mẫu) và `val` (`~100` mẫu): `~47.5%` single-shot, `~47.5%` multi-chunk `kiem-lai`, `~5%` `repair_json`.
- `manifest.json` ghi lại: tổng số mẫu theo `task`/`book`, phân vị token (`p50`, `p90`, `p99`, `max`), danh sách vùng cấm Holdout, hash SHA-256 của `train.jsonl` & `val.jsonl`, và số lượng mẫu bị loại theo từng lý do lọc.

---

## 4. Chi Tiết Bước 3.2 — Huấn Luyện 2D Dense QLoRA Trên Vertex AI (`1 × A100 40GB` Spot) & Cổng Canary

### 4.1. Đóng gói Container cố định qua Cloud Build (`tools/phase3_sft/docker/Dockerfile`)
- Dùng `gcloud builds submit` build và đẩy image trực tiếp lên Artifact Registry cùng vùng (`<GCP_REGION>-docker.pkg.dev/<GCP_PROJECT_ID>/phase3-sft/unsloth-gemma4:v1`).
- Ghim phiên bản cố định (`torch`, `unsloth`, `transformers`, `peft`, `trl`, `bitsandbytes`, `safetensors`, `accelerate`) tương thích kiến trúc `gemma4` — **không** `pip install` động lúc Spot VM khởi động (rút thời gian khởi chạy xuống `< 60s` và tránh xung đột gói làm tốn tiền `A100`).
- Mọi giá trị `<GCP_PROJECT_ID>`, `<GCP_REGION>`, `<GCP_BUCKET_URI>`, `<AR_REPO>` truyền qua cờ CLI hoặc biến môi trường `.env` (gitignored); tuyệt đối không hardcode trong mã nguồn.

### 4.2. Khóa chính xác `205` module 2D Dense & Loss Masking (`train_sft.py`)
- **Mô hình nền:** `unsloth/gemma-4-26B-A4B-it-bnb-4bit` (`dtype=torch.bfloat16`, `load_in_4bit=True`, `max_seq_length=8192`).
- **Bộ lọc target modules cứng (tránh bẫy `vision_tower` & `experts`):**
  - Quét `model.named_modules()`, thu thập các module Linear/Linear4bit có tên khớp:
    `r"(?:^|\.)language_model\.layers\.\d+\.(?:self_attn\.(?:q|k|v|o)_proj|mlp\.(?:gate|up|down)_proj)$"`
  - Chỉ dùng fallback không tiền tố `language_model.` nếu xác nhận cây module không chứa `vision_tower`.
  - Chặn cứng nếu bất kỳ module nào được chọn chứa `vision_tower`, `embed_vision`, `audio_tower`, hoặc `experts`.
  - **`assert len(target_module_names) == 205` trước khi khởi tạo LoRA/PEFT** (khớp 1–1 với `25 × 7 + 5 × 6 = 205` tensor 2D của `tools/convert_gemma4_lora.py`).
- **Chat template & Response-only Loss Masking:**
  - Format `messages` theo đúng chat template của Gemma 4 (khớp template mà `llama-server /v1/chat/completions` sinh ra).
  - Bật **`train_on_responses_only`** (mask `-100` trên toàn bộ token `system` và `user`; chỉ tính cross-entropy loss trên token của `assistant` + token kết thúc lượt `<end_of_turn>`).
- **Siêu tham số SFT (ưu tiên giữ KL gần base để bảo toàn MTP acceptance):**
  - `lora_dropout = 0.0`, `bias = "none"`, `use_gradient_checkpointing = "unsloth"`
  - `packing = False`, `per_device_train_batch_size = 1`, `gradient_accumulation_steps = 16` (effective batch = `16`)
  - `optim = "adamw_8bit"`, `learning_rate = 5e-5`, `lr_scheduler_type = "cosine"`, `warmup_ratio = 0.05`, `weight_decay = 0.01`, `max_grad_norm = 1.0`
  - `num_train_epochs = 1.5` (`~225–240` optimizer steps với `~2,420` mẫu train)
  - `bf16 = True`, `fp16 = False`, `seed = 20261225`

### 4.3. Cổng Canary Bắt Buộc (`--mode canary`, `10` steps, `timeout = 1800s`)
Chặn cứng `--mode full` cho tới khi Canary xác nhận đủ 4 điều kiện trên đúng `a2-highgpu-1g` (`1 × A100 40GB`, `SPOT`):
1. **Đúng `205` target modules**, `0` `vision_tower`/`experts`.
2. **Đo trần VRAM thực tế với mẫu dài nhất:** sắp xếp `16` mẫu dài nhất (`7,500–7,900` tokens) chạy trước, đo `peak_vram_gib = torch.cuda.max_memory_allocated() / 1024**3`:
   - Thử **`r = 64, lora_alpha = 64`** trước: nếu `peak_vram_gib <= 35.5 GiB` và `0` OOM → chốt `(rank=64, max_seq_length=8192)`.
   - Nếu `> 35.5 GiB` hoặc OOM → tự động thử lại ngay trong Canary ở **`r = 32, lora_alpha = 32`** (và nếu vẫn `> 35.5 GiB` thì hạ `max_seq_length = 6144`).
   - Ghi cấu hình thắng cùng `peak_vram_gib`, `step_seconds`, và `loss` ban đầu vào `<GCS_BUCKET_URI>/phase3_sft/<run_id>/canary_report.json`.
3. **Lưu và đọc lại checkpoint trên GCS** thành công.
4. **Kiểm chứng vòng khép kín ở local (`$0`):** `submit_vertex_job.py --pull-and-convert` tải checkpoint Canary về `.tmp/phase3_sft/artifacts/`, chạy `tools/convert_gemma4_lora.py` xuất file `.lora.gguf`, và nạp thử qua `llama-server --lora` trên cổng `1239` dịch thông 1 đoạn mẫu.

### 4.4. Full SFT & Chống mất tiến độ Spot (`--mode full`, `timeout = 18000s`)
- **Cấu hình máy:** `a2-highgpu-1g` (`1 × NVIDIA_TESLA_A100` 40GB, `scheduling.strategy = SPOT`), ưu tiên `--region asia-southeast1` (cho phép chuyển sang `us-central1` / `europe-west4` khi hết dung lượng Spot).
- **Trần thời gian cứng:** `timeout = 1800s` (Canary) và `timeout = 18000s` (Full SFT — `5` giờ) ngăn chặn rủi ro job treo đốt credit.
- **Checkpoint & tự động Resume:**
  - `save_steps = 25`, `save_total_limit = 3`, `eval_strategy = "steps"`, `eval_steps = 50`, `load_best_model_at_end = True`, `metric_for_best_model = "eval_loss"`.
  - Khi worker Spot bị thu hồi và Vertex AI khởi động lại, `train_sft.py` tự quét `checkpoint-*` mới nhất trên `/gcs/<bucket>/phase3_sft/<run_id>/checkpoints/` và truyền `resume_from_checkpoint=<latest>`.
- **Xuất artifact cuối:** Lưu `final_adapter/adapter_model.safetensors`, `adapter_config.json`, `training_metrics.json`. Tại local, chạy:
  ```powershell
  uv run python -m tools.phase3_sft.submit_vertex_job --pull-and-convert --run-id <run_id> --out-gguf "%USERPROFILE%\.local\llama-server\models\gemma-4-26B-A4B-tien-hiep-sft-v1.lora.gguf"
  ```
  (Gọi trực tiếp `tools/convert_gemma4_lora.py` thay cho `convert_lora_to_gguf.py` của `llama.cpp`.)

---

## 5. Nghiệm Thu A/B Local & Tiêu Chí Quyết Định Bước 3.3 (`eval_holdout_ab.py`)

Chạy cục bộ trên clone tạm dưới `.tmp/phase3_eval/` (tự dọn sau khi hoàn tất, `books/*` chỉ đọc, `--hybrid-glossary-mode off` với snapshot cố định để tốn `0` token `agy` mining):

- **3 lát cắt Holdout bắt buộc:**
  1. `kiem-lai` `Ch.84–85` (`2` chương vừa, đối chiếu trực tiếp với `v2.11.1`).
  2. `kiem-lai` `Ch.1075–1084` (`10` chương dài, đối chiếu trực tiếp với `v2.11.1` và `v2.11.2 Ch.1081`).
  3. `gou-zai` `Ch.1500–1504` (`5` chương trong vùng Holdout `Ch.1494–1543`, kiểm chứng tổng quát hóa sang bộ Tiên hiệp khác).
- **2 cấu hình chính (+ 1 nhánh dự phòng tự động):**
  - Nhánh A (Base): `v2.11.2` không `--llama-lora`.
  - Nhánh B (SFT + MTP ON): `v2.11.2` + `--llama-lora <sft.lora.gguf>`.
  - Nhánh C (Tự động kích hoạt nếu Nhánh B có `mtp_accept_pct < 22%` hoặc `avg_decode_tok_s < 65.0`): `v2.11.2` + `--llama-lora <sft.lora.gguf> --llama-mtp-model none`.
- **Tiêu chí đạt (Pass Gate):**
  - `0` lỗi QA cứng (`0` sót ký tự Đông Á, `0` `dropped_content`, `0` lỗi parse JSON `repair_lines`).
  - `avg_decode_tok_s >= 65.0`.
  - `chapter_escalated`: `<= 1/10` trên `Ch.1075–1084` và `== 0` trên `Ch.84–85` + `gou-zai` `Ch.1500–1504`.
  - Điểm **Blind Judge** (chấm mù đối xứng qua `agy`):
    - `kiem-lai` `Ch.84–85`: `>= 7.60` (baseline `v2.11.1`: `6.58`).
    - `kiem-lai` `Ch.1075–1084`: `>= 7.30` (baseline `v2.11.1`: `6.07`).
- **Quy tắc đóng Phase 3 vs mở Bước 3.3 (DPO on-policy):**
  - Nếu Blind Judge trung bình đạt **`>= 8.00`** trên cả `Ch.84–85` lẫn `Ch.1075–1084` (và `gou-zai` `Ch.1500–1504` cải thiện rõ so với Base) → **chốt hoàn tất Phase 3**, không cần chạy thêm Bước 3.3 DPO.
  - Nếu đạt ngưỡng Pass Gate nhưng nằm trong khoảng **`[7.30, 8.00)`** với lỗi tập trung vào văn phong/đại từ lặp lại → chuyển sang thiết kế **Bước 3.3 (DPO/ORPO on-policy)**, sinh `rejected` trực tiếp từ chính bản SFT (không sinh từ base) để giữ ổn định MTP acceptance.
- Lưu báo cáo đã khử thông tin nhạy cảm tại `docs/benchmarks/2026-12-25-gemma4-26b-phase3-sft-acceptance.md` (hoặc ngày nghiệm thu thực tế).

---

## 6. Kiểm Thử, Bảo Mật & Vệ Sinh Đường Dẫn

- **Unit tests (không yêu cầu GPU hay tài khoản GCP thật):**
  - `tests/test_phase3_holdout.py`: xác nhận chặn toàn bộ `73` chương `kiem-lai` và `50` chương `gou-zai` kể cả khi xuất hiện ở `prev_tail`, và `train`/`val` không chia cắt cùng chương.
  - `tests/test_phase3_glossary_slice.py`: xác nhận chọn snapshot gần nhất `<= chapter_id` (không rò thuật ngữ tương lai) và format compact khớp `_format_local_glossary_compact`.
  - `tests/test_phase3_aligner.py`: kiểm chứng DP alignment khớp biên trên dữ liệu giả lập có divider `————`, glossary anchors, thoại `“...”`, và từ chối chunk lệch tỷ lệ `> 30%` hoặc `missing_terms > 1`.
  - `tests/test_phase3_repair_synth.py`: xác nhận cả 4 dạng lỗi đều tạo JSON hợp lệ và `_apply_line_patches` khôi phục nguyên bản sạch `100%`.
  - `tests/test_phase3_build_dataset.py`: xác nhận schema ChatML, ngưỡng `STATIC_SYSTEM_GLOSSARY_MAX_CHARS = 18_000`, trần `est_total_tokens <= 7,900`, tỷ lệ `5%` `repair_json`, và tính tất định theo seed.
  - `tests/test_phase3_train_sft_helpers.py`: dựng cây module giả lập giống Gemma 4 (có cả `vision_tower`, `embed_vision`, `audio_tower`, `experts`, `25` SWA layers, `5` Global `K=V` layers) và khẳng định hàm lọc trả đúng `205` module, đồng thời kiểm thử logic tự hạ `r=64 → r=32 → seq_len=6144` theo `peak_vram_gib`.
  - `tests/test_phase3_submit_vertex_job.py`: mock `gcloud` / Vertex payload kiểm tra `SPOT`, `timeout` cứng (`1800s` / `18000s`), cổng chặn `--mode full` khi thiếu `canary_report.json` hợp lệ, và không lộ biến bí mật trong log.
- **Chất lượng & vệ sinh repo:** Mọi file mới dưới `tools/phase3_sft/` và `tests/test_phase3_*.py` phải vượt `ruff check`, `ruff format --check`, `pytest -q`, `tools/sync_harness_adapters.py --check`, và `tools/check_privacy_hygiene.py`.
- **Bảo vệ thông tin nhạy cảm:** Tuyệt đối không commit `GCP_PROJECT_ID`, `GCP_BILLING_ACCOUNT_ID`, `GCP_BUCKET_URI`, email, số dư credit hoặc đường dẫn tuyệt đối cá nhân.
