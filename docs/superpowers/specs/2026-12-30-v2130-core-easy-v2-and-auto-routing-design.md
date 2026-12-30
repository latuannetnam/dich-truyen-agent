# v2.13.0 (Chặng 1: `v2.13-core`) — Nâng cấp `easy-v2` và Định tuyến `--engine auto` Tự hành

**Ngày thiết kế:** `2026-12-30` · **Mốc đối chiếu:** `f52ea81` · **Phạm vi:** Chặng 1 (`v2.13-core`, tách độc lập trước Chặng 2 `v2.13-acceptance`)

---

## 1. Mục tiêu, Phạm vi Chặng 1 (`v2.13-core`) & Ranh giới với Chặng 2 (`v2.13-acceptance`)

### 1.1. Mục tiêu

Dựa trên số liệu đo thật của **`v2.12.0` + `Gemma-4-26B-A4B-it QAT`** từ ba báo cáo [2026-12-28-v2120-easy-hybrid-acceptance.md](../../benchmarks/2026-12-28-v2120-easy-hybrid-acceptance.md), [2026-12-30-v2120-long-tang-field-evaluation.md](../../benchmarks/2026-12-30-v2120-long-tang-field-evaluation.md) và [2026-12-30-qwen4-vs-gemma4-v2120-benchmark.md](../../benchmarks/2026-12-30-qwen4-vs-gemma4-v2120-benchmark.md), Chặng 1 (`v2.13-core`) giải quyết triệt để **5 điểm nghẽn thực chiến** trước khi bước sang vòng nghiệm thu chính thức:

1. **Văn phong cổ trang (`tone: archaic`):** Dọn mâu thuẫn trong prompt/template gốc (`"ông ta"`, `"khai mạc"`) và bổ sung cơ chế gợi ý từ vựng cổ trang mềm dẻo (`<archaic_diction_hints>`) không chặn cứng.
2. **Bảo toàn thông báo tác giả (`author_note`):** Mở rộng nhận diện mẫu ngắn thực tế, giữ lại thuật ngữ glossary thực sự khớp nguồn thay vì xóa trắng, và thêm kiểm định tất định CPU (`verify_author_note_fidelity`) trước khi promote.
3. **Tối ưu chi phí & tốc độ `final_qa`:** Chuyển sang chia lô cân bằng 1-turn song song (`max_workers=5`, chống lô mồ côi 1 chương), khóa kiểm vùng cuối `checked_last_region` chống đọc lướt ở lô 3 chương, và vá lỗi giao diện `UltraQuotaGuard` trong `_agy_qa_batch`.
4. **Phát hiện lệch phân phối ngoại lai (OOD Gate) & khóa tên phiên âm `·`:** Bổ sung tín hiệu phiên âm có dấu chấm giữa (`transliteration_dots_per_1k`) và thực thể ngoại lai POS (`foreign_entities_per_1k`) với ngưỡng suy ra thuần túy từ hai sách mốc (`cross_reads = 0`), đẩy các sách ngoài phân phối (kỳ huyễn phương Tây như *Thuật Sư*, *Hogwarts*) từ `easy` sang `uncertain` → `source_review` + `probe`, đồng thời khóa bắt buộc thuật ngữ chứa dấu `·`/`・`/`•` vào nhóm `required` glossary của `easy-v2`.
5. **Tự hành cấu hình & Preflight dừng-khắc-phục:** Đóng gói mặc định hiện vật hiệu chuẩn `templates/calibration/v2130-gemma4-26b-qat.json` (không bắt buộc khai báo `.env`) và bổ sung Preflight Local Runtime dừng tạm (`paused`, exit code `2`) kèm hướng dẫn khắc phục từng bước + tự nạp lại `.env` khi `--resume`.

### 1.2. Ranh giới bất biến trong Chặng 1

- **Không đổi mặc định toàn cục:** Giữ nguyên `--engine agy` và `--hybrid-quality-profile legacy` trong suốt Chặng 1.
- **Bảo toàn dữ liệu sách (`Forward-Only Storage`):** Không sửa đổi, nén hay xóa bất kỳ workspace nào trong `books/*` (bao gồm baseline chuẩn `books/long-tang-clean-60`).
- **Giữ nguyên niêm phong tập 40 chương `continuous`:** Phạm vi `gou-zai-chu-sheng-mo-men-dang-ren-cai` chương `1100–1139` trong `.tmp-bench/v2120` **tiếp tục niêm phong tuyệt đối** trong suốt Chặng 1. Việc thiết kế giao thức nghiệm thu chống overfit, mở tập niêm phong và cân nhắc nâng `--engine auto` làm mặc định thuộc **Chặng 2 (`v2.13-acceptance`)**.
- **Không dùng External LLM API:** Mọi lượt gọi cloud vẫn đi qua `agy` native cô lập (`"useG1Credits": false`) và đi qua `UltraQuotaGuard`.

---

## 2. Định danh Phiên bản Chất lượng `easy-v2` & Tương thích ngược `easy-v1`

Tất cả lượt chạy mới dùng `--engine auto` hoặc `--hybrid-quality-profile easy` cần được phân biệt rõ provenance với các workspace `easy-v1` cũ (`books/long-tang-clean-60` và dữ liệu benchmark `v2.12.0`).

- **Trong `src/dich_truyen_agent/orchestrator/models.py`:**
  - Cập nhật ánh xạ mặc định trong `QUALITY_REVISIONS`: `"easy": "easy-v2"` (giữ nguyên `"legacy": "legacy-v2112"`, `"balanced": "balanced-v1"`).
  - Bổ sung hằng số `SUPPORTED_EASY_REVISIONS: frozenset[str] = frozenset({"easy-v1", "easy-v2"})`.
- **Hợp đồng tương thích ngược 100% khi resume / QA / export:**
  - `resolve_quality_policy()` và `resolve_easy_policy()`: khi `resume=True` trên một run đã ghim `hybrid_quality_revision == "easy-v1"`, giữ nguyên revision `"easy-v1"` đang ghim (không ném `Unsupported hybrid quality revision 'easy-v1'`). Các run mới không có revision lưu sẵn ghi nhận `"easy-v2"`.
  - `src/dich_truyen_agent/qa_queue.py` (`build_queue`) và `src/dich_truyen_agent/orchestrator/graph.py` (`qa_node` khi lọc `easy_cids` từ `reports/easy-provenance.json`): chấp nhận `revision in SUPPORTED_EASY_REVISIONS` (`{"easy-v1", "easy-v2"}`) để các workspace lịch sử như `books/long-tang-clean-60` tiếp tục chạy QA, repair, phê duyệt và export bình thường.
  - `src/dich_truyen_agent/orchestrator/hybrid.py` / `easy_pipeline.py`: ghi `revision` hiệu dụng của run (`"easy-v2"` cho run mới, `"easy-v1"` nếu đang resume run cũ) vào `reports/easy-provenance.json`.
  - Quy tắc riêng của `easy-v2` (ví dụ gợi ý mềm `<archaic_diction_hints>`) chỉ kích hoạt trên chương có `revision == "easy-v2"` (hoặc chạy dưới run `easy-v2`).

---

## 3. Hiệu chuẩn Mặc định `v2130-features-v1` & Cổng Phát hiện Lệch Phân phối (OOD Gate)

### 3.1. Căn cứ thực nghiệm CPU & Lý do loại bỏ mật độ thẻ ngoặc

Trục điểm `0..100` của `v2.12.0` (`v2120-features-v2`) được hiệu chuẩn trên hai sách mốc tiên hiệp Trung Hoa (*Cẩu Tại* và *Kiếm Lai*), dẫn đến truyện kỳ huyễn phương Tây ít hư từ cổ văn (như *Thuật Sư*) bị chấm `12,25` điểm (`easy`).

Khi khảo sát tổng hợp (không đọc nội dung văn học vào báo cáo) trên các sách cục bộ trước khi thiết kế:

| Đặc trưng trên `1.000` CJK | Sách Trung Hoa truyền thống (*Cẩu Tại*, *Kiếm Lai*, *Long Tạng*, *Khai Cục*, *Mạt Nhật*, *Toàn Chức*) | Truyện kỳ huyễn/phiên âm phương Tây (*Hogwarts*, *Thuật Sư*) | Quyết định |
|---|---:|---:|---|
| Mật độ thẻ ngoặc `【…】`/`《…》`/`「…」` | `median` lên tới `9,42` (`P90 = 13,32` ở *Cẩu Tại*) | `median = 2,48 – 3,01` (`P90 = 3,01 – 3,43`) | **LOẠI** khỏi cổng OOD (gây báo động giả ngay trên truyện hệ thống dễ) |
| `transliteration_dots_per_1k` (cụm có `·`/`・`/`•`) | `median = 0,00 – 0,05` (`P90 = 0,00 – 0,18`) | `median = 0,50 – 0,57` (`P90 = 0,50 – 0,80`) | **GIỮ** (tách biệt rõ ràng) |
| `foreign_entities_per_1k` (POS `nrt`, `nrfg` dài `>= 2` CJK) | `median = 0,86 – 2,13` (`P90 = 1,35 – 3,11`) | `median = 3,01 – 7,23` (`P90 = 3,01 – 13,06`) | **GIỮ** (chi phí CPU bằng 0 nhờ tái dùng `_tokenize_pos`) |

*(Ghi chú: Số liệu khảo sát trên chỉ nhằm lựa chọn đặc trưng. Khi hiệu chuẩn thực tế `templates/calibration/v2130-gemma4-26b-qat.json`, `fit_anchors()` tuyệt đối tuân thủ `cross_reads = 0` và chỉ tính ngưỡng từ hai sách mốc hợp lệ.)*

### 3.2. Thiết kế `v2130-features-v1` (`src/dich_truyen_agent/orchestrator/difficulty_features.py`)

- Nâng `FEATURE_VERSION = "v2130-features-v1"`.
- Giữ nguyên 100% 7 nhóm `GROUP_ORDER` / `GROUP_SIGNALS` và `GROUP_WEIGHTS` của trục điểm `0..100` để bảo toàn tính đơn điệu và độ tách biệt `4/4` fold giữa *Cẩu Tại* (`easy`) và *Kiếm Lai* (`hard`).
- Bổ sung regex biên dịch sẵn:
  ```python
  _TRANSLIT_DOT_RE = re.compile(
      r"[\u4e00-\u9fff]{1,10}[·・•][\u4e00-\u9fff]{1,10}(?:[·・•][\u4e00-\u9fff]{1,10})*"
  )
  ```
- Trích xuất thêm 2 trường OOD không chứa nội dung trong dict `features` của mỗi cửa sổ 20 chương (chỉ tính trên chương văn xuôi, bỏ qua `author_note` đã xác nhận):
  - `transliteration_dots_per_1k`: số cụm khớp `_TRANSLIT_DOT_RE` trên `1.000` CJK văn xuôi.
  - `foreign_entities_per_1k`: số thực thể phân biệt trong cửa sổ có Jieba POS `flag in ("nrt", "nrfg")` và `count_cjk_chars(word) >= 2` trên `1.000` CJK văn xuôi (tái dùng danh sách `tokens` đã tách từ sẵn).
- Cập nhật `LEXICON_DIGEST` theo `FEATURE_VERSION` mới.

### 3.3. Công thức ngưỡng OOD thuần từ hai sách mốc (`src/dich_truyen_agent/orchestrator/difficulty.py`)

- Trong `fit_anchors(easy, hard)`:
  - Tính thống kê cửa sổ của hai tín hiệu OOD trên `easy` và `hard` anchors (dùng `weighted_quantile` theo trọng số `prose_count`):
    - `easy_p90_dots`, `hard_p90_dots`
    - `easy_med_foreign`, `hard_med_foreign`
  - Đóng băng khối `ood_thresholds` ngay trong `anchors` (nằm trong digest mật mã SHA-256 của `anchors` và `calibration.json`):
    - `transliteration_dots_median = max(0.35, 2.0 * max(easy_p90_dots, hard_p90_dots))`
    - `transliteration_dots_p90 = max(0.50, 3.0 * max(easy_p90_dots, hard_p90_dots))`
    - `foreign_entities_median = max(4.50, 2.0 * max(easy_med_foreign, hard_med_foreign))`
- Trong `classify(windows, anchors)`:
  - Sau khi chấm điểm trục chính `score` và nhãn sơ bộ `label`:
    - Tính `dots_median` (weighted quantile `0.50`), `dots_p90` (weighted quantile `0.90`), và `foreign_median` (weighted quantile `0.50`) trên các cửa sổ văn xuôi hợp lệ có giá trị hữu hạn.
    - Ghi lại dict tổng hợp `ood = {"triggered": bool, "reasons": list[str], "metrics": {...}, "thresholds": {...}}` trong kết quả phân loại (`reports/difficulty.yaml`).
    - Nếu nhãn sơ bộ là `"easy"` (`score <= 30.0`, không vướng `peak >= 70.0`):
      - Nếu `dots_median >= transliteration_dots_median` HOẶC `dots_p90 >= transliteration_dots_p90`: thêm `"transliteration_dots"` vào `ood_reasons`.
      - Nếu `foreign_median >= foreign_entities_median`: thêm `"foreign_entities"` vào `ood_reasons`.
      - Nếu `ood_reasons` không rỗng: chuyển `label` từ `"easy"` sang **`"uncertain"`**, đặt `ood_triggered = True` để bộ định tuyến kích hoạt `source_review` + dịch thử `probe` trên Gemma 4 (`local >= 7.5`, `hybrid >= 8.0`, `0` lỗi cuối).
    - Nếu nhãn sơ bộ là `"hard"` (`score >= 70.0`): giữ nguyên `"hard"` (đi thẳng `agy`, không tốn chi phí `probe`).
    - Nếu `anchors` không có khóa `ood_thresholds` (hiện vật cũ trong test fixture): không kích hoạt cổng OOD, giữ `ood_triggered = False`.

### 3.4. Hiện vật hiệu chuẩn mặc định đóng gói sẵn (`src/dich_truyen_agent/orchestrator/calibration.py`)

- Sinh và kiểm chứng `templates/calibration/v2130-gemma4-26b-qat.json` bằng `tools/hybrid_benchmark/v2120/calibrate.py` (`cross_reads = 0`, loại trừ toàn bộ `HOLDOUT_RANGES` và 10 lát cắt `v2.12`, tách biệt `4/4` fold). Giữ nguyên `templates/calibration/v2120-gemma4-26b-qat.json` phục vụ đối chiếu lịch sử.
- Khai báo trong `calibration.py`:
  - `BUNDLED_DEFAULT_CALIBRATION_RELPATH = "templates/calibration/v2130-gemma4-26b-qat.json"`
  - `BUNDLED_DEFAULT_CALIBRATION_DIGEST`: chuỗi hex SHA-256 chính xác sinh bởi `canonical_calibration_digest()` của tệp `templates/calibration/v2130-gemma4-26b-qat.json`.
- Thứ tự phân giải calibration cho `--engine auto`:
  1. Giá trị đã ghim trong `RunPolicy` khi `resume=True` (ngoại lệ duy nhất: khi run đang tạm dừng vì chính `calibration_remediation_required`, xem Mục 4.3).
  2. Cấu hình truyền tường minh hoặc cặp biến môi trường `DICH_TRUYEN_DIFFICULTY_CALIBRATION` + `DICH_TRUYEN_DIFFICULTY_DIGEST` trong OS env / `.env`.
  3. Khi người dùng **không** khai báo cả hai biến môi trường trên: tự động dùng `BUNDLED_DEFAULT_CALIBRATION_RELPATH` + `BUNDLED_DEFAULT_CALIBRATION_DIGEST` (vẫn chạy đầy đủ `load_calibration()` kiểm tra SHA-256, `verify_anchors()`, và `DEFAULT_MODEL_FINGERPRINT`).
  4. Khi người dùng khai báo chỉ **1 trong 2** biến môi trường, hoặc file cấu hình riêng bị thiếu / là symlink / sai digest / sai `model_fingerprint`: **không** âm thầm quay về bản đóng gói sẵn mà dừng tạm `paused` (`error_code = "calibration_remediation_required"`, exit code `2`) kèm hướng dẫn khắc phục rõ ràng.

---

## 4. Preflight Local Runtime — Dừng tạm (`paused`), Tư vấn Khắc phục & Tiếp tục Mượt khi `--resume`

### 4.1. Nguyên tắc & Điểm kích hoạt

Theo quyết định vận hành đã thống nhất, hệ thống **không** âm thầm chuyển sang đốt quota cloud `agy` khi chưa cấu hình hoặc cấu hình lỗi runtime local. Thay vào đó, hệ thống dừng tạm ở trạng thái **`paused` (`exit_code = 2`)**, xuất hướng dẫn khắc phục cụ thể từng bước, và tự nạp lại cấu hình vừa sửa khi người dùng chạy `--resume`.

Helper tập trung `check_local_runtime_readiness(config, *, project_root: Path | None = None) -> dict[str, Any]` được đặt tại `src/dich_truyen_agent/orchestrator/runners/llama_server.py` (tái sử dụng kiểm tra file GGUF, `expected_gguf_shard_paths`, `inspect_gguf_capabilities`, đường dẫn `llama_bin`, và `/health` loopback URL).

**Quy tắc thời điểm kiểm tra:**
- **Bắt buộc chạy preflight** khi tuyến thực sự cần GPU:
  1. `--engine hybrid` (mọi profile `legacy`, `balanced`, `easy`).
  2. `--engine auto` ngay trước khi chạy `probe` (nhãn `uncertain` sau `source_review`) HOẶC ngay trước khi vào vòng dịch `hybrid` (nhãn `easy`).
- **Không chạy preflight GPU** khi `--engine agy` hoặc khi `--engine auto` phân loại CPU/`source_review` ra `hard → agy`.

### 4.2. Danh mục 5 kiểm tra & Thông điệp tư vấn khắc phục

Mọi lỗi preflight trả về dict `{"ok": False, "error_code": "local_runtime_remediation_required", "reason": "<mã ngắn>", "message": "<hướng dẫn 3 phần>"}`. Thông điệp hiển thị cho người dùng luôn có cấu trúc `[Nguyên nhân]` · `[Cách khắc phục]` · `[Lệnh chạy tiếp]`:

| Trường hợp (`reason`) | Điều kiện kích hoạt | Nội dung tư vấn chính |
|---|---|---|
| `missing_llama_model` | `llama_model` rỗng / chưa khai báo (và không ở chế độ dùng server đã bật sẵn với model rõ ràng). | Khai báo `DICH_TRUYEN_LLAMA_MODEL` trong `.env` (hoặc `--llama-model`); nếu chủ ý dịch cloud thì chạy `--resume --engine agy`. |
| `missing_model_or_shard` | File `.gguf` không tồn tại hoặc thiếu bất kỳ split shard nào từ `expected_gguf_shard_paths()`. | Liệt kê tên tệp/shard bị thiếu, hướng dẫn kiểm tra lại thư mục model rồi chạy `--resume`. |
| `invalid_mtp_config` | `llama_mtp_model` không `disabled`/`builtin` nhưng file thiếu hoặc lệch kiến trúc GGUF so với model chính. | Sửa `DICH_TRUYEN_LLAMA_MTP_MODEL`, dùng `--llama-mtp-model builtin` (nếu model nhúng sẵn MTP) hoặc `--llama-mtp-model none`. |
| `missing_llama_bin` | `llama_autostart=True`, server chưa phản hồi `/health` tại `llama_url`, và không tìm thấy `llama_bin`. | Cài đặt hoặc cập nhật `DICH_TRUYEN_LLAMA_BIN` trỏ tới `llama-server` / `llama-server.exe` rồi chạy `--resume`. |
| `server_unreachable_or_start_failed` | `llama_autostart=False` và `/health` không phản hồi, HOẶC `LlamaServerManager.start()` thất bại (hết VRAM, cổng bận, cờ lỗi). | Đính kèm dòng lỗi cuối ngắn gọn của `llama-server` (ẩn đường dẫn cá nhân nhạy cảm nếu cần), gợi ý giải phóng VRAM (ví dụ dừng container WSL Docker đang dùng GPU) hoặc kiểm tra cổng `llama_url`, rồi chạy `--resume`. |

Tương tự, lỗi cấu hình biến môi trường hiệu chuẩn trả `status = "paused"`, `error_code = "calibration_remediation_required"` với hướng dẫn sửa đủ cặp `DICH_TRUYEN_DIFFICULTY_CALIBRATION` + `DICH_TRUYEN_DIFFICULTY_DIGEST` (hoặc bỏ cả hai dòng để dùng bản đóng gói sẵn `v2130-gemma4-26b-qat.json`).

### 4.3. Tự nạp lại `.env` khi `--resume` (`src/dich_truyen_agent/orchestrator/orchestrator.py`)

- Trong `_run_once_resume`: đọc `prev_error_code = summary.get("error_code")`.
- Khi `summary.get("status") == "paused"` và `prev_error_code in ("local_runtime_remediation_required", "calibration_remediation_required")`:
  - Nạp lại từ `.env` (chỉ áp dụng cho các trường không bị ghi đè tường minh qua cờ CLI của lần `--resume`):
    - Với `local_runtime_remediation_required`: các trường `llama_bin`, `llama_model`, `llama_mtp_model`, `llama_mtp_disabled`, `llama_lora`, `llama_lora_disabled`, `llama_url`, `llama_n_cpu_moe`, `llama_autostart`.
    - Với `calibration_remediation_required`: `difficulty_calibration_path`, `difficulty_calibration_digest` (nếu cả hai đều bị xóa khỏi `.env`, cho phép quay về bản đóng gói sẵn `BUNDLED_DEFAULT_CALIBRATION_*`).
  - Cập nhật lại `run_policy` trong `run_summary.json` và tiếp tục đúng bước đang dở (không chạy lại các chương/crawl đã hoàn tất).
- Tất cả các kịch bản `--resume` khác (duyệt cổng QA/crawl, tạm dừng quota 5h/tuần) giữ nguyên quy tắc ghim cứng `RunPolicy` như trước để không làm trôi cấu hình giữa chừng.

---

## 5. Văn phong Cổ trang Mềm dẻo (`tone: archaic`), Khóa Tên Phiên âm `·` & Bảo toàn `author_note`

### 5.1. Dọn mâu thuẫn prompt gốc & Hướng dẫn từ vựng cổ trang cho Gemma 4

Kiểm tra trực tiếp mã nguồn cho thấy chính template hiện hành đang chứa hai ví dụ trái ngược với luật cổ trang (`"ông ta"` bị cấm bởi `_MODERN_PRONOUN_MULTI_RE`, và `"khai mạc"` mang sắc thái hiện đại):

1. `templates/styles/tien_hiep.yaml`:
   - Sửa guideline đại từ trưởng bối nam chính diện (dòng 29): bỏ `"ông ta"`, thay bằng `"ông"`, `"ông ấy"` hoặc danh xưng vai vế (`"lão nhân"`, `"trưởng lão"`).
   - Sửa ví dụ few-shot `宗门大比即将开始，各路天才齐聚一堂。` (dòng 59) từ `"Tông môn đại tỷ sắp khai mạc, các lộ thiên tài tề tựu một nơi."` thành `"Tông môn đại tỷ sắp mở màn, thiên tài các ngả tề tựu một nơi."`
2. `.harness/source/agents/translator.md`:
   - Sửa ví dụ `narrator_pronoun` (dòng 59): thay `"ông ta"` bằng `"ông ấy"`.
   - Chạy `uv run python tools/sync_harness_adapters.py` để đồng bộ toàn bộ 28 file harness adapters.
3. `src/dich_truyen_agent/orchestrator/runners/llama_server.py` (`_load_shared_craft_rules`):
   - Bổ sung một quy tắc ngắn gọn về từ vựng cổ trang (chỉ áp dụng khi văn phong cổ trang / `tone: archaic`): hạn chế liên từ convertese `"bất quá"` (ưu tiên `"có điều"`, `"nhưng"`, `"chỉ là"`), tránh từ hành chính hiện đại (`khai mạc`, `suất tuyển dụng`, `nhân viên`…) trong mạch kể cổ đại nghiêm túc, và giữ đúng sắc thái trang phục/sinh hoạt cổ (`劲装` → `võ phục gọn gàng`, không dịch thành `cẩm y`; `寮舍` → `lều xá` / `phòng xá`).

### 5.2. Quét gợi ý mềm `<archaic_diction_hints>` cho `final_qa` (không chặn cứng)

- Bổ sung helper `_find_archaic_diction_hints(vi_text: str) -> list[tuple[int, str]]` trong `src/dich_truyen_agent/qa.py`:
  - Quét từ dòng 2 trở đi (bỏ qua dòng tiêu đề L1).
  - Trước khi khớp regex trên từng dòng, xóa tạm toàn bộ nội dung nằm trong cặp ngoặc vuông `[…]` (`re.sub(r"\[[^\]]*\]", "", line)`) để không bao giờ bắt nhầm bảng trạng thái hệ thống.
  - Danh sách từ/cụm nhạy cảm (không phân biệt hoa thường, khớp theo ranh giới từ `(?<!\w)...(?!\w)`): `bất quá`, `khai mạc`, `bế mạc`, `suất tuyển dụng`, `tuyển dụng`, `nhân viên`, `phỏng vấn`, `hợp đồng lao động`, `chỉ tiêu tuyển sinh`.
- **Nguyên tắc mềm dẻo tuyệt đối:**
  - **Không** tạo `QAFinding` trong `run_qa_check()`.
  - **Không** ghi lỗi hoặc cảnh báo vào `reports/qa-report.yaml`.
  - **Không** kích hoạt local surgical repair.
  - Chỉ trong lượt `run_batched_bilingual_qa` của `final_qa.py` khi `tone == "archaic"` và chương thuộc revision `"easy-v2"`, nếu có kết quả gợi ý thì đính kèm thẻ:
    ```text
    <archaic_diction_hints>
    Gợi ý mềm (KHÔNG phải lỗi bắt buộc): L12 ('bất quá'), L45 ('khai mạc').
    Nếu dòng thuộc mạch kể/thoại cổ trang nghiêm túc thì kết hợp thay bằng từ cổ điển tự nhiên trong patches; nếu là lời bông đùa xuyên không, giễu nhại hoặc thuật ngữ hệ thống có chủ đích thì GIỮ NGUYÊN (không tính vào defects).
    </archaic_diction_hints>
    ```
  - *(Chữ ký kiểm tra `validate_bilingual_patch` chấp nhận patch chỉ sửa gợi ý mềm này mà không cần có entry trong `defects`, đồng thời vẫn áp dụng đủ kiểm tra tất định về CJK dư, ngoặc, alias cấm và đại từ hiện đại.)*

### 5.3. Khóa bắt buộc tên phiên âm ngoại lai (`·`/`・`/`•`) trong `easy-v2`

- Trong `_format_glossary_line()` (`src/dich_truyen_agent/orchestrator/easy_prompt.py`): nếu chuỗi nguồn `src` chứa bất kỳ ký tự phân cách phiên âm nào trong `("·", "・", "•")`, đặt `is_required = True` để mọi tên ngoại lai xuất hiện trong chương không bao giờ bị cắt bỏ khi chật ngân sách mềm `soft_cap`.
- Trong prompt local glossary mining (`src/dich_truyen_agent/orchestrator/hybrid_glossary.py`): bổ sung hướng dẫn ngắn giữ nhất quán quy tắc phiên âm tên riêng có dấu `·` theo tiền lệ đã có trong glossary.

### 5.4. Bảo toàn thông báo tác giả (`is_note=True`)

- **Mở rộng nhận diện ngắn:** Bổ sung các mẫu thông báo thực tế vào `_NOTICE_TITLE_RE` và `_NOTICE_BODY_RE` (`difficulty_features.py`, dùng chung bởi `is_runtime_author_note` trong `easy_prompt.py`): `聊聊`, `汇报`, `说一下`, `推本`, `完结感言`, `月初`, `月底`, `补更`, `欠更`, `卡文`, `整理大纲`. Vẫn giữ nghiêm hai rào an toàn: `<= 450` CJK và `< 2` khối hội thoại (`_QUOTE_BLOCK_RE`).
- **Giữ glossary khớp mặt chữ:** Trong `_fit_span()` (`easy_prompt.py`), bỏ phép thay thế `{} if is_note else glossary`; truyền trực tiếp `glossary` vào `_select_easy_glossary(raw_span, glossary, soft_cap)` để tên sách, tác giả, nhân vật thực sự xuất hiện trong thông báo vẫn được dịch đúng chuẩn canonical.
- **Kiểm định tất định CPU trước khi promote (`verify_author_note_fidelity`):** Thêm hàm `verify_author_note_fidelity(raw: str, vi: str, *, chapter_id: int) -> list[str]` trong `easy_prompt.py` và gọi trong `HybridTranslationPipeline` đối với chương `is_note=True`:
  1. **Tiêu đề:** Dòng 1 không rỗng, khớp `^#\s*Chương\s+{chapter_id}:\s+\S+`, không sót chữ Hán.
  2. **Bảo toàn con số:** Mọi con số Ả Rập (`\d+(?:[.,]\d+)?`) xuất hiện trong thân nguyên tác (sau khi bỏ dòng tiêu đề đầu tiên) phải hiện diện tương ứng trong thân bản dịch (so sánh theo multiset hoặc tập giá trị số chuẩn hóa; không để rơi mất mốc giờ/ngày/số phiếu/số chương).
  3. **Độ đầy đủ:** Thân bản dịch không rỗng và `len(vi_body.strip()) >= max(20, count_cjk_chars(raw_body))`.
  - Nếu trả danh sách lỗi khác rỗng: thực hiện tối đa 1 lượt local sửa/sinh lại ngắn; nếu vẫn còn lỗi thì escalate riêng chương thông báo ngắn đó lên `agy` trước khi promote (tránh trượt cổng `failed_notes` như chương `1402`).

---

## 6. Tối ưu `final_qa` — Chia lô Cân bằng 1-Turn Song song, Khóa `checked_last_region` & Vá Quota Guard

### 6.1. Cơ sở chọn 1-turn song song thay vì multi-turn warm session

Chỉ số `cost_ratio` của cổng §9 tính theo `inclusive_tokens = input_tokens + cache_read_tokens + output_tokens`. Trong khi đó, mỗi phiên `agy` CLI 1-turn tiêu tốn cố định khoảng `30.750` token nền (`cache_read_tokens`). Nếu ghép nhiều lô vào một phiên đa lượt (`multi-turn`), `cache_read_tokens` sẽ cộng dồn bậc hai `O(K^2)` theo số turn và mất tính song song. Do đó, giữ kiến trúc **1-turn song song** đồng thời giảm số lô mồ côi 1 chương và chạy toàn bộ lô trong 1 đợt duy nhất mang lại lợi ích kép trên cả token lẫn thời gian tường (`wall_seconds`).

### 6.2. Thuật toán chia lô cân bằng (`batch_easy_chapters_for_qa` trong `src/dich_truyen_agent/orchestrator/final_qa.py`)

- Hằng số mặc định mới:
  - `DEFAULT_QA_BATCH_MAX_CHAPTERS = 3`
  - `DEFAULT_QA_BATCH_PAIR_MAX_CJK = 6_800` (cho phép ghép đôi 2 chương dài vừa `~2.800–3.400` CJK như *Thuật Sư* thay vì tách lẻ 1 chương/lô)
  - `DEFAULT_QA_BATCH_TRIPLE_MAX_CJK = 7_500` (cho phép ghép 3 chương ngắn/vừa `~1.800–2.500` CJK)
  - `DEFAULT_QA_MAX_WORKERS = 5` (xử lý song song trọn vẹn 14–15 chương như `[3, 3, 3, 3, 3]` hoặc `[3, 3, 3, 3, 2]` trong **1 đợt duy nhất**)
- Thuật toán gom tăng dần theo `chapter_id` (giữ tương thích chữ ký khi caller truyền tường minh `max_chapters` hoặc `max_cjk`):
  1. Nếu lô đang mở `cur` có `len(cur) == 1`: thêm chương kế tiếp khi `cur_cjk + ch_cjk <= pair_max_cjk`.
  2. Nếu `len(cur) == 2` (và `max_chapters >= 3`): thêm chương kế tiếp khi `cur_cjk + ch_cjk <= triple_max_cjk`.
  3. **Tái cân bằng đuôi chống lô mồ côi:** Sau vòng gom, nếu `len(batches) >= 2`, `len(batches[-1]) == 1` và `len(batches[-2]) == 3`, chuyển chương cuối của `batches[-2]` sang đầu `batches[-1]` nếu tổng CJK của cặp mới `<= pair_max_cjk` (ví dụ `[3, 1] → [2, 2]`, `[3, 3, 1] → [3, 2, 2]`).

### 6.3. Khóa kiểm vùng cuối `checked_last_region` chống rơi chú ý ở lô 3 chương

- Tách helper `_format_interleaved_bilingual_with_last_region(raw: str, vi: str) -> tuple[str, str | None]` trong `final_qa.py` (hàm `format_interleaved_bilingual_chapter` gọi lại helper này để giữ nguyên tương thích chữ ký), trả về `(text, last_region_id)` (ví dụ `"r22"`).
- Schema JSON yêu cầu trong prompt `run_batched_bilingual_qa`:
  ```json
  {
    "chapters": {
      "<chapter_id>": {
        "checked_last_region": "r<N>",
        "defects": [{"code": "<1 trong 7 mã>", "line": 12, "source_ids": ["s10"]}],
        "patches": [{"line": 12, "text": "<dòng đã sửa, 1 dòng duy nhất>"}]
      }
    }
  }
  ```
- **Quy tắc kiểm chứng tất định CPU sau mỗi lô:**
  1. Mọi `chapter_id` trong lô **bắt buộc** phải có mặt trong `result["chapters"]` (chấp nhận key kiểu `str` hoặc `int`).
  2. Riêng với lô có **`len(batch) == 3`** (và chương có `last_region_id` khác `None`): giá trị `checked_last_region` trả về **bắt buộc** phải khớp đúng `last_region_id` của chương đó.
  3. Nếu bất kỳ chương nào không đạt (1) hoặc (2), gom vào danh sách `incomplete_cids` và tự động gọi **tối đa 1 lượt bù đơn lẻ** (`phase = f"final_qa_retry_{cid}"`, 1 chương/lượt) cho riêng các chương chưa được kiểm đủ trước khi tổng hợp `replacements` và commit `qa_transaction`.

### 6.4. Vá lỗi `UltraQuotaGuard` trong `_agy_qa_batch` (`src/dich_truyen_agent/orchestrator/graph.py`)

- Thay đoạn `hasattr(active_quota_guard, "check")` cũ (không khớp giao diện `probe()` + `evaluate()` của `UltraQuotaGuard`) trong `_agy_qa_batch` (và bất kỳ lượt `final_qa_pronoun_followup` nào) bằng helper dùng chung `_check_quota(active_quota_guard, model, auto_wait_5h=bool(getattr(config, "quota_auto_wait_5h", True)))` từ `src/dich_truyen_agent/orchestrator/quality_agent.py`.

---

## 7. Ma trận Kiểm thử & Tiêu chuẩn Hoàn thành Chặng 1 (`v2.13-core`)

### 7.1. Ma trận kiểm thử tự động (Offline)

| Tập kiểm thử | Nội dung bắt buộc kiểm chứng |
|---|---|
| `tests/test_difficulty_features.py` & `tests/test_difficulty_calibration.py` | `FEATURE_VERSION == "v2130-features-v1"`, `transliteration_dots_per_1k`, `foreign_entities_per_1k`, `ood_thresholds` sinh thuần từ hai sách mốc (`cross_reads = 0`), chuyển `easy → uncertain` trên mẫu OOD mà vẫn giữ `4/4` fold *Cẩu Tại* (`easy`) vs *Kiếm Lai* (`hard`), nạp mặc định `BUNDLED_DEFAULT_CALIBRATION_RELPATH` khi `.env` trống, và dừng `calibration_remediation_required` khi `.env` khai báo thiếu 1 biến hoặc sai digest. |
| `tests/test_local_runtime_preflight.py` *(hoặc gộp trong `test_book_router.py` / `test_orchestrator_resume.py`)* | Đủ 5 mã lý do của `check_local_runtime_readiness` trả `paused` (`exit_code = 2`) kèm thông điệp 3 phần; không yêu cầu GPU khi `--engine auto` phân loại `hard → agy`; `--resume` tự nạp lại `.env` sau `local_runtime_remediation_required` / `calibration_remediation_required` và vẫn giữ ghim cứng `RunPolicy` với các loại `paused` khác. |
| `tests/test_easy_prompt.py` & `tests/test_qa.py` | `tien_hiep.yaml` và `translator.md` không còn `"ông ta"` / `"khai mạc"`; `_find_archaic_diction_hints` bỏ qua `[…]` và không sinh `QAFinding`; khóa `required` cho thuật ngữ chứa `·`/`・`/`•`; giữ glossary khớp mặt chữ khi `is_note=True`; `verify_author_note_fidelity` bắt đúng lỗi thiếu tiêu đề, mất số, cụt thân bài. |
| `tests/test_final_qa.py` | `batch_easy_chapters_for_qa` cho `[3, 2]`, `[2, 2]`, `[3, 2, 2]`, và cặp chương `~3.000` CJK ghép đôi `[2, 2, 1]`; retry đơn lẻ khi thiếu key chương hoặc sai `checked_last_region` ở lô 3 chương; chấp nhận patch gợi ý mềm `<archaic_diction_hints>` không có entry `defects`; tương thích ngược `easy-v1` + `easy-v2`; `_check_quota` gọi đúng `probe()` + `evaluate()`. |

### 7.2. Cổng chất lượng bắt buộc khi hoàn tất Chặng 1

1. Bộ lệnh chất lượng offline toàn bộ đạt mã thoát `0`:
   ```powershell
   $env:PYTHONUTF8=1
   $env:UV_CACHE_DIR="$PWD\.uv-cache"
   uv lock --check --offline
   uv run python -m pytest -q
   uv run ruff check src tests main.py tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
   uv run ruff format --check src tests main.py tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
   uv run python tools/sync_harness_adapters.py --check
   uv run python tools/check_privacy_hygiene.py
   ```
2. Kiểm chứng phân loại CPU chỉ-đọc trên các sách cục bộ (không chạm tập niêm phong `1100–1139` và không sửa `books/*`): xác nhận *Cẩu Tại* và *Long Tạng* đạt `easy`, *Kiếm Lai* đạt `hard`, còn *Thuật Sư* và *Hogwarts* tự động chuyển `uncertain` kèm cờ OOD (`transliteration_dots` / `foreign_entities`).
3. Chỉ sau khi hoàn tất và kiểm chứng Chặng 1 mới mở chu kỳ thiết kế **Chặng 2 (`v2.13-acceptance`)** để đóng băng mã nguồn, chạy nghiệm thu lát cắt, mở tập `continuous` 40 chương niêm phong và quyết định đổi mặc định sang `--engine auto`.
