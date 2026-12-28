# Nâng chất lượng dịch hybrid với Gemma 4 26B A4B mà chưa cần fine-tuning

- **Ngày rà soát** 26/12/2026
- **Trạng thái** Bản thảo đã cập nhật sau phản biện kỹ thuật. Các thay đổi đề xuất chưa được triển khai hoặc nghiệm thu.
- **Phạm vi** Hybrid `v2.11.2`, `agy` và `llama-server b13689` chạy `gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf` với `mtp-gemma-4-26B-A4B-it.gguf` trên RTX 4070 SUPER 12 GB, RAM 64 GB. Chưa xét LoRA, SFT hoặc DPO.

**Khuyến nghị** Giữ cấu hình suy luận hiện tại làm đối chứng. Đo lại chất lượng v2.11.2, sửa các trường hợp bản dịch sai vẫn được chấp nhận, rồi thử glossary theo cảnh, chia đoạn thích ứng và hậu kiểm song ngữ. Chỉ mở rộng vai trò của `agy` khi đo được số lỗi nghiêm trọng giảm thêm trên cùng ngân sách. Xem xét lại nhu cầu fine-tuning sau khi có kết quả các đợt 0–3.

Điểm chấm mù **6,07–6,58 thuộc v2.11.1**. Hiện chưa có đủ dữ liệu để xác định trần chất lượng của Gemma, dự báo mức tăng điểm cho từng biện pháp hoặc cam kết tỷ lệ quota. Các con số ở mục 6 là **mục tiêu nghiệm thu đề xuất**.

## 1. Bằng chứng và giới hạn của dữ liệu

### 1.1. Đối chiếu ba phiên bản

| Phiên bản | Chương 84–85 | Chương 1075–1084 | Phạm vi kết luận |
|---|---|---|---|
| [v2.11.0](../benchmarks/2026-12-24-v211-hybrid-acceptance.md) · `9420e91` | Hybrid 7,30 so với agy 9,00. Chuyển 1/6 chunk cho agy | Hybrid 8,78 so với agy 8,55. Chuyển 12/38 chunk và dịch lại trọn 4/10 chương | Kết quả phối hợp hai model. Các chương 1077, 1078, 1081, 1083 do agy dịch lại toàn bộ |
| [v2.11.1](../benchmarks/2026-12-25-v2111-hybrid-acceptance.md) · `25dd627` | Hybrid 6,58 so với agy 8,79. Local dịch 6/6 chunk, agy vẫn khai thác glossary | Hybrid 6,07 so với agy 9,00 trên **6 chương mẫu**. Toàn lát cắt chuyển 11/38 chunk và dịch lại trọn chương 1081 | Không có lỗi QA nghiêm trọng theo bộ kiểm tra lúc đó, nhưng người chấm ghi nhận nhiều lỗi nghĩa và xưng hô |
| [v2.11.2](../benchmarks/2026-12-25-gemma4-26b-step30-lora-smoketest.md#L24) · `e0354f8` | Chưa chấm lại | Chỉ thử chương 1081, tắt mining. Dịch 3 chunk, sửa 2, chuyển 0. Mất hai dòng phân cảnh liên tiếp | Đã xác nhận cải thiện ngân sách sinh trên một chương. Chưa có điểm chấm mù tương ứng |

Khi so sánh cần kiểm soát ba yếu tố gây nhiễu sau.

- **Tuyến dịch và mẫu chấm.** Sáu chương chấm ở v2.11.1 gồm 1075, 1077, 1078, 1080, 1083, 1084. Ba chương trong số này từng được agy dịch lại trọn vẹn ở v2.11.0. Không cộng số chunk chuyển tuyến với số chương dịch lại vì có phần trùng.
- **Model và glossary.** Model agy đổi từ `gemini-4-hydrogen-medium` sang `gemini-helium-medium`. Lát cắt dài dùng bộ glossary 5.532 mục ở lần nghiệm thu trước và snapshot chương 1050 có 5.261 mục ở v2.11.1. Chương 84–85 dùng snapshot chương 50 có 147 mục. Glossary hoàn chỉnh 6.486 mục chỉ cho biết trạng thái về sau. Cần xác nhận tên và ghi chú thực sự có mặt trong prompt tại thời điểm dịch.
- **Thứ tự thay đổi.** Đối chiếu `git diff 25dd627 e0354f8 -- src/dich_truyen_agent/orchestrator/hybrid.py` cho thấy v2.11.1 dùng YAML, có truyền `note` khi có dữ liệu. v2.11.2 mới dùng [glossary rút gọn](../../src/dich_truyen_agent/orchestrator/hybrid.py#L150) bỏ `note` cho local. Việc bỏ ghi chú có thể ảnh hưởng v2.11.2 nhưng không giải thích được lỗi đã xảy ra ở v2.11.1.

**Giả thuyết cần kiểm tra.** Khi chặn ký tự ngoại lai và chuẩn hóa ngoặc, hệ thống ít chuyển chương cho agy hơn. Một số lỗi ngữ nghĩa vì thế có thể tồn tại đến bản cuối. Để kiểm tra, lưu riêng điểm của bản local trước sửa, bản sau sửa và bản cuối, cùng lý do chuyển tuyến. So sánh trên chính các đoạn có thay đổi tuyến dịch. Không chủ động tạo lỗi hình thức để kích hoạt agy.

### 1.2. Các lỗi cần đưa vào bộ kiểm thử hồi quy

| Quan sát trong nghiệm thu | Cần kiểm tra khi phát lại |
|---|---|
| `钟倩` (Chung Thiến) bị gọi là “nàng”, `姜尚真` (Khương Thượng Chân) là “bà”, `谢狗` (Tạ Cẩu) là “gã” | Tách lỗi thiếu dữ liệu nhân vật, lỗi truy xuất và lỗi gán sai người được nhắc tới. Đối chiếu riêng lời kể và lời thoại |
| `崔瀺` (Thôi Sàm) thành “Thôi Trác”, `魏檗` (Ngụy Bách) thành “Ngụy Bấn” 17 lần | Kiểm tra lần lượt bước khai thác tên mới, chọn mục vào prompt, kiểm tra từng lần xuất hiện, phạm vi sửa và quyết định chấp nhận |
| Gọi bé gái là “nàng”, đổi “muội” thành “ngươi”, đảo chủ–tân, sai điển cố | Xác định người nói, người nghe, chủ thể hành động, tuổi và quan hệ trong cảnh. Chấm bằng đối chiếu song ngữ |
| Mất câu, mất dấu `————`, lẫn Hangul, ngoặc đơn cong lệch, văn phong hiện đại | Tách lỗi cấu trúc có thể xác minh tự động khỏi nhận xét phong cách cần ngữ cảnh |

Các ví dụ lấy từ báo cáo nghiệm thu. Chưa có bằng chứng truy vết từng lượt gọi để khẳng định một nguyên nhân duy nhất cho mỗi lỗi. Tỷ lệ sửa 15/23 ở v2.11.1 là thống kê chung của lát cắt dài.

### 1.3. Kết quả tái hiện trên dữ liệu giả

Khi rà soát mã tại `a08ac49`, 105 kiểm thử thuộc năm tệp `test_hybrid_quality.py`, `test_hybrid_orchestrator.py`, `test_hybrid_glossary.py`, `test_llama_server_runner.py` và `test_qa.py` đều qua. Một số kiểm thử đang bảo vệ chính sách miễn trừ hiện hành. Các phép thử bổ sung sau gọi trực tiếp hàm Python, không chạy model và chưa được thêm vào bộ test.

| Đầu vào kiểm tra | Kết quả hiện tại | Yêu cầu sau sửa |
|---|---|---|
| Lặp riêng `魏檗笑道` hoặc `崔瀺看着他` 17 lần, glossary trống | `jieba.posseg` tách tên thành hai từ đơn, không có ứng viên | Phát hiện ứng viên tên hiếm ngay cả khi bộ tách từ bỏ sót |
| Có mục `character` chưa canonical, dịch sai 17/17 | `ok=True`, thiếu 0 mục do bộ lọc POS | Không bỏ qua nhân vật đã biết chỉ vì POS |
| Tên canonical, dịch sai 17/17 | Báo thiếu 1 mục rồi được miễn trừ | Không miễn trừ lỗi tên đã xác nhận |
| Tên canonical, đúng 1/17, sai 16/17 | `ok=True` | Phát hiện biến thể sai ở những đoạn còn lại |
| Mất hai dòng `————` | `missing_scene_dividers=2` nhưng `ok=True` | Định vị, khôi phục và kiểm tra lại thứ tự |
| Còn “Anh ta” trong giọng cổ trang hoặc ngoặc kép lệch sau sửa | Hàm chấp nhận sau sửa trả `True` | Ghi đúng lỗi còn lại và chuyển xử lý theo mức độ |
| Thiếu ngoặc đóng `’` | Chunk vẫn đạt, QA chương có kiểm tra riêng | Phát hiện sớm và đối chiếu lại sau ghép |

Đường dẫn kiểm chứng gồm [khai thác ứng viên](../../src/dich_truyen_agent/orchestrator/hybrid_glossary.py#L147), [kiểm tra tên](../../src/dich_truyen_agent/orchestrator/hybrid_quality.py#L461), [kiểm tra chunk](../../src/dich_truyen_agent/orchestrator/hybrid_quality.py#L526) và [quy tắc miễn trừ](../../src/dich_truyen_agent/orchestrator/hybrid.py#L176). Khi đổi chính sách, cập nhật [đặc tả §6.3–6.5](../superpowers/specs/2026-12-24-hybrid-llama-server-architecture-design.md#L221) cùng các test [đại từ](../../tests/test_hybrid_orchestrator.py#L507), [ngoặc](../../tests/test_hybrid_orchestrator.py#L2217) và [phân cảnh](../../tests/test_hybrid_quality.py#L665).

## 2. Kiến trúc đề xuất

`Chunk` trong tài liệu là phần nguyên tác được dịch trong một lượt. Một chunk có thể gồm nhiều đoạn văn. Chương vẫn là đơn vị kiểm tra cuối và lưu bản dịch chính thức.

```mermaid
flowchart TD
    A["Nguyên tác và ngữ cảnh đã xác nhận"] --> B["Chia theo cảnh, độ khó và ngân sách token"]
    B --> C{"Tuyến dịch"}
    C -->|"Thông thường"| D["Gemma dịch với glossary của cảnh"]
    C -->|"Mơ hồ"| E["Tóm tắt vai thoại có chọn lọc"]
    E --> D
    C -->|"Rủi ro cao đã kiểm chứng"| F["agy dịch chunk"]
    D --> G["Gióng đoạn và kiểm tra chung"]
    F --> G
    G --> H{"Kết quả"}
    H -->|"PASS"| I["Chấp nhận chunk và cập nhật ngữ cảnh tạm"]
    H -->|"REVIEW"| J["Đối chiếu song ngữ ở đoạn nghi vấn"]
    J -->|"Bác bỏ cảnh báo có căn cứ"| K["Ghi quyết định và kiểm tra lại"]
    J -->|"Xác nhận lỗi"| S{"Còn lượt sửa?"}
    S -->|"Có"| L["Sửa đúng vùng lỗi hoặc dịch lại phần thiếu"]
    S -->|"Không"| M
    L --> K
    K --> G
    J -->|"Chưa đủ căn cứ"| M{"Còn lượt và quota?"}
    H -->|"FAIL"| M
    M -->|"Có"| N["Chia nhỏ, dịch lại hoặc chuyển agy"]
    N --> G
    M -->|"Không"| O["Dừng hoặc tạm dừng theo chính sách"]
    I --> P{"Đã đủ chunk?"}
    P -->|"Chưa"| B
    P -->|"Đủ"| Q["Ghép chương, kiểm tra độ phủ và các cổng staging"]
    Q -->|"Đạt"| R["Promote nguyên tử, lưu trạng thái đã xác nhận"]
    Q -->|"Lỗi"| M
```

### 2.1. Một chính sách kiểm tra cho mọi tuyến

Hiện [nhánh local sau repair](../../src/dich_truyen_agent/orchestrator/hybrid.py#L1161) có thể chấp nhận kết quả khi không có bản vá. [Nhánh sau khi agy dịch chunk](../../src/dich_truyen_agent/orchestrator/hybrid.py#L1261) chỉ dùng header, tỷ lệ độ dài và ký tự ngoại lai để quyết định chuyển sang dịch lại cả chương tại bước này. Các kiểm tra staging và QA vẫn chạy ở các bước sau.

Đề xuất dùng cùng bộ đánh giá sau chuẩn hóa cho local, bản vá, chunk do agy dịch và bản ghép. Phân biệt rõ ba trạng thái.

| Trạng thái | Điều kiện điển hình | Hành động |
|---|---|---|
| `PASS` | Đủ nội dung, không còn lỗi chặn hoặc cảnh báo chưa giải quyết theo chính sách | Tiếp tục theo thứ tự chương |
| `REVIEW` | Tần suất tên lệch, đại từ mơ hồ, dấu hiệu văn hiện đại, tỷ lệ độ dài bất thường, gióng đoạn thiếu chắc chắn | Định vị và đối chiếu. Lưu bằng chứng nếu bác bỏ cảnh báo. Chỉ vá vùng có lỗi xác nhận |
| `FAIL` | Đầu ra bị cắt, thiếu đoạn đã xác nhận, sai tên đã khóa có bằng chứng, còn alias cấm hoặc ký tự ngoại lai, lỗi cấu trúc chưa giải quyết | Không chấp nhận nguyên trạng. Ưu tiên khắc phục cục bộ khi an toàn, sau đó dịch lại hoặc chuyển tuyến có giới hạn |

- Dùng chung quy tắc trước và sau sửa. Tách `attempted`, `patch_applied`, `resolved`, `accepted_with_warning`, `escalated`. Chỉ tính sửa thành công khi lỗi mục tiêu biến mất và không phát sinh lỗi chặn. Ghi rõ tuyến tạo bản dịch và tuyến sửa.
- Mỗi lỗi có mã, vùng nguồn–đích, mức độ, bằng chứng và số lượt đã dùng. Nếu kết quả không đổi, không lặp cùng thao tác. Giới hạn tổng số lượt sửa, audit và dịch lại theo chunk và chương. Hết quota thì áp dụng quy tắc pause/resume hiện có.
- Đối chiếu số lượng **và vị trí** phân cảnh, kể cả hai dấu liên tiếp. Chỉ chèn lại dấu khi biên đã xác định chắc chắn. Kiểm tra ngoặc kép và đơn cong ở biên chunk và toàn chương, loại trừ dấu nháy giữa chữ. Dùng hợp các lớp ký tự của [QA](../../src/dich_truyen_agent/qa.py#L31) và [bộ lọc local](../../src/dich_truyen_agent/orchestrator/runners/gguf_vocab.py#L41) để thêm Hangul/Kana mà vẫn giữ kiểm tra dấu câu CJK và ký tự toàn chiều rộng.
- Giữ nguyên các cổng staging, kiểm tra xung đột glossary, phê duyệt QA và lưu nguyên tử. Chỉ cập nhật bộ nhớ bền vững từ chương đã promote. Khi thử lại hoặc resume, bỏ trạng thái tạm của bản dịch đã loại.

### 2.2. Dự phòng đủ chỗ cho bản dịch trước khi gửi yêu cầu

[Runner hiện tại](../../src/dich_truyen_agent/orchestrator/runners/llama_server.py#L695) ước lượng token theo ký tự rồi đặt sàn `max_tokens` ở 2.048. Khi chỗ trống dưới sàn, yêu cầu có thể vượt ngân sách. [Hàm nhận kết quả](../../src/dich_truyen_agent/orchestrator/runners/llama_server.py#L610) cũng chưa giữ `finish_reason`.

1. Ước lượng hoặc đếm token của prompt đã áp chat template. Dự phòng đầu ra theo phân vị cao của số token Việt trên mỗi CJK ở các đoạn cùng loại đã dịch đủ. Theo dõi sai số bằng số liệu thực tế.
2. Chỉ gửi khi `prompt + dự phòng đầu ra + biên an toàn ≤ context`. Nếu thiếu chỗ, bỏ ví dụ tùy chọn, rút gọn ghi chú ít liên quan rồi chia nhỏ ở biên an toàn. Giữ nguyên nguồn và tên bắt buộc. Áp dụng cho cả chương dịch một lượt.
3. Lưu `finish_reason`, giới hạn thực gửi, số token vào/ra và tín hiệu cắt nếu server cung cấp. Với `length`, loại bản cụt, chia lại vùng nguồn và kiểm tra độ phủ trước khi ghép. Khi thiếu tín hiệu kết thúc, vẫn kiểm tra câu cuối và độ phủ.
4. Giữ kiểm tra `dropped_content` hiện tại làm đối chứng. Thử các ngưỡng 2,90 ký tự Việt/CJK hoặc 78% số đoạn dưới dạng cảnh báo. Đo báo nhầm riêng cho thơ, thoại ngắn, đoạn gộp và chunk dưới 1.000 CJK trước khi nâng thành điều kiện chặn.

## 3. Tăng chất lượng bản dịch local

### 3.1. Chia theo cảnh, độ khó và ngân sách token

[Hai tham số độc lập](../../src/dich_truyen_agent/orchestrator/models.py#L84) hiện có giá trị `hybrid_chunk_threshold_cjk=6500` và `hybrid_chunk_target_cjk=4000`. [Vòng dịch](../../src/dich_truyen_agent/orchestrator/hybrid.py#L1040) chỉ gọi bộ chia khi vượt ngưỡng đầu. Nếu chỉ đổi target thành 2.000, chương 5 dài 2.448 CJK và cả chương 6.000 CJK vẫn được dịch một lượt.

Thử ba cấu hình trên cùng nguyên tác. A giữ nguyên mặc định. B dùng ngưỡng và mục tiêu cùng bằng 2.000 CJK. C kiểm tra ngân sách cho mọi chương và chọn mục tiêu theo bảng sau. B và C dùng cùng quy tắc bảo vệ hội thoại để dễ so sánh.

| Loại nội dung | Mục tiêu thử nghiệm (CJK/chunk) | Tín hiệu lựa chọn |
|---|---:|---|
| Tường thuật đơn giản | 2.800–3.500 | Ít chuyển vai, ít tên mới |
| Hội thoại thông thường | 2.000–2.500 | Người nói rõ ràng |
| Đối thoại nhiều vai | 1.400–2.000 | Nhiều lượt liên tiếp không nêu chủ thể, vai vế thay đổi |
| Thơ, cổ văn, điển cố | 1.000–1.600 | Cấu trúc biền ngẫu, trích dẫn, mật độ hư từ cổ cao |

Ưu tiên dấu chuyển cảnh trong khoảng ±25% vị trí mục tiêu, sau đó đến biên đoạn đã đóng ngoặc. Không cắt giữa cặp phân cảnh liên tiếp. Nếu một đoạn quá dài, tìm biên câu an toàn và ghi rõ trạng thái hội thoại đang mở. Kiểm tra ghép lại nguồn không thiếu, lặp hoặc đảo đoạn. Giữ `prev_tail` từ phần đã chấp nhận gần nhất. Đo cả lỗi chuyển vai tại biên và thời gian toàn chương vì chia nhỏ làm tăng số lượt gọi.

### 3.2. Chọn đúng thông tin đưa vào prompt

[Runner](../../src/dich_truyen_agent/orchestrator/runners/llama_server.py#L647) đặt glossary chương vào `system` nếu dài tối đa 18.000 ký tự. Khi đó bảng riêng của chunk không được gửi thêm. Nếu bảng chương quá lớn, runner dùng glossary của chunk trước `prev_tail` và nguồn. Việc đưa dữ liệu liên quan đến gần đầu ra đáng thử nhưng có thể làm giảm tỷ lệ tái sử dụng KV-cache.

[Gemma 4 Technical Report](https://arxiv.org/html/2607.02770v1) và [phân tích GGUF](./2026-12-25-gemma4-26b-hardware-model-optimization.md#L30) mô tả 25 tầng SWA cửa sổ 1.024 và 5 tầng Global. Tỷ lệ `200/210` là tỷ lệ **KV heads** tính theo tầng. Không thể suy ra 95,2% năng lực chú ý bị mất. Thông tin có thể truyền giữa các tầng qua biểu diễn trung gian và các tầng Global.

Với giả định dịch tuần tự và độ dài phân bố đều, khoảng cách từ token sinh ở tỷ lệ `x` tới phần nguồn tương ứng xấp xỉ `(1−x) × L_nguồn + L_sau_nguồn + x × L_đích`. Khi chưa thêm phần sau nguồn, 4.000 CJK có thể tương ứng khoảng 3.600–5.040 token khoảng cách, còn 2.000 CJK khoảng 1.800–2.520. Cả hai vẫn vượt 1.024. Thêm glossary cuối prompt đưa tên tới gần biên sinh nhưng cũng đẩy nguyên tác ra xa. Cần đo lỗi theo đầu, giữa và cuối chunk.

Thử từng thay đổi trên cùng tập thuật ngữ. Trước hết so sánh vị trí trước và sau nguồn. Sau đó thêm ghi chú chọn lọc, cuối cùng mới thêm ví dụ. [Prompt Repetition](https://arxiv.org/html/2512.14982v1) đánh giá lặp đầu vào trên những tác vụ khác. Hiệu quả của việc di chuyển một phần glossary trong dịch Trung–Việt vẫn cần đo riêng.

```text
SYSTEM ổn định theo profile
  Vai trò, quy tắc dịch, văn phong, định dạng đầu ra
USER thay đổi theo chunk
  Chỉ thị tiêu đề và phần tiếp nối
  Ví dụ cùng truyện nếu đã qua kiểm chứng và còn ngân sách
  Ngữ cảnh liền trước
  Nguyên tác cần dịch, có biên rõ ràng
  Thuật ngữ, nhân vật, cách xưng hô đang dùng trong cảnh
  Chỉ thị cuối yêu cầu dịch đầy đủ phần nguyên tác
```

- Thử ngân sách **400–700 token cho toàn bộ phần sau nguồn**. Ưu tiên tên đã khóa, người nói/nghe, đại từ ngôi kể, alias cấm và thông tin phân biệt nhân vật. Chọn ý liên quan từ `entry.note`. Nếu dữ liệu bắt buộc vượt ngân sách, chia lại chunk. Đo cả số token thực tế và tỷ lệ tên bắt buộc có trong prompt.
- [Hàm dựng style](../../src/dich_truyen_agent/orchestrator/runners/llama_server.py#L189) dùng quy tắc viết sẵn, đọc tệp nhưng không dùng nội dung và chỉ lấy tối đa bốn ví dụ. Tách quy tắc văn học dùng chung từ [hướng dẫn dịch](../../.harness/source/agents/translator.md). Loại hướng dẫn thao tác tệp, YAML và staging khỏi prompt dịch văn bản. Bổ sung ví dụ đối chiếu văn tự nhiên và văn dịch sát chữ.
- Bổ sung cách gọi trẻ em cho [profile tiên hiệp](../../templates/styles/tien_hiep.yaml), giữ ưu tiên quy ước riêng của truyện. Thử bỏ “v.v.” khỏi ví dụ và đo lại, chưa có bằng chứng ký hiệu này gây lỗi đầu ra. [Pipeline đọc style tại workspace](../../src/dich_truyen_agent/orchestrator/hybrid.py#L249), nên ghi phiên bản style thực dùng và thử trên bản sao cô lập. Sửa template chỉ tác động đến workspace dùng template mới.

### 3.3. Phân biệt tên đã biết và ứng viên mới

| Nhóm | Cách chọn và kiểm tra |
|---|---|
| Mục canonical | Giữ khi xuất hiện, ưu tiên dạng đã khóa và alias cấm |
| Nhân vật đã xác định | Giữ cả tên hai chữ dù `jieba` tách rời. Không suy giới tính tuyệt đối từ tên Việt hoặc một đại từ |
| Thuật ngữ chồng lấn | Khớp dài nhất theo từng vị trí, vẫn giữ lần xuất hiện độc lập của tên ngắn |
| Từ hai chữ phổ thông chưa khóa | Dùng POS, loại mục và ngữ cảnh để giảm nhiễu như `辛苦`, `美酒`, `瀑布` |
| Tên mới chưa chắc chắn | Tạo ứng viên kèm bằng chứng. Không tự động ghi vào glossary chính thức |

Áp dụng lựa chọn trên ở bước dựng prompt local. Giữ [ngữ cảnh glossary đầy đủ](../../src/dich_truyen_agent/glossary.py#L242) cho kiểm tra xung đột, alias và các tuyến khác. Dùng từ điển tách từ riêng từng truyện nếu bổ sung từ đã biết vào `jieba` để tránh ảnh hưởng chéo workspace.

Với tên mới, kết hợp họ đơn/kép và 1–2 chữ kế tiếp, động từ thoại/hành động, chữ hiếm, hậu tố như `先生`, `道友`, `师兄`, `山主`. Cho phép đề xuất từ lần đầu nếu có nhiều tín hiệu. Đo độ chính xác, độ bao phủ, số ứng viên và token mining phát sinh. Ngưỡng chữ hiếm ngoài GB2312 cấp 1 chỉ là tín hiệu hỗ trợ. Phân biệt “thiếu ngữ cảnh” với “đã loại” để có thể xét lại khi xuất hiện bằng chứng mới.

[Đặc tả mining hiện tại](../superpowers/specs/2026-12-24-hybrid-llama-server-architecture-design.md#L266) giữ nguyên thuật ngữ cũ. Đề xuất bổ sung `note` hoặc đại từ còn thiếu phải qua luồng duyệt riêng, lưu nguồn và chỉ bổ sung sau xác nhận. Không ghi đè giá trị có sẵn.

**Kiểm tra theo lần xuất hiện.** Ghi số lần tên xuất hiện trong nguồn, số lần Việt hóa đúng, biến thể sai, đại từ thay thế hợp lý và số lần chưa xác định theo vùng đã gióng. Khớp theo biên từ tiếng Việt. Thử ngưỡng dưới 50% khi tên lặp từ hai lần để tạo cảnh báo. Không yêu cầu lặp tên máy móc. Một tên đúng không xóa lỗi ở các đoạn khác. Tổng hợp theo chương để việc chia nhỏ không nhân số lỗi được miễn trừ.

## 4. Hậu kiểm song ngữ và phối hợp với agy

### 4.1. Gióng đoạn trước khi sửa

[`repair_lines()`](../../src/dich_truyen_agent/orchestrator/runners/llama_server.py#L713) hiện nhận tên profile và tone, có snippet nguồn cho thuật ngữ thiếu, nhưng chưa có đoạn nguồn tương ứng cho từng dòng lỗi. Với mỗi tên thiếu, hàm chỉ tìm lần đầu và chọn tối đa năm dòng Việt quanh vị trí ước lượng. [Bộ gióng SFT](../../tools/phase3_sft/aligner.py#L79) gióng chunk vào khoảng đoạn của cả chương, yêu cầu có tiêu đề và tổng số đoạn Việt ít nhất gấp ba số chunk. Dùng lại ý tưởng chấm điểm biên, không gọi trực tiếp hàm đó để sửa từng dòng tiếp nối.

Đề xuất xây dựng bộ gióng đơn điệu dùng chung trong `src/` theo năm bước.

1. Lưu số dòng và khoảng ký tự gốc trước khi bỏ dòng trống. Tách tiêu đề, đoạn văn, lượt thoại và dấu phân cảnh. Hỗ trợ cả chunk tiếp nối không có header.
2. Gióng bằng quy hoạch động với quan hệ 1–1, 1–2, 2–1, 1–0 và 0–1. Kết hợp độ dài tương đối, tên riêng, số, dấu câu, thoại và mốc phân cảnh. Giữ điểm tin cậy và cờ vùng thiếu hoặc thừa.
3. Khi gióng chắc chắn, gửi đúng đoạn nguồn, dòng Việt liên quan, quy tắc style cần thiết, glossary và danh sách dòng được phép sửa. Tìm mọi lần sai, chia thành nhóm nhỏ thay vì mở quyền sửa cả chunk.
4. Dùng bản vá dòng cho lỗi thay thế. Với 1–0, dịch lại vùng nguồn có biên xác định rồi ghép và kiểm tra hai bên. Với 0–1, xác minh trước khi loại nội dung. Không ép sửa khi gióng mơ hồ.
5. Từ chối dòng ngoài phạm vi, trùng số dòng, bản vá rỗng hoặc thay đổi ngoài mục tiêu. Kiểm tra lại độ phủ, alias, tên, ngoặc, phân cảnh và nghĩa ở vùng đã sửa. Hoàn tác bản vá làm phát sinh lỗi nghiêm trọng.

### 4.2. Đối chiếu ngữ nghĩa có chọn lọc

Ưu tiên kiểm tra đảo chủ–tân, sai người nói hoặc người nghe, mất phủ định, sai số lượng/tuổi/thời gian, mất hành động hoặc vế câu và hiểu sai thành ngữ. Dùng cùng thang mức độ cho đánh giá tự động và chấm mù. Theo hướng tách định vị lỗi khỏi sửa lỗi của [TEaR](https://arxiv.org/abs/2402.16379), lượt kiểm tra chỉ trả về lỗi kèm bằng chứng ở vùng nghi vấn.

Ví dụ dưới đây sử dụng dữ liệu giả để minh họa cấu trúc kết quả.

```json
{
  "issues": [
    {
      "source_paragraphs": [12],
      "target_lines": [14],
      "type": "subject_object_reversal",
      "severity": "major",
      "evidence": "Nguồn ghi A cứu B. Bản dịch ghi B cứu A.",
      "suggested_patch": "A cứu B."
    }
  ]
}
```

- Regex cho “mình”, “cậu”, “bạn”, “tôi”, “pháp luật”, “kết hôn”, cụm lặp và từ hiện đại chỉ đánh dấu theo profile. Giữ ngoại lệ như “tôi luyện”, “tôi tớ”. Tên nam duy nhất trong đoạn vẫn có thể đi cùng “nàng” nếu câu sau nói tới người khác.
- So sánh ba nhánh trên cùng mẫu gồm không audit, Gemma tự đối chiếu và agy đối chiếu độc lập. Chấm lại một mẫu ngẫu nhiên các đoạn đã `PASS` để đo lỗi bị bỏ sót. Không dùng điểm tự tin do model tự khai làm bằng chứng duy nhất.
- Theo dõi riêng số lỗi xác nhận, lỗi sửa đúng, báo nhầm, sửa quá tay và chi phí cho mỗi lỗi nghiêm trọng được loại bỏ. Nếu sửa không chắc chắn, ưu tiên giữ bản gốc để đối chiếu hoặc chuyển tuyến.

### 4.3. Hỗ trợ trước dịch và chuyển tuyến

Thử cách phân tuyến dưới đây sau khi đã đo hiệu quả bản local. Dùng số liệu hiệu chỉnh để chọn ngưỡng, không ép đủ tỷ lệ chunk ở từng tầng.

| Rủi ro | Tín hiệu | Xử lý thử nghiệm |
|---|---|---|
| Thấp | Ít vai, tên xác định, diễn biến rõ | Local dịch và qua cổng chung |
| Vừa | Nhiều lượt thoại ẩn chủ ngữ, tên mới, thay đổi vai vế | So sánh không có thẻ cảnh, thẻ local và thẻ agy. Chỉ audit vùng còn nghi vấn |
| Cao | Cổ văn dày, thơ, chiếu chỉ, nhiều điển cố hoặc lỗi nghiêm trọng chưa giải quyết | Đo hiệu quả agy dịch trực tiếp so với local rồi sửa. Ưu tiên chuyển chunk trước khi dịch lại cả chương |

Thẻ cảnh thử nghiệm dài 150–250 token, gồm nhân vật hiện diện, quan hệ có hướng `A → B`, người nói cuối, cách xưng và gọi, nghĩa của các cụm khó cùng vị trí nguồn. Đánh dấu thông tin chưa chắc chắn, không ghi đè glossary. So sánh với chỉ dùng `prev_tail`. [DelTA](https://arxiv.org/abs/2410.08143) và [MAPS](https://arxiv.org/abs/2305.04118) cung cấp hướng thử nghiệm về bộ nhớ và gợi ý trước dịch.

[Phiên escalation hiện tại](../../src/dich_truyen_agent/orchestrator/hybrid.py#L536) xoay ở 120.000 token và có thể dùng qua nhiều chương. Thử tách theo chương hoặc đặt lại khi chuyển cảnh không liên tục. Đo lỗi lẫn vai cùng chi phí nạp lại chỉ dẫn. Mọi lượt agy đi qua cơ chế quản trị quota, ghi nhật ký và resume của orchestrator.

## 5. Chi phí và các thử nghiệm độc lập

### 5.1. Tách token đầu ra, tổng token và quota agy

Trong [nghiệm thu v2.11.1](../benchmarks/2026-12-25-v2111-hybrid-acceptance.md#L29), chương 1075–1084 tiêu thụ 343.047 token mining, 463.159 token chuyển chunk và 106.821 token dịch lại chương 1081, tổng cộng **913.027 token** khi tính lượt mining đầu. Ở chương 84–85, dù không chuyển chunk nào, mining vẫn tốn 87.091 token. Đây là số liệu token trong báo cáo, chưa cho biết phần trăm quota thực tế.

Gọi `p` là tỷ lệ chunk dịch trọn bằng agy, `q` là tỷ lệ chunk nhận brief, `B` là số token đầu ra một brief và `T` là số token đầu ra của một chunk dịch trọn. Với các chunk dài tương đương và không tính những lượt khác, tỷ lệ output agy xấp xỉ `p + q × B/T`.

| Kịch bản minh họa | Tỷ lệ output so với agy dịch trọn |
|---|---:|
| `p = 5–10%`, `q = 20–30%`, `B = 250`, `T = 5.000` | 6–11,5% |
| Cùng tỷ lệ và độ dài brief, `T = 2.500` | 7–13% |

Các phép tính trên chưa gồm seed, mining, audit, retry, fallback, input hoặc cache. Khi độ dài thay đổi, cộng token từng lượt thực tế. Giảm độ dài chunk cũng có thể làm tăng số brief. Vì vậy chưa có cơ sở cam kết mức quota 4–8%.

**Cách đo đề xuất** So sánh tổng token agy của hybrid với tổng token agy dịch thuần trên cùng phạm vi, model, trạng thái đầu và cách tính cache. Báo riêng input, cached input, output, tỷ lệ gọi lại và chi phí từng công đoạn. Không cộng cached input hai lần. Tách lượt chạy mới có seed/mining khỏi lượt tái sử dụng glossary. Theo dõi biến động quota 5 giờ và tuần qua [QuotaGuard](../../src/dich_truyen_agent/orchestrator/quota.py#L189) khi có thể cô lập mức sử dụng. Nếu có reset hoặc tác vụ đồng thời, ghi rõ chưa xác định được quota riêng.

### 5.2. Tính lại KV-cache f16 cho target model

[Microbenchmark Pha 1](../benchmarks/2026-12-25-gemma4-26b-phase1-microbench.md#L40) ghi nhận `--moe-cache-fit` tương đương `-ub 8192 -b 8192 --spec-draft-n-ubatch 512`. Giá trị 512 áp dụng cho draft. [Mã tạo cache](https://raw.githubusercontent.com/ggml-org/llama.cpp/b13689/src/llama-model.cpp#L3023-L3034) truyền `cparams.n_ubatch` vào [bộ cấp phát SWA](https://raw.githubusercontent.com/ggml-org/llama.cpp/b13689/src/llama-kv-cache-iswa.cpp#L64-L74). Với `-c 16384 -np 1`, SWA 1.024 và không bật `--swa-full`, số ô SWA là `min(16384, 1024 + n_ubatch)` làm tròn lên bội số 256.

Ước tính dưới đây giả định cấp phát cả K và V, 5 tầng Global × 2 × 1.024 phần tử mỗi ô, 25 tầng SWA × 2 × 2.048 phần tử mỗi ô, q8_0 dùng 1,0625 byte/phần tử và f16 dùng 2 byte/phần tử.

| Target model | Số ô SWA | q8_0 (MiB) | f16 (MiB) | Chênh lệch (MiB) |
|---|---:|---:|---:|---:|
| Giả định cũ `-ub 512` | 1.536 | 329,375 | 620 | +290,625 |
| Cấu hình benchmark `-ub 8192` | 9.216 | 1.126,25 | 2.120 | **+993,75** |

Đây là phép tính cho cache của target, chưa bao gồm MTP, bộ đệm khác hoặc thay đổi tự động của MoE cache. **Giữ q8_0 làm mặc định.** Khi thử f16, lưu cấu hình thực sau auto-fit, số ô và dung lượng KV từng loại theo log, VRAM đỉnh, MoE cache, tỷ lệ chấp nhận draft, tốc độ và điểm chất lượng. Không suy ra trực tiếp mức giảm expert cache hay tốc độ từ dung lượng lý thuyết.

### 5.3. Các biến chỉ thử sau khi đã có đối chứng

| Biến | Cách thử và điều kiện giữ lại |
|---|---|
| Đọc Hán–Việt | Ưu tiên glossary đã khóa, tên xác nhận từ chương trước, từ điển tên/họ kép, từ điển cụm rồi mới đến từng chữ. [Unihan `kVietnamese`](https://www.unicode.org/reports/tr38/#kVietnamese) có thể chứa nhiều cách đọc và mang trạng thái provisional. Dùng như gợi ý cho tên mới, kiểm tra quyền phân phối từng nguồn trước khi đóng gói. Đo số tên đúng và số tên bị sửa sai |
| Ví dụ cùng truyện | Thử không có ví dụ rồi 1–3 cặp gióng tốt, xếp theo BM25, thể loại đoạn, tỷ lệ thoại và độ đa dạng. Chỉ lấy bản đã kiểm chứng ở chương trước, có nguồn gốc rõ. Loại bản bị từ chối, chương tương lai, bản tham chiếu của tập đánh giá và dữ liệu trùng. [NovelTrans](https://aclanthology.org/2024.wmt-1.98/) là nghiên cứu tham khảo trên các cặp ngôn ngữ khác |
| Sampler | Giữ đối chứng `T=0.2, top_p=0.95, top_k=64, min_p=0.05`. Thử riêng thứ tự sampler, `min_p`, rồi `T` trong 0,25 / 0,45 / 0,60. Thử DRY tắt và bật nhẹ trên cấu hình đã chọn. Đo lỗi lặp, tên và câu thoại lặp có chủ ý. [B1a/B1b](../benchmarks/2026-12-25-gemma4-26b-phase1-microbench.md#L58) đổi nhiều tham số cùng lúc nên chưa tách được tác dụng của nhiệt độ |
| Phân tích và JSON | Giữ `--reasoning off` cho đối chứng. Tách lượt phân tích cần trích chữ Hán khỏi lượt sinh tiếng Việt có `logit_bias`. So sánh JSON hiện tại và GBNF giới hạn schema trên dữ liệu giả. Đo JSON hợp lệ, bản vá đúng phạm vi, cắt đầu ra, rò rỉ khối suy luận và lỗi máy chủ |
| MTP và thinking | [Server b13689](https://raw.githubusercontent.com/ggml-org/llama.cpp/b13689/tools/server/server-common.cpp#L1623-L1629) có đọc `reasoning_budget_tokens`. Chưa xác nhận `speculative.n_max=0` tắt MTP theo request trong [server-task.cpp](https://raw.githubusercontent.com/ggml-org/llama.cpp/b13689/tools/server/server-task.cpp) và [server-context.cpp](https://raw.githubusercontent.com/ggml-org/llama.cpp/b13689/tools/server/server-context.cpp#L630-L664). Đo `draft_n`, `draft_n_accepted`, cache hit và so với lượt tắt MTP lúc khởi động. Xem [#30256](https://github.com/ggml-org/llama.cpp/issues/30256) và [#30419](https://github.com/ggml-org/llama.cpp/issues/30419) như tình huống cần tái hiện trên đúng build |

## 6. Lộ trình và cách nghiệm thu

### 6.1. Thứ tự triển khai

| Đợt | Hạng mục | Bằng chứng cần có trước khi đi tiếp |
|---|---|---|
| **0. Đo mốc v2.11.2** | Cố định dữ liệu, model, cấu hình và cách chấm. Đo cả local lẫn hybrid | Điểm từng chương, đường đi từng chunk, chi phí và thời gian đối chứng. Tách dữ liệu thiếu khỏi số 0 |
| **1. Cổng chất lượng** | Thống nhất quyết định, sửa lọt tên, ngoặc, phân cảnh, tín hiệu cắt và ngân sách output | Ca hồi quy mục 1.3 đạt chính sách mới trên cả local và agy. Không đếm miễn trừ là sửa thành công |
| **2. Prompt và chia đoạn** | Thử lần lượt vị trí glossary, ghi chú, style, tên hiếm, sau đó kích thước chunk | Đo cải thiện tên, vai thoại và độ phủ theo vùng. Không đánh đổi bằng tăng lỗi biên hoặc tràn context |
| **3. Hậu kiểm song ngữ** | Gióng đoạn, sửa theo nguồn, dò mất ý, thử Gemma audit có chọn lọc | Đo độ chính xác gióng, lỗi sửa đúng, lỗi mới và phần bị bỏ sót. Đánh giá lại nhu cầu fine-tuning |
| **4. Phối hợp agy** | Thử thẻ cảnh, audit, dịch trực tiếp phần khó và tách phiên | Chọn tuyến theo số lỗi nghiêm trọng giảm thêm trên mỗi đơn vị chi phí, kiểm tra quota và resume |
| **5. Tối ưu bổ sung** | Từ điển ngoài, BM25, sampler, DRY, f16, thinking và MTP | Chỉ giữ thay đổi có lợi trên tập độc lập và trong giới hạn tài nguyên |

### 6.2. Thiết kế benchmark

| Tập | Mục đích |
|---|---|
| Chương 4–8 | Chương ngắn, tên hiếm, tác động của ngưỡng bật chia đoạn |
| Chương 84–85 | Hội thoại, trẻ em, đổi vai và liên kết giữa các chunk |
| Chương 1075–1084 | Glossary lớn, điển cố, chương dài. Chấm đủ 10 chương và báo riêng 6 chương cũ để đối chiếu |
| 10–20 chương chưa dùng để tối ưu | Khóa danh sách trước khi thử, phân tầng theo độ dài và độ khó. Dành cho nghiệm thu độc lập sau khi chốt cấu hình |

1. **Cô lập dữ liệu.** Dùng workspace thử nghiệm ngoài `books/*`, giữ đúng thứ tự và tiền nhiệm. Cố định phiên bản mã, GGUF, MTP, model agy, glossary, stop-list, style, ngữ cảnh đầu, cấu hình server và seed lấy mẫu nếu hỗ trợ. Lưu mã định danh của từng bản chạy. Không dùng glossary hoàn chỉnh chứa kiến thức về tương lai làm đối chứng lịch sử.
2. **Tách biến.** Mỗi phép thử thay một yếu tố. Với prompt/repair, phát lại cùng ngữ cảnh đầu. Khi đổi cách chia, đối chiếu trên cùng đoạn nguồn hoặc toàn chương vì số chunk khác nhau. Đo thêm một lượt tuần tự để phát hiện lỗi lan truyền qua `prev_tail`. Giữ bản local trước sửa, sau sửa và bản cuối trong phạm vi thử nghiệm. Với chunk đi thẳng agy, nếu không có bản local đối chứng thì ghi thiếu và báo độ phủ mẫu.
3. **Chấm mù theo cặp.** Ẩn model, đảo thứ tự A/B theo chương, dùng cùng bản agy tham chiếu và thang 10 điểm. Giữ trọng số cũ gồm ngữ nghĩa 25%, độ mượt 25%, giọng tiên hiệp 20%, xưng hô 15%, ngữ pháp/ngoặc 15%. Đánh dấu riêng lỗi nghiêm trọng. Người đánh giá độc lập phân xử các ca bất đồng. Tác vụ đọc và dịch chương dùng luồng dịch cô lập của dự án, chỉ tổng hợp số liệu ở phiên điều phối.
4. **Báo cáo.** Báo điểm và chênh lệch theo từng chương, trung bình theo chương, số chương thắng/hòa/thua và độ bất định theo cặp khi đủ mẫu. Đếm lỗi theo 1.000 CJK, độ chính xác và độ bao phủ của bộ dò, số lần sửa, tỷ lệ CJK chuyển agy, token theo công đoạn, thời gian thực và VRAM đỉnh. Tách tốc độ sinh văn xuôi khỏi lượt JSON ngắn. Chương 1081 đạt trung bình 75,44 tok/s cho ba lượt dịch so với 99,98 tok/s khi tính cả hai lượt sửa.
5. **Quyết định.** Chọn cấu hình trên tập phát triển, chốt trước khi chấm tập độc lập. Nếu kết quả không ổn định, tăng số cặp hoặc lặp với seed khác. Không dùng điểm trung bình cao để bỏ qua lỗi nghiêm trọng đã xác nhận. Nếu dùng tập độc lập để chỉnh tiếp, chọn tập mới cho lần nghiệm thu sau.

### 6.3. Mục tiêu đề xuất cho cấu hình cuối

| Chỉ số | Mục tiêu | Cách đọc |
|---|---:|---|
| Điểm chấm mù local | ≥ 7,5/10 | Bản sau xử lý local, trước agy sửa hoặc dịch thay, trên mẫu đối chứng cố định |
| Điểm chấm mù hybrid | ≥ 8,0/10 | Bản cuối trên cùng tập chương |
| Khoảng cách với agy | ≤ 1,0 điểm | Điểm agy trừ điểm hybrid theo cặp |
| Lỗi QA nghiêm trọng | 0 | Báo riêng cảnh báo còn lại và lý do chấp nhận |
| Mất đoạn, mất phân cảnh, dịch sai tên canonical đã xác nhận | 0 mỗi loại | Đối chiếu với nguồn, phân biệt đại từ thay thế hợp lệ |
| Tỷ lệ tổng token agy | ≤ 15% | Mục tiêu chi phí ban đầu theo mục 5.1. Báo quota quan sát được riêng |
| Thông lượng toàn pipeline | ≥ 80% mốc v2.11.2 | CJK nguồn hoàn tất trên giây, cùng phần cứng và phạm vi, tính cả mining, repair, audit và fallback. Tách thời gian tạm dừng chờ quota hoặc phê duyệt |

Các đợt trung gian có thể làm tăng số lần chuyển agy khi phát hiện thêm lỗi. Theo dõi biến động này ngay từ đợt 1. Nếu chưa đạt đồng thời yêu cầu chất lượng, chi phí và thông lượng, giữ cấu hình thử nghiệm riêng và công bố rõ tiêu chí còn thiếu trước khi đề xuất đổi mặc định.

## 7. Tài liệu tham khảo bổ sung

- [Đặc tả kiến trúc hybrid v2.11](../superpowers/specs/2026-12-24-hybrid-llama-server-architecture-design.md), [đối chứng chương 4–8](../benchmarks/2026-12-24-gemma4-26b-optimization-ch4-8.md) và [đối chứng chương 84–85](../benchmarks/2026-12-24-gemma4-26b-long-chapters-ch84-85.md).
- Nghiên cứu dịch văn học và suy luận nhiều bước gồm [TransAgents](https://arxiv.org/abs/2405.11804), [DRT-o1](https://arxiv.org/abs/2412.17498), các công trình hậu kiểm tại [NAACL 2024](https://aclanthology.org/events/naacl-2024/) và [EMNLP 2024](https://aclanthology.org/events/emnlp-2024/).
- Tham khảo cấu hình từ [Unsloth Gemma 4](https://unsloth.ai/docs/models/gemma-4) và [QAT](https://unsloth.ai/docs/models/gemma-4/qat). Tham khảo cách tổ chức glossary và quy trình dịch tại [GalTransl](https://github.com/xd2333/GalTransl), [LinguaGacha](https://github.com/neavo/LinguaGacha), [AiNiee](https://github.com/neavo/AiNiee) và [SakuraLLM](https://github.com/SakuraLLM/SakuraLLM). Kết quả của các hệ thống khác cần được kiểm chứng lại trên cặp Trung–Việt và cấu hình của dự án.
