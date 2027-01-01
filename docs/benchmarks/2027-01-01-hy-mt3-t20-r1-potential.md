# Hy-MT3-30B-A3B · Kết quả sàng lọc T20-R1

**Quyết định `stop_structure`.** Cả ba cấu hình có ngữ cảnh đều mất độ trung thực cấu trúc trước khi hoàn thành ba chương sàng lọc. Không có ứng viên được chọn cho lượt xác nhận. Giữ Gemma 4 26B-A4B QAT làm mốc hiện tại và dừng đánh giá Hy-MT3 ở đây.

## Kết quả trên Windows ngày 01/01/2027

Run `win-hy30-r1-01` dùng Hy-MT3 Q4_K_M trên RTX 4070 SUPER 12 GB, slot 8K, trần đoạn 1.000 CJK, trần sinh 4.096 token và seed 20261231. Mỗi nhánh được yêu cầu chạy tuần tự Cẩu Tại 670–672 với tiền nhiệm 669 và glossary snapshot 640. Thời gian đo từ khi server sẵn sàng đến khi pipeline kết thúc.

| Prompt | Chương hợp lệ | Điểm dừng | Chi tiết | Giây |
|---|---:|---:|---|---:|
| R1 · Thuật ngữ | 0/3 | 670 | Lượt sinh đầu thiếu các cặp ngoặc. Kiểm tra sau sửa cục bộ báo mất nhiều cặp | 93 |
| R2 · Thêm ngữ cảnh | 0/3 | 670 | 15 cặp trong bản ghép, nguồn có 17 | 206 |
| R3 · Thêm chỉ dẫn giữ ngoặc | 0/3 | 670 | 16 cặp trong bản ghép, nguồn có 17 | 204 |
| R4 · Thêm văn phong và xưng hô | 1/3 | 671 | Chương 670 đạt 17/17 và không có cảnh báo số trong ngoặc. Chương 671 có 8 cặp trong bản ghép, nguồn có 7 | 511 |

Bốn lượt dịch và sửa mất khoảng 16,9 phút tổng cộng, chưa tính khởi động server. Đã xác nhận cả bốn tiến trình `llama-server` thuộc run đều dừng. Dùng GGUF đã có, tải thêm 0 byte và tiêu thụ 0 cuộc gọi, 0 token `agy`. Báo cáo máy lưu trường điểm bằng `null`. Các bộ đếm lỗi chấm mù là rỗng vì giai đoạn chấm chưa mở.

## Diễn giải

- R4 tiến xa nhất. Ở chương 671, số dấu mở trong các lượt sinh đầu cộng lại bằng 7. Bản ghép sau xử lý có 8 cặp, kèm cảnh báo khác biệt số trong ngoặc. Hai phép đo dùng quy tắc đếm khác nhau. Cần hiện vật trước và sau từng patch để quy nguyên nhân cho một thao tác cụ thể.
- Bộ kiểm phát hiện 0 lần rò rỉ rõ ràng trong các lượt này. Kết quả chỉ bao phủ những đoạn đã sinh. Những nhánh dừng sớm chưa đi tới các vị trí từng rò rỉ trong T20 cũ.
- Tất cả lượt sinh được ghi nhận kết thúc với `finish_reason=stop`. Lượt dài nhất sinh 1.725 token. Chương 672 chưa được mở để sinh bởi không nhánh nào hoàn tất chương 671. Kiểm thử CPU đã xác nhận trường hợp hợp lệ kết thúc bằng dấu hai chấm. Tác dụng của bản sửa ở 672 chưa được đo trên GPU.
- T20 trước đó đo Gemma 8,66 điểm và Hy H2 4,615 điểm trên cùng năm chương. R1 không tạo điểm mới vì thiếu ứng viên đủ độ phủ. Quyết định lần này dựa trên kiểm tra cấu trúc của vòng sàng lọc.
- Lệnh đầu kết thúc sau khi đã ghi đủ bốn arm do so sánh ID chương số nguyên với khóa chuỗi. `--resume` đọc lại hiện vật và tái tạo quyết định mà không sinh thêm. Mã đã chuẩn hóa ID ở cả hai dạng và bổ sung kiểm thử hồi quy.

Phương pháp và ngưỡng được mô tả trong [kế hoạch T20-R1](../superpowers/plans/2027-01-01-hy-mt3-t20-r1-potential.md). Bằng chứng máy nằm trong thư mục run riêng dưới `.tmp-bench/hy-mt3-30b/`. Receipt cũ vẫn ghi `smoke=pass, dev=fail`.

Sau khi đóng benchmark, bản GGUF 19.502.694.048 byte, script hẹn chạy và các bản sao staging đã được xóa. Hai run chính vẫn cung cấp đầu vào cho lệnh báo cáo offline.
