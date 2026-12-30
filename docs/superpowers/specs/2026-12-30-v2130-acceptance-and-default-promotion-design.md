# v2.13.0 (Chặng 2: `v2.13-acceptance`) — Nghiệm thu Chống Overfit, Mở Tập 40 Chương Niêm phong & Nâng Mặc định `--engine auto`

**Ngày thiết kế:** `2026-12-30` · **Mốc đối chiếu:** `00cbf4a` · **Phạm vi:** Chặng 2 (`v2.13-acceptance`, nối tiếp Chặng 1 `v2.13-core` tại [2026-12-30-v2130-core-easy-v2-and-auto-routing-design.md](2026-12-30-v2130-core-easy-v2-and-auto-routing-design.md))

---

## 1. Mục tiêu, Bối cảnh & Ranh giới Bảo toàn Dữ liệu

### 1.1. Mục tiêu

Kiểm định độc lập, chống overfit cho toàn bộ nâng cấp **`v2.13-core`** (`easy-v2`, cổng OOD `v2130-features-v1`, chia lô `final_qa` cân bằng 3-ch/2-ch kèm `checked_last_region`, gợi ý mềm `<archaic_diction_hints>`, khóa tên phiên âm `·`, bảo toàn `author_note`, và preflight dừng-khắc-phục), qua đó:

1. Xác minh lại `dev` 15 chương (`freeze`) bằng cách tái sử dụng baseline `A`/`L0` đã kiểm hash từ `.tmp-bench/v2120`.
2. Đánh giá mù trên **30 chương `eval + cross` hoàn toàn mới chưa từng mở** (bao gồm 1 đầu sách tiên hiệp mới chưa từng xuất hiện trong `v2.12.0` hay Qwen4, và kiểm chứng trực tiếp luồng OOD `uncertain → source_review + probe` trên *Thuật Sư*).
3. **Chỉ khi `main_45_pass == True`:** mở niêm phong tập **40 chương `continuous` (`gou-zai-chu-sheng-mo-men-dang-ren-cai` `1100–1139`)**, quan sát trực tiếp `easy_monitor` mốc chương 20/40 trên mạch liên tục.
4. **Chỉ khi `full_acceptance == True`:** nâng đồng bộ mặc định toàn cục lên **`--engine auto`** và **`--hybrid-quality-profile easy` (`easy-v2`)**, nâng phiên bản gói lên **`2.13.0`**.

### 1.2. Lý do thay mới hoàn toàn 30 chương `eval + cross`

Toàn bộ 30 chương `eval + cross` của đợt đo `v2.12.0` (*Cẩu Tại* `100–104`, `800–804`, `1400–1404`; *Khai Cục* `4–8`; *Mạt Nhật* `300–304`; *Thuật Sư* `600–604`) đã được mở và mổ xẻ để định hướng thiết kế `v2.13-core`. Thay mới 100% 30 chương này bằng các dải chương chưa từng đọc đảm bảo số liệu vòng chính không chịu thiên lệch overfit.

### 1.3. Ranh giới bảo toàn bất biến

- **Forward-Only Storage:** Tuyệt đối không sửa đổi, nén hay xóa bất kỳ tệp nào trong `books/*`.
- **Bảo toàn đối chứng lịch sử:** Giữ nguyên vẹn `.tmp-bench/v2120` và toàn bộ unit test `v2.12.0`; mọi hiện vật của Chặng 2 ghi cô lập dưới `.tmp-bench/v2130`.
- **Không dùng External LLM API:** Mọi lượt gọi cloud đi qua `agy` native cô lập (`"useG1Credits": false`) và đi qua `UltraQuotaGuard` (`floor_5h = 0.10`, `floor_weekly = 0.10`).

---

## 2. Ma trận 10 Lát cắt `v2130` (85 Chương) & Tái Hiệu chuẩn Chống Rò rỉ (`cross_reads = 0`)

### 2.1. Bảng 10 lát cắt của `--suite v2130`

| Khóa lát cắt | Đầu sách | Nhóm | Dải chương | `predecessor` | `snapshot` | `notes` | Vai trò |
|---|---|---|---:|---:|---:|---|---|
| `gz_dev_early` | `gou-zai-chu-sheng-mo-men-dang-ren-cai` | `dev` | `4–8` | `3` | `3` | `()` | Tái dùng `A`/`L0` từ `v2120` |
| `gz_dev_long` | `gou-zai-chu-sheng-mo-men-dang-ren-cai` | `dev` | `670–674` | `669` | `640` | `()` | Tái dùng `A`/`L0` từ `v2120` |
| `gz_dev_probe` | `gou-zai-chu-sheng-mo-men-dang-ren-cai` | `dev` | `1450–1454` | `1449` | `1420` | `(1453,)` | Kiểm chứng `author_note` & ngoặc `1450` |
| `gz_eval_v2_early` | `gou-zai-chu-sheng-mo-men-dang-ren-cai` | `eval` | `220–224` | `219` | `190` | `()` | Tươi, chưa từng mở |
| `gz_eval_v2_mid` | `gou-zai-chu-sheng-mo-men-dang-ren-cai` | `eval` | `950–954` | `949` | `920` | `()` | Tươi, chưa từng mở |
| `gz_eval_v2_late` | `gou-zai-chu-sheng-mo-men-dang-ren-cai` | `eval` | `1320–1324` | `1319` | `1290` | `()` | Tươi, chưa từng mở |
| `kd_cross_early` | `kiem-dao-de-nhat-tien` | `cross` | `4–8` | `3` | `1` | `()` | Đầu sách tiên hiệp mới, glossary mỏng |
| `mr_cross_mid` | `mo-ri-zhang-lang` | `cross` | `600–604` | `599` | `569` | `()` | Tươi, mạt thế, cách dải cũ 300 ch |
| `ss_cross_ood` | `shu-shi-shou-ce` | `cross` | `890–894` | `889` | `860` | `()` | Tươi, cách dải cũ 290 ch, kiểm chứng OOD |
| `gz_continuous_40` | `gou-zai-chu-sheng-mo-men-dang-ren-cai` | `continuous` | `1100–1139` | `1099` | `1099` | `()` | Niêm phong cứng tới khi `main_45_pass == True` |

*(Cả 10 lát cắt đã xác minh chỉ-siêu-dữ-liệu tồn tại đủ `raw`, `predecessor` đã dịch và tệp `glossary-snapshots/chapter-XXXX.yaml` tương ứng trên đĩa; không đọc 1 byte nội dung chương nào trong lúc thiết kế.)*

### 2.2. Tập loại trừ hiệu chuẩn hợp nhất chống rò rỉ 100%

- Mở rộng `CROSS_BOOKS` trong `tools/hybrid_benchmark/v2120/manifest.py` để bao gồm cả `kiem-dao-de-nhat-tien`:
  ```python
  CROSS_BOOKS: frozenset[str] = frozenset({
      KHAI_CUC,
      KIEM_DAO,
      MO_RI,
      SHU_SHI,
  })
  ```
- Cập nhật `excluded_chapters_for_book(book)` loại trừ **hợp nhất (`union`)** của:
  1. `HOLDOUT_RANGES` (`tools/phase3_sft/holdout.py`).
  2. Toàn bộ 10 lát cắt của `_SUITE_V2120`.
  3. Toàn bộ 10 lát cắt của `_SUITE_V2130`.
  Riêng trên *Cẩu Tại*, tập loại trừ tăng từ `120` lên **`135` chương** (`50` holdout + `15` dev + `15` eval v2120 + `15` eval v2130 + `40` continuous), đảm bảo không một chương đánh giá nào nằm trong dữ liệu fit hiệu chuẩn CPU.
- Trước khi chạy Cổng 1 (`dev`), tái sinh `templates/calibration/v2130-gemma4-26b-qat.json` bằng `tools/hybrid_benchmark/v2120/calibrate.py` (`cross_reads = 0`, kiểm chứng `4/4` fold tách biệt), rồi đồng bộ `BUNDLED_DEFAULT_CALIBRATION_DIGEST` trong `src/dich_truyen_agent/orchestrator/calibration.py`.

---

## 3. Nâng cấp Harness Benchmark (`--suite v2120|v2130`, Cô lập `.tmp-bench/v2130`)

### 3.1. Tham số hóa suite & cô lập thư mục (`manifest.py`, `workspace.py`, `cli.py`)

- **Trong `tools/hybrid_benchmark/v2120/manifest.py`:**
  - Giữ nguyên `_SUITE_V2120` làm mặc định của `suite(name="v2120")` và `manifest_digest(name="v2120")` để bảo toàn 100% chữ ký và mã băm lịch sử của các bài test `v2.12.0`.
  - Bổ sung `_SUITE_V2130` gồm 10 lát cắt tại Bảng 2.1, truy xuất qua `suite("v2130")` và `manifest_digest("v2130")`.
- **Trong `tools/hybrid_benchmark/v2120/workspace.py` (`check_target`):**
  - Cho phép đích clone nằm dưới `.tmp-bench/v2120` hoặc `.tmp-bench/v2130` (bắt buộc nằm nghiêm ngặt dưới `.tmp-bench/` và tách rời hoàn toàn khỏi `books/`).
- **Trong `tools/hybrid_benchmark/v2120/cli.py`:**
  - Bổ sung cờ toàn cục `--suite {v2120,v2130}` (mặc định `"v2120"`).
  - Bổ sung cờ `--reuse-baselines-from <path>` cho lệnh con `dev`.

### 3.2. Thực thi `easy-v2`, vá `UltraQuotaGuard` & tái sử dụng baseline `dev` (`live_runner.py`)

- **Revision ứng viên:** Khi `suite_name == "v2130"`, cả `run_dev_15` lẫn `_run_slices_stage` chạy nhánh ứng viên bằng `hybrid_quality_profile="easy"`, `hybrid_quality_revision="easy-v2"`.
- **Quota Guard chuẩn:** Thay toàn bộ đoạn `hasattr(guard, "check")` trong `live_runner.py` bằng helper dùng chung `_check_quota(guard, model, auto_wait_5h=True)` từ `src/dich_truyen_agent/orchestrator/quality_agent.py`. Nếu trả `quota_wait_5h`, chờ theo `reset_time` hoặc tạm dừng sạch không mất checkpoint.
- **Tái sử dụng baseline trên `dev` 15 chương (`--reuse-baselines-from .tmp-bench/v2120`):**
  - Nạp lại bản dịch và kết quả chấm mù của `A` và `L0` từ `.tmp-bench/v2120/dev/` sau khi đối chiếu khớp SHA-256 nguyên tác từng chương `raw`.
  - Do `audit_bilingual` đã nghỉ hưu, nhánh `easy-v2` trên `dev` chỉ sinh và chấm mù **1 lần duy nhất (`qa_mode="selective"`)**, ánh xạ kết quả vào cấu trúc `dev_metrics.json` tương thích với `freeze` và `passes()` (tiết kiệm ~75% lượt sinh chương ở pha `dev`).

### 3.3. Chuẩn hóa metadata trên bản clone giữa sách (`_prepare_orchestrator_branch_clone`)

Kiểm tra thực tế `books/*/book.yaml` cho thấy `gou-zai`, `kiem-dao-de-nhat-tien` và `mo-ri-zhang-lang` đều có sẵn `translated_title`, riêng `shu-shi-shou-ce` chưa có trường này — gây ra lượt `metadata_translation` chương 1 (`~80.105` token) không thuộc chi phí dịch lát cắt 5 chương ở `v2.12.0`.

- Khi tạo bản clone nhánh trong `.tmp-bench/v2130` cho lát cắt có `start > 1` (lát cắt giữa sách đã có tiền nhiệm `predecessor >= 1`), nếu `book.yaml` **trên bản clone** thiếu `translated_title`, tự động điền `bdata["translated_title"] = str(bdata.get("title") or bdata.get("book_slug"))` (và `translated_author` từ `author` nếu có) **đồng nhất cho cả 3 nhánh `A`, `L0`, `easy-v2`**.
- Tuyệt đối không chạm vào `books/shu-shi-shou-ce/book.yaml`.

### 3.4. Định tuyến trước điểm chuẩn sản xuất (`_decide_book_route` khớp `book_router.py`)

Trước khi sinh hay chấm bất kỳ lát cắt `eval` hoặc `cross` nào, `_decide_book_route` chạy phân loại CPU bằng `anchors` trong `.tmp-bench/v2130/calibration.json`:

- `label == "easy"` → `router_choice = "hybrid"` (`probe_tokens = 0`).
- `label == "hard"` → `router_choice = "agy"` (`probe_tokens = 0`).
- `label == "uncertain"` (ví dụ `shu-shi-shou-ce` bị cổng OOD `transliteration_dots` chuyển từ `easy` sang `uncertain`): thực thi đúng hợp đồng 2 bước sản xuất của `book_router.py`:
  1. **`source_review`:** Trích tối đa 3 mẫu nguồn `<= 800` CJK bằng `select_source_samples` (chỉ chọn từ các chương ngoài dải đánh giá `890–894`) và gọi 1 lượt `agy` cô lập. Nếu `label == "hard"` và `confidence == "high"` (hoặc `insufficient_data == True`), chốt `router_choice = "agy"`.
  2. **Sequential `probe` không rò rỉ lát cắt đánh giá:** Dựng bản clone dùng một lần cho dải đầu sau seed **`4–8`** (`probe_ids(4, last_id, seed=3)`, tiền nhiệm `3`, snapshot `3` — cách xa lát cắt đánh giá `890–894` hơn 880 chương, `0` rò rỉ; đã xác minh đủ `raw` `4–8`, `pred=3` và `chapter-0003.yaml` trên đĩa), chạy `easy-v2` (`L`) + `final_qa` (`H`), chấm độc lập từng chương (`local_score`, `hybrid_score`, `final_errors`, `note_passed`) và quyết định qua `evaluate_probe_results` (`local_mean >= 7.5`, `hybrid_mean >= 8.0`, `final_errors == 0`, `note_failures == 0` → `"hybrid"`, ngược lại → `"agy"`).
  - Cộng đầy đủ toàn bộ token và thời gian của cả `source_review` + `probe` vào `probe_tokens` và `probe_seconds` trong `router_decisions.json`.
- Dù `router_choice` là `"agy"` hay `"hybrid"`, bước đo lát cắt vẫn sinh đủ cả `A`, `L0`, `easy-v2` (`L` & `H`) để công bố số liệu đối chứng đầy đủ; `release_decision()` trong `score.py` giữ nguyên quy tắc hiện hành (sách `cross` được router chủ động định tuyến sang `"agy"` được miễn cổng hiệu năng/điểm `easy` miễn cả 4 bản đo hoàn tất hợp lệ).

---

## 4. Quy trình Vận hành GPU, 4 Cổng Thực thi & Chính sách Đổi Mặc định `v2.13.0`

### 4.1. Quản trị GPU & Tiến trình

- Xác nhận GPU sẵn sàng với người dùng trước khi bắt đầu các pha GPU (`dev`, `eval+cross`, `continuous`).
- Chủ động kiểm tra và tạm dừng container Docker GPU trong WSL nếu phát hiện tranh chấp VRAM; **không** tự bật lại Docker GPU sau khi hoàn tất.
- Cuối mỗi pha GPU, xác minh tiến trình `llama-server` do benchmark sở hữu đã dừng sạch (`server_stopped == True`, `NO_LLAMA_SERVER`).

### 4.2. Chuỗi 4 cổng thực thi cứng

1. **Cổng 0 — CPU Offline:** Tái hiệu chuẩn `templates/calibration/v2130-gemma4-26b-qat.json` với tập loại trừ hợp nhất (`v2120 ∪ v2130 ∪ holdout`), cập nhật `BUNDLED_DEFAULT_CALIBRATION_DIGEST`, chạy `prepare` + `calibrate` + `offline-check` với `--suite v2130 --root .tmp-bench/v2130` (`sealed_reads_blocked == True`, `raw_text_read == False`, `cross_reads == 0`).
2. **Cổng 1 — `dev` 15 + `freeze`:** Chạy `dev --suite v2130 --reuse-baselines-from .tmp-bench/v2120 --confirm-gpu`. Chỉ khi `passes(dev_metrics) == True` mới chạy `freeze` ghi `.tmp-bench/v2130/freeze.json` và mở `eval_open = True`. Nếu trượt: dừng lại phân tích, tuyệt đối không mở `eval`/`cross` tươi.
3. **Cổng 2 — `eval` tươi 15 + `cross` tươi 15:** Chạy `eval --suite v2130 --confirm-gpu` gồm định tuyến trước điểm (`router_decisions.json`), sinh đủ `A`, `L0`, `easy-v2` (`L`, `H`) và chấm mù độc lập (2 reviewer + judge khi lệch theo `needs_judge`). Xét cổng §9 độc lập từng nhóm và từng sách `cross`, không làm tròn và không bù chéo.
   - Nếu `main_45_pass == False`: **DỪNG NGAY**, giữ nguyên niêm phong `1100–1139` (`continuous_open = False`), giữ nguyên mặc định CLI `agy`/`legacy`, xuất báo cáo trung thực.
4. **Cổng 3 — Mở niêm phong `continuous` 40 chương (`1100–1139`):** Chỉ chạy khi `main_45_pass == True` (`continuous_open = True`). Niêm phong nhãn nguồn `continuous-labels.json` trước khi dịch, sau đó chạy tuần tự 40 chương liên tục (`1100–1139`, tiền nhiệm & snapshot `1099`) cho `A`, `L0` và `easy-v2` (quan sát trực tiếp `easy_monitor` ở mốc chương 20 = `ch. 1119` và chương 40 = `ch. 1139`), chấm mù độc lập toàn bộ 40 chương.

### 4.3. Chính sách đổi mặc định toàn cục & phát hành `v2.13.0`

**Chỉ khi `full_acceptance == True`** (cả vòng `45` chương lẫn tập `40` chương `continuous` đều đạt 100% cổng §9):

1. Cập nhật mặc định trong `src/dich_truyen_agent/orchestrator/models.py` và `src/dich_truyen_agent/cli.py`:
   - `DEFAULT_ENGINE = "auto"` (`OrchestratorConfig.engine = "auto"`).
   - `DEFAULT_QUALITY_PROFILE = "easy"` (`QUALITY_REVISIONS["easy"] == "easy-v2"`).
   - Bảo toàn 100% hành vi `--resume` trên workspace cũ: các run đã lưu `run_policy` trong `run_summary.json` thiếu trường `requested_engine` hoặc đã ghim `"agy"` / `"legacy"` / `"balanced"` / `"easy-v1"` giữ nguyên chính sách đã ghim của chúng, không bị đổi ngầm giữa chừng.
   - Bảo toàn các cờ chỉ định / rollback tường minh: `--engine agy`, `--engine hybrid --hybrid-quality-profile legacy`, `--engine hybrid --hybrid-quality-profile balanced`.
2. Nâng phiên bản gói lên **`2.13.0`** đồng bộ trên `pyproject.toml`, khai báo version nguồn, `uv.lock` (`uv lock --offline`), `ARCHITECTURE.md`, `.harness/source/guides/shared-main-agent.md` (+ `tools/sync_harness_adapters.py`) và `docs/runbooks/v212-easy-hybrid-and-auto-operations.md`.

Dù đạt hay trượt, luôn xuất báo cáo nghiệm thu định lượng đầy đủ (không chứa nội dung truyện, không chứa tên người dùng hay đường dẫn máy cá nhân) tại `docs/benchmarks/2026-12-30-v2130-easy-v2-acceptance.md`.

---

## 5. Ma trận Kiểm thử & Cổng Chất lượng Bắt buộc

### 5.1. Kiểm thử offline cho harness `v2130` (bắt buộc PASS trước khi chạy GPU)

| Tập kiểm thử | Nội dung bắt buộc kiểm chứng |
|---|---|
| `tests/test_hybrid_benchmark_manifest.py` | `suite("v2120")` giữ nguyên `manifest_digest` lịch sử; `suite("v2130")` đủ 10 lát cắt (`15/15/15/40`); `excluded_chapters_for_book` loại hợp nhất `v2120 ∪ v2130 ∪ holdout` (`135` chương trên *Cẩu Tại*); `kiem-dao-de-nhat-tien` nằm trong `CROSS_BOOKS`; dải `1100–1139` bị chặn đọc ở mọi pha trước `continuous_open`. |
| `tests/test_v2130_acceptance_harness.py` | `--suite v2130` chạy `easy-v2`; `--reuse-baselines-from` kiểm khớp SHA-256 trước khi nạp `A`/`L0`; chuẩn hóa `translated_title` đồng nhất trên bản clone `start > 1` mà không sửa `books/*`; `_decide_book_route` chạy `source_review` + `probe` `4–8` (ngoài dải đánh giá) qua `evaluate_probe_results`; `_check_quota` dùng `probe() + evaluate()`; `workspace.check_target` cho phép `.tmp-bench/v2130` và chặn trùng `books/`. |
| Cập nhật mặc định (chỉ khi `full_acceptance == True`) | `tests/test_orchestrator_models.py`, `tests/test_orchestrator_policy_resume.py`, `tests/test_orchestrator_cli.py`, `tests/test_hybrid_orchestrator.py`: xác nhận mặc định mới là `engine="auto"` + `profile="easy"` (`easy-v2`), trong khi `--resume` trên run cũ thiếu trường vẫn giữ `"agy"` / `"legacy-v2112"`. |

### 5.2. Cổng chất lượng offline cuối cùng

Toàn bộ 6 lệnh kiểm tra (`uv lock --check --offline`, `uv run ruff check ...`, `uv run ruff format --check ...`, `uv run python tools/sync_harness_adapters.py --check`, `uv run python tools/check_privacy_hygiene.py`, `uv run python -m pytest -q`) phải trả mã thoát `0`.
