# Đánh giá thực chiến v2.12.0 — `--engine auto` (`easy-v1`) trên *Long Tạng* (*龙藏*)

**Ngày đo thật:** `2026-12-29` – `2026-12-30`
**Mốc mã nguồn trước đánh giá cuối:** `4779739` (bổ sung bộ lọc East-Asian script trong `translation` của glossary ngay sau lượt sạch 60 chương)
**Quyết định mặc định:** Giữ nguyên `--engine agy` và `--hybrid-quality-profile legacy` cho tới khi hoàn tất vòng `v2.13` và mở tập `continuous` 40 chương niêm phong.
**Workspace chuẩn lưu giữ cục bộ (gitignored):** `books/long-tang-clean-60` (60 chương đầu độc lập, dùng làm baseline đối chứng cho pha sau).

---

## 1. Mục tiêu và bối cảnh thực nghiệm

Sau đợt nghiệm thu lát cắt 45 chương ([2026-12-28-v2120-easy-hybrid-acceptance.md](2026-12-28-v2120-easy-hybrid-acceptance.md)), nhóm tiến hành thử nghiệm vận hành thực tế **`--engine auto --hybrid-qa-mode selective --qa-repair auto`** trên một bộ truyện tiên hiệp hoàn toàn mới: ***Long Tạng* (*龙藏*)** — tác giả *Yên Vũ Giang Nam*, nguồn `piaotia.com` (`1.592` chương, `--style tien_hiep`).

Quy trình gồm 4 lượt tiến hóa nối tiếp:

1. **Lượt 1 (`20` ch):** kiểm thử end-to-end lần đầu `--engine auto` qua CLI.
2. **Lượt 2 (`21–50` ch):** đo hiệu năng ổn định (không còn chi phí seed mở đầu).
3. **Lượt 3 (`51–150` ch):** stress test đường dài 100 chương liên tục, kích hoạt thật `easy_monitor` mốc 20 & 40, xác nhận 3 đoạn, tự khóa `locked_engine: agy` và kiểm chứng watchdog WSL Docker GPU.
4. **Lượt 4 (`books/long-tang-clean-60`, `60` ch độc lập):** chạy lại từ đầu bằng **1 lệnh `-y` duy nhất** không kế thừa dữ liệu cũ sau khi vá toàn bộ lỗi gốc.

---

## 2. Chuỗi lỗi thực chiến phát hiện & các commit khắc phục

| Commit | Lỗi phát hiện khi chạy thật | Giải pháp đã áp dụng |
|---|---|---|
| `71c8d89` | Thiếu bản cài cố định `calibration.json` và `translate_node` chưa nối callback phân loại workspace. | Cài `templates/calibration/v2120-gemma4-26b-qat.json` (`digest: e108299c...`), hỗ trợ đọc `.env` + đường dẫn tương đối, nối `classify_workspace_source` & `build_auto_routing_context`. |
| `d57f888` | Chữ ký gọi `open_translation_session`, `LlamaServerManager`, `LlamaServerClient` và `.usage` trong `build_auto_routing_context` bị lệch. | Căn chỉnh đúng contract của `AgyRunner`, `LlamaServerManager` và trả `SimpleNamespace(text, usage)`. |
| `a3d24e9` | CLI truyền trùng `engine` giữa `hybrid_cfg` và `resolved_easy` vào `OrchestratorConfig`. | Gộp thành một dict `merged_hybrid_cfg` trước khi khởi tạo. |
| `60a6781` | (a) `<天地狂徒>` kích hoạt cảnh báo giả `html_tags`; (b) local glossary mining 96 ứng viên tràn `16k` ctx; (c) `routing.jsonl` rỗng & `last_committed_chapter` không cập nhật; (d) `easy_monitor` chưa nối vào `HybridTranslationPipeline`; (e) đại từ hiện đại (`ông ta`) còn sót ở chương seed. | (a) Regex `_HTML_TAG_RESIDUE_RE`; (b) sub-batch `<= 40` ứng viên + split retry khi overflow; (c) `append_audit()` + `write_projections()` sau mỗi commit; (d) nối `easy_monitor.monitor()` ở mốc 20/40; (e) tiêm `<archaic_pronoun_fixes_required>` và mở rộng quét `final_qa`. |
| `3a76f5b` | Chương `87` (`二合一大章`) phủ luôn chương `88` bị chặn nhầm là `clear numeric chapter gaps: [88]`. | Nhận diện marker `二合一` / `三合一` / range title trong `crawler.py` và định tuyến vào `catalog_notes`. |
| `cdaecd7` | `quality_agent._check_quota()` gọi `UltraQuotaGuard.evaluate(model)` thay vì `probe()` trước. | Gọi `guard.probe()` lấy `QuotaSnapshot` trước `evaluate(snapshot, model=model)`. |
| `4779739` | (a) Chính tựa sách `龙藏` lọt vào `glossary.yaml` (`Long Tạng`) gây bão repair & `36%` escalate ở `51–138`; (b) `v2120_findings` (`ch.131, 138`) báo `stale_hash` sau khi `final_qa` đã vá xong; (c) mâu thuẫn prompt khiến 3 chương còn sót `ông ta`. | (a) Chặn tựa sách CJK & cắt tiền tố `<BookTitle> 第N章` trong `glossary.py`, `hybrid_glossary.py`, `hybrid.py`, `hybrid_quality.py`; (b) `RoutingStore.resolve_findings()` sau `final_qa` commit & bỏ qua row `resolved` trong `merge_ledger_findings`; (c) thêm pass `final_qa_pronoun_followup` gom tối đa 5 chương/lượt. |
| *(bản vá hiện tại)* | `6/9` cảnh báo còn lại trên `clean-60` do chữ Hán lẫn trong `translation` của glossary local (`漓泉散 → 漓 Tuyền Tán`, `晏铭 → 晏铭`). | Chặn `EAST_ASIAN_SCRIPT_RE.search(trans)` trong `extract_glossary_local`, `prepare_glossary_merge` và bỏ qua entry non-canonical lẫn chữ Hán trong `build_chapter_glossary_context`. |

---

## 3. Đối chiếu định lượng: Trước vá (`51–150`, nhiễm `龙藏`) vs Sau vá (`long-tang-clean-60`)

| Chỉ số | Trước vá (`51–150`, nhiễm `龙藏`) | Sau vá (`long-tang-clean-60`, độc lập) |
|---|---|---|
| Raw CJK xử lý | `249.360` (`100` ch) | `132.617` (`60` ch) |
| Chạy `-y` xuyên suốt 1 lệnh | Dừng ở `ch.14` / `ch.87` / `ch.75` | **Đạt:** `crawl` (`60/60`, `warnings: []`) → `qa-report` (`52m 36s`) |
| Điểm CPU (`difficulty.yaml`) | `24,34` (`easy`, 4 quartiles) | **`23,88` (`easy`, 3 quartiles: `26,1 / 22,9 / 22,1`)** |
| `龙藏` trong `glossary.yaml` | Có (`50/51` cảnh báo) | **Không (`0` cảnh báo `龙藏`)** |
| Tỷ lệ `chapter_escalated` | `36,0%` (`32/89` ch) | **`5,3%` (`3/57` ch: `17, 24, 32`)** — giảm **`6,8x`** |
| Local surgical repair thành công | `33,3%` (`15/45`) | **`84,6%` (`11/13`)** |
| Tốc độ local GPU (`Gemma-4-26B-A4B QAT`) | `49,13s/ch` (`82,9 tok/s`) | **`23,08s/ch` (`107,09 tok/s`)** — nhanh gấp **`2,1x`** |
| Local glossary mining | `10` cửa sổ, `warnings: 0` | **`6` cửa sổ, `480` ứng viên → `109` chấp nhận, `389` loại, `warnings: 0`** (`total=145`) |
| `easy_monitor` mốc `20` & `40` | Mốc 20 trượt → mốc 40 trượt → khóa `agy` (`139–150`) | **Mốc 20 (`ch.24`) trượt → rescue `agy`, `streak: 1`; mốc 40 (`ch.45`) ĐẠT → reset `streak: 0`** |
| `routing.jsonl` / `last_committed_chapter` | `123` dòng / `ch.138` | **`169` dòng / `ch.60`** |
| `final_qa` vá giao dịch | `258` dòng / `69` ch (`43` rev) | **`159` dòng / `57` ch (`31` rev + `1` pronoun follow-up, `blocked: []`)** |
| Cảnh báo `modern_pronoun` (`ông ta`...) | `3` chương (`2, 3, 74`) | **`0 / 60` chương** |
| Kết quả `qa-report.yaml` | `2` lỗi `stale_hash` / `54` warning | **`0` lỗi (`passed: true`) / `9` warning** (`6/9` do chữ Hán lẫn trong glossary `translation` — đã vá) |
| Tỷ lệ độ dài Việt / Trung gốc | `3,52x – 4,33x` (`avg 3,84x`) | `3,57x – 4,10x` (`avg 3,80x`) |
| Token Cloud (`agy`) | `2,52M` no-cache / `8,11M` incl-cache | `1,14M` no-cache / `2,46M` incl-cache (`cache_hit: 58,2%`) |
| Tiêu hao quota Ultra | 5h `-10,38%` · weekly `-1,64%` | **5h `-1,94%` (`87,3%→85,4%`) · weekly `-0,62%` (`54,1%→53,5%`)** |
| Nội suy cả bộ `1.592` chương *Long Tạng* | — | **~`16,5%` quota tuần** |

*(Ghi chú: Watchdog WSL Docker GPU hoạt động suốt các lượt chạy `51–150` và `clean-60` với `0` byte log tranh chấp; tiến trình `llama-server` đều tự tắt sạch sau khi hoàn tất.)*

---

## 4. Trạng thái lưu giữ & khuyến nghị cho pha tiếp theo (`v2.13`)

- **Dọn dẹp workspace:** Đã xóa 3 workspace thử nghiệm cũ (`books/long-tang`, `books/long-tang-50`, `books/long-tang-150` cùng 3 lock file tương ứng). Chỉ giữ lại **`books/long-tang-clean-60`** (đủ 60 chương dịch, `glossary.yaml` sạch 145 thuật ngữ, `routing.jsonl` 169 dòng, `qa-report.yaml` 0 lỗi) làm mốc tham chiếu cục bộ cho pha benchmark tiếp theo.
- **Đánh giá độ chín kiến trúc `v2.12`:** Sau khi vá các lỗi thực chiến trên, luồng `--engine auto` (`easy-v1`) đạt độ ổn định và hiệu quả chi phí cao trên truyện tiên hiệp/phổ thông (`23,1s/ch` local, `5,3%` escalate, `0` lỗi QA, `0` cảnh báo đại từ cổ trang, `~0,62%` quota tuần cho 60 chương).
- **Hạng mục còn lại trước khi cân nhắc nâng `auto` thành mặc định (`v2.13`):**
  1. Bổ sung đặc trưng phiên âm ngoại lai & mật độ thuật ngữ cho truyện kỳ huyễn phương Tây (như *Thuật Sư*).
  2. Chuẩn hóa mẫu `author_note` ngắn phát sinh mới.
  3. Gom lô `final_qa` thích ứng theo ngân sách ký tự CJK cho chương ngắn để giảm thêm chi phí cloud.
  4. Tự lùi êm (`graceful fallback`) sang `agy` khi `.env` chưa cấu hình `llama-server` cục bộ.
  5. Mở niêm phong tập kiểm định dài 40 chương liên tục (`continuous`) trong `.tmp-bench/v2120`.
