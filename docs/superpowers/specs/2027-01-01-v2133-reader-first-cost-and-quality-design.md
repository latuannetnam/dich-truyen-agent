# v2.13.3 — Giảm chi phí và bảo toàn chất lượng Reader-First

Ngày 2027-01-01 · Đề xuất thiết kế · Mã thử nghiệm `v2133`. Phiên bản package vẫn là `2.13.0`. Tài liệu này chưa cho phép triển khai, chạy benchmark hoặc phát hành.

**Quyết định của chủ dự án.** Reader-First hiện tại luôn là mặc định. Dù đạt toàn bộ tiêu chí, bản tối ưu chỉ được xem xét đổi mặc định sau khi chủ dự án xem báo cáo kết quả và duyệt riêng. Không tự bật qua `auto`, biến môi trường, `-y`, migration hoặc resume.

## 1. Mục tiêu và phạm vi

Giữ chất lượng đọc của Reader-First tại `f415b4d` (A) làm điều kiện tiên quyết. B là ứng viên tối ưu. B chỉ chạy ở workspace benchmark tách biệt trong giai đoạn nghiên cứu. Kết quả không đủ chắc chắn đồng nghĩa với giữ A. Không có bộ chấm hữu hạn nào bảo đảm mọi chương tương lai đều ngang A. Cam kết kỹ thuật là bảo toàn đường chạy A, tránh ghi đè dữ liệu và chặn phát hành khi chứng cứ yếu hoặc có hồi quy.

| Phương án | Lợi ích | Rủi ro và quyết định |
|---|---|---|
| Khắc phục retry, giảm prefix trong phiên độc lập, sau đó thử từng thay đổi riêng | Dễ truy nguyên chi phí và giữ nguyên cách biên tập | Chọn trước. Có thể chưa đủ giảm 30% |
| Tái sử dụng phiên QA ngắn và lọc glossary | Có thể giảm chi phí lặp lại | Lịch sử có thể ảnh hưởng văn phong, tên riêng và patch. Mỗi tính năng phải qua thử nghiệm riêng |
| Gộp hai chương đại trà, giảm reasoning hoặc bỏ QA chương sạch | Ít lượt gọi hơn | Loại khỏi ứng viên đầu. Sáu chương regular trước đây là bằng chứng chống bỏ QA. Chỉ nghiên cứu ghép có điều kiện ở giai đoạn sau |

**Đích vận hành cho Long Tàng 1–60.** Trung vị ≤ 1.450.000 cloud token không tính cache-read và ≤ 55 phút từ đầu đến export. Mong muốn 1,30–1,45 triệu, mở rộng ≤ 1,25 triệu nếu chất lượng vẫn đạt. Tăng tốc không bù được lỗi dịch. Mục tiêu chất lượng tham chiếu 8,7–8,8 trên mẫu lịch sử, tiêu chí quyết định là so sánh mù theo cặp với A trong cùng đợt đo (§7).

### 1.1. Dữ liệu gốc và giới hạn suy luận

Xem [đánh giá Reader-First](../../benchmarks/2027-01-01-v2132-long-tang-reader-first-evaluation.md), [đối chứng trước đó](../../benchmarks/2027-01-01-v2130-long-tang-field-evaluation.md) và [nghiệm thu streaming](../../benchmarks/2026-12-30-v2131-streaming-qa-acceptance.md). Đối chiếu với `reports/runs/*/run_summary.json`, `routing.jsonl` và metadata sự kiện native trong hai workspace Long Tàng.

| Hạng mục | Cũ | A | Chênh lệch |
|---|---:|---:|---:|
| QA gồm Pass-2 | 618.100 | 1.195.408 | +577.308 |
| Dịch cloud gồm retry | 192.045 | 591.545 | +399.500 |
| Glossary cloud | 0 | 204.570 | +204.570 |
| Metadata và monitor | 51.457 | 61.758 | +10.301 |
| Tổng | 861.602 | 2.053.281 | +1.191.679 |

- A có 3 seed, 6 escalation, 51 chương local được QA trong 50 batch, gồm cặp 24 và 27. Prompt Reader-First, trần ghép **tổng** 3.600 CJK, cứu hộ khi cần, không ép mọi chương thành singleton. Batch không nhất thiết gồm hai số chương liên tiếp. Giữ hành vi thực này trong A.
- Riêng QA tăng 273.376 input, 275.779 thinking và 28.153 output còn lại. Có 11/50 lượt không đọc cache so với 2/36 trước đó. Khoảng 30.100 token prefix là ước lượng từ lượt có cache. Chưa xác định nguyên nhân dịch vụ, kích thước từng công cụ hoặc tác dụng của warm session.
- Chương 26 trượt monitor, Gemini ghi `chuong-026` thay cho `chuong-0026`. Fallback tốn thêm 187.202 token. Chưa biết bản ghi sai tên có đạt kiểm định hay ngang chất lượng bản fallback. Chương 47 cũng trượt monitor. Hai trường hợp này không phải bằng chứng để hạ ngưỡng monitor.
- Nếu tránh được một fallback và 9 + 4 + 3 lượt mất cache tương ứng QA, Gemini dịch và glossary, phép tính minh họa cho 1.384.479 token. Không dùng số mô phỏng này để nghiệm thu. Riêng glossary đã có 3/6 lượt đọc cache, nên chưa có cơ sở hứa giảm xuống 60k bằng warm session.
- A đạt 8,784, 0 lỗi nghiêm trọng trên **15 chương được chọn**, 15/15 đúng ngoặc. Một số ví dụ trong prompt đến từ chính tập này. `adjudicated = 0` chỉ có nghĩa chưa vượt ngưỡng phân xử. Không ngoại suy thành 60 chương không lỗi.

## 2. Tách bản đối chứng, ứng viên và dữ liệu

### 2.1. Ba mốc so sánh

1. **A lưu trữ** gồm SHA mã nguồn, hash scope, hash từng đầu vào/đầu ra và chỉ số của `books/long-tang-v2132-60`. Chỉ đọc. Neo chất lượng lịch sử để nhận ra khi cả A và B cùng xuống do model thay đổi.
2. **A chạy lại** dùng checkout sạch của `f415b4d`, cùng lockfile, runtime, model, cấu hình và dữ liệu ban đầu với B. Giữ log của từng lần. Xác nhận HEAD chạy không bật thử nghiệm cho cùng kết quả với A trên fixture cố định trước khi đo.
3. **B** dùng mã ứng viên và manifest đóng băng. Mỗi phép so sánh thay một biến. Sau cùng đo lại tổ hợp đã chọn trực tiếp với A. Không cộng dồn mức tiết kiệm từ các thử nghiệm riêng.

Mỗi lần chạy có thư mục độc lập `.tmp-bench/v2133/<experiment>/<replicate>/<arm>/`, workspace vật lý riêng, không hardlink, junction hay symlink về nguồn. Chỉ công cụ benchmark và worker cô lập được xử lý nội dung theo quyền đọc hiện hành. Main Agent chỉ nhận metadata, số liệu và mã lỗi. Không ghi, đổi tên, dọn file hay chạy resume trên `books/*`. Không sửa suite hoặc artifact lịch sử. Dừng nếu hash nguồn trước/sau khác nhau.

### 2.2. Chọn chính sách và resume

- Giai đoạn nghiên cứu chỉ cho benchmark runner truyền cấu hình thử nghiệm đã xác thực vào factory. Không thêm cờ production trong đợt đầu. A tiếp tục dùng callable hiện hành khi không có cấu hình. Không đổi `easy-v2`, phân loại CPU, calibration, route hard/OOD, `legacy`, `balanced`, pure `agy` hay policy cũ.
- Khai báo ở manifest thử nghiệm các trường `schema_version`, `arm`, `base_sha`, `candidate_sha`, `strict_qa`, `staging_recovery`, `qa_transport` (isolated, minimal, warm), `qa_max_turns`, `glossary_strategy` (cloud, compact, selective), `pair_max_cjk`, hash prompt, model, settings đã lọc, policy và suite. Trường lạ, tổ hợp chưa đăng ký hoặc workspace ngoài root benchmark đều bị từ chối.
- Khóa `experiment_digest` riêng cùng run, scope, epoch và revision, không sửa cách băm policy của workspace cũ. A không cần trường mới. Run B thiếu hoặc lệch digest khi resume phải dừng trước lần gọi đầu, không suy đoán từ môi trường. Không dùng chung checkpoint, glossary window, stamp QA, session hay quota journal giữa các arm. Quota thật vẫn do cùng cơ chế bảo vệ kiểm soát.
- Chỉ xem xét thêm lựa chọn production opt-in sau nghiệm thu bằng thay đổi riêng. Không mở lại workspace A bằng B, không thay revision âm thầm khi resume.

### 2.3. Bất biến áp dụng cho mọi ứng viên

Giữ thứ tự dịch N sau N−1, seed, model dịch/QA/fallback, anti-calque, ngưỡng local repair, kiểm tra note, monitor 20/40 và xác nhận, khóa engine một chiều, lộ trình quota và giới hạn attempt. Không bỏ chương cần QA, không giảm bảy mã lỗi, không hạ quyền biên tập nhóm B, không biến gợi ý khoảng 15 dòng thành giới hạn cứng. Giữ retry đơn chương và Pass-2 cứu hộ, kiểm tra glossary, typography, transactional revision và gate export theo hash.

Tất cả cloud call qua native `agy`, `useG1Credits=false`, kiểm tra quota trước từng turn kể cả retry và rescue, không mở rộng quyền tool. Không dùng API model ngoài. Thử nghiệm GPU cần thông báo trước và chờ xác nhận riêng cho từng đợt. Thiết kế này không khởi chạy GPU hoặc cloud.

## 3. Đo lường trước khi tối ưu

### 3.1. Ranh giới trách nhiệm

| Thành phần | Trách nhiệm của nhánh thử nghiệm |
|---|---|
| [agy_stream.py](../../../src/dich_truyen_agent/orchestrator/runners/agy_stream.py) | Thu metadata theo turn, sự kiện ghi file thành công, usage từng bước và trạng thái kết thúc. Không tự phán quyết chương đạt |
| [hybrid.py](../../../src/dich_truyen_agent/orchestrator/hybrid.py) | Gắn nguyên nhân chuyển tuyến, gọi helper phục hồi trước fallback, chọn chiến lược glossary trước cửa sổ |
| [graph.py](../../../src/dich_truyen_agent/orchestrator/graph.py) | Tiêm callable QA theo manifest, giữ nguyên callable A. Giữ quota guard, timeout, quyền và vòng đời |
| [final_qa.py](../../../src/dich_truyen_agent/orchestrator/final_qa.py) | Dùng chung validator cho mọi phản hồi B. Chỉ báo hoàn tất sau khi kiểm tra từng chương |
| [streaming_qa.py](../../../src/dich_truyen_agent/orchestrator/streaming_qa.py) | Worker chỉ tính toán trong RAM. Luồng chính ghi telemetry, kiểm hash, commit revision, stamp và drain |
| [tracer.py](../../../src/dich_truyen_agent/orchestrator/tracer.py) và [benchmark](../../../tools/hybrid_benchmark/v2120/) | Đối soát chi phí, khóa manifest, so sánh mù, xuất quyết định có lý do. Tách bộ đo mới khỏi suite lịch sử |

Tách helper phục hồi staging, quản lý session và đánh giá kết quả thành module nhỏ. Không sao chép toàn bộ `hybrid.py` hoặc xây orchestrator thứ hai.

### 3.2. Sổ chi phí và bằng chứng

Ghi riêng `turns.jsonl` qua luồng chính, một dòng cho mỗi lượt thực sự đã gửi, kể cả thất bại. Khóa duy nhất gồm run, session nội bộ và turn index. Phân biệt lượt bị chặn trước khi gửi, attempt logic và bước LLM bên trong. Retry cùng nội dung vẫn tính tiền, không cộng thêm tổng từng bước vào tổng lượt.

- Ghi phase, subphase, model, batch ID, chapter IDs, attempt, worker, turn, thời điểm, thời lượng, trạng thái, lý do fallback/rotation, số tool call, hash cấu hình, context cuối, input, cache-read, output, thinking và tổng. Phân biệt cache-read của **bước đầu** với cache tích lũy sau tool call.
- Ghi mã nguyên nhân đầu tiên và chuỗi xử lý cho local repair, thiếu số/ngoặc, residue, length, glossary, monitor, lỗi kỹ thuật, timeout, staging và lỗi verify. Không suy diễn nguyên nhân từ việc có repair trước đó.
- Không ghi nội dung chương, token xác thực, absolute path, payload tool hoặc thông tin tài khoản vào báo cáo. Log native giữ riêng theo chính sách hiện có. Dùng định danh phiên nội bộ, không công bố conversation ID.
- `T = Σ(input_tokens + output_tokens)` cho các lượt cloud sản xuất từ metadata tới export, gồm lỗi, retry, rescue, monitor và fallback. Đối soát với `total_tokens`. Thinking đã thuộc output. Tách cache-read, tỷ lệ hit theo token, số lượt không đọc cache, tổng cả cache, chi phí theo model và thời gian GPU. Không dùng T để khẳng định giảm tiền hoặc quota cùng tỷ lệ.
- Dùng delta của bộ đếm tích lũy trong cùng phiên. Đối soát tổng delta với số cuối phiên và kiểm tra lần gọi đầu sau reset. Bộ đếm lùi, mất result sau gửi, thiếu usage bắt buộc, trùng ID hay sai tổng phải đánh dấu `usage_unknown` và chặn nghiệm thu chi phí. Không biến số chưa biết thành 0. Nếu model không cung cấp thinking, ghi rõ thiếu trường phân tích này.
- Đo thời gian end-to-end thực, không cộng thời lượng worker song song. Tách riêng chi phí chấm mù, replay, shadow, xác nhận tay và chạy lỗi của benchmark. Công bố cả tổng chi phí nghiên cứu lẫn chi phí vận hành.

## 4. Phục hồi lỗi staging mà không hạ chuẩn dịch

Áp dụng riêng cho lượt dịch nguyên chương của nhánh easy B tại `_translate_full_chapter_via_agy`. Đường dẫn chuẩn luôn do [get_staging_paths](../../../src/dich_truyen_agent/workspace.py#L268) sinh. Không dùng tên tự đoán từ câu trả lời của model.

1. **Trước lượt gọi**, lưu trạng thái tồn tại và định danh các tên hợp lệ trong đúng thư mục staging của run. Gắn bộ thu sự kiện `on_event` riêng cho attempt. Chỉ nhận metadata của `write_file` kết thúc DONE cùng phiên và lượt, không nhận chỉ dẫn từ prose. Thiếu sự kiện thì không phục hồi.
2. **Sau khi kết thúc phiên**, chỉ xét khi native báo SUCCESS, không timeout/cancel/quota, file chuẩn bị thiếu hoặc có cặp proposal lệch tên. Nếu mọi file đúng thì đi thẳng vào kiểm tra hiện hành. Không phục hồi khi lỗi ngữ nghĩa hoặc model từ chối.
3. **Đối sánh chặt**. Tên chương chỉ được thiếu số 0 đầu, phần số phải là chữ số ASCII cùng chapter ID, attempt hai chữ số và hậu tố chính xác. Mỗi loại có đúng một nguồn mới, TXT bắt buộc, YAML tùy theo hợp đồng hiện tại. Nếu có YAML đã báo ghi thì phải tìm đủ đúng cặp. Từ chối file cũ, nhiều ứng viên, xung đột với đích, đường dẫn thoát root, ADS, link, reparse point hoặc file đổi giữa lúc ghi nhận và đọc.
4. **Phục hồi một lần** dưới workspace lock. Chép nguyên byte bằng thao tác tạo mới không ghi đè, kiểm tra hash nguồn và đích, giữ nguyên file sai tên làm bằng chứng. Ghi journal ý định, hash từng file và trạng thái hoàn tất trước khi cho phép promote. Crash giữa TXT/YAML chỉ được hoàn tất lại khi journal và mọi hash khớp, nếu khác thì chặn. Không tính thêm attempt LLM cho thao tác file.
5. **Kiểm định**. Chạy cùng đường kiểm tra header/chapter, nội dung, glossary proposal, predecessor, hash và promotion như khi file đúng ngay từ đầu. Không ép accept. Nếu không phục hồi được trước khi ghi, giữ nguyên retry ladder và trần attempt. Nếu kiểm định thất bại, dùng xử lý lỗi tương ứng hiện hành. Trạng thái đĩa dở dang không xác minh được phải dừng an toàn.

**Cổng chất lượng riêng.** Bản Gemini phục hồi thay thế một bản Claude nên đầu ra có thể đổi dù sửa lỗi hệ thống. Trên clone, so mù ứng viên chương 26 với bản đã promote, kiểm tra proposal và ảnh hưởng tới các chương sau. Dùng fixture lỗi ép buộc cho nhiều chapter ID và replay thêm tình huống thực khi có. Chưa đủ bằng chứng về nội dung thì chỉ báo lỗi tên file, chưa tự promote từ phục hồi. Không gán 187.202 token tiết kiệm cho lần chạy không phát sinh lỗi.

## 5. QA giữ chất lượng đọc

### 5.1. Kiểm tra chung cho ứng viên

Đường hiện tại kiểm `checked_last_region` ở Pass-1, nhưng retry chỉ nhận dict và Pass-2 đọc patch mà chưa kiểm lại tương đương. Trong B, dùng một bộ kiểm tra chung cho cả ba. Đo riêng thay đổi này ở B0 để tránh quy nhầm hiệu quả cho cache.

- Ràng buộc kết quả với batch, chapter ID, hash bản nháp, revision, glossary và mã vùng cuối do builder sinh. JSON phải đúng schema, không trùng khóa, không lẫn chương ngoài batch. Kiểm đủ `defects`, `patches`, kiểu dữ liệu, mã lỗi, số dòng, source ID và vùng cuối từng chương. Không coi thiếu trường là danh sách rỗng. Mã vùng cuối chỉ là tín hiệu độ phủ, không chứng minh hiểu đúng nội dung.
- Chương thiếu hoặc sai coverage được thử lại đơn chương bằng phiên A mới tối đa một lần. Phản hồi lẫn chương hoặc có dấu nhiễm lịch sử làm mất hiệu lực toàn bộ phản hồi đó. Không dùng lại kết quả lỗi. Không nhân số retry bởi nhiều tầng.
- Giữ salvage từng dòng, kiểm alias, đại từ, CJK, số và nội dung ngoặc. Dòng bị loại, patch bị từ chối hoặc thiếu ngoặc đi Pass-2 trên đúng bản sau patch hợp lệ, bằng phiên mới. Còn lỗi nghiêm trọng chưa được xử lý, cứu hộ thất bại hoặc thiếu coverage sau retry thì giữ trạng thái chưa đạt. Không stamp, resolve finding hay cho export. Chỉ đưa kết quả hợp lệ hoàn chỉnh về luồng chính.
- Trước commit so hash đĩa với hash lúc enqueue. Hash lệch thì bỏ kết quả, đưa bản hiện hành về luồng kiểm tra chính. Commit qua `qa_transaction` rồi mới stamp `qa_audited_sha256` theo hash mới. Sau crash, đối soát revision và provenance trước khi gửi lại. Không giả định exactly-once cho call mất kết nối, phải tránh áp patch hai lần.
- Khi drain, mọi chương đủ điều kiện đều có trạng thái cuối rõ ràng. QA cuối chỉ xử lý phần thiếu hợp lệ theo ngân sách đã lưu, không lặp vô hạn. Chương seed, escalated và author note có kiểm định riêng như A, vẫn nằm trong mẫu đánh giá end-to-end.

### 5.2. Ưu tiên phiên độc lập

**B0** dùng phiên độc lập như A, chỉ thêm kiểm tra §5.1 và phép đo. **B1** giữ nguyên byte prompt QA, model, thứ tự chương, max workers, batch, các quy tắc và JSON của B0. Khảo sát khả năng cấu hình native để giảm khai báo công cụ không sử dụng, ổn định phần cố định và tách metadata biến động. Kiểm chứng bằng argv/settings đã lọc, init, số token từng bước và kiểm thử quyền. Quyền deny không chứng minh schema tool đã biến mất. Nếu CLI không hỗ trợ, ghi `unsupported`, giữ phiên A. Không bỏ hướng dẫn cần thiết, không thay cấu hình toàn máy.

Đo riêng QA, glossary và bước đầu dịch Gemini. Không cho worker dịch mất quyền đọc/ghi cần thiết. Không ghép lịch sử dịch, QA, monitor và glossary. Không gọi mồi để làm đẹp tỷ lệ cache. Nếu có lần khởi động mồi thực sự trong sản phẩm, tính đủ chi phí.

### 5.3. Warm session chỉ là một thử nghiệm độc lập

**B2** thay vòng đời phiên của B0, không kèm thay cấu hình công cụ của B1. Thử 3 turn rồi tối đa 5 turn trên dev. Chỉ dùng cho Pass-1 streaming, giữ pool 2 worker. Mỗi worker sở hữu độc quyền một session, chỉ gửi một turn tại một thời điểm. Khóa theo run, scope, epoch, book, role, model, style, policy, prompt revision và digest glossary toàn cửa sổ. Đổi khóa, qua mốc monitor, gặp note hoặc đổi route thì đóng phiên. Glossary từng chương và dữ liệu song ngữ vẫn gửi đầy đủ từng lượt.

- Lập lịch theo thứ tự batch cố định cho từng worker để replay được. Khởi tạo lười, xoay trước khi vượt trần theo `context_tokens` cuối + ước lượng input mới + dự phòng output, trần là min giữa giới hạn runtime đã xác minh và 120.000. Dự phòng tối thiểu 16.384 token, tăng theo quan sát dev trước freeze. Không biết giới hạn hoặc thiếu telemetry thì dùng phiên độc lập.
- Đóng khi phát hiện chapter ID cũ, patch lặp ngoài ngữ cảnh, JSON cắt cụt, tool call ngoài hợp đồng, lỗi timeout, quota, cancel, drain hoặc exception. Kiểm thử tình huống cắt phản hồi ở giới hạn 16.384 ký tự hiện hành. Không dùng chung phiên cho retry và rescue. Resume luôn mở phiên mới. Dừng gửi khi quota chặn, đóng worker trước khi nhả lock.
- Một dấu hiệu nhiễm chương đã xác nhận loại B2 khỏi đợt xét duyệt, kể cả sau khi retry thành công. Dùng fixture hai chương có cùng số dòng và mã vùng nhưng tên, vai, phủ định và số trái ngược. Chấm thủ công các nghi vấn mà schema không thể bắt. Báo cáo riêng turn đầu, giữa và cuối phiên.
- Nếu B1 và B2 tương đương trong sai số đo, chọn B1. Nếu cả hai không giảm tổng token sau khi tính retry và lịch sử, giữ phiên A.

## 6. Glossary và các thử nghiệm sau

**G0 — Đối chứng.** Giữ cửa sổ 10 chương, tối đa 150 candidate, lọc term đã biết và rejected, cloud Helium một lượt và fallback local theo A. Không dùng `--hybrid-glossary-mode` để điều khiển easy vì policy hiện hành từ chối tổ hợp này.

**G1 — Rút gọn biểu diễn.** Dùng mã số nội bộ từng cửa sổ thay việc lặp lại tên trường và term trong JSON. Loại snippet trùng byte, giữ ngữ cảnh phân biệt nghĩa, tần suất, dấu hiệu hậu tố, tone và glossary đã biết. Bảng ánh xạ bất biến gắn với hash cửa sổ. Kiểm thử round-trip, đủ candidate và không thay đổi thứ tự. Đo trước khi thử thay người quyết định thuật ngữ.

**G2 — Phân loại có chọn lọc.** Chạy song song về mặt đánh giá trên clone. Lần đầu chỉ ghi nhận quyết định local, cloud A vẫn là nguồn duy nhất ghi glossary của đối chứng. Chỉ chuyển sang thử B ghi riêng khi bảng sai khác đã được duyệt trên dev.

| Dấu hiệu | Cách xử lý B |
|---|---|
| Tên người, địa danh, tông môn, cảnh giới, pháp bảo, công pháp, đại từ mơ hồ, alias xung đột, phiên âm hoặc nhiều cách đọc | Chuyển cloud với đủ ngữ cảnh, kể cả khi local đề xuất reject |
| Từ thông thường khớp danh sách loại đã kiểm chứng trên dev, không có tín hiệu tên riêng hay xung đột | Cho phép loại local, lưu lý do và kiểm tra mẫu bị loại |
| Thuật ngữ ít rủi ro có ánh xạ duy nhất theo từ điển đã khóa, local khớp hoàn toàn và không mâu thuẫn | Cho phép đề xuất local sau validation. Nếu chưa có từ điển phù hợp thì nhóm này rỗng |
| Thiếu dữ liệu, bất đồng, ngoài phân phối hoặc chưa có luật | Chuyển cloud. Không dùng độ tự tin do model tự khai làm tiêu chí duy nhất |

Gộp nhóm cần cloud một lần mỗi cửa sổ. Nếu không giảm payload có ý nghĩa trên dev thì giữ G0/G1. Không thay đổi vĩnh viễn danh sách rejected do thiếu phản hồi. Validate đủ ID, accepted và rejected không giao nhau, cấm đổi term cũ, kiểm CJK, category, pronoun, alias và va chạm. Nếu kết quả không hợp lệ, bỏ toàn bộ delta chưa commit và chạy lại G0 trong ngân sách. Với lỗi quota/offline, giữ luật fallback local của A, ghi nguồn thực tế, không tạo vòng thử cloud.

Chỉ luồng chính cập nhật glossary. Ghi journal trước khi merge gồm hash trước, hash sau dự kiến, delta và digest cửa sổ trong vùng riêng tư. Hoàn tất glossary, rejected, vô hiệu cache rồi mới ghi window mined. Khi resume chỉ tiếp tục từ trạng thái khớp journal, nếu không khớp thì dừng. Không tái sử dụng glossary cuối truyện cho cửa sổ trước. Đánh giá cả false reject, tên đúng âm, đại từ, alias và sự nhất quán ở các lần xuất hiện sau. Đếm số term được nhận không thay thế đánh giá này. Đích 40–80k token/60 chương chỉ là giả thuyết nghiên cứu.

**Ngoài ứng viên đầu.** Nếu chưa đạt chi phí, chỉ sau khi có báo cáo riêng mới thử trần ghép 4.200 rồi 4.800 CJK, tối đa 2 chương. Chỉ ghép hai chương liên tiếp, cùng cửa sổ, không có repair, warning, chuyển route, monitor, note, ngoặc phức tạp hoặc term mơ hồ. Thiếu tín hiệu thì giữ cách ghép A. Kiểm tra thứ tự đầu/cuối batch và retry riêng. Thử giảm reasoning hoặc thay prompt trong thí nghiệm khác, không gộp với đổi batch. Mọi thay đổi này cần freeze và đánh giá lại.

## 7. Thử nghiệm chứng minh chất lượng

### 7.1. Trình tự và điều kiện dừng

| Bước | Dữ liệu và phép thử | Chỉ đi tiếp khi |
|---|---|---|
| 0. CPU offline | Fixture tổng hợp, fake runner, kiểm parity, bảo mật đường dẫn, quyền đọc, resume, kế toán (§8) | Toàn bộ đạt, mặc định không bật B, không đọc tập niêm phong |
| 1. Sàng lọc QA | A/A để đo nhiễu, sau đó A/B0, B0/B1 và B0/B2. Chạy 6 regular trước rồi mở rộng đủ 15 chương cũ. Chỉ cần native cloud khi replay thực | Không lỗi nghiêm trọng mới, đúng ngoặc, coverage đủ, không nhiễm turn. Loại nhánh không có lợi ích. Không dùng tập cũ làm bằng chứng tổng quát hóa |
| 2. Thử từng thành phần | Staging shadow và lỗi ép buộc. G0/G1 trước G2. Đo trên dev, phân tách chi phí theo phase | Có báo cáo từng biến và chọn tổ hợp đơn giản nhất. Thành phần chưa chứng minh được thì tắt |
| 3. Freeze | Khóa đúng một B, tiêu chí, hash dữ liệu, manifest, mã, model, runtime, seed, grader và thứ tự chạy | Không đổi giữa chừng. Thiếu biến bắt buộc thì dừng |
| 4. Kiểm định độc lập | A/B trực tiếp trên ít nhất 30 chương prose chưa dùng để sửa prompt hoặc chọn ứng viên, từ ít nhất hai truyện. Thêm note và ca đặc biệt riêng | Đạt toàn bộ cổng chất lượng dưới đây, không chỉ đạt trung bình |
| 5. End-to-end | Ba cặp chạy mới Long Tàng 1–60. Chấm đủ 60 chương của cặp chính đã chỉ định trước, kiểm các ca rủi ro của hai cặp còn lại | Đạt chất lượng, tính toàn vẹn, chi phí và thời gian. Nếu không đủ ngân sách, ghi thiếu bằng chứng |
| 6. Báo cáo | Công bố kết quả, phân tích chênh lệch, xem xét thủ công và diễn tập trở về A | Dừng ở báo cáo. Không đổi mặc định |

Các bước có thể dừng sớm khi phát hiện hồi quy. Không được dừng sớm để tuyên bố đạt. Trước mỗi đợt live, ước tính riêng số lượt và token chấm, dịch, QA, shadow. Trước mỗi đợt GPU, chờ xác nhận. Khi hết ngân sách, bảo toàn artifact và trả trạng thái chưa đủ bằng chứng.

**Tách tập dữ liệu.** Regression gồm regular 10, 15, 20, 29, 41, 50 và outlier 22, 32, 37, 44, 48, 52, 55, 56, 57. Theo dõi riêng nhóm escalation 11, 21, 25, 26, 42, 47, ba seed và những chương đổi route giữa A/B. Không lấy lại chương đã lộ đáp án làm mẫu độc lập. Tập độc lập dùng ít nhất 10 đoạn truyện rời nhau, mỗi đoạn 3 chương prose liên tiếp, mỗi truyện ít nhất 4 đoạn. Chọn theo metadata trước khi xem đầu ra. Đủ nhóm hội thoại, tên mới, tu luyện, câu nhiều vế, số và ngoặc. Bổ sung fixture riêng cho note, mạt thế, đô thị và điểm chuyển cửa sổ.

Với mỗi đoạn độc lập, dịch tuần tự từ snapshot đã khóa, giữ nguyên ID gốc và trạng thái seed. Nếu thử glossary, cấp phạm vi đủ cửa sổ thật trong manifest, bao gồm mọi chương phụ cần cho lookahead, và khóa danh sách 3 chương chấm chính từ trước. Không mô phỏng cửa sổ 10 chương bằng 3 chương. Nếu thử warm session, replay cả luồng theo thứ tự đã khóa, không xoay phiên giữa chừng chỉ vì tới chương chấm. Chốt cặp end-to-end đầu tiên hợp lệ làm cặp chính. Hai cặp sau chấm lại 15 chương regression, mọi trường hợp đổi tuyến, phục hồi, rescue và ca đã phát hiện vấn đề ở cặp chính. Ghi riêng từng lần, không gộp mẫu lặp để tăng độ tin cậy.

Dùng cơ chế cấp quyền đọc trong [manifest.py](../../../tools/hybrid_benchmark/v2120/manifest.py), loại holdout, các tập từng dùng và phần lookahead chồng lấn. Khóa predecessor và snapshot hợp lệ. Không dựng prefix làm lộ chương nằm ngoài phạm vi. Nếu thiếu dữ liệu thích hợp thì dừng. Thí nghiệm này **không** mở khóa hay thay thế giao thức 45 + 40. Giữ nguyên niêm phong Cẩu Tại 1100–1139. Mọi đánh giá nâng mặc định toàn cục vẫn phải đáp ứng giao thức nghiệm thu tương ứng và quyết định riêng của chủ dự án.

### 7.2. Replay và chấm mù

- Replay QA dùng cùng raw hash, `pre_qa_snapshots`, glossary excerpt, rejected aliases, revision, style, note flag, mã vùng, thứ tự và ranh giới batch tại thời điểm enqueue. Snapshot hiện tại lưu bản nháp, không bảo đảm lưu đủ ngữ cảnh. Nếu thiếu, tạo bộ đầu vào chung từ lần chạy đối chứng instrumented trên clone hoặc ghi rõ chỉ dùng để sàng lọc. Tuyệt đối không dùng glossary cuối thay cho dữ liệu thiếu. Muốn đo G1/G2 phải dịch lại tuần tự.
- Với fixture xác định, A/A phải trùng byte sau chuẩn hóa các trường biến động đã liệt kê. Với live A/A, không đòi model sinh giống byte. Đo chênh lệch, kiểm tra drift so với A lưu trữ. Nếu A chạy lại giảm quá 0,10 trên 15 chương, có lỗi nghiêm trọng mới hoặc đổi model giữa cặp, đánh dấu đợt đo không ổn định và điều tra trước khi kết luận.
- Giữ rubric [live_runner.py](../../../tools/hybrid_benchmark/v2120/live_runner.py) và [grading.py](../../../tools/hybrid_benchmark/v2120/grading.py). Che tên nhánh, route, chi phí, patch count và thứ tự chạy. Đảo vị trí theo seed khóa trước, cân bằng A/B ở mỗi nhóm. Hai reviewer độc lập Neon Medium và High, phân xử theo `needs_judge`. Lưu từng điểm, mã lỗi, vị trí nguồn và kết quả phân xử. Nếu hai output cùng hash, gắn chung một kết quả chấm và vẫn tính đủ mẫu.
- Giữ `glossary_text=""` khi so với lịch sử. Bổ sung kiểm tra thuật ngữ độc lập dùng glossary chuẩn đã khóa trước lát cắt, không lấy đáp án từ một nhánh. Với tên mới, rà lần xuất hiện đầu và các lần sau. So từng lỗi theo chapter, mã, vùng nguồn và ý nghĩa. Không bù lỗi mới bằng việc sửa lỗi khác.
- Rà mù bởi người đọc song ngữ cho mọi lỗi mới hoặc tranh chấp, chương phục hồi, nghi nhiễm lịch sử, chương giảm ≥ 0,50 và mẫu ngẫu nhiên 10% mỗi nhóm còn lại (ít nhất một chương mỗi nhóm có dữ liệu). Chỉ người đánh giá được phép xem văn bản trong môi trường riêng. Thiếu kết luận cần thiết thì chưa đạt. Không chỉnh bản dịch giữa chấm và tính điểm.

### 7.3. Cổng chất lượng đồng thời

| Chỉ số | Điều kiện để đề nghị duyệt |
|---|---|
| Mẫu lịch sử 15 chương | B đạt ≥ 8,70, giảm trung bình không quá 0,10 so với A lưu trữ chấm lại cùng rubric và A chạy lại. 0 lỗi nghiêm trọng, 15/15 đúng ngoặc |
| Tập độc lập | Trung bình chênh lệch B−A ≥ 0 và cận dưới một phía 95% ≥ −0,10. Không có lỗi nghiêm trọng mới đã xác nhận |
| End-to-end 60 | Chênh lệch trung bình prose ≥ −0,10. Mọi note đạt checklist. Không tăng lỗi nghiêm trọng, không có lỗi nghiêm trọng mới, kể cả seed, fallback và chương đổi route |
| Từng nhóm và từng truyện | Regular, outlier, từng truyện, chương khó, vị trí sau trong batch/phiên và nhóm chuyển tuyến không giảm trung bình quá 0,10. Theo dõi riêng ngữ nghĩa và độ mượt, mỗi trục không giảm quá 0,10. Nhóm nhỏ rà toàn bộ nếu dưới 5 mẫu |
| Toàn vẹn nội dung | Không mới sai tên chuẩn, nhầm vai, mất ý, sai phủ định, số, payload ngoặc hay rò lịch sử. 100% đúng ngoặc trên mẫu chấm. Không có suy giảm nhất quán thuật ngữ đã xác nhận |
| Vận hành | Không có warning/error trên Long Tàng, 100% chương cần QA có stamp đúng hash, không áp patch trùng, không bỏ qua gate, export đọc được và đúng đủ thứ tự chương |

Đơn vị so sánh là chương cùng nguồn, không phải lượt gọi hay reviewer. Tính trên điểm chưa làm tròn. Dùng bootstrap ghép cặp theo đoạn, phân tầng theo truyện, lấy lại số đoạn ban đầu mỗi truyện có hoàn lại, giữ nguyên toàn bộ cặp trong đoạn. 10.000 lần, seed 20270101, lấy phân vị 5% của trung bình chênh lệch. Báo cáo cả phân bố, điểm thấp nhất, W/T/L (±0,05) và các ca giảm sâu. Cận này chỉ mô tả các truyện đã chọn. Không coi chương cùng đoạn hoặc các lần lặp model là mẫu độc lập. Nếu khoảng quá rộng thì kết luận chưa đủ bằng chứng. Không nới biên sau khi thấy kết quả hoặc thử nhiều B trên cùng tập kín.

### 7.4. Cổng chi phí và thời gian

Chạy cùng máy, model, runtime, giới hạn GPU, cấu hình MTP, số worker, scope, định dạng export và điều kiện bắt đầu. Chạy tuần tự từng nhánh, thứ tự cặp AB, BA, rồi thứ tự được seed chọn trước. Không chạy A và B tranh GPU hay cố xóa cache phía dịch vụ. Ghi cache của bước đầu, tình trạng quota và phiên bản khả dụng. Cặp không tương đương do thay model, outage hoặc chờ quota phải báo riêng, chạy lại cả cặp để đủ ba cặp hợp lệ. Không loại cặp chỉ vì cache miss, fallback đắt hoặc kết quả xấu.

B đạt khi đồng thời có trung vị T ≤ 1,45M, thời gian trung vị ≤ 55 phút, ít nhất 2/3 cặp giảm T và trung vị của `1 − T_B/T_A` ≥ 15%. Ngưỡng tương đối này là đề xuất để tránh nhận công từ biến động của một run cũ. Công bố chi phí từng cặp, min/max, thời gian gồm cả chờ thực, token/1.000 CJK, cache-read và thinking theo model. Phân tích độ nhạy khi bỏ riêng chi phí fallback bất thường khỏi cả hai nhánh nhưng chỉ xét đạt bằng tổng đầy đủ. Không suy ra tiết kiệm thường xuyên nếu toàn bộ lợi ích chỉ đến từ một ca lỗi. Khi cache-read hoặc tài nguyên local tăng, báo rõ đánh đổi cho chủ dự án.

## 8. Kiểm thử bắt buộc trước live

Tất cả fixture dùng dữ liệu tổng hợp trong thư mục tạm, runner giả lập và clock điều khiển được. Chặn network, GPU và truy cập ngoài phạm vi trong bộ offline. Không chạy CLI lên sách thật để kiểm thử.

| Bộ kiểm thử | Tình huống | Kết quả yêu cầu |
|---|---|---|
| CLI, policy, resume | Không truyền cấu hình, auto/easy, hard/OOD, legacy, checkpoint cũ, digest sai, cờ xung đột | A giữ đúng default, không sinh cấu hình B. Nhánh sai bị chặn trước gọi model |
| Golden master A | Cùng fake transcript trên checkout A và HEAD tắt B. So prompt bytes, model, settings, batch, route, retry, revision, glossary, translation, QA report và nội dung ebook giải nén | Trùng sau khi loại đúng timestamp, UUID, đường dẫn root tạm và metadata ZIP biến động. Không bỏ qua sai khác văn bản, hash nội dung hay thứ tự |
| Staging | 026/0026, 1/0001, file đúng tên, YAML thiếu khi đã khai báo, sai chapter/attempt/run, tên kép, hash đổi, link, ghi đè, crash giữa cặp, verify fail | Chỉ phục hồi ca duy nhất có chứng cứ. Không thoát root, không promote thiếu kiểm tra, không tăng trần retry |
| Native stream và tracer | Nhiều tool step, DONE lặp, mất result, bộ đếm lùi, reset, 0 cache, thiếu usage, 3 turn warm, timeout, hủy và quota giữa các turn | Delta chính xác, không đếm đôi thinking, không biến chi phí chưa biết thành 0, không rò worker |
| Final QA | JSON rỗng/cắt, sai chapter, trùng khóa, last-region sai ở từng pass, patch lẫn CJK, alias sai, lỗi ngoặc số, một dòng hỏng giữa nhiều dòng đúng | Salvage hợp lệ, retry có giới hạn, không đóng finding khi chưa chắc chắn, không stamp giả |
| Streaming và transaction | Hai worker hoàn thành đảo thứ tự, hash đổi khi chờ, crash trước/sau commit và trước stamp, restart, quota khi còn batch đuôi | Chỉ luồng chính ghi, idempotent khi drain/resume, không lọt chương chưa audit, không dùng lại session sau pause |
| Glossary | ID thiếu/trùng/lạ, tên riêng giống từ thường, khác nghĩa theo ngữ cảnh, alias xung đột, note, cửa sổ cuối ngắn, lỗi giữa merge và record | Không mất candidate, không ghi đè canonical, không trộn cửa sổ, resume xác định, fallback và chi phí có dấu vết |
| Grader và quyết định | Điểm đúng biên, một lỗi mới dù tổng giảm, nhóm nhỏ tụt, A/A drift, thiếu reviewer, thiếu cặp, dữ liệu giao nhau, T đạt nhưng chất lượng trượt | Kết quả lần lượt theo ngưỡng, thiếu chứng cứ không được đạt, không đổi default kể cả khi mọi ô xanh |

Mở rộng các test hiện có ở `tests/test_hybrid_orchestrator.py`, `test_orchestrator_agy_stream.py`, `test_orchestrator_tracer.py`, `test_final_qa.py`, `test_v2131_streaming_and_outlier_qa.py`, `test_qa_transaction.py`, nhóm `test_hybrid_benchmark_*` và thêm test quyết định v2133 tách biệt. Bắt buộc chạy toàn bộ lệnh chất lượng trong [AGENTS.md](../../../AGENTS.md), gồm lock offline, pytest, Ruff, đồng bộ harness và privacy. Lưu kết quả từng lệnh gắn đúng commit ứng viên.

## 9. Quyết định phát hành và trở về A

### 9.1. Báo cáo phải tái kiểm tra được

Trong root thử nghiệm lưu manifest, freeze digest, sổ lượt gọi, kết quả kiểm hash, bảng cặp mù, kết luận phân xử, bảng sai khác thuật ngữ, quyết định từng cổng và bằng chứng diễn tập rollback. Bản đưa vào `docs/benchmarks/` chỉ chứa dữ liệu tổng hợp, mã lỗi, định danh chương, hash và đường dẫn tương đối an toàn.

| Trạng thái | Hành động |
|---|---|
| `REGRESSION` | Có hồi quy xác nhận, sai quyền đọc, sai hash hoặc bỏ qua kiểm định. Dừng nhánh, giữ dữ liệu điều tra, mặc định A |
| `INCONCLUSIVE` | Thiếu mẫu, thiếu usage, khoảng tin cậy quá rộng, reviewer chưa kết luận hoặc baseline biến động. Không tuyên bố đạt |
| `QUALITY_ONLY` | Đạt chất lượng nhưng chưa đạt chi phí hoặc thời gian. Giữ A và xem lại nguồn chi phí |
| `READY_FOR_REVIEW` | Đạt tất cả kiểm thử của thiết kế. Báo cáo đưa chủ dự án xem, vẫn giữ A |

Đánh giá theo thứ tự trên. Nếu trung bình B−A ở tập độc lập âm nhưng chưa chứng minh giảm quá biên 0,10, hoặc ước lượng đạt mà cận dưới chưa đạt, trả `INCONCLUSIVE`. Nếu có lỗi nghiêm trọng mới đã xác nhận, ưu tiên `REGRESSION` bất kể khoảng tin cậy. Nhóm không phát sinh trong cả hai nhánh ghi rõ không áp dụng, không tính là đã kiểm thử. Tính năng chưa được kích hoạt trên dữ liệu thật không đủ điều kiện đưa vào tổ hợp phát hành. Không có trạng thái nào tự chỉnh mã, config, calibration, biến môi trường hoặc phiên bản. Dữ liệu đã mở dùng để sửa lỗi trở thành regression, không dùng lại để tuyên bố kiểm định độc lập cho B mới. Mỗi lần sửa phải có digest mới và tập độc lập mới nếu đã nhìn kết quả kín.

### 9.2. Cách dừng an toàn

- **Trong benchmark**, ngừng enqueue, hủy phần chưa gửi, chờ hoặc đóng phiên đang chạy có giới hạn, ghi chi phí và trạng thái, không commit kết quả đến muộn của epoch cũ. Giữ nguyên clone B. A và sách gốc không phụ thuộc clone này.
- **Diễn tập trước khi trình duyệt**, giả lập sự cố sau cửa sổ glossary, giữa QA và sau revision. Khởi chạy A ở workspace sạch từ snapshot A hợp lệ trước thay đổi sớm nhất. Nếu không có snapshot đáng tin thì chạy lại từ đầu trên clone. Kiểm predecessor, glossary, report, export và hash. Không tráo cờ giữa sách rồi coi các chương sau là A sạch.
- **Nếu sau này được duyệt triển khai**, bản opt-in ban đầu chỉ dành cho workspace mới do người vận hành chọn. Thu hồi bằng cách ngăn tạo run B mới và dừng an toàn run B bị ảnh hưởng. Không ghi đè các chương đã promote. Nếu muốn thay bản dịch bị ảnh hưởng, cần quyết định riêng và tái tạo trong workspace mới.
- **Điều kiện đổi mặc định** gồm báo cáo, phạm vi được duyệt, commit và digest chính xác, cơ chế rollback đã thử, nghiệm thu toàn cục nếu áp dụng, và xác nhận rõ ràng của chủ dự án cho thay đổi đó. Duyệt tài liệu, duyệt kế hoạch, cho phép đo GPU và đồng ý đổi mặc định là các quyết định riêng.

**Thứ tự đề xuất cho kế hoạch sau khi duyệt thiết kế.** Khóa A và phép đo trước. Tiếp theo kiểm chứng B0, phục hồi staging và B1 độc lập. Chỉ mở rộng sang B2 hoặc G1/G2 nếu cần. Khi tổ hợp đơn giản đã đạt mục tiêu, dừng thêm thay đổi để giảm rủi ro. Bước cuối là nộp báo cáo và chờ quyết định.
