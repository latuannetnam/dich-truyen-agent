# Báo Cáo Sẵn Sàng Google Cloud & Kế Hoạch Thực Thi Pha 3 (Fine-Tuning `gemma-4-26B-A4B` LoRA/DPO)

- **Ngày kiểm tra:** 2026-12-25
- **Mục đích:** Lưu đầy đủ trạng thái tài khoản Google Cloud, Billing Credit, Budget Alert, Quota GPU, kiểm kê kho dữ liệu `books/` và quy trình thực thi Pha 3 để tiếp tục gọn gàng ở phiên làm việc (session) khác.
- **Tài liệu liên kết:**
  - Nghiên cứu tối ưu tổng thể: [2026-12-25-gemma4-26b-hardware-model-optimization.md](./2026-12-25-gemma4-26b-hardware-model-optimization.md)
  - Báo cáo micro-benchmark Pha 1: [2026-12-25-gemma4-26b-phase1-microbench.md](../benchmarks/2026-12-25-gemma4-26b-phase1-microbench.md)
  - Đặc tả kiến trúc `v2.11` (không chỉnh sửa trong phiên này): [2026-12-24-hybrid-llama-server-architecture-design.md](../superpowers/specs/2026-12-24-hybrid-llama-server-architecture-design.md)

---

## 1. Kết Quả Kiểm Tra Tài Khoản Google Cloud (`2026-12-25`)

| Hạng mục | Giá trị đã xác minh | Ghi chú quan trọng |
| :--- | :--- | :--- |
| **Tài khoản `gcloud`** | `<GCP_ACCOUNT_EMAIL>` | Google Cloud SDK `559.0.0` đã xác thực lại thành công (`gcloud auth login`). |
| **Project** | `<GCP_PROJECT_ID>` (`<GCP_PROJECT_NAME>`) | Project Number: `<GCP_PROJECT_NUMBER>` · Vùng mặc định: `asia-southeast1`. |
| **Billing Account** | `<GCP_BILLING_ACCOUNT_ID>` | `open: true`, `currencyCode: VND`, `billingEnabled: true` (đã nâng cấp từ Free Trial từ tháng 02/2026). |
| **Credit dùng được cho GPU** | **`Google Developer Program premium benefit - CREDIT_TYPE_MONTHLY`** | Còn **`<REDACTED_GPU_CREDIT_BALANCE>`** · Phạm vi: `all of Google Cloud Platform and Google Maps APIs` (dùng trực tiếp cho Vertex AI Custom Training, Compute Engine, Cloud Storage) · **Hạn dùng: `<REDACTED_EXPIRY_DATE>`**. |
| **Credit KHÔNG dùng cho GPU** | `Trial credit for GenAI App Builder` | `<REDACTED_GENAI_TRIAL_CREDIT>` — **chỉ áp dụng cho Vertex AI Search / Agent Builder**, không trừ cho GPU training. |
| **APIs đã bật sẵn** | `aiplatform.googleapis.com` *(Agent Platform API / Vertex AI)*, `compute.googleapis.com`, `notebooks.googleapis.com`, `storage.googleapis.com`, `billingbudgets.googleapis.com` | `billingbudgets.googleapis.com` vừa được bật trong phiên `2026-12-25`. |

### Budget Alert đã tạo & xác nhận hoạt động

- **Tên ngân sách:** `<GCP_PHASE3_BUDGET_NAME>` (ID: `<GCP_BUDGET_ID>`)
- **Giới hạn:** **`<REDACTED_MONTHLY_BUDGET_CAP>`**
- **Phạm vi lọc:** Chỉ tính riêng `projects/<GCP_PROJECT_NUMBER>` (`<GCP_PROJECT_ID>`)
- **Cách tính (`creditTypesTreatment`):** **`EXCLUDE_ALL_CREDITS`** (cảnh báo theo **tổng chi tiêu gộp trước khi trừ credit**, tránh tình trạng credit che mất cảnh báo chi tiêu thực)
- **Mốc gửi email cảnh báo (tới `<GCP_ACCOUNT_EMAIL>`):** `50%`, `80%`, `100%` chi tiêu thực tế (`CURRENT_SPEND`) và `100%` dự báo (`FORECASTED_SPEND`).
- *(Ghi chú: tài khoản cũng có sẵn 1 budget toàn billing account mức `<REDACTED_ACCOUNT_BUDGET_CAP>` không bị đụng tới.)*

---

## 2. Kết Quả Kiểm Tra Quota GPU Thực Tế

### 2.1. Compute Engine (`compute.googleapis.com`)
- `GPUS_ALL_REGIONS = 0`, `NVIDIA_A100_GPUS = 0`, `NVIDIA_A100_80GB_GPUS = 0`, `NVIDIA_L4_GPUS = 0` trên cả 6 vùng đã kiểm tra (`us-central1`, `us-east4`, `us-west1`, `asia-southeast1`, `asia-northeast1`, `europe-west4`).

### 2.2. Vertex AI / Agent Platform API (`aiplatform.googleapis.com`, quét đủ 51 mục `CustomModelTraining*`)

| Quota ID | Vùng có quota `> 0` | Giá trị | Trạng thái cho `gemma-4-26B-A4B` |
| :--- | :--- | :---: | :--- |
| **`CustomModelTrainingPreemptibleA100GPUsPerProjectPerRegion`** (**`A100 40GB` Spot**) | **`asia-southeast1`**, **`us-central1`**, **`europe-west4`** | **`1`** | **SẴN SÀNG DÙNG NGAY** (chạy Unsloth QLoRA 4-bit, `max_seq_length=4096`) |
| `CustomModelTrainingPreemptibleV100GPUsPerProjectPerRegion` | `asia-east1`, `europe-west4`, `us-central1`, `us-west1` | `1` | Quá nhỏ (`16 GB`) cho 26B |
| `CustomModelTrainingPreemptibleT4GPUsPerProjectPerRegion` | `asia-southeast1`, `asia-northeast1`, `europe-west4`... (9 vùng) | `1` | Quá nhỏ (`16 GB`) cho 26B |
| `CustomModelTrainingPreemptibleP100/P4GPUsPerProjectPerRegion` | 6–7 vùng | `1` | Quá nhỏ (`8–16 GB`) cho 26B |
| **`CustomModelTrainingPreemptibleA10080GBGPUsPerProjectPerRegion`** | Không có | **`0`** | Đã gửi yêu cầu (`vertex-a100-80gb-spot-us-central1`) nhưng **từ chối tự động** (`granted=0, reconciling=None`) |
| **`CustomModelTrainingA10080GBGPUsPerProjectPerRegion`** | Không có | **`0`** | Đã gửi yêu cầu (`vertex-a100-80gb-ondemand-us-central1`) nhưng **từ chối tự động** (`granted=0, reconciling=None`) |
| `CustomModelTrainingL4*` / `CustomModelTrainingH100*` | Không có | `0` | Chưa mở |

**Nguyên nhân khóa `A100 80GB` (xác nhận trực tiếp trên Console UI):**
> `"Enter a new quota value between 0 and 0. Based on your service usage history, you are not eligible for a quota increase at this time."`

Vì project `<GCP_PROJECT_ID>` chưa có lịch sử chi tiêu GPU trên Vertex AI, trần tự xin `A100 80GB` bị khóa cứng ở `0`. Chạy trước 1–2 job ngắn trên **`A100 40GB` Spot** vừa hoàn thành mục tiêu Pha 3, vừa tạo lịch sử sử dụng thực tế để mở khóa khả năng xin `A100 80GB` về sau (nếu muốn làm thêm Pha 2 REAP).

---

## 3. Kiểm Kê Kho Dữ Liệu Huấn Luyện Sẵn Có (`books/`)

Quét metadata cục bộ ghi nhận tổng **`6,473+` chương đã hoàn thành** (`state: completed`) và **`17,900+` thuật ngữ glossary**:

| Workspace (`books/<slug>`) | Thể loại chính | Chương hoàn thành | Thuật ngữ glossary |
| :--- | :--- | ---: | ---: |
| `mo-ri-zhang-lang` | Mạt thế (`mat_the`) | `2,112` | `3,434` |
| `gou-zai-chu-sheng-mo-men-dang-ren-cai` | Tiên hiệp / Cổ phong | `1,543` | `2,556` |
| `shu-shi-shou-ce` | Kỳ huyễn / Tây phương | `1,378` | `4,836` |
| `kiem-lai` | Tiên hiệp (`tien_hiep`) | `1,298` | `6,486` |
| `khai-cuc-hoang-co-thanh-the` / `v29-exact` | Tiên hiệp | `30` / `30` | `150` / `166` |
| `kiem-dao-de-nhat-tien` | Tiên hiệp | `30` | `149` |
| `tien-cong-khai-vat` / `van-co-de-nhat-than` | Tiên hiệp | `20` / `20` | `75` / `115` |
| `quan-zhi-fa-shi` | Đô thị / Ma pháp | `15` | `52` |
| Các bộ ngắn khác (`mot-niem-vinh-hang`, `tien-phu-truong-sinh*`, `bang-hoc-tap-hogwarts`, `sieu-nang-luc...`, `sinh-hoat-bai-lan...`) | Hỗn hợp | `17` | `70` |

> **Lưu ý:** Đã kiểm tra binary cài đặt tại `%USERPROFILE%\.local\llama-server\bin\llama.dll` chứa cả ký hiệu `lora` lẫn `moe_cache`.

---

## 4. Quy Trình Thực Thi Pha 3 Đề Xuất Cho Session Sau (Tận Dụng `1 × A100 40GB` Spot)

### Bước 0 — Smoke-test tương thích `--lora` local (BẮT BUỘC trước khi tốn tiền cloud, `$0`, ~2 phút)
- Chạy cô lập trên port `1239` bằng `%USERPROFILE%\.local\llama-server\bin\llama-server.exe` (`b13689`).
- Tạo 1 file **LoRA GGUF r=16 khởi tạo bằng 0** nhắm đúng các tensor 2D (`attn_q`, `attn_k`, `attn_v`, `attn_output`, shared dense `ffn_gate`, `ffn_up`, `ffn_down` — không đụng tensor 3D `ffn_*_exps`).
- Xác nhận 3 điều:
  1. `llama-server b13689` nạp thành công `--lora` lên `gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf`.
  2. Chạy ổn định đồng thời với **`--moe-cache-fit --moe-cache-cpu-share 0.90`** và **`--spec-type draft-mtp`**.
  3. Đo chính xác mức suy giảm `tok/s` (so với baseline `80.5–84.1 tok/s`) để quyết định dùng **LoRA rời runtime** hay chuyển hướng **Merge + REAP**.

### Bước 1 — Chuẩn hóa Dataset SFT + DPO ("Ít mà Tinh")
- **Tập SFT (`1,500–2,500` đoạn):** Cắt các chương đã hoàn thành từ `books/` thành đoạn **`~1,000–1,400` chữ Hán** (đảm bảo `prompt + completion <= 4,096` token khớp trần VRAM `A100 40GB`), dựng đúng định dạng prompt thuần văn bản `v2.11 §5.3` (`system` tĩnh + glossary lọc theo đoạn → bản dịch `agy` sạch QA).
- **Tập DPO/ORPO (`250–400` cặp):** Dùng `llama-server` local (`80 tok/s`, miễn phí) dịch các đoạn khó (nhiều thành ngữ, địa danh dễ nhầm, ẩn chủ ngữ) làm `rejected`, lấy bản dịch `agy` làm `chosen`.
- **Tập Holdout kiểm định:** Tách riêng `50–100` đoạn không đưa vào train (cộng thêm `Ch.4..8` và `Ch.84..85` của `books/kiem-lai` để so sánh trực tiếp với bảng điểm benchmark trước đó).

### Bước 2 — Chạy Vertex AI Custom Training Job trên `1 × A100 40GB` Spot
- **Vùng & Máy:** `asia-southeast1` hoặc `us-central1` · **`a2-highgpu-1g`** (`1 × NVIDIA A100 40GB`, `12 vCPU`, `85 GB RAM`, Spot `<REDACTED_COST_ESTIMATE>` cho `2.5–4` giờ).
- **Cấu hình Unsloth an toàn trên `40 GB` VRAM:**
  ```python
  max_seq_length = 4096
  load_in_4bit = True
  # Tắt vision layers; chỉ gắn LoRA vào Attention + Shared Dense FFN
  # (KHÔNG gắn vào 128 routed experts / router để xuất LoRA GGUF sạch và tránh OOM)
  r = 16
  lora_alpha = 16
  lora_dropout = 0
  target_modules = [
      "q_proj", "k_proj", "v_proj", "o_proj",
      "gate_proj", "up_proj", "down_proj",
  ]
  use_gradient_checkpointing = "unsloth"
  per_device_train_batch_size = 1
  gradient_accumulation_steps = 8
  learning_rate = 5e-5  # Nhẹ để giữ phân phối KL gần bản gốc & bảo toàn MTP acceptance
  ```
- **Chống mất tiến độ Spot:** Lưu checkpoint mỗi `50` bước trực tiếp lên **Google Cloud Storage bucket** (cùng vùng với job để không tốn phí truyền dữ liệu chéo vùng).
- **Xuất artifact:** Chuyển adapter PEFT bằng `convert_lora_to_gguf.py --outtype f16` ra file LoRA GGUF rời (~`80–120 MB`), nạp qua `--lora` trên nền **`gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf`** → **giữ 100% chuẩn QAT 4-bit** và dễ tách riêng từng thể loại (`tien_hiep.lora.gguf`, `mat_the.lora.gguf`).

### Bước 3 — Nghiệm Thu Local & Mở Rộng Sang Pha 2 (Tùy Chọn)
- Chạy `tools/local_benchmark` A/B giữa `base` và `base + --lora` trên `Ch.4..8` và `Ch.84..85`:
  - Tiêu chí đạt: Điểm Blind Judge tăng rõ (`7.75 → ≥8.15` trên `Ch.4..8`, `7.38 → ≥7.95` trên `Ch.84..85`), `0` lỗi sót chữ Hán (kết hợp CJK `logit_bias`), tốc độ `tok/s` và tỉ lệ chấp nhận MTP (`~35–42%`) không sụt mạnh.
- Sau khi hoàn thành 1–2 job Vertex AI (`A100 40GB`) và có lịch sử tiêu dùng, có thể thử gửi lại yêu cầu nâng `A100 80GB` nếu muốn chạy tiếp **Pha 2 (REAP `128 → 88` experts để nhét 100% QAT 4-bit vào 12 GB VRAM)**.

---

## 5. Lệnh Kiểm Tra Nhanh Đầu Session Mới

```powershell
# 1. Xác nhận đăng nhập & project mặc định
gcloud auth list
gcloud config get-value project

# 2. Kiểm tra quota A100 40GB Spot & A100 80GB trên Vertex AI
gcloud beta quotas preferences list --project=<GCP_PROJECT_ID> --quiet
gcloud beta quotas info describe CustomModelTrainingPreemptibleA100GPUsPerProjectPerRegion --service=aiplatform.googleapis.com --project=<GCP_PROJECT_ID> --quiet

# 3. Kiểm tra budget alert bảo vệ chi tiêu
gcloud billing budgets list --billing-account=<GCP_BILLING_ACCOUNT_ID> --quiet
```
