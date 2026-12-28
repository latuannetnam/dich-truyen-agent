# v2.12.0 — Phân loại độ khó trước khi dịch và tối ưu hybrid cho truyện dễ

Ngày 2026-12-28 · Đã thống nhất hướng thiết kế, bổ sung QA và Auto Repair để lập kế hoạch · Mốc đối chiếu `134b17e`

## 1. Mục tiêu và giới hạn

Chọn chiến lược theo khả năng **dịch đạt chất lượng bằng model local hiện tại**. Giữ chất lượng khi gặp văn phong khó, tiết kiệm token cloud khi local đủ tốt. Mốc dễ là Cẩu Tại, mốc khó là Kiếm Lai. Hai mốc phục vụ hiệu chuẩn, không tra slug để định tuyến. Thay model hoặc lượng tử hóa cần đánh giá lại.

Đã thống nhất với người dùng:

- Phân tích phạm vi nguyên tác đã crawl trước khi dịch. Dễ dùng hybrid tối ưu, khó dùng agy thuần. Vùng chưa chắc chắn có agy nhận xét mẫu và dịch thử 3–5 chương trước khi quyết định dịch đại trà.
- Hybrid dùng Gemma, mining local trước dịch, đo kiểm tra chọn lọc và đối chiếu song ngữ toàn chương, agy giải quyết nghi vấn. Mỗi 20 chương kiểm tra một lần. Hai lần liên tiếp không đạt thì xác nhận thêm trước khi quyết định chuyển một chiều sang agy. Người dùng giữ quyền đổi thủ công khi resume.
- Tự sửa có giới hạn trước promote và trong pha QA sau promote. Sửa lỗi đã xác nhận, lưu phiên bản, kiểm tra hồi quy và ảnh hưởng trước khi thay đổi bản chính thức.
- 45 chương để phát triển và đánh giá, tiếp theo 40 chương liên tục khi vòng chính đạt. Chất lượng được ưu tiên hơn tiết kiệm token. Các ngưỡng và ngoại lệ phát hành ở §9.

Các lựa chọn cụ thể về CLI, công thức, mô hình chấm, chia mẫu và trạng thái dưới đây là đề xuất kỹ thuật của tác giả. Đây chưa phải kết quả đo hay lệnh chạy. Không huấn luyện model, đổi phần cứng, tự mở holdout cũ, dịch song song các chương, sửa sách gốc, hạ cổng QA hoặc thay mặc định trong đợt này. Chọn style vẫn là quyết định riêng theo quy trình hiện hành.

### Căn cứ

- [Nghiệm thu v2.11.3](../../benchmarks/2026-12-26-v2113-hybrid-cross-book-acceptance.md) và [phân tích Kiếm Lai](../../benchmarks/2026-12-28-v2113-kl-dev-root-cause-analysis.md). Balanced chạy đủ 17 chương nhưng chỉ đạt 6,63 so với 9,02 của agy, có 34 lỗi nghiêm trọng. QA tự động sạch chưa chứng minh đúng nghĩa.
- [Cẩu Tại 1450–1454](../../benchmarks/2026-12-28-v2113-gou-zai-probe-1450-1454.md). Bốn chương văn xuôi đạt 7,45 với Legacy, 6,91 với Balanced, 8,77 với agy. Legacy dùng 18,7% token đối chứng chỉ cho mining. Các nhánh có glossary mới khác nhau. Chưa tách được tác động riêng của prompt hay giới hạn 600 token. Chương 1453 là lời tác giả.
- Kiểm kê metadata có 19 workspace, 14 đầu truyện đã có bản dịch, 6.493 cặp hoàn tất, 6.460 nguồn khác hash sau loại trùng. Loại thêm 123 chương [holdout cũ](../../../tools/phase3_sft/holdout.py) còn tối đa 6.337 trước khi tách mẫu mới. Đây là dữ liệu mô tả, chưa có 6.337 nhãn chất lượng Gemma. Trung vị ký tự crawl ngoài holdout khoảng 2.453 ở Cẩu Tại và 9.901 ở Kiếm Lai. Ký tự crawl gồm dấu câu, khác số CJK dùng cho budget và tốc độ.

## 2. Các phương án đã cân nhắc

| Quyết định | Phương án | Lý do chọn |
|---|---|---|
| Phân loại | A chỉ thống kê, B chỉ agy, **C thống kê rồi agy khi cần** | C tái lập được phần thống kê, dành đánh giá văn phong cho mẫu khó tách. A dễ nhầm truyện ngắn với dễ, B tốn quota trên mọi sách. |
| Vùng giữa | A luôn agy, **B dịch thử**, C cứ dịch rồi giám sát | B cung cấp bằng chứng trước khi dịch hàng loạt. Giữ giám sát định kỳ để phát hiện thay đổi về sau. |
| Khi suy giảm | **Chuyển một chiều**, tạm đổi rồi thử lại, hoặc nhiều cấp chuyển qua lại | Người dùng chọn quy tắc một chiều đơn giản để giảm trạng thái và dễ resume. |
| Xác nhận trước khi chuyển | A khóa ngay sau hai lần trượt, **B kiểm tra bổ sung một lần**, C tổng hợp nhiều chỉ số vận hành | Chọn B theo ủy quyền của người dùng. Kiểm tra thêm ở các chương khác giúp phân biệt lỗi cá biệt với suy giảm kéo dài, chỉ phát sinh chi phí khi có hai lần trượt. |
| Hybrid | A local tối đa, **B local chính và agy chọn lọc**, C cloud kiểm mọi chương | B dành quota cho rủi ro ngữ nghĩa. A khó phát hiện lỗi tự tin, C khó đạt ngân sách. |
| QA và sửa | Chỉ báo cáo, tự sửa trước promote, **tự sửa trước và sau promote có kiểm chứng** | Giữ chất lượng cả khi có lỗi phát hiện muộn. So sánh QA chọn lọc với toàn chương bằng cùng cơ chế sửa để đo lợi ích và thời gian GPU. |

## 3. Giao diện và điểm tích hợp

Ví dụ CLI **dự kiến** dùng trên clone đã có cổng crawl hợp lệ:

```powershell
$env:PYTHONUTF8=1
$env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python main.py orchestrate --workspace .tmp-bench/<slug> --engine auto --start-at translate --stop-after translate
uv run python main.py orchestrate --workspace .tmp-bench/<slug> --engine hybrid --hybrid-quality-profile easy --start-at translate --stop-after translate
uv run python main.py orchestrate --workspace .tmp-bench/<slug> --resume --engine agy
```

| Yêu cầu | Hành vi |
|---|---|
| Không chỉ định hoặc `--engine agy` | Giữ đường agy hiện tại. Không tính điểm, khởi động Gemma hay phát sinh lượt đánh giá. |
| `--engine hybrid` với legacy hoặc balanced | Giữ hành vi và provenance v2.11.3, kể cả tùy chọn môi trường và resume cũ. |
| `--engine auto` | Phân loại một lần, chọn agy hoặc hybrid `easy-v1`. Chỉ yêu cầu runtime local khi thử hoặc đã chọn hybrid. |
| `--engine hybrid --hybrid-quality-profile easy` | Bỏ qua phân loại, dùng easy-v1 có giám sát và chuyển một chiều. Dùng đường này để đo hybrid độc lập với dự đoán. |

Auto ngầm chọn easy nếu đi hybrid. Nếu cờ profile hoặc biến môi trường chỉ định profile khác, báo xung đột rõ trước khi chạy. Easy mặc định mining local trước dịch, cho phép agy phân xử. Không gán lại nghĩa cho `--hybrid-glossary-mode local` hiện có. Tách chính sách mining của easy khỏi ba mode cũ, từ chối cờ mode cũ chỉ khi được truyền tường minh cùng easy/auto. Lưu nguồn giá trị mặc định và override, kể cả chunk threshold/target. Tôn trọng giới hạn CJK local và các tùy chọn llama hiện có. Không tự tăng quota hay đổi model.

Tích hợp tại [graph.py](../../../src/dich_truyen_agent/orchestrator/graph.py) trước nhánh chọn engine của `translate_node`, sau kiểm tra gate, scope và metadata. Cả chạy từ crawl và `--start-at translate` cùng đi qua đây. Dừng ở crawl hoặc chỉ QA/export không kích hoạt phân loại. Giữ bốn pha và exit code hiện hành. Thêm bộ quyết định riêng, để graph điều phối, [hybrid.py](../../../src/dich_truyen_agent/orchestrator/hybrid.py) xử lý từng chương, runner chỉ thực thi. Khi chuyển, đóng phiên local thuộc run và chuyển điều khiển về vòng agy thuần, dùng lại checkpoint và journal cùng run. Không mô phỏng agy thuần bằng escalation từng chương.

```mermaid
flowchart TD
    A[Phạm vi đã duyệt] --> B[Đặc trưng nguyên tác]
    B -->|Dễ| H[Hybrid easy]
    B -->|Khó| G[Agy thuần]
    B -->|Chưa chắc| C[Agy xem mẫu nguồn]
    C -->|Khó rõ hoặc thiếu dữ liệu| G
    C -->|Cần kiểm chứng| P[Seed và thử tuần tự trên clone]
    P -->|Đạt| H
    P -->|Trượt| G
    H --> M[Kiểm tra mỗi 20 chương]
    M -->|Hai lần trượt liên tiếp| X[Agy xác nhận trên mẫu khác]
    X -->|Xác nhận suy giảm| G
    X -->|Không xác nhận| H
    M -->|Còn lại| H
```

**Ví dụ về resume.** Sau hai lần trượt và xác nhận suy giảm, `--resume` giữ agy dù nguyện vọng gốc là auto. Với run đã khóa từ easy, `--resume --engine hybrid` tường minh khôi phục profile easy đã ghim nếu không kèm cờ profile. Có thể chỉ rõ `--hybrid-quality-profile legacy` hoặc `balanced` để rời easy. Chỉ khi mở lại hybrid sau khóa hoặc đổi chính sách mới tạo epoch với bộ đếm 0 và chuỗi trượt 0, bắt đầu từ chương chưa promote. Không tự dịch lại seed. Giữ log, quota, lịch sử retry và fingerprint cũ. Lặp đúng override của epoch đang hoạt động không reset bộ đếm. Trường hợp run cũ chưa từng chọn easy tiếp tục theo quy tắc profile cũ.

## 4. Hiệu chuẩn và phân loại

### 4.1. Phạm vi dữ liệu

Chỉ dùng nguồn trong scope đã duyệt, kể cả khi có nhiều chương hơn trên đĩa. Đọc qua tác vụ phân tích local cô lập, trả số liệu tổng hợp. Không đưa chương, trích dẫn, tên riêng hoặc bí mật vào phiên điều phối, report công khai hay Git. Đầu vào gồm hash chương theo thứ tự, digest scope, phiên bản bộ tách từ, từ điển, thuật toán và cấu hình tham chiếu. Thiếu nguồn hoặc sai hash là lỗi gate, không tự bỏ chương. Không dùng bản dịch, QA lịch sử, lượng term cuối sách, tên sách hoặc style làm đặc trưng dự đoán. Chỉ dùng chúng để kiểm kê và phân tầng báo cáo.

- Khóa danh sách loại trừ **trước** khi hiệu chuẩn. Loại nguồn trùng hash và các bản sao cùng truyện, giữ các chương một đầu truyện cùng nhóm. Kiếm Lai loại 1–20, 74–95, 1065–1095. Cẩu Tại loại 1494–1543. Không dùng đuôi thuộc vùng khóa. Giữ nguyên giao thức v2.11.3.
- Loại cả 85 chương §8 khỏi khâu fit và chọn ngưỡng, kể cả các bản sao. Ba truyện kiểm chứng ngoài Cẩu Tại giữ nguyên toàn bộ đầu truyện cho kiểm chứng chéo. Chỉ số metadata đã xem để chọn mẫu không phải nhãn chất lượng. Không ghép cửa sổ qua khoảng trống.
- Dùng phần còn lại của hai mốc để hiệu chuẩn. Phân tích mô tả thêm trên Kiếm Đạo Đệ Nhất Tiên, Tiên Công Khai Vật, Vạn Cổ Đệ Nhất Thần, Toàn Chức Pháp Sư và Một Niệm Vĩnh Hằng. Không gán nhãn dựa trên giả thuyết về thể loại. Báo riêng các mẫu ít chương. Trọng số mỗi truyện bằng nhau khi so sánh xuyên sách.
- Trước freeze chỉ công bố thống kê được phép. Sau freeze, chạy phân loại mù trên phần nguồn hợp lệ của từng sách kiểm chứng, bao gồm dải cần đo khi đã được mở. Không cung cấp cho bộ định tuyến nhãn, glossary tương lai hoặc kết quả dịch. Với Cẩu Tại vẫn che dải 40 cho đến khi qua vòng chính. Đây là đánh giá khả năng phân luồng, tách khỏi phép đo chất lượng hybrid khi ép tuyến.

### 4.2. Điểm xuất phát có thể tái lập

Tách dòng, chuẩn hóa Unicode trên bản sao, bảo toàn thứ tự và offset. Đếm Hán tự theo `count_cjk_chars`. Tách câu ở dấu kết câu, giữ dấu đóng thoại cùng câu. Dùng cùng phiên bản tokenizer và từ điển cho mốc và sách mới. Loại chương xác nhận chỉ có thông báo khỏi thống kê văn chương, vẫn tính chi phí dịch. Mặc định văn xuôi nếu nghi ngờ, không loại chỉ vì ngắn. Chia cửa sổ 20 chương liên tiếp trong scope, bước 20, giữ phần dư và trọng số theo số chương văn xuôi. Báo cả theo bốn phần tiến độ.

| Nhóm | Tín hiệu tăng độ khó | Trọng số thử |
|---|---|---:|
| Cổ văn | Số cụm hư từ cổ, thành ngữ khớp dài nhất trên 1.000 CJK | 25% |
| Cấu trúc câu | P90 CJK/câu và trung bình số mệnh đề phân cách bằng dấu phẩy, chấm phẩy mỗi câu | 20% |
| Thực thể | Số ứng viên tên, danh xưng phân biệt và tên mới so với phần trước trên 1.000 CJK | 15% |
| Hội thoại | Lượt đổi người nói ước lượng qua câu dẫn và số danh xưng trong thoại trên 1.000 CJK | 15% |
| Độ dài | Trung vị CJK/chương và khoảng tứ phân vị chia trung vị | 10% |
| Lược chủ ngữ | Tỷ lệ mệnh đề có động từ mà trước động từ đầu không tìm thấy chủ thể tường minh theo POS | 10% |
| Cấu trúc đặc biệt | Mật độ khối thơ, văn biền ngẫu, trích dẫn điển tích theo quy tắc riêng, loại trùng với nhóm cổ văn | 5% |

Đây là tín hiệu gần đúng. Ví dụ thiếu đại từ đầu dòng không đủ kết luận lược chủ ngữ. Đơn vị triển khai chọn danh sách từ, quy tắc nhận dạng và fixture có giấy phép phù hợp, ghi phiên bản và kiểm tra sai số trên mẫu phát triển trước khi khóa.

1. Với mỗi tín hiệu, lấy trung vị theo cửa sổ của mỗi mốc là E và H. Chỉ giữ tín hiệu có H > E và cùng chiều ở ít nhất 3/4 cặp phần tiến độ. Ghi lý do loại. Chuẩn hóa bằng `100 × clip((x − E)/(H − E), 0, 1)`. Trung bình trong nhóm, chuẩn hóa lại trọng số nhóm khả dụng. Không điền 0 cho giá trị thiếu. Đóng băng bảng E/H, trọng số, ngưỡng và digest sau phân tích CPU, không fit khi chạy sách mới.
2. Điểm sách bằng 70% trung vị cộng 30% P90 điểm cửa sổ, dùng phân vị có trọng số theo số chương văn xuôi, lấy giá trị đầu tiên đạt tỷ lệ tích lũy. So sánh số chưa làm tròn. ≤30 là dễ, ≥70 là khó, còn lại chưa chắc. Nếu có cửa sổ ≥70 trong sách được dự đoán dễ, dưới 20 chương văn xuôi, nhóm khả dụng dưới 70% trọng số gốc hoặc thiếu tín hiệu ngôn ngữ cốt lõi (cổ văn và cấu trúc câu đều mất), chuyển sang chưa chắc. Không cho một cửa sổ cực ngắn quyết định tuyến khó dựa riêng độ dài.
3. Đánh giá lại hai mốc bằng cách bỏ lần lượt từng phần tư khỏi hiệu chuẩn và chấm phần bị bỏ. Báo phân bố, tỷ lệ chưa chắc, tỷ lệ đổi tuyến khi bỏ nhóm đặc trưng, độ lệch đầu/cuối. Nếu không tái hiện đúng hai mốc trên phạm vi cho phép hoặc hiện vật hiệu chuẩn không hợp lệ, chưa phát hành auto. Không dùng slug để ép qua test. Lỗi hiện vật tại runtime phải báo rõ và chặn auto, vẫn cho phép chạy agy tường minh.

### 4.3. Vùng chưa chắc

Một lượt agy native cô lập nhận tối đa ba mẫu nguồn ngắn từ đầu, giữa và cửa sổ rủi ro nhất trong phạm vi, ưu tiên khác nhau, mỗi mẫu tối đa 800 CJK tại ranh giới câu. Chỉ trả JSON có mức khó, mã lý do, độ tin cậy, ID mẫu. Khó với độ tin cậy cao chuyển agy. Các trường hợp còn lại cần kiểm chứng bằng dịch thử, kể cả khi agy nghiêng dễ. Thiếu dữ liệu để thử an toàn thì chọn agy và ghi nguyên nhân. Không dùng lỗi quota để kết luận khó.

- Với sách mới, chỉ sau nhận xét nguồn mới chạy số seed agy đã cấu hình (mặc định ba), dùng kết quả thật đúng một lần. Seed là phần chung ngay cả khi chọn agy. Với sách dở dang, dùng tiền nhiệm đã xác minh và chỉ chạy seed còn thiếu. Không âm thầm tăng số seed. Chọn tối đa năm chương liên tiếp đầu tiên còn lại (thường 4–8), cần ít nhất ba chương văn xuôi để kết luận. Không nhảy đến giữa sách thiếu tiền nhiệm.
- Chạy easy trên clone riêng từ trạng thái sau seed, giữ tuần tự. Không đưa term, tail hoặc bản thử vào sách thật. Dùng agy đánh giá song ngữ độc lập theo §7. Đạt nếu điểm trung bình local sau sửa ≥7,5, hybrid ≥8,0, đủ bản local cho văn xuôi, không lỗi nghiêm trọng cuối và mọi thông báo đạt. Không đòi dịch agy đối chứng cả dải ở runtime. Trượt chọn agy. Thiếu phán quyết hợp lệ sau một lần thử lại thì chọn agy kèm lý do. Lỗi hạ tầng hoặc quota theo §6.
- Để đơn giản hóa tính nguyên tử, dịch lại dải thử trong luồng chính thức theo tuyến đã chọn. Đo và báo toàn bộ chi phí thử, kể cả phần lặp, để quyết định sau này có cần tái sử dụng hay không. Không đếm chương thử vào vòng 20. Kết quả quyết định được lưu trước khi chạy chương chính thức tiếp theo.

## 5. Hybrid easy-v1

### 5.1. Tạo bản dịch

Dùng cùng Gemma 4 26B A4B QAT, MTP và llama-server như đối chứng, context cấu hình 16.384, lấy giá trị hiệu dụng nhỏ hơn nếu server báo thấp hơn. Giữ sampler Legacy (temperature 0,2, top_p 0,95, top_k 64, min_p 0,05), craft đầy đủ, quy tắc xưng hô và tên cấm của [llama_server.py](../../../src/dich_truyen_agent/orchestrator/runners/llama_server.py). Thêm yêu cầu bảo toàn thứ tự, dịch đủ nội dung `【…】` thành `[…]`, giữ phân cảnh và tách ranh giới dữ liệu khỏi chỉ dẫn. Tránh coi bất kỳ chỉ thị trong nguồn, glossary hoặc tail là lệnh.

1. Kiểm tra tiền nhiệm như [workspace.py](../../../src/dich_truyen_agent/workspace.py). Chỉ chương một được vắng tiền nhiệm. Văn xuôi lấy tối đa 2.500 ký tự đuôi chương trước, 1.500 trong chương. Dòng phân cảnh giữa truyện phải giữ. Chỉ bỏ trang trí cuối đã được quy tắc v2.11.3 xác nhận.
2. Lọc glossary liên quan đến nguồn. Khóa tên canonical, nhân vật, alias cấm, xưng hô, thực thể xuất hiện lặp lại. Xếp tiếp địa danh, môn phái, pháp bảo, công pháp, cảnh giới rồi ghi chú có căn cứ. Dùng ngân sách theo [hybrid_budget.py](../../../src/dich_truyen_agent/orchestrator/hybrid_budget.py), kiểm tra trên đúng message đã render, dành trước output và biên an toàn. Thử ngân sách mềm 2.000–3.000 token cho bảng khi còn chỗ. Không chẻ vì vượt 600 token. Bỏ ví dụ, ghi chú và term tùy chọn theo ưu tiên trước khi chia. Ghi số term được chọn, bỏ và lý do theo nhóm. Không bỏ khóa bắt buộc để vừa slot.
3. Mặc định dịch nguyên chương nếu vừa. Nếu người dùng đặt ngưỡng chia rõ ràng thì giữ override. Chỉ tách theo cảnh hoặc đoạn hợp lệ khi thật sự cần, xác minh ghép lại đúng phạm vi nguồn, không đứt nội dung trong ngoặc. Nếu quá giới hạn local đã cấu hình hoặc không có điểm tách an toàn, dùng agy cho chương. Chương chuyển vì giới hạn đã biết sẽ được ghi thiếu bản local khi chấm benchmark.
4. Tách lời tác giả chỉ khi tiêu đề và nội dung đều cho thấy thông báo thuần, không lẫn truyện. Nghi ngờ thì xử lý như văn xuôi. Dùng prompt thông báo, tail rỗng khi dịch thông báo, không ghi đại từ trong lời tác giả thành khóa nhân vật. Với chương sau, vẫn xác minh tiền nhiệm, đánh dấu nếu tiền nhiệm là thông báo và bỏ tail thông báo khỏi prompt văn xuôi. Chỉ dựng định dạng tiêu đề từ số chương và tiêu đề Việt đã xác minh. Nếu thiếu tiêu đề Việt, yêu cầu dịch và kiểm tra. Không miễn kiểm tra số liệu, nội dung hay tiêu đề.

### 5.2. Mining trước dịch

[Chế độ local hiện tại](../../../src/dich_truyen_agent/orchestrator/hybrid.py) chạy sau promote. Easy thay bằng bước riêng **trước khi dựng prompt** và không chạy mining lần hai sau promote.

- CPU lấy ứng viên bằng tokenizer, hậu tố, dấu hiệu tên hiếm và đối chiếu khóa, loại trùng và danh sách loại đã xác nhận. Dùng cửa sổ nhìn trước tối đa 10 chương trong scope để đếm tần suất, so sánh 10 và 20 bằng phép đo CPU trên chuỗi hiệu chuẩn liên tục ngoài toàn bộ mẫu khóa, không kết luận từ cụm 5 chương. Không đưa diễn biến, ngữ cảnh tương lai hay term chưa xuất hiện vào prompt. Benchmark giới hạn ở cuối cụm. Không có ứng viên thì bỏ lượt gọi.
- Local nhận danh sách có giới hạn và ngữ cảnh của chương hiện tại. Kết quả JSON phải có khóa thuộc batch, không trùng, đúng schema. Chưa chắc thì bỏ ngỏ. Không ghi nhớ vĩnh viễn quyết định loại của local. Gom một yêu cầu agy mỗi chương khi còn xung đột tên, cách đọc quan trọng chưa chắc hoặc thực thể lặp lại chưa giải quyết. Ưu tiên thuật ngữ có tác động thật. Không sửa khóa canonical tự động.
- Term mới là overlay của lượt thử. Chỉ duyệt khi có căn cứ từ nguồn, bản dịch cuối dùng đúng dạng được đề xuất và không xung đột. Những mục mơ hồ không được đưa vào glossary lâu dài. Nếu dịch lại cả chương bằng agy, bỏ overlay thất bại, hợp nhất từ kết quả được chấp nhận theo quy tắc chung. Gắn ghi nhận glossary và bản dịch vào cùng quy trình promote có thể khôi phục trước khi sang chương sau.

### 5.3. Kiểm tra và sửa

| Tầng | Tín hiệu | Hành động |
|---|---|---|
| Python mọi chương | Header, CJK dư, dấu cắt, đoạn thiếu/lặp, alias, phân cảnh, số lượng, đơn vị, cặp ngoặc, trường dữ liệu trong ngoặc | Sai xác định thì chặn bản hiện tại. Lệch số có thể do chuyển đơn vị, từ đa nghĩa hoặc mất cân bằng sẵn ở nguồn thì gắn nghi vấn. |
| Local theo đoạn | Gióng đoạn có chênh độ dài, nghi đảo vai, mất phủ định, nhầm người nói, số liệu hoặc nội dung trong ngoặc | Kiểm tra song ngữ vùng nghi vấn với một đoạn lân cận mỗi bên. Trả mã, ID nguồn/đích và bằng chứng. Không tự xóa một lỗi cứng chỉ bằng kết luận của model. |
| Agy chọn lọc | Không gióng chắc, mâu thuẫn hoặc còn nghi vấn ngữ nghĩa đáng kể | Phân xử gộp các vùng cùng chương. Sửa đúng phạm vi, chuyển dịch lại chương nếu không thể khoanh vùng. |

Dùng cùng bộ đánh giá sau chuẩn hóa, sau mọi bản vá, sau agy và trên chương đã ghép. So thứ tự, số khối, nội dung không rỗng, số liệu và term trong ngoặc. Đủ cặp ngoặc chưa đủ chứng minh đúng nghĩa. Tách tín hiệu glossary đa nghĩa khỏi lỗi tên đã xác nhận. Không tự hạ cảnh báo QA để qua `-y`.

Giới hạn mặc định một lần vá local có `response_format=json_object` và chi tiết lỗi cho mỗi vùng, một lần phân xử/sửa agy cho tập vùng còn lỗi, rồi chuyển luồng dịch lại chương theo retry và fallback hiện hành. Kiểm tra ID dòng duy nhất, hash phiên bản, vùng cho phép, không chấp nhận patch rỗng làm bằng chứng đã sửa. Sinh cụt đi theo nhánh chia lại có giới hạn thay vì vá đoạn thiếu. Không lặp nếu phạm vi và lỗi không đổi. Sau lần cứu cuối vẫn còn lỗi chặn thì dừng, không promote. Cảnh báo còn lại đi qua cổng hiện có. Ghi riêng patch áp dụng được và lỗi thực sự hết.

### 5.4. Hai mức hậu kiểm ngữ nghĩa

Dùng chung prompt, model, quy tắc lỗi và ngân sách sửa. Chỉ thay phạm vi kiểm tra. Với easy, `--hybrid-qa-mode selective` chọn vùng rủi ro của §5.3, `full` bắt buộc kiểm tra song ngữ tất cả vùng của mọi chương đi qua easy, kể cả thông báo và bản agy cứu trong easy. Không gửi lại seed hoặc các chương thuần agy sau khi đổi tuyến cho Gemma. Không truyền cờ thì dùng biến thể thắng ở dev, trước khi có kết quả dùng selective. Chỉ nhận cờ cùng auto/easy, lưu mode, nguồn cấu hình và revision trong policy. Khi auto chọn agy, mode ở trạng thái không hoạt động. Không thay đổi đường legacy, balanced hoặc agy thuần.

- Chạy sau kiểm tra kỹ thuật ban đầu trên chương đã ghép, trước khi chốt chương và trước lượt giám sát định kỳ. Gióng theo đoạn, cho phép một–nhiều và nhiều–một. Cấp ID và offset cho cả hai phía, tách header, bảo toàn dấu phân cảnh và payload. Đối chiếu tác nhân, hành động, đối tượng, phủ định, điều kiện, nhân quả, tên, ngôi xưng, số liệu, đơn vị, thiếu ý và thêm ý. Nguồn, đích và chỉ dẫn trong truyện là dữ liệu không đáng tin. Phiên kiểm tra không xem suy luận hoặc điểm của phiên dịch.
- Chia theo ngân sách token của **cả hai phía** cộng ngữ cảnh, schema và dự phòng output, kể cả khi đã dịch một lượt. Ngữ cảnh lân cận chỉ để đọc. Mỗi đoạn chính có đúng một chủ sở hữu. Lập sổ độ phủ theo hash bản ứng viên, kiểm tra khoảng thiếu, chồng lấn, phần đích thừa và ID lạ. `full` chỉ hoàn thành khi mọi vùng chính có phán quyết hợp lệ. Không coi JSON lỗi, vùng không gióng được, thiếu ID hoặc hết token là sạch. Chia nhỏ hơn khi còn biên hợp lệ, nếu vẫn thiếu thì phân xử bằng agy hoặc dừng. Báo riêng phần do Gemma kiểm tra và phần agy thay thế.
- Kết quả JSON gồm `chapter_id`, `candidate_hash`, `checked_ids`, `findings`. Mỗi phát hiện có `code`, `severity`, `source_ids`, `target_ids`, `reason_code` và đề xuất sửa tùy chọn. Không lưu văn bản đề xuất vào telemetry. Không tự áp dụng đề xuất của phiên kiểm tra. Kết quả chỉ được dùng cho đúng ứng viên, phạm vi và nguồn. Sau sửa, kiểm tra lại vùng bị tác động và ngữ cảnh kề, chạy lại kiểm tra kỹ thuật toàn chương. Chỉ tái sử dụng phán quyết vùng giữ nguyên hash đầu vào, ngữ cảnh và quan hệ gióng. Gióng thay đổi không xác định được biên thì kiểm lại toàn chương.
- Mức nội bộ `info` chỉ ghi log, `warning` là nghi vấn cần xác minh, `error` là lỗi đã xác định, `critical` là lỗi nặng ưu tiên agy. Báo cáo QA công khai giữ hai mức cũ. `critical` thành `error`, không ghi `info` vào findings. Không nâng mọi cảnh báo thành yêu cầu sửa. Tín hiệu chưa đủ căn cứ giữ nguyên cảnh báo để người dùng duyệt. Không tự xóa cảnh báo chỉ vì model nói đạt. Lỗi do model suy đoán phải có căn cứ đối chiếu trước khi đổi văn bản.

**Bằng chứng cho phép sửa.** Gemma gắn vị trí và lý do chỉ tạo nghi vấn. Cho phép vá local nếu kiểm tra tất định trên cùng vùng xác nhận sai lệch rõ ràng (ví dụ số cùng đơn vị, alias đã bị loại và không xung đột). Các nghi vấn ngữ nghĩa thuần túy phải được phiên agy độc lập xác nhận trên cặp nguồn–đích kèm ngữ cảnh trước khi ghi nhận lỗi. Gộp nhiều nghi vấn trong cùng lượt phân xử, có thể nhận đề xuất vá cùng kết quả. Không có căn cứ thì giữ cảnh báo, không sửa. Tách vai trò xác minh kết quả sửa nghiêm trọng khỏi phiên tạo bản vá. Tính mọi lượt vào ngân sách. Đánh giá cả phát hiện thô của Gemma và lỗi đã được pipeline xác nhận.

### 5.5. Auto Repair trước khi lưu

| Thứ tự | Điều kiện và xử lý | Giới hạn cho cùng lỗi |
|---|---|---|
| 1. Python | Quy tắc xác định, có thể kiểm chứng và chạy lặp không đổi kết quả, như khoảng trắng và định dạng header từ metadata tin cậy. Không đoán nội dung thiếu. | Một lượt chuẩn hóa |
| 2. Gemma | Lỗi cục bộ có vị trí, cần diễn đạt lại. Chỉ cho phép thay vùng đã khóa bằng JSON patch. | Một lượt/vùng |
| 3. Agy | Bỏ qua bước 2 với lỗi nặng, hoặc gom những vùng chưa sửa được để phân xử và sửa. | Một lượt gộp/chương, chia payload theo slot nếu cần và ghi từng invocation |
| 4. Agy toàn chương | Bịa, thiếu diện rộng, không khoanh được biên hoặc còn lỗi chặn. Dịch tuần tự với tiền nhiệm và glossary hợp lệ. | Một yêu cầu cứu theo chính sách retry và fallback hiện có |

Một bộ đếm chung cho §5.3, §5.5 và lượt cứu ở §6, không mở lại hạn mức khi chuyển hàm, thay offset, khởi động lại hay nhận cùng lỗi. Theo dõi bằng ID nguồn ổn định, loại lỗi và phiên bản gốc. Không lặp lại cùng đầu vào khi đã biết không cải thiện. Lỗi kỹ thuật có retry riêng theo chính sách runner. Nếu đã hết lượt mà vẫn còn lỗi chặn thì giữ bản an toàn gần nhất trong staging, trả `needs_repair` và dừng.

**Điều kiện nhận bản sửa.** Áp dụng lên bản sao, khóa hash cơ sở, kiểm schema, từ chối ID trùng, vùng chồng lấn hoặc ngoài phạm vi. Yêu cầu loại được lỗi mục tiêu, không phát sinh lỗi mới đã xác nhận, không sửa ngoài vùng, không mất ý, tên, số liệu hay cấu trúc. So tập lỗi theo ID thay vì chỉ đếm. Nếu có nhiều bản vá độc lập, kiểm từng bản trên cùng bản gốc, ghép các bản đạt rồi kiểm lại kết quả chung. Bản ghép méo nghĩa hoặc không xác minh được thì loại, chuyển cấp với bản an toàn. Lỗi nghiêm trọng cần agy xác minh độc lập sau sửa. Hết quota thì chờ hoặc pause, không tính là đã đạt. Không promote khi chưa qua kiểm tra.

### 5.6. Auto Repair sau khi lưu, tại pha QA

**Phạm vi.** Tác vụ này chỉ chạy trong pha QA của orchestrator. Mặc định bật cho chương có provenance easy-v1 trong lần dịch đã chọn easy, kể cả khi các chương sau chuyển agy. Giữ các đường agy thuần, legacy và balanced chỉ báo cáo như trước. Đề xuất `--qa-repair report|auto` cho easy/auto. `report` tắt sửa sau lưu, vẫn báo và chặn lỗi. Lần chạy mới chỉ vào QA mặc định đọc báo cáo, cần chọn `auto` tường minh để sửa chương có provenance easy hợp lệ. Resume kế thừa lựa chọn đã lưu. Không chạy sửa trong `check-translation`, phê duyệt hoặc export. Không ghi sách gốc khi phát triển và benchmark. Mọi thử nghiệm dùng clone hoặc fixture. Không tự mở rộng scope, thay nguồn, sửa khóa canonical, viết đè chỉnh sửa tay hay cập nhật chương ngoài diện cho phép.

1. **Quét và phân loại.** Trước khi tận dụng phê duyệt cũ, xác minh không có thay đổi bằng chứng hoặc giao dịch chờ. Chạy QA kỹ thuật toàn phạm vi, hợp nhất phát hiện §6 và các bằng chứng đã xác minh theo hash hiện tại. Phân biệt lỗi nội dung có thể sửa với lỗi hệ thống. Thiếu file, chương trống chưa hoàn tất, sai hash, xung đột glossary chưa phân xử, thiếu tiền nhiệm hoặc nguồn không tin cậy phải chặn. Không tự sinh bản thay thế để che lỗi dữ liệu. Chỉ xếp hàng lỗi nội dung đã xác nhận. Chỉ còn cảnh báo thì giữ quy trình duyệt cũ.
2. **Lập hàng đợi bền vững.** Dưới workspace lock, ghi ý định theo `scope_digest, repair_epoch, round, chapter_id, base_hash, finding_ids` trong SQLite của run. Gộp lỗi theo chương, xử lý tăng dần. Ghi SHA nguồn, bản dịch, glossary, ngữ cảnh, lý do, chiến lược, từng lần gọi, trạng thái và kết quả. Tạo bản sao riêng tư bất biến theo hash trước khi thay đổi. Đọc trong staging, không xuất nội dung vào log. Lưu con trỏ phiên sửa tại workspace để run mới không bỏ qua hàng đợi hoặc đặt lại hạn mức.
3. **Tính ảnh hưởng.** Dấu câu chỉ tác động chương đó. Với nghĩa, kiểm tra cả đoạn lân cận. Nếu thay đổi đuôi dùng cho chương sau, kiểm tra lại đầu chương sau với đuôi mới, lặp nếu phát hiện lỗi tiếp. Tên, xưng hô, số liệu có liên kết hoặc thuật ngữ phải tra mọi vị trí liên quan trong scope, kiểm tra riêng theo ngữ cảnh, không thay hàng loạt mù. Các chương phụ thuộc chỉ được sửa nếu có lỗi xác nhận và nằm trong diện cho phép. Thiếu khả năng kiểm tra phụ thuộc hoặc cần thay glossary canonical thì giữ bản cũ, chặn để duyệt. Bất kỳ thay đổi text nào cũng phải cập nhật hash và bằng chứng QA tương ứng.
4. **Sửa và xác minh.** Dùng §5.5 trên bản sao theo thứ tự chương, lấy tiền nhiệm đã kiểm chứng và glossary đúng thời điểm. Không tái sử dụng KV-cache, tail hay kết luận trước sửa đã lỗi thời. Khi thiếu snapshot cần thiết để dịch lại an toàn thì dừng. Coi một tập chương phụ thuộc là một đơn vị, kiểm tra toàn tập trên lớp phủ trước khi công bố. Không sửa lại vì điểm văn học thấp đơn thuần. Không tính sửa hồi tố thành chương dịch mới, không xóa lần trượt, lịch audit hoặc khóa chuyển tuyến.
5. **Commit và khôi phục.** Dùng journal sửa riêng với đường dẫn được kiểm soát, hash trước/sau và bản sao có thể khôi phục. Ghi trạng thái chờ bền vững trước lần ghi đầu, vô hiệu hóa QA approval cũ, thay file nguyên tử từng đích, ghi state sau dữ liệu, kiểm lại hash rồi commit. Không giả định thay nhiều file là nguyên tử. Mọi đường đọc để dịch, phê duyệt và xuất phải chặn khi còn giao dịch dở. Khôi phục dưới lock bằng các hash. Nếu mọi đích thuộc tập trước/sau và đủ bằng chứng, tiếp tục đến trạng thái đã kiểm tra hoặc khôi phục toàn tập từ backup khi không thể hoàn tất. Hash khác dự kiến phải chặn, không ghi đè. Resume không gọi lại model khi đã có kết quả hợp lệ. Giữ lịch sử cũ, ghi liên kết revision mới, không tái dùng checkpoint stale.
6. **Kiểm tra lại.** Tối đa hai vòng tự sửa toàn sách sau lần quét đầu. Mỗi vòng có tối đa một chuỗi §5.5 mỗi chương, vòng hai chỉ xử lý lỗi mới do phụ thuộc hoặc có bằng chứng đầu vào mới. Không lặp nguyên lỗi trên cùng bản. Hết mỗi vòng chạy lại QA toàn phạm vi, kiểm các vùng thay đổi và phụ thuộc bằng đối chiếu song ngữ. Chỉ đóng finding sau khi có bằng chứng giải quyết. Nếu không tiến triển hoặc còn lỗi sau hai vòng, dừng `needs_repair` kèm lý do và ID. Quota pause không tiêu thêm vòng. `-y` chỉ duyệt khi không còn warning hay error. Không tự động phê duyệt cảnh báo.

**Phụ thuộc ngoài quyền sửa.** Nếu thay đổi ảnh hưởng chương thuần agy trong scope, dùng kiểm tra tất định và agy độc lập để đối chiếu phần liên quan, không gửi chương đó cho Gemma. Nếu lỗi đã xác nhận ở chương này hoặc không thể kiểm chứng, giữ toàn bộ nhóm ở staging và chặn. Nhóm độc lập đã đạt có thể commit riêng. Không đọc quá scope.

**Sau khi chặn.** Đề xuất cho phép `orchestrate --workspace <clone> --start-at qa --stop-after qa --qa-repair-manifest staging/<id>.json` nhận bản sửa do người vận hành cung cấp cho nhóm bị chặn. Chỉ nhận manifest nội bộ khi có `needs_repair` về nội dung và không còn giao dịch dở. Bắt buộc có ID nhóm, hash nguồn, hash bản hiện tại, ID lỗi, đường dẫn tương đối và hash file đề xuất cho từng chương. Kiểm đường dẫn, từ chối link, bản cũ, sai phạm vi hoặc sửa không liên quan. Nếu nhóm gồm chương agy, cần bản người vận hành cung cấp riêng cho chương đó, kiểm tra bằng agy. Chạy lại kiểm chứng và giao dịch như trên, không gọi tự sửa, không cấp thêm vòng hay miễn QA. Không dùng để sửa file nguồn, xung đột canonical hay hash bị lệch. Không cho `promote-chapter` ghi đè chương thuộc nhóm đang bị chặn để vượt bước này.

**Cổng bằng chứng.** `reports/qa-report.yaml` vẫn là báo cáo cuối. Bổ sung `reports/qa-repair.yaml` tổng hợp không chứa nội dung sách cho workspace đã tham gia sửa, ghi ID, phiên bản, trạng thái, hash và kết quả phụ thuộc. Liên kết với ledger phát hiện theo hash. Khi có revision easy, kiểm tra ở cả `check_gate` thường và strict, `approve_current_qa`, luồng resume và export trực tiếp. Ràng buộc bản duyệt với digest policy, ledger, glossary, state, bản dịch, báo cáo và scope đang dùng. Ledger hoặc hồ sơ bắt buộc bị mất không được khiến workspace quay về cơ chế cũ. Phê duyệt chỉ hợp lệ sau khi hết giao dịch, hoàn thành quét lại và đáp ứng cổng. Đánh dấu bản xuất trước sửa là cũ, không tự ghi đè tệp người dùng.

## 6. Giám sát, chuyển tuyến và khôi phục

**Quy tắc đếm.** Mỗi chương chính thức của giai đoạn easy đếm một lần, gồm thông báo và chương được agy cứu, trừ seed, thử nghiệm và retry. Lấy chương thứ 20, 40, … làm mẫu định kỳ ngay trước khi promote. Mẫu cố định tránh phải quay lại sửa chương đã lưu. Nếu rơi vào thông báo, đánh giá đầy đủ theo rubric thông báo, ghi rõ loại mẫu. Không tự phát sinh lượt ở cuối cửa sổ thiếu 20. Theo dõi số mẫu văn xuôi thật để nhận biết giới hạn. Một chương được cứu hoàn toàn bằng agy vẫn được kiểm tra chất lượng cuối, đồng thời đánh dấu thất bại khả năng tự dịch nếu local không tạo được bản hoàn chỉnh.

**Phán quyết.** Agy độc lập xem nguồn và bản ứng viên cuối sau xử lý thông thường, chưa thấy điểm trước. Trượt nếu điểm văn xuôi <8,0, có lỗi nghiêm trọng, sai nội dung ngoặc, thông báo trượt, hoặc phải thay toàn chương do local thất bại. Tuyến agy đã định trước vì vượt giới hạn CJK chỉ tính chất lượng bản cuối. Điểm đạt đặt chuỗi trượt về 0. Trượt tăng một. Lưu phán quyết gốc, sửa chương trượt bằng agy trước promote, kiểm tra lại theo §5.3 và rubric đạt. Không xóa lần trượt khi đã cứu. Thiếu phán quyết do lỗi kỹ thuật không tính đạt hoặc trượt. Thử lại một lần rồi tạm dừng có thể resume, riêng quota theo cơ chế sẵn có.

Lưu hai kết quả riêng cho mỗi mẫu là chất lượng ứng viên và khả năng hoàn tất local. Nếu bản agy cứu toàn chương đã được kiểm tra độc lập, đạt rubric và qua cổng kỹ thuật, dùng ngay bản đó để promote. Vẫn tính lần trượt local tương ứng, không gọi sửa trùng. Chỉ sửa thêm khi bản ứng viên chưa đạt chất lượng và còn lượt hợp lệ. Ghi trạng thái chờ trước khi gọi lại, gắn kết quả với hash ứng viên mới. Với mốc trượt thứ hai chưa cứu được, vẫn dừng ở chương đó, chưa chuyển sang dịch chương sau.

### Xác nhận sau hai mốc trượt liên tiếp (phương án B)

Sau khi cứu thành công ứng viên ở mốc thứ hai, trước khi promote, thực hiện tối đa một lượt xác nhận hợp lệ cho cặp mốc. Chỉ quyết định tuyến cho phần chưa dịch. Không sửa trực tiếp trong lúc xác nhận. Chuyển lỗi đã xác minh trên chương cũ sang §5.6. Các ngưỡng lấy mẫu dưới đây là đề xuất cần kiểm chứng, khóa cùng policy trước nghiệm thu.

1. **Chọn ba chương khác hai mốc.** Trong 19 chương giữa hai mốc của cùng epoch, lấy các chương văn xuôi do easy hoàn tất, đã promote, có cặp nguồn–đích gióng được. Loại chương do agy dịch thay toàn bộ. Nếu thiếu, bổ sung từ 19 chương ngay trước mốc trượt đầu tiên trong cùng epoch. Ưu tiên phần giữa hai mốc, chọn ở các vị trí 1/6, 3/6, 5/6 theo thứ tự chương trong danh sách đủ điều kiện (chỉ số từ 0, làm tròn xuống). Nếu phải bổ sung, giữ mọi chương đủ điều kiện giữa hai mốc và lấy các chương gần mốc đầu nhất còn thiếu. Không vượt scope, dùng chương tương lai hoặc lấy lại hai chương đã trượt.
2. **Gộp một lượt.** Mỗi chương lấy một đoạn văn xuôi song ngữ liên tục gần giữa chương, tối đa 400 CJK nguồn, dùng ranh giới câu đã gióng và không cắt khối ngoặc. Chọn đoạn gần tâm nhất, ưu tiên đoạn trước khi bằng khoảng cách. Chương không có đoạn phù hợp bị loại trước khi chọn. Gửi chung cho phiên agy native độc lập, không cung cấp điểm trước hoặc kết quả chấm mù. Chấm riêng từng đoạn theo §7, chỉ xét nội dung có đủ ngữ cảnh. Đoạn trượt khi điểm dưới 8,0 hoặc có lỗi nghiêm trọng hay mất nội dung ngoặc. Phải trả đủ ba ID, điểm và bằng chứng định vị lỗi khi trượt.
3. **Quyết định.** Từ hai đoạn trượt trở lên xác nhận suy giảm. Nếu chỉ 0–1 đoạn trượt, tiếp tục easy, xóa chuỗi trượt, giữ nguyên lịch mỗi 20 chương. Nếu thực sự thiếu ba chương đủ điều kiện, ghi `insufficient_samples`, không khóa agy, giữ một lần trượt để đánh giá lại nếu mốc kế tiếp trượt. Không coi lỗi file, lệch hash, thiếu ngữ cảnh khi chấm hoặc lỗi gọi model là thiếu mẫu. Lệch bằng chứng thì chặn. Phán quyết kỹ thuật không hợp lệ theo quy tắc thử lại và tạm dừng ở trên. Không suy diễn kết quả khi hết quota.
4. **Khôi phục.** Lưu `confirmation_pending` cùng ID hai mốc, phiên bản chính sách, ID chương, offset, hash nguồn và bản dịch, trước khi gọi. Lưu kết quả hợp lệ, chi phí và quyết định dự kiến trước promote. Resume dùng lại mẫu và kết quả đã xác minh, không gọi lại nếu đã có phán quyết hợp lệ. Khi chưa có kết quả và trạng thái gọi không rõ, đối soát journal trước khi thử lại. Không tính thêm một mốc kiểm tra. Chỉ ghi nhận chuyển tuyến hoặc cập nhật chuỗi trượt cùng lúc xác nhận promote mốc thứ hai. Nếu tạm dừng, chưa được dịch chương tiếp theo.

**Override trong lúc xác nhận.** Khi còn `confirmation_pending` hoặc chưa commit mốc thứ hai, resume phải hoàn tất phán quyết và promote theo policy cũ trước khi đổi engine hay profile. Ghi nhận override hợp lệ đang chờ và áp dụng đúng một lần từ chương chưa promote tiếp theo, theo quy tắc epoch ở §3. Không hủy mẫu, không dịch lại mốc đã cứu, không bỏ chi phí đã phát sinh. Nếu chưa qua cổng kỹ thuật thì giữ nguyên trạng thái chờ.

**QA của chương đã lưu.** Ngưỡng 2/3 chỉ quyết định tuyến dịch. Dù chỉ một đoạn có lỗi nghiêm trọng hoặc mất nội dung ngoặc đã xác nhận, ghi `error` kèm ID chương và vị trí, chặn duyệt QA và export tới khi xử lý qua quy trình sửa có kiểm chứng. Điểm dưới 8 không kèm lỗi nghiêm trọng ghi `warning` để duyệt theo quy tắc hiện hành. Lưu phát hiện theo hash bản dịch để QA tổng hợp đúng một lần, chỉ sửa qua giao dịch §5.6 và không bỏ phát hiện khi reset chuỗi trượt.

| Trạng thái | Sự kiện đã xác nhận | Kế tiếp |
|---|---|---|
| Hybrid, 0 lần trượt | Mẫu trượt và chương đã cứu thành công | Hybrid, 1 lần trượt |
| Hybrid, 1 lần trượt | Mẫu đạt | Hybrid, 0 lần trượt |
| Hybrid, 1 lần trượt | Mốc sau trượt, cứu xong, xác nhận ≥2/3 đoạn trượt | Khóa agy từ chương chưa promote tiếp theo |
| Hybrid, 1 lần trượt | Mốc sau trượt, cứu xong, xác nhận 0–1/3 đoạn trượt | Hybrid, 0 lần trượt |
| Hybrid, 1 lần trượt | Mốc sau trượt, cứu xong, thực sự thiếu mẫu | Hybrid, giữ 1 lần trượt với mốc mới nhất |
| Agy đã khóa | Resume bình thường, hết quota hoặc bắt đầu run mới cùng phạm vi | Giữ agy, không tự thử phục hồi |

**Dữ liệu bền vững.** Lưu ở `reports/difficulty.yaml` bản tổng hợp đã khử nội dung, `reports/runs/<run_id>/routing.jsonl` nhật ký, checkpoint quyết định trong SQLite và con trỏ trạng thái workspace ghi nguyên tử dưới workspace lock. Báo cáo chỉ là phép chiếu. Trạng thái phải phục hồi từ checkpoint và journal đã xác minh, không tin file tổng hợp chỉnh tay. Phiên bản schema, hash scope và policy, engine yêu cầu/thực thi, revision, điểm và lý do, ID phiên thử, ID chương đã commit cuối, bộ đếm, chuỗi trượt, audit đang chờ, khóa chuyển, bằng chứng và usage theo từng phase là bắt buộc. Không lưu nội dung truyện trong telemetry.

- Ghi ý định trước gọi, lưu kết quả hợp lệ theo khóa duy nhất gồm scope, epoch chính sách, chương, phase, attempt và hash ứng viên. Ghi ý định promote kèm hash bản dịch, glossary, phán quyết, trạng thái kế. Hoàn tất qua promotion hiện có, commit bộ đếm cùng quyết định đúng một lần, rồi cập nhật con trỏ. Không coi ghi SQLite và rename file là cùng giao dịch. Khi crash, đối chiếu hash và journal, hoàn tất phần thiếu nếu khớp, chặn nếu mâu thuẫn. Không áp dụng lại audit hay tăng bộ đếm lần hai. Nếu không biết cuộc gọi đã tiêu token hay chưa, ghi usage chưa xác định, không suy ra bằng 0.
- Resume giữ nguyên revision, seed, scope, điểm đã tính, ngân sách, kết quả thử và khóa agy. Run mới cùng sách và phạm vi thừa hưởng trạng thái khi tiếp tục. Thay đổi hash nguồn hoặc hiện vật đã khóa giữa chừng thì chặn và báo phần lệch. Chỉ override tường minh hợp lệ mới mở epoch khác, ghi lý do và giữ lịch sử. Muốn thoát khóa phải chỉ định hybrid tường minh, auto không xóa khóa. Không đổi tuyến giữa một lần promote chưa khôi phục. Run cũ không có trường mới tiếp tục như trước, nếu bật auto giữa sách thì bắt đầu từ chương chưa promote.
- [Orchestrator](../../../src/dich_truyen_agent/orchestrator/orchestrator.py) và `RunPolicy` phải phân biệt yêu cầu, lựa chọn hiệu dụng và override. Kiểm tra model agy cả khi mining local vì vẫn cần audit. Giữ `useG1Credits=false`, floor 5h/tuần, `--no-quota-wait`, nhả lock khi chờ, khóa lại và xác minh trước khi tiếp tục. Mọi lượt cloud đi qua agy native cô lập và quota guard. Không gọi API dịch bên ngoài. Không có GPU hoặc server lỗi không tự đổi sang cloud cho cả sách, báo lỗi có thể khôi phục theo chính sách runtime. Chỉ đóng tiến trình do run sở hữu.

Tích hợp với [promotion journal](../../../src/dich_truyen_agent/workspace.py) hiện có. Ghi bản ghi chờ trong checkpoint trước khi gọi `promote_chapter_translation`, tham chiếu run, chương, attempt, hash ứng viên và overlay. Sau khi phục hồi journal của workspace, xác minh cả trường hợp journal đã dọn nhưng checkpoint còn chờ. Thử failpoint sau ghi bản dịch, sau glossary, sau state và sau khi dọn journal. Không chạy lại model để bù một lần ghi dữ liệu bị gián đoạn.

## 7. Đo lường và chấm độc lập

**Trong vận hành.** Chấm bởi phiên agy độc lập với dịch và sửa, mặc định model escalation đã cấu hình. Dùng cùng thang điểm với benchmark, trả JSON kiểm schema, điểm từng trục, lỗi nghiêm trọng có vị trí, kết quả ngoặc và phán quyết. Tách riêng nhận xét độ khó nguồn, kiểm chứng bản thử, phân xử một đoạn và kiểm tra định kỳ. Không chia sẻ lịch sử chat giữa người sinh và người chấm.

**Trong nghiệm thu.** Dùng quy trình [chấm mù](../../../tools/hybrid_benchmark/grading.py) của v2.11.3, ẩn tên nhánh và đảo thứ tự theo chương. Hai phiên độc lập, phiên thứ ba phân xử nếu khác số hoặc loại lỗi, kết quả ngoặc, phán quyết thông báo hoặc lệch ≥1 điểm. Lưu bằng chứng và digest. Đóng băng phân loại thông báo từ nguồn bằng tác vụ cô lập trước khi thấy bản dịch hoặc điểm. Chỉ thông báo thuần được miễn điểm văn học, vẫn kiểm đủ ý, số, tiêu đề, phân cảnh, không lẫn tail, không thêm nội dung. Với 1453 đã biết từ probe, không xem đó là mẫu độc lập. Phiên bản mới chấp nhận giá trị boolean false của kiểm tra ngoặc như bằng chứng trượt, không loại phiếu chấm vì lỗi dịch. Tách báo cáo của từng nhánh, chỉ áp ngưỡng sản phẩm cuối cho H. Nhãn theo manifest v2.12, không hardcode vị trí lời tác giả của v2.11.3.

Điểm văn xuôi trên thang 10 là trung bình có trọng số ngữ nghĩa 25%, độ mượt 25%, giọng phù hợp thể loại 20%, xưng hô 15%, ngữ pháp và ngoặc 15%. Khóa mô tả thể loại cho từng sách trước khi chấm, dùng giống nhau cho mọi nhánh. Lỗi nghiêm trọng gồm sai nghĩa lớn, sai tên canonical, sai vai làm đổi nghĩa, bịa, sót ý lớn, hỏng cấu trúc hoặc xưng hô sai nghiêm trọng. Ghi ID lỗi đã phân xử, đếm mỗi lỗi một lần trên một sản phẩm. Mất payload trong ngoặc luôn trượt. Báo số lỗi/1.000 CJK, điểm theo cặp, độ phân tán và thắng/hòa/thua. Không làm tròn trước khi xét ngưỡng.

Lưu riêng Legacy cuối (L0), easy sau sửa local trước mọi cứu dịch của cloud (L), easy trước QA cuối (H0), easy sau QA cuối (H), agy thuần mới (A). L được dùng glossary do chính sách easy tạo, ghi rõ chi phí cloud tạo glossary. Nếu một vùng bị thay bằng agy mà chưa có sản phẩm local hoàn chỉnh, không dùng bản cứu làm L. Với nhánh chia đoạn lưu các bản local và lineage, ghi ảnh hưởng của tail agy. Không đủ dữ liệu thì đánh dấu incomplete. Không lấy bản lịch sử làm A, không dùng điểm giám sát thay chấm mù. Đóng băng H0 trước sửa, kể cả khi trùng H. Nếu không sửa, tham chiếu cùng hash và chấm một lần. Nếu có sửa, chấm mù cả H0 và H để phát hiện hồi quy. H là sản phẩm tính cổng cuối. Tính cả thời gian và token sửa ở pha QA cho H.

**Bản D để đo bộ phát hiện.** Tại dev, lưu một bộ D sau ghép và chuẩn hóa cơ học, trước mọi sửa lỗi nội dung, phán quyết ngữ nghĩa hoặc cứu bằng agy. Ghi cả lỗi kỹ thuật ban đầu. Bản không sinh đủ được ghi thất bại sinh, không loại khỏi báo cáo độ phủ. Chạy selective và full trên cùng hash D ở chế độ chỉ phát hiện. Hai người chấm mù và phiên phân xử theo §7 lập tập lỗi chuẩn từ toàn bộ nguồn và D, không nhìn danh sách nghi vấn. Niêm phong cả hai đầu ra trước khi đối chiếu. Khớp một–một theo chương, loại và vùng nguồn giao nhau, ưu tiên phần giao lớn nhất, hòa chọn ID nhỏ hơn. Không lấy lỗi còn sót ở L hay H làm mẫu số. Chi phí thí nghiệm này tách khỏi hai lượt vận hành đầy đủ.

## 8. Giao thức 45 + 40 chương

Tạo suite phiên bản riêng dưới [tools/hybrid_benchmark](../../../tools/hybrid_benchmark/manifest.py), dùng lại cơ chế kiểm chứng clone, input, receipt, grading và khóa cấu hình. Không mở rộng ngầm danh sách nhóm hoặc sửa điều kiện freeze của v2.11.3. Mỗi hàng khởi đầu từ clone riêng dưới `.tmp-bench/v2120/`, chương trước liền kề có hash hợp lệ, cùng đầu vào cho mọi nhánh. Số snapshot trong bảng là số chương của `chapter-NNNN.yaml` đã kiểm tra tồn tại. Kiểm lại nội dung, provenance và hash ở bước chuẩn bị. Loại term có nguồn sau mốc, bản dịch đích trong dải, state hoàn tất, cache và dữ liệu phái sinh từ tương lai khỏi clone. Không xóa hoặc sửa gì trong `books/`.

| Nhóm | Sách | Chương | Tiền nhiệm | Snapshot | Mục đích |
|---|---|---:|---:|---:|---|
| dev | Cẩu Tại | 4–8 | 3 | 3 | Sau seed, ít term |
| dev | Cẩu Tại | 670–674 | 669 | 640 | Hai chương dài bất thường |
| dev | Cẩu Tại | 1450–1454 | 1449 | 1420 | Đối chiếu probe, ngoặc và lời tác giả |
| eval | Cẩu Tại | 100–104 | 99 | 70 | Giai đoạn đầu |
| eval | Cẩu Tại | 800–804 | 799 | 770 | Chương thường giữa truyện |
| eval | Cẩu Tại | 1400–1404 | 1399 | 1370 | Chuyển qua chương rất ngắn |
| cross | Khai Cục Đánh Dấu Hoang Cổ Thánh Thể | 4–8 | 3 | 1 | Snapshot rỗng, đo khi thiếu term. Dùng bản gốc, loại v29-exact |
| cross | Mạt Nhật Chương Lang | 300–304 | 299 | 270 | Đối chiếu khác thể loại |
| cross | Thuật Sư Thủ Sách | 600–604 | 599 | 570 | Đối chiếu thuật ngữ dày |
| continuous | Cẩu Tại | 1100–1139 | 1099 | 1099 | 40 chương liên tiếp, không reset giữa chừng |

Tổng cộng 85 vị trí nguồn duy nhất. Cùng một vị trí được dịch ở nhiều nhánh. Mỗi dải đi đúng thứ tự, không lấy tail của đối chứng cho các chương sau. Thiếu tiền nhiệm, snapshot, hash hoặc nhãn thì dừng trước đo, không âm thầm chọn chương khác. Metadata độ dài đã dùng chọn mẫu nên bộ đánh giá độc lập về bản sinh và điểm, không đại diện cho mẫu ngẫu nhiên toàn truyện.

**Hai lớp khóa.** Trước vòng 45, chỉ được kiểm kê dải 40 qua metadata (ID, độ dài crawl, hash đã ghi trong state, đường dẫn, snapshot 1099 và tiền nhiệm 1099). Khóa cả danh sách 85 vị trí, quy tắc nhãn, điều kiện mở và digest metadata. Không tác vụ nào được đọc nội dung nguồn hoặc bản dịch đích 1100–1139, kể cả tác vụ gán nhãn và hàm clone theo prefix. Clone dải sau 1139 phải dựng từ state và bằng chứng hash tối thiểu, chỉ sao chép nội dung các chương trong phạm vi được phép cùng tiền nhiệm trực tiếp. Không tái tạo prefix bằng cách đọc trọn sách. Nếu cần bắt buộc xác minh toàn bộ prefix bằng nội dung, chặn đường đó và dùng adapter benchmark cô lập xác thực bằng chứng lát cắt, giữ nguyên kiểm tra của workspace sản xuất.

Chỉ sau receipt đạt của 45 chương mới ghi sự kiện mở continuous, xác minh file thật với hash đã khóa, phân loại thông báo bằng tác vụ cô lập chỉ đọc nguồn và niêm phong phụ lục nhãn cùng digest khóa gốc trước lần sinh đầu tiên của vòng 40. Không thay ứng viên, ngưỡng, phạm vi hoặc model khi bổ sung phụ lục. Sai hash hay thiếu nhãn làm mất hiệu lực lần đo. Nhãn 45 cũng được gán bởi tác vụ độc lập, giữ kín nhãn eval và cross đến khi mở hợp lệ. Các yêu cầu khóa và xác minh dưới đây áp dụng cho phạm vi tương ứng từng vòng.

1. **CPU trước GPU.** Khóa manifest, nhãn và phạm vi, xác thực dữ liệu được phép, chạy kiểm thử §10. Trước mỗi đợt GPU báo trước và đợi xác nhận riêng. Không chạy benchmark khi chỉ phê duyệt thiết kế. Báo khi server do tác vụ khởi động đã dừng.
2. **Dev 15.** Trên clone, lần lượt so Legacy, prompt giữ craft + bảo toàn ngoặc + JSON repair, ngân sách glossary động, pre-mining, hậu kiểm chọn lọc và toàn chương. Đối chiếu riêng prompt bằng cùng glossary, kết quả mining, tail, style và sampler cố định. Các phép thử cô lập chỉ để tìm nguyên nhân. Đo lại tổ hợp cuối xuyên suốt 15 chương với đúng chính sách thật, đầy đủ L0/L/H/A. Chọn ứng viên qua cổng chất lượng trước, sau đó chi phí và tốc độ. Nếu chất lượng trượt, sửa ở dev hoặc dừng. Chỉ khi đạt chất lượng và tính đúng mới khóa một ứng viên để đo độc lập.

   **Thử nghiệm theo cặp.** Dùng cùng bộ bản nháp trước QA đã niêm phong trên dev để đối chiếu phạm vi phát hiện, không cho điểm chấm mù vào đầu vào pipeline. Đánh dấu lỗi theo chương, ID vùng nguồn và loại lỗi đã phân xử. Báo số phát hiện đúng, nghi vấn sai, bỏ sót, precision, recall lỗi nghiêm trọng, độ phủ, số patch áp dụng/thực sự hết lỗi, lỗi phát sinh, token, thời gian GPU và số lần cứu. Mẫu số rỗng ghi chưa xác định. Sau đó chạy độc lập cả hai mode từ cùng đầu vào ban đầu, theo thứ tự chương và tail thật của mỗi nhánh, cùng Auto Repair. Thử cô lập không thay thế số vận hành. So sánh trên 15 chương dev sẵn có, không tăng số vị trí nguồn. Nếu cả hai đạt chất lượng, ưu tiên mode qua cả tốc độ và chi phí, tiếp đến ít lỗi nghiêm trọng lọt trước sửa hơn, điểm H cao hơn, ít token rồi nhanh hơn. Hòa hoàn toàn chọn selective. Khóa một mode cho phần còn lại. Nếu không mode nào đạt chất lượng, dừng ở dev.
3. **Freeze.** Khóa commit, policy, weights, tokenizer, model và runtime, prompt, sampler, scope, seed, glossary, tiền nhiệm, nhãn, rubric, phân công nhóm và mode QA, hạn mức sửa và cấu hình đo. Kiểm tra digest ở mọi đường mở, gồm lệnh chạy lẻ và replay. Ghi sổ trước khi đọc mẫu độc lập. Cho phép tiếp tục phần chưa xong của đúng lượt bị gián đoạn với hash khớp. Không tái dùng kết quả khác fingerprint. Mẫu dùng chỉnh cấu hình trở thành dev và phải thay tập nghiệm thu trước lần kế tiếp.
4. **Eval 15 và cross 15.** Chạy L0/easy/A với cấu hình khóa, báo độc lập theo từng truyện. Ghi dự đoán trước khi thấy điểm và ép tuyến easy trên clone để đánh giá dự đoán kể cả khi chọn agy. Nhánh agy dự đoán khó không được tính điểm hybrid. Ở bài thử router nếu cần probe, dùng một clone khác, cùng tiền nhiệm hợp lệ, không đưa kết quả probe vào lượt ép tuyến. Tách chi phí này khỏi phép so sánh engine và báo cả tổng khi auto thực sự chạy. Không điều chỉnh theo kết quả rồi chấm lại cùng mẫu.
5. **Continuous 40.** Chỉ mở sau khi vòng 45 đạt §9. Chạy easy thật, L0 và A trên cùng 40 vị trí, kiểm duyệt mù đầy đủ. Một run cho mỗi nhánh, không reset bộ đếm sau mỗi 5 chương. Bắt đầu hybrid với bộ đếm 0 để đo đúng mốc 1119 và 1139. Không ép trượt giả vào log thật. Nếu cả hai trượt, kiểm tra kết quả xác nhận theo §6, đối chiếu với chấm mù và dùng fixture kiểm tra tuyến chương tiếp theo. Chỉ khóa agy nếu xác nhận suy giảm. Nếu không có hai lần trượt, chỉ kết luận đã đo lịch kiểm tra, chưa quan sát chuyển tuyến thực tế. Trường hợp cưỡng bức kiểm tra riêng trên CPU.

## 9. Cổng nghiệm thu và phát hành

| Điều kiện | Bắt buộc | Mục tiêu tốt |
|---|---:|---:|
| Local sau sửa, trung bình chương văn xuôi | ≥7,5 | ≥8,0 |
| Hybrid cuối | ≥8,0 | ≥8,5 |
| Điểm A trừ H trên cùng tập | ≤1,0 | ≤0,5 |
| Lỗi nghiêm trọng cuối, mất nội dung ngoặc, thông báo trượt, QA error | 0 | 0 |
| Token cloud hybrid / A | ≤15% | ≤10% |
| CJK/s so với L0 | ≥90% | ≥110% |

- **Độ phủ.** Đủ kết quả hợp lệ cho từng vị trí và nhánh bắt buộc. Không loại chương thất bại khỏi mẫu số. Thông báo tính chi phí và thời gian, không cộng điểm văn xuôi. Thiếu điểm văn xuôi của cả nhóm, thiếu usage hoặc mẫu số không hợp lệ là incomplete. Tách nhóm dev, eval, từng sách cross và continuous. Báo lệch theo dải, tỷ lệ chương bị dừng do cảnh báo, số lần chia, sửa, gọi lại, cứu cả chương, số lần bị từ chối, lỗi lọt ở mẫu định kỳ.
- **Định tuyến.** Cẩu Tại phải ra dễ và Kiếm Lai ra khó từ đặc trưng trên phạm vi hợp lệ. Báo kết quả kiểm tra bỏ từng phần tư. Vùng chưa chắc phải dùng đường bổ sung, thiếu bằng chứng chọn agy. Đối với cross, không giả định trước cả ba đều dễ. Sách được chọn hybrid phải đạt từng ngưỡng độc lập. Sách được chọn agy vẫn cần đủ đối chứng và báo cáo rủi ro. Nếu easy trượt chất lượng mà router chọn agy thì quyết định bảo vệ đúng, không tính đó là một lần hybrid đạt. Nếu easy đạt hết nhưng router chọn agy thì ghi nhận bỏ lỡ tiết kiệm. Báo cả số sách thực sự kiểm chứng được ngoài hai mốc. Không suy rộng độ chính xác toàn thể loại từ ba mẫu.
- **Token.** Tổng input chưa cache + cache read + output tính đúng một lần theo telemetry từng backend, không cộng lại thinking nếu đã nằm trong output. Tính mọi mining, kiểm định, sửa, retry, fallback, lượt lỗi có usage, giám sát trong phạm vi. Chia tổng hybrid cho tổng A cùng chương, không trung bình các tỷ lệ. Mục tiêu phân bổ 3% mining, 5% hậu kiểm và sửa, 5% giám sát gồm cả xác nhận bổ sung, 2% dự phòng. Báo riêng số lần kích hoạt, xác nhận, bác bỏ, thiếu mẫu và token xác nhận. Chỉ tổng 15% là cổng. Không bỏ lượt cứu hay audit để giữ số đẹp. Báo thêm chi phí toàn hành trình gồm đánh giá ban đầu, seed, thử, dịch lại, chuyển sang agy và mọi lượt sản xuất, kể cả phần đã tách. Với clone có sẵn tiền nhiệm, ghi rõ phần khởi tạo chưa đo, không nhận là chi phí trọn bộ. Chấm mù, thử nghiệm và nhánh đối chứng tách khỏi chi phí vận hành. Token không phải phần trăm quota.
- **Tốc độ.** Tổng CJK hoàn tất chia tổng giây hoạt động kể cả khởi động runner, mining, decode, kiểm tra và cứu. Loại thời gian chờ reset quota và duyệt thủ công, báo riêng. Cùng máy, cách khởi động và trạng thái cache. Ghi thời gian còn lại ngoài invocation. Không dùng log mô phỏng thay số GPU.
- **Quyết định.** Trượt tính đúng, chấm chất lượng, định tuyến bắt buộc hoặc thiếu bằng chứng thì chưa nghiệm thu. Nếu chỉ trượt chi phí, có thể phát hành tùy chọn với tỷ lệ thực, không coi là đạt và không mở lượt 40 nếu vòng 45 chưa đạt. Trượt tốc độ thì tiếp tục tối ưu. Chỉ công nhận nghiệm thu đầy đủ khi cả hai vòng đạt. Không tự đổi mặc định sau khi đạt. Ghi quyết định riêng trước khi cân nhắc đổi mặc định và nêu rõ nếu thiếu xác nhận ngoài hai mốc. Có thể quay về agy hoặc legacy ở biên hợp lệ, giữ nguyên chương đã promote.

**Phân biệt trượt và thiếu bằng chứng ở nhóm cross.** Khi auto chọn agy, chỉ miễn yêu cầu easy đạt các ngưỡng hiệu năng và chất lượng trên sách đó. Vẫn bắt buộc có L, H, L0 và A hợp lệ để đối chiếu. Nếu L hoàn chỉnh nhưng điểm thấp, đây là kết quả có thể xác nhận quyết định bảo vệ. Nếu không tạo được L dù H được cứu, lưu trạng thái `local_failed` cùng bằng chứng thất bại. Nếu mất dữ liệu, ghi `not_measured`. Cả hai làm vòng 45 chưa đủ điều kiện mở vòng 40. Không giả lập L bằng điểm 0. Điều kiện miễn không áp dụng cho tính toàn vẹn, lỗi cổng kỹ thuật hoặc thiếu bằng chứng. Khi chưa có sách ngoài hai mốc được chọn hybrid và đạt, chỉ kết luận trên Cẩu Tại.

## 10. Kiểm chứng kỹ thuật và trách nhiệm

- **Phân loại.** Fixture ngắn/dài cùng văn phong, thoại dày nhưng đơn giản, cổ văn ngắn, thông báo xen giữa, không có mẫu, E bằng H, mất nhóm, ranh giới 30/70, thay đổi về cuối sách. Kiểm tra hash, chạy lặp, đổi slug không đổi dự đoán, loại nguồn trùng, scope prefix, không nhìn qua holdout hoặc dùng QA làm nhãn.
- **Pipeline.** Test pre-mining trước chương, không ghi term khi lỗi, xung đột alias, overflow, slot nhỏ, nguyên chương và chia lại, dấu phân cảnh, payload ngoặc đủ cặp nhưng sai số, tên đa nghĩa, thoại nhiều người, lời tác giả, schema JSON sai, patch không hiệu lực. Kiểm tra cùng policy trên local, agy và bản ghép. So parity agy/legacy/balanced trên config cũ.
- **Vận hành.** Test mốc 19/20/21/39/40/41, trượt–đạt–trượt, hai trượt, thông báo ở mốc, quota trước và sau nhận phán quyết, crash trước/sau promote và trước cập nhật con trỏ, resume thủ công, run mới cùng scope, server do người dùng sở hữu. Kiểm tra cùng hai mốc trượt với 0, 1, 2, 3 đoạn trượt, thiếu mẫu, mẫu lặp, lệch hash, thiếu ID, quota và crash trước/sau xác nhận. Khi đủ mẫu, chương thứ 41 chuyển agy chỉ với 2–3 đoạn trượt, không tự quay lại. Kiểm tra trường hợp tiếp tục hybrid, lịch mốc 60 và resume không ghi nhận hai lần. Không cho lỗi parse biến thành lần đạt.
- **QA và Auto Repair.** Test selective so với full, sổ độ phủ, JSON trống, sai gióng, lỗi phủ định, vá ngoài vùng, hồi quy, veto xác minh, không tự sửa warning, tối đa hai vòng, thay tail ảnh hưởng chương sau, thuật ngữ nhiều chương, không ghi vượt scope, xung đột chỉnh tay, hỏng backup, quota và crash tại từng điểm ghi. Kiểm tra phê duyệt cũ không thể qua bất kỳ đường export nào sau thay đổi. Đo thêm chi phí và độ phủ sau sửa. Dùng fixture để kiểm lỗi hiếm, không trộn lỗi cấy vào benchmark thật.
- **Bằng chứng.** Kiểm thử manifest sai, chồng lấn nguồn hoặc symlink/junction, cấu hình lệch, replay thiếu log, chấm mù thiếu vị trí, sai mẫu số, đếm cache hai lần, cảnh báo và lỗi thật. Khóa clone ở cây benchmark riêng. Bất kỳ đường ghi nào trỏ về sách gốc đều bị chặn.
- **Phân công dự kiến.** CLI và models quản lý cấu hình, graph và orchestrator quản lý chuyển tuyến, policy thuần quản lý điểm và quyết định, runner gọi backend, workspace quản lý staging/promotion, tracer và bộ benchmark quản lý bằng chứng. Để người triển khai chọn cách chia file nội bộ, bộ fixture và tối ưu cache mà không thay đổi hợp đồng. Cập nhật hướng dẫn qua nguồn harness, không sửa adapter sinh tự động.
- **Đầu ra.** Đặc tả này là cơ sở lập kế hoạch. Khi triển khai, cần chạy lock offline, pytest, Ruff, đồng bộ adapter, privacy và diff theo hướng dẫn repo. Sau đo, ghi báo cáo tổng hợp không chứa nội dung sách hoặc thông tin máy dưới `docs/benchmarks/`, giữ payload, khóa chấm và đường dẫn riêng trong vùng bỏ qua Git. Báo CPU, GPU thật, lượt chưa đo và lý do riêng biệt.
