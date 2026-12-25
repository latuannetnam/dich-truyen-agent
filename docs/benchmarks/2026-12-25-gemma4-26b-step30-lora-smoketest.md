# Báo Cáo Nghiệm Thu `v2.11.2` (`Ch.1081`) & Step 3.0 LoRA Smoke-Test (`Gemma-4-26B-A4B`)

- **Ngày thực hiện:** `2026-12-25`
- **Phiên bản:** `v2.11.2` (`feat/v2112-mechanical-step30`)
- **Mô hình & binary:** `%USERPROFILE%\.local\llama-server\models\gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf`, `llama-server b13689` (`--moe-cache-fit --moe-cache-cpu-share 0.90`, `n_ctx = 16384`, `1` slot)
- **Phần cứng:** `63.82 GiB` host RAM, `28` luồng CPU (`-t 20 -tb 20`), VRAM trống `11,069 MiB` (`--moe-cache-mib 4616` khi bật MTP, `4991` khi tắt MTP)
- **Chi phí Step 3.0:** `$0`, `0` quota `agy`
- **Phán quyết Step 3.0:** **`GO`** — chọn **2D Dense LoRA `r=64`** (`141.8 MB`, `87.22 tok/s`), **loại 3D MoE Experts (`r=8`)** (`27.68 tok/s`, chậm `-68.2%` so với baseline).

---

## 1. Xác Minh Cấu Trúc GGUF Thật (0 GPU, 0 quota)

Kiểm tra trực tiếp bằng `extract_cjk_token_ids` và `inspect_gemma4_lora_targets` trên file GGUF thật:

| Chỉ số | Kết quả | Ghi chú |
| --- | ---: | --- |
| `blocked_tokens` (`CJK + Hangul + Kana`) | **`28,815`** | `10.99%` vocab `262,144` (tăng từ `20,572` CJK-only ở `v2.11.1`) |
| `dense_2d` (LoRA 2D) | **`205`** | `25 × 7 + 5 × 6` (5 lớp Global `K=V`: `5, 11, 17, 23, 29` không có `v_proj`) |
| `total_with_experts` (2D + 3D MoE) | **`265`** | `205` dense + `60` tensor 3D MoE experts |

---

## 2. Nghiệm Thu `v2.11.2` Trên `Ch.1081` (Shadow, `--hybrid-glossary-mode off`)

Chạy trên workspace clone độc lập `.tmp/v2112-ch1081` (snapshot glossary `chapter-1050.yaml`, không sửa `books/*`):

- **Run ID:** `42730aae-8efe-4bd1-b331-d4c24755ec0d` (`exit 0`, thời gian wall `4m19s`)
- **Nguyên tác:** `12,343` ký tự / `10,483` ký tự CJK (`3` chunk)

| Chỉ số | `v2.11.1` (`Ch.1075–1084` / `Ch.1081`) | `v2.11.2` (`Ch.1081`) | Đánh giá |
| --- | --- | --- | --- |
| `cjk_logit_bias_tokens` | `20,572` | **`28,815`** | Đạt |
| `prompt_tokens` / chunk | `12,238 – 13,167` (bị clamp `max_tokens=2048`) | **`10,872 / 10,685 / 10,627`** | Đạt (còn `5.5k–5.7k` dư địa, `~5.0k–5.2k` ngân sách output khả dụng sau `-512` safety reserve, `0` chunk clamp `2048`) |
| `local_prompt_cache_hit_ratio` (tổng) | `4.25%` (`Ch.1075–1084`) | **`34.52%`** (`13,504 / 39,124`)* | Tăng `8.1×` (riêng 2 chunk tiếp nối đạt **`63.18%`** & **`63.53%`**) |
| `local_chunks` (`total / repaired / escalated`) | `Ch.1081` rơi vào `chapter_escalated` | **`3 / 2 / 0`** | Đạt (`2/2` surgical repair thành công) |
| `chapter_escalated` / `chunk_escalated` | `1 / 10` (`Ch.1081`) | **`0 / 0`** | Đạt |
| `local_avg_decode_tok_per_s` | `92.12` (overall `Ch.1075–1084`) | **`99.98 tok/s`** | Trung bình không trọng số cả 5 request (gồm 2 lượt repair ngắn `157.43` & `116.17 tok/s`); riêng 3 chunk dịch đạt **`75.44 tok/s`** (`(65.70 + 79.03 + 81.58) / 3`) |
| `local_avg_wall_seconds` | — | `39.91 s` | — |
| `tr_cjk` / `tr_foreign_ea` | `1` Hangul (`숙` ở `Ch.1075–1084`) | **`0 / 0`** | Đạt |
| Tỷ lệ ký tự dịch / CJK (`tr_words`) | — | **`4.30`** (`45,116` ký tự / `10,004` từ) | Khỏe |
| `glossary_adherence_warnings` | — | `1` | Cảnh báo nhẹ, không escalate |

### Chi tiết từng request trong `llama_server.log` (`Ch.1081`)

| Request | Loại | Prompt | Cached | Eval | Decode (`tok/s`) | Draft acc | `truncated` |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `task 0` | Chunk 1 | `10,872` | `0` | `4,309` | `65.70` | `32.81%` | `0` |
| `task 2176` | Surgical repair 1 | `3,513` | `0` | `481` | `157.43` | `88.80%` | `0` |
| `task 2311` | Chunk 2 | `10,685` | `6,751` | `4,472` | `79.03` | `38.11%` | `0` |
| `task 4401` | Chunk 3 | `10,627` | `6,751` | `4,474` | `81.58` | `40.59%` | `0` |
| `task 6422` | Surgical repair 3 | `3,425` | `0` | `59` | `116.17` | `80.39%` | `0` |

> **Ghi nhận thực tế:**
> - `prompt_tokens` giảm còn `10,627–10,872` thay vì `~6.5k–8.5k` do bản thân mỗi chunk dài của `Ch.1081` + glossary compact (`13,814` ký tự) + system prompt vẫn chiếm ~`10.6k` tokens, nhưng **đã thoát hoàn toàn ngưỡng clamp `2048`**.
> - `local_prompt_cache_hit_ratio` tổng là `34.52%` (sát mốc `35%`) vì `2` lượt surgical repair (`3,513` + `3,425` prompt tokens) không dùng lại KV prefix; tính riêng 2 chunk tiếp nối đạt **`63.35%`** (`6,751` token prefix cố định vẫn được giữ nguyên qua lượt repair). *Lưu ý đối chiếu: `run_summary.json` ghi nhận `13,504 / 39,124` (`34.52%`), trong khi tổng các dòng per-task trong `llama_server.log` là `13,502 / 39,122` (`34.51%`, lệch đúng `+2` token ở cả tử và mẫu).*
> - Hai dòng phân cảnh `————` đứng sát nhau trong raw (`['————', '————']`) không còn xuất hiện trong bản dịch (`[]`). Đáng theo dõi thêm ở `hybrid_quality.py` / chunker khi có cặp divider liên tiếp.

---

## 3. Ma Trận Step 3.0 LoRA Smoke-Test (`tools/local_benchmark/lora_smoketest.py`, cổng `1239`)

Chạy tuần tự 8 cấu hình trên 3 prompt thật (`ch5`, `ch84_c0`, `ch84_c1` từ `books/kiem-lai`, chỉ đọc):
- Tổng thời gian chạy: `25m05s`
- Perturbation tổng hợp cho `C3a`/`C3b`: prime-tiled (`4093`) Gaussian FP16, `--perturb-scale 0.005`
- Mọi adapter đều được chuyển đổi bằng pure-Python `tools/convert_gemma4_lora.py` sang GGUF v3 FP16 và nạp trực tiếp qua `--lora` trong `llama-server b13689` — **tất cả `8/8` cấu hình đều nạp và chạy xong (`ok: true`, `0` crash)**.

| Cấu hình | Rank | MTP | Adapter (MB) | `moe_cache_mib` | Prefill TB (`tok/s`) | Decode TB (`tok/s`) | `ch5 / ch84_c0 / ch84_c1` (`tok/s`) | Draft acc | `ch84_c1` cached |
| --- | ---: | :---: | ---: | ---: | ---: | ---: | --- | ---: | ---: |
| `C0_base_mtp_on` | — | ON | `0.0` | `4,616` | `2,964.5` | **`86.95`** | `87.63 / 82.35 / 90.86` | `39.21%` | `3,391` |
| `C1_2d_r16_zero` | `16` | ON | `35.5` | `4,616` | `1,940.2` | **`91.48`** | `93.13 / 87.14 / 94.17` | `39.30%` | `3,391` |
| `C2a_2d_r16_tiny` | `16` | ON | `35.5` | `4,616` | `1,950.9` | **`91.31`** | `93.95 / 86.64 / 93.34` | `39.12%` | `3,391` |
| `C2b_2d_r32_tiny` | `32` | ON | `70.9` | `4,616` | `1,466.2` | **`86.74`** | `88.25 / 82.77 / 89.20` | `39.06%` | `3,391` |
| `C2c_2d_r64_tiny` | `64` | ON | `141.8` | `4,616` | `1,458.8` | **`87.22`** | `88.79 / 82.21 / 90.66` | `39.13%` | `3,391` |
| `C3a_2d_perturbed_mtp_on` | `64` | ON | `141.8` | `4,616` | `1,463.2` | **`86.80`** | `88.35 / 82.93 / 89.11` | `38.70%` | `3,391` |
| `C3b_2d_perturbed_mtp_off` | `64` | OFF | `141.8` | `4,991` | `2,573.5` | **`84.54`** | `86.22 / 82.55 / 84.84` | `0.00%` | `3,391` |
| `C4_3d_experts_r8_probe` | `8` | ON | `453.8` | `4,616` | `1,627.8` | **`27.68`** | `27.24 / 27.56 / 28.23` | `38.97%` | `3,391` |

> **Phân tích định lượng:**
> 1. **2D Dense LoRA (`C1..C3a`) không có chi phí decode đáng kể:** ngay cả ở `r=64` (`141.8 MB`), tốc độ decode đạt `86.80–87.22 tok/s` (ngang `C0` `86.95 tok/s`). `C1`/`C2a` nhỉnh hơn `C0` (`~91.4` vs `86.95 tok/s`) nhiều khả năng do warm page cache / dao động xung GPU, không kết luận LoRA làm tăng tốc.
> 2. **Prefill giảm khi gắn 2D LoRA + MTP ON:** từ `2,964.5 tok/s` (`C0`) xuống `1,940–1,951 tok/s` (`r=16`, `-34%`) và `1,459–1,466 tok/s` (`r=32/64`, `-51%`). Trên prompt ~`6,000` token (mới ~`3,000–4,500` token nhờ KV cache), độ trễ thêm chỉ khoảng `~1–1.5s/chunk`.
> 3. **MTP OFF (`C3b`) là phương án dự phòng rất mạnh:** giải phóng `+375 MiB` VRAM cho MoE cache (`4,616 → 4,991 MiB`), giữ `84.54 tok/s` decode (`-2.26 tok/s` so với `C3a`), và tăng prefill lên `2,573.5 tok/s` (`+75.9%` so với `C3a`). Nếu Phase 3 fine-tune thật làm giảm draft acceptance của MTP, chuyển `--llama-mtp-model none` vẫn chạy rất nhanh.
> 4. **3D MoE Experts (`C4`) không phù hợp chạy runtime `--lora`:** tuy nạp thành công (`453.8 MB`, `60` target expert tensors / `120` LoRA A+B tensors, experts-only) và không crash dưới `--moe-cache-fit`, nhưng tốc độ decode sụt **`3.14×`** (`86.95 → 27.68 tok/s`, wall time tăng từ `38–46s` lên `118–136s`/chunk). Không đưa 3D Experts vào ứng viên runtime LoRA của Phase 3.
> 5. **KV prefix cache (`ch84_c1_cached_tokens`) ổn định tuyệt đối:** cả `8/8` cấu hình đều hit chính xác `3,391` tokens.
> 6. **Lưu ý giới hạn:** `C3a`/`C3b` dùng nhiễu Gaussian tổng hợp (`--perturb-scale 0.005`), chỉ chứng minh đường chạy runtime ổn định và không suy biến output (`3,076–3,767` completion tokens/run); tỷ lệ chấp nhận MTP thực tế vẫn cần đo lại trên adapter Phase 3 đã fine-tune thật.

---

## 4. Phán Quyết & Đề Xuất Cho Phase 3

```json
{
  "verdict": "GO",
  "recommended_2d_rank": 64,
  "recommended_2d_tok_s": 87.22,
  "include_3d_experts_candidate": false
}
```

- **Chốt kiến trúc adapter Phase 3:** dùng **2D Dense LoRA** (chọn `r=64`, hoặc `r=32` nếu cần tiết kiệm VRAM train / chống overfit trên tập dữ liệu nhỏ; `alpha` theo chuẩn Phase 3), chuyển đổi sang GGUF v3 FP16 qua `tools/convert_gemma4_lora.py` và chạy runtime `--llama-lora` trực tiếp trên `llama-server b13689`.
- **Không train/load 3D MoE Experts** cho nhánh runtime `--lora` (nếu muốn đụng vào trọng số expert trong tương lai, phải merge BF16 rồi quantize lại).
- **Dự phòng MTP:** giữ MTP mặc định ON; nếu adapter fine-tune thật kéo tụt draft acceptance xuống thấp, dùng `--llama-mtp-model none` (`84.54 tok/s`, prefill `2,573.5 tok/s`).
