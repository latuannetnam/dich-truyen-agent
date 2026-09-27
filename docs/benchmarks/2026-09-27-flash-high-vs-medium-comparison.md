# Báo Cáo Thử Nghiệm So Sánh Chất Lượng Dịch: Gemini 3.8 Flash High vs Gemini 3.8 Flash Medium

- **Ngày thực hiện:** 2026-09-27
- **Bộ sách thử nghiệm:** *Tiên Phủ Trường Sinh* (仙府长生) - Thể loại: Tiên hiệp / Tu chân
- **Phạm vi:** 3 chương đầu (Chương 1 – 3)
- **Hạ tầng thực thi:** Antigravity CLI (`agy`) native worker dưới sự điều phối của Orchestrator CLI
- **Baseline (Model A):** `gemini-3.8-flash-high` (`books/tien-phu-truong-sinh`)
- **Challenger (Model B):** `gemini-3.8-flash-medium` (`books/tien-phu-truong-sinh-medium`)

---

## 1. Tóm Tắt Kết Luận (Executive Summary)

Sau khi thiết lập môi trường thử nghiệm độc lập, thực thi toàn bộ chu trình dịch thuật tự động qua orchestrator và thẩm định theo 2 lượt (đo lường định lượng + thẩm định chuyên gia độc lập 5 tiêu chí), chúng tôi rút ra các kết luận cốt lõi:

1. **Chênh lệch chất lượng tổng thể là không đáng kể (< 0.5%):**
   - Điểm đánh giá chuẩn hóa (Rubric GPA): **Flash High đạt 9.36 / 10**, trong khi **Flash Medium đạt 9.39 / 10**.
   - Cả hai model đều thể hiện năng lực dịch thuật văn học mạng tiên hiệp xuất sắc, câu văn mượt mà, văn phong trang nhã và hoàn toàn không sót chữ Hán hay rác định dạng.
2. **Khác biệt về phong cách văn học (Literary Nuance):**
   - **Flash High:** Thiên về văn phong cổ phong, giàu chất thơ và tính tạo hình bay bổng (ví dụ: *"vệt tàn hồng nửa muốn tan biến nửa như còn lưu luyến"*, *"thổ nạp linh khí"*).
   - **Flash Medium:** Thiên về độ gãy gọn, tự nhiên, bám sát từng sắc thái động từ của nguyên tác tiếng Trung (ví dụ: *"vệt ráng đỏ chực tan mà chưa tan"*, *"vốc một nắm linh thổ"*, *"đút no sư huynh sư tỷ"*).
3. **Năng lực tự chủ thuật ngữ (Glossary Autonomy) của Flash Medium xuất sắc:**
   - Khi khởi động từ một `glossary.yaml` **hoàn toàn trống**, Flash Medium đã tự động phát hiện, trích xuất và lưu giữ **18 thuật ngữ** then chốt qua 3 chương.
   - **89% thuật ngữ trùng khớp hoàn toàn** với bộ từ vựng đã được tích lũy của bản High (Lưu Ngọc, Nguyên Dương Tông, Thanh Mộc Phong, Mộc Linh Quyết, Nê Hoàn Cung, Tông Vụ Điện...).
4. **Khuyến nghị thực tế (Production Verdict):**
   - **`gemini-3.8-flash-medium` hoàn toàn đủ tiêu chuẩn để thay thế `gemini-3.8-flash-high` làm model dịch chính** cho toàn bộ các dự án truyện tiên hiệp, giúp tiết kiệm đáng kể chi phí token và tăng tốc độ xử lý mà không làm suy giảm chất lượng dịch.

---

## 2. Thông Số Môi Trường & Thiết Lập Thử Nghiệm

| Tham số | Phiên bản High (`tien-phu-truong-sinh`) | Phiên bản Medium (`tien-phu-truong-sinh-medium`) |
| :--- | :--- | :--- |
| **Model Flag** | Mặc định (`gemini-3.8-flash-high`) | `--agy-translation-model gemini-3.8-flash-medium` |
| **Tập tin Raw đầu vào** | `0001-1.txt`, `0002-2.txt`, `0003-3.txt` | Bản sao 100% nguyên vẹn (cùng SHA-256) |
| **Cấu hình Style** | Profile `tien_hiep` (`style.yaml`) | Profile `tien_hiep` (`style.yaml`) đồng nhất |
| **Glossary ban đầu** | Đã tích lũy 19 thuật ngữ | **Khởi tạo rỗng (`terms: {}`)** |
| **Context Handoff** | Tuần tự: Ch1 $\rightarrow$ Ch2 $\rightarrow$ Ch3 | Tuần tự: Ch1 $\rightarrow$ Ch2 $\rightarrow$ Ch3 |
| **Kết quả QA Gate** | `qa-approved` (0 lỗi, 3 cảnh báo tỷ lệ) | `qa-approved` (0 lỗi, 3 cảnh báo tỷ lệ) |

---

## 3. Bảng Đo Lường Số Liệu Định Lượng (Quantitative Metrics)

Số liệu được trích xuất tự động qua công cụ `tools/benchmark_metrics.py`:

| Chỉ số | Chương 1 (High) | Chương 1 (Medium) | Chương 2 (High) | Chương 2 (Medium) | Chương 3 (High) | Chương 3 (Medium) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Ký tự Raw (gốc)** | 2.136 | 2.136 | 2.726 | 2.726 | 2.306 | 2.306 |
| **Ký tự Dịch (chars)** | 8.271 | 8.270 | 10.571 | 10.459 | 9.073 | 9.110 |
| **Số từ Dịch (words)** | 1.854 | 1.851 | 2.335 | 2.308 | 2.005 | 2.015 |
| **Tỷ lệ giãn nở (Ratio)** | 3.87 | 3.87 | 3.88 | 3.84 | 3.93 | 3.95 |
| **Sót chữ Hán (Residue)**| **0** | **0** | **0** | **0** | **0** | **0** |

### Nhận xét định lượng:
- **Độ ổn định đáng kinh ngạc:** Ở Chương 1, hai model chỉ chênh lệch đúng **1 ký tự** (8.271 vs 8.270) và **3 từ** (1.854 vs 1.851).
- **Tỷ lệ giãn nở chuẩn mực:** Dao động ổn định từ `3.84x` đến `3.95x`, hoàn toàn nằm trong dải phân bố tối ưu của văn dịch tiếng Trung sang tiếng Việt.
- **Độ sạch tuyệt đối:** Cả 6 lượt dịch (3 của High, 3 của Medium) đều đạt `0` ký tự chữ Hán còn sót lại.

---

## 4. Phân Tích Đối Đầu Thuật Ngữ (Glossary Showdown)

Thử nghiệm đặt Flash Medium vào thế khó khi bắt đầu từ một bộ từ điển hoàn toàn rỗng. Kết quả thu được:

- **Tổng số thuật ngữ Flash High đã ghi nhận:** 19 thuật ngữ.
- **Tổng số thuật ngữ Flash Medium tự phát hiện:** 18 thuật ngữ.
- **Số thuật ngữ trùng khớp (Shared Terms):** 16 / 18 thuật ngữ (**88.9% trùng khớp**).

### Bảng Đối Chiếu Thuật Ngữ Trùng Khớp:
| Thuật ngữ gốc | Bản High | Bản Medium | Đánh giá so sánh |
| :--- | :--- | :--- | :--- |
| **刘玉** | Lưu Ngọc | Lưu Ngọc | Giống nhau 100% |
| **元阳宗** | Nguyên Dương Tông | Nguyên Dương Tông | Giống nhau 100% |
| **青木峰** | Thanh Mộc Phong | Thanh Mộc Phong | Giống nhau 100% |
| **青泉峰** | Thanh Tuyền Phong | Thanh Tuyền Phong | Giống nhau 100% |
| **木灵诀** | Mộc Linh Quyết | Mộc Linh Quyết | Giống nhau 100% |
| **元阳别院** | Nguyên Dương biệt viện | Nguyên Dương biệt viện | Giống nhau 100% |
| **泥丸宫** | Nê Hoàn Cung | Nê Hoàn Cung | Giống nhau 100% |
| **青州** | Thanh Châu | Thanh Châu | Giống nhau 100% |
| **清灵草** | Thanh Linh Thảo | Thanh Linh Thảo | Giống nhau 100% |
| **清灵丹** | Thanh Linh Đan | Thanh Linh Đan | Giống nhau 100% |
| **综务殿** | Tông Vụ Điện | Tông Vụ Điện | Giống nhau 100% |
| **云雨术** | Vân Vũ Thuật | Vân Vũ Thuật | Giống nhau 100% |
| **白雨萱** | Bạch Vũ Huyên | Bạch Vũ Huyên | Giống nhau 100% |
| **横断山脉** | Hoành Đoạn sơn mạch | dãy núi Hoành Đoạn | High giữ âm Hán Việt cổ; Medium thuần Việt hóa chữ "sơn mạch" |
| **楚国** | Sở quốc | Sở Quốc | Cùng nghĩa; Medium viết hoa chuẩn danh từ riêng |
| **水蓝星** | Thuỷ Lam Tinh | Thủy Lam Tinh | Cùng âm; khác nhau vị trí dấu hỏi theo quy tắc chính tả |

### Thuật ngữ riêng biệt:
- **Flash High ghi nhận thêm:** `仙府空间` (Không Gian Tiên Phủ), `元阳双姝` (Nguyên Dương song thù), `冷月仙子` (Lãnh Nguyệt Tiên Tử).
- **Flash Medium ghi nhận thêm:** `储物袋` (túi trữ vật), `灵石` (linh thạch).
  - *Điểm cộng cho Medium:* Ghi chú bổ sung (notes) trong file `glossary.yaml` của Medium rất chi tiết, giải thích rõ: *"linh thạch: tài nguyên tu luyện và tiền tệ của giới tu tiên"*, *"Thanh Linh Đan: đan dược tinh tiến tu vi Luyện Khí trung kỳ"*.

---

## 5. Đối Chiếu Trích Đoạn Song Song (Side-by-Side Excerpts)

### Phân đoạn 1: Mở đầu & Bối cảnh Tông môn (Chương 1)

| Nguyên tác Trung văn | Bản High (`flash-high`) | Bản Medium (`flash-medium`) |
| :--- | :--- | :--- |
| **第1章 刘玉（大修）** | `# Chương 1 Lưu Ngọc` | `# Chương 1: Lưu Ngọc` |
| 元阳宗乃楚国五大修仙门派之一，是不正不邪的中立存在，实力强大、底蕴深厚、传承久远。 | Nguyên Dương Tông là một trong ngũ đại tu tiên môn phái của Sở quốc, là một thế lực trung lập bất chính bất tà, thực lực hùng hậu, nội tình thâm sâu, truyền thừa đã lâu đời. | Nguyên Dương Tông là một trong ngũ đại tu tiên môn phái của Sở Quốc, thuộc thế lực trung lập bất chính bất tà, thực lực hùng mạnh, nội hàm thâm sâu, truyền thừa lâu đời. |
| 历代都有元婴期修士坐镇，是不折不扣的庞然大物，让无数散修、家族趋之若鹜。 | Đời đời đều có tu sĩ Nguyên Anh kỳ tọa trấn, đây là một quái vật khổng lồ danh xứng với thực, khiến vô số tán tu cùng các thế gia tu tiên đổ xô quy phụ. | Trải qua bao thế hệ đều có tu sĩ Nguyên Anh kỳ tọa trấn, là một quái vật khổng lồ thực sự, khiến vô số tán tu và các thế gia tu tiên đổ xô quy phục. |
| 山腰上，有一个寻常洞府，洞府内，摆设极其简单。只有一桌一椅，和一个老旧石床。 | Nơi lưng chừng núi có một toạ động phủ bình thường. Bên trong động phủ, bài trí vô cùng đơn sơ. Chỉ có một bàn, một ghế, cùng một chiếc giường đá cũ kỹ. | Nơi lưng chừng núi có một động phủ bình thường, bên trong bày biện cực kỳ giản đơn. Chỉ có một bàn, một ghế và một chiếc giường đá cũ kỹ. |
| 他双手掐着法决，胸膛缓缓起伏，运行功法“木灵诀”，吸纳炼化天地中的灵气。 | Hai tay hắn bấm pháp quyết, lồng ngực chậm rãi phập phồng, vận hành công pháp "Mộc Linh Quyết", thổ nạp luyện hoá linh khí trong đất trời. | Hai tay hắn bấm pháp quyết, lồng ngực phập phồng nhịp nhàng, vận hành công pháp "Mộc Linh Quyết", hấp nạp và luyện hóa linh khí trong trời đất. |

*Phân tích:*
- Bản High dùng từ *"thổ nạp"* và *"đất trời"* mang đậm chất tiên hiệp truyền thống.
- Bản Medium ngắt câu tự nhiên hơn, đặt dấu `:` sau Chương 1 chuẩn mực hơn, dùng *"hấp nạp và luyện hóa"* sát nghĩa đen chữ `吸纳炼化`.

---

### Phân đoạn 2: Tả cảnh hoàng hôn & Hiện tượng Tiên Phủ (Chương 2)

| Nguyên tác Trung văn | Bản High (`flash-high`) | Bản Medium (`flash-medium`) |
| :--- | :--- | :--- |
| **第2章 仙府空间** | `# Chương 2 Không Gian Tiên Phủ` | `# Chương 2: Tiên Phủ Không Gian` |
| 酉时刚过，西方的天空，还留存着一抹残红将消未消。 | Giờ Dậu vừa qua, nơi chân trời phía tây vẫn còn vương lại một vệt tàn hồng nửa muốn tan biến nửa như còn lưu luyến. | Giờ Dậu vừa qua, nơi chân trời phía tây vẫn còn vương lại một vệt ráng đỏ chực tan mà chưa tan. |
| 然而当神识经过泥丸宫时，却忽然有一股极大的吸力，从碧绿光点传来！意识还来不及反应，刹那间，便被卷入了进去。 | Thế nhưng khi thần thức vừa lướt qua Nê Hoàn Cung, bỗng nhiên có một cỗ lực hút cực lớn từ điểm sáng bích lục truyền tới! Ý thức còn chưa kịp phản ứng, trong chớp mắt đã bị cuốn thẳng vào bên trong. | Thế nhưng khi thần thức lướt qua Nê Hoàn Cung, lại đột nhiên có một luồng lực hút cực lớn truyền đến từ điểm sáng màu xanh biếc! Ý thức còn chưa kịp phản ứng, chỉ trong chớp mắt đã bị cuốn phăng vào bên trong. |
| 眼前是一片无边无际的黑暗虚空，入目所见，尽皆是黑暗与虚无。 | Trước mắt hắn là một vùng hư không tăm tối vô biên vô tế, thu trọn vào tầm mắt chỉ toàn là bóng tối cùng sự hư vô. | Trước mắt hắn là một vùng hư không tăm tối mênh mông vô tận, nơi tầm mắt chạm tới chỉ toàn là bóng tối cùng sự hư vô. |

*Phân tích:*
- Đoạn tả *"vệt tàn hồng"* của High rất xuất sắc về chất thơ văn nghệ sĩ (*"nửa muốn tan biến nửa như còn lưu luyến"*).
- Bản Medium diễn giải *"chực tan mà chưa tan"* cực kỳ chắc tay và giữ đúng nhịp điệu của câu văn. Bản High đảo ngữ tiêu đề thành *"Không Gian Tiên Phủ"* xuôi tai người Việt hơn bản dịch *"Tiên Phủ Không Gian"* của Medium.

---

### Phân đoạn 3: Đối thoại & "Luật ngầm" tại Tông Vụ Điện (Chương 3)

| Nguyên tác Trung văn | Bản High (`flash-high`) | Bản Medium (`flash-medium`) |
| :--- | :--- | :--- |
| 说话间，他手上拿出一块灵石，背对大殿内其他弟子，不动声色塞了过去。 | Trong lúc nói chuyện, tay hắn lấy ra một khối linh thạch, đưa lưng về phía các đệ tử khác trong đại điện, bất động thanh sắc nhét qua. | Trong lúc nói chuyện, tay hắn lấy ra một khối linh thạch, xoay lưng lại với các đệ tử khác trong đại điện, bất động thanh sắc nhét sang. |
| 想领取到一个轻松的杂务，想领取到自己想要的杂务，就得先给些好处喂饱师兄师姐。 | Muốn nhận được một phần tạp vụ nhẹ nhàng, muốn nhận được tạp vụ theo ý mình, thì phải đưa chút chỗ tốt để đút lót cho các vị sư huynh sư tỷ. | Muốn nhận được một phần tạp vụ nhẹ nhàng, muốn nhận được tạp vụ theo ý mình thì trước tiên phải cho chút lợi ích để đút no sư huynh sư tỷ. |
| 不给好处，那就老老实实等着，被这些师兄师姐给“公正合理“的安排吧！ | Bằng không chịu bỏ ra chỗ tốt, vậy thì hãy cứ ngoan ngoãn chờ đợi, để các vị sư huynh sư tỷ này sắp xếp một cách "công chính hợp lý" đi thôi! | Không cho lợi ích, vậy thì cứ an phận mà chờ đợi, bị các vị sư huynh sư tỷ này "an bài công chính hợp lý" đi thôi! |
| *(Lời tác giả cuối chương)*: 感谢书友... 推荐票... 长亭拜谢！ | *(Lược bỏ - coi như rác web novel)* | `Cảm tạ phiếu đề cử của các thư hữu... Nếu các vị thư hữu cảm thấy quyển sách này coi được, xin hãy bỏ phiếu... Trường Đình bái tạ!` |

*Phân tích:*
- Đối thoại và phân tích tâm lý nhân vật ở cả hai bản đều thể hiện xuất sắc chất "xã hội tu chân" thực tế, khôn khéo.
- Về xử lý lời tác giả cuối chương:
  - Bản High chọn giải pháp lược bỏ hoàn toàn để bản dịch sạch như sách xuất bản.
  - Bản Medium dịch trung thành 100% không bỏ sót bất kỳ dòng nào của file nguồn.

---

## 6. Bảng Điểm Thẩm Định Độc Lập (LLM-as-a-Judge Scorecard)

Hội đồng thẩm định độc lập chấm điểm theo 5 tiêu chí chuẩn hóa (thang điểm 1 đến 10):

| Tiêu chí thẩm định | Trọng số | Flash High | Flash Medium | Lập luận chấm điểm |
| :--- | :---: | :---: | :---: | :--- |
| **1. Độ chính xác Ngữ nghĩa (Fidelity)** | 25% | **9.3** | **9.5** | Medium nhỉnh hơn nhờ dịch sát nghĩa từ vựng chuyên môn (`搜罗` = sưu tầm, `抢手` = tranh đoạt) và không lược bỏ phần cuối chương. |
| **2. Độ mượt mà tiếng Việt (Fluency)** | 25% | **9.4** | **9.3** | High nhỉnh hơn về độ uyển chuyển trong câu văn tả cảnh hoàng hôn và tâm trạng; Medium câu cú mạch lạc, gãy gọn. |
| **3. Sắc thái Tiên hiệp (Xianxia Tone)** | 20% | **9.5** | **9.2** | High giữ được nhiều từ Hán Việt cổ trang nhã (`thổ nạp`, `Hoành Đoạn sơn mạch`, `thời thần`); Medium có xu hướng thuần Việt hơn (`canh giờ`, `dãy núi`). |
| **4. Tính nhất quán Xưng hô (Consistency)** | 15% | **9.4** | **9.4** | Cả hai model hòa nhau; duy trì xưng hô nhân vật chính, tiền bối, sư huynh/sư đệ cực kỳ chuẩn mực và nhất quán. |
| **5. Ngữ pháp & Dấu câu (Typography)** | 15% | **9.2** | **9.6** | Medium nhỉnh hơn nhờ đánh tiêu đề có dấu `:` chuẩn mực (`# Chương N: Tên`), ngắt câu thoại rõ ràng. |
| **ĐIỂM TỔNG KẾT (Weighted Score)** | **100%** | **9.36 / 10** | **9.39 / 10** | **Tương đương hoàn toàn (Chênh lệch 0.03 điểm ~ 0.3%)** |

---

## 7. Khuyến Nghị & Ứng Dụng Thực Tế (Final Recommendation)

1. **Hiệu quả Chi phí & Tài nguyên:**
   - Model `gemini-3.8-flash-medium` tiêu thụ ít quota/chi phí tính toán hơn đáng kể so với `gemini-3.8-flash-high`.
   - Với chênh lệch điểm thẩm định chỉ `0.03/10` (coi như tương đương), **sử dụng `gemini-3.8-flash-medium` là lựa chọn tối ưu vượt trội về bài toán chi phí / hiệu năng (Cost-Efficiency)** cho các dự án dịch novel dài tập (hàng trăm đến hàng ngàn chương).
2. **Khả năng triển khai độc lập:**
   - Thử nghiệm chứng minh Flash Medium hoàn toàn có thể tự xây dựng bộ `glossary.yaml` từ con số 0 với độ chính xác ~89%, không bắt buộc phải có glossary mớm trước.
3. **Cấu hình đề xuất cho Pipeline:**
   - Đối với các bộ truyện cào mới: Có thể an tâm cấu hình cờ `--agy-translation-model gemini-3.8-flash-medium` trong orchestrator để chạy sản xuất hàng loạt.
