# Thiết kế benchmark Hy-MT3-30B-A3B và Gemma 4 26B-A4B QAT cho truyện Trung → Việt

**Ngày 31/12/2026 · Bản đề xuất để duyệt · Nền mã đã khảo sát `d67a706` · Chưa chạy benchmark**

[Đánh giá các model dịch và hướng fine-tune](../../research/2026-12-31-translation-models-and-local-finetuning.md) giải thích lý do chọn Hy. Tài liệu này quy định cách kiểm tra model gốc trước khi cân nhắc huấn luyện. Chưa có lệnh chạy riêng cho suite này. Các ngưỡng, hiện vật và thay đổi bên dưới là thiết kế, chưa phải tính năng đã triển khai.

## 1. Quyết định cần đưa ra

1. **Năng lực dịch local.** Khi nhận cùng nguồn, thuật ngữ và điểm bắt đầu, Hy có giữ nghĩa, giọng truyện và quan hệ nhân vật tốt như Gemma sau số lượt sửa local giới hạn không?
2. **Chất lượng người đọc nhận được.** Với cùng chính sách `easy-v2` và Streaming QA, Hy còn chênh bao nhiêu? Bao nhiêu lỗi do cloud sửa hoặc phải dịch thay?
3. **Khả năng vận hành.** Trên từng máy, chi phí cloud, số chữ nguồn hoàn tất mỗi giờ, bộ nhớ và độ ổn định có chấp nhận được không?

So sánh **hai cấu hình có thể triển khai**. Gemma giữ QAT và draft MTP đang dùng. Hy dùng GGUF Q4_K_M nguyên bản, template và sampler phù hợp. Hiệu số bao gồm lượng tử hóa, prompt, cách chia đoạn và runtime. Không quy mọi khác biệt cho kiến trúc hoặc số tham số active.

| Phương án | Lợi ích | Giới hạn và lựa chọn |
|---|---|---|
| Đổi duy nhất file GGUF | Ít công chuẩn bị | Dễ kế thừa MTP, template và sampler của Gemma. Chỉ hữu ích để chẩn đoán |
| So local có kiểm soát rồi chạy hybrid đầy đủ | Nhìn được cả lỗi gốc lẫn lượng sửa cloud | **Chọn phương án này**, tốn thêm lượt dịch để tránh lẫn ngữ cảnh sau cứu dịch |
| Chỉ chấm EPUB hoặc bản cuối | Sát trải nghiệm đọc | Không thể biết mức phụ thuộc cloud hoặc lý do cần fine-tune |

Không huấn luyện, đổi engine mặc định, hiệu chỉnh router, xuất sách hoặc sửa workspace thật trong thử nghiệm. Duyệt đặc tả và đồng ý dùng GPU là hai quyết định riêng.

## 2. Đối tượng, môi trường và cấu hình khóa

### 2.1. Hai nhánh đối chứng

| Thuộc tính | G · Gemma chuẩn | T · Tencent Hy |
|---|---|---|
| File | `gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf` | `Hy-MT3-30B-A3B-Q4_K_M.gguf` |
| Kích thước | 14.249.047.104 byte | 19.502.694.048 byte |
| Draft | `mtp-gemma-4-26B-A4B-it.gguf` riêng, 251.939.328 byte | `--llama-mtp-model none`, tắt cả suy đoán tự động |
| LoRA | Tắt | Tắt |
| Slot | 16.384 token, một slot | 8.192 mặc định, thử 16.384 riêng ở dev |
| Sinh bản dịch | `EASY_SAMPLING` hiện tại, nhiệt 0,2, top-p 0,95, top-k 64, min-p 0,05 | Nhiệt 0,7, top-p 1, top-k tắt, min-p 0, repeat penalty 1 |
| Đầu ra | Ngân sách động hiện tại, trần 12.288 | Tối đa 4.096 token mỗi lần, kể cả thử 16K |
| Prompt | Giữ `easy-v2` nguyên trạng | Chọn một cấu hình ở §4 rồi khóa |

[GGUF chính thức của Tencent](https://huggingface.co/tencent/Hy-MT3-30B-A3B-GGUF/blob/f42e8581c94e4d1b2259d6171fa199a7fae56edd/Hy-MT3-30B-A3B-Q4_K_M.gguf) có SHA-256 LFS `6e301af0e6d374ff16953dd61665c53e2993ef0b439e2d5ee28f1b6f6570bfea`. Đối chiếu **file tải thực** trước khi chạy. Ghi tương tự cho G, draft, tokenizer, template và build server theo hệ điều hành. Không thay IQ2 nếu Q4 không vừa. [Tencent hướng dẫn](https://huggingface.co/tencent/Hy-MT3-30B-A3B#inference-and-deployment) top-k = −1 cho 30B. Ánh xạ sang giá trị tắt của backend đã kiểm tra, ghi cả giá trị gửi và hiệu dụng. Không áp sampler 1.8B/7B cho 30B.

### 2.2. Hai máy, hai câu trả lời về hiệu năng

- **Windows là máy đối chứng chính.** RTX 4070 SUPER 12 GB, i7-14700F, RAM 64 GB. Chạy lần lượt từng model qua cùng build llama-server hỗ trợ cả hai. Bắt đầu bằng `--moe-cache-fit` của runner hiện có. Nếu cache không hoạt động, đo cấu hình `--n-cpu-moe` tường minh ở Gate 0, không cộng hai cơ chế. Chọn cấu hình ổn định nhanh nhất trên cùng fixture sau warm-up, khóa trước dev. Ghi số layer, cache, VRAM riêng và shared GPU memory. Tìm thấy chuỗi `hy_v3` trong thư viện cục bộ chỉ là dấu hiệu hỗ trợ.
- **Mac mini M6 32 GB là máy kiểm chứng.** Dùng Metal với cùng file, template và sampler đã khóa. Thử `--n-cpu-moe 0` trước để tránh tự đẩy 13 lớp sang CPU khi RAM dưới 48 GiB. Đo memory pressure, RAM đỉnh, swap đầu/cuối, thời gian và lỗi. Nếu cần đổi offload hoặc slot thì ghi thành cấu hình riêng. Không suy tốc độ Mac từ Windows.
- Trên mỗi máy giữ cố định build, số luồng, batch, KV cache, flash attention và số slot giữa các nhánh khi tương thích. Nếu phải thay build để chạy T, đo lại G trên build đó. Thử khởi động nguội riêng. Chạy ba lần fixture kỹ thuật sau warm-up, báo trung vị và khoảng. Xen kẽ thứ tự G/T theo block bằng seed đã khóa. Không chạy song song hai model trên cùng máy, không tự dừng dịch vụ của người dùng.
- Sau khi khóa cấu hình trên Windows, lặp trên Mac ít nhất hai block chấm chính ở §3, gồm Cẩu Tại 745–749 và Kiếm Lai 881–885, cả G và T. Đo cùng chế độ local, chấm mù lại đầu ra khác hash. Nếu cần so tốc độ hybrid phải chạy cùng hai nhánh hybrid trên Mac. Báo riêng số liệu và độ phủ, không gộp thành 55 chương hay tuyên bố nghiệm thu Mac trên 10 chương.

## 3. Chọn mẫu và cô lập dữ liệu

### 3.1. Manifest đề xuất

Đã đối chiếu **tên file** của nguồn, tiền nhiệm và snapshot trong sáu workspace. Chưa xác thực nội dung, provenance, nhãn hay khả năng dùng làm seed. Mỗi dòng chấm chính là một block năm chương liên tiếp. Cột snapshot là số chương trong `checkpoints/glossary-snapshots/chapter-NNNN.yaml`.

| Vòng | Workspace dưới `books/` | Dải chạy | Tiền nhiệm | Snapshot | Vai trò |
|---|---|---:|---:|---:|---|
| Dev | `gou-zai-chu-sheng-mo-men-dang-ren-cai` | 670–674 | 669 | 640 | Tái dùng dev cũ để chọn prompt |
| Pilot | `long-tang-clean-60` | 4–20 | 3 | 1 | Dịch đủ 17, chấm 4, 6, 10, 15, 18 |
| Chính 1 | Cẩu Tại, cùng slug trên | 165–169 | 164 | 135 | Đầu truyện |
| Chính 2 | Cẩu Tại | 745–749 | 744 | 715 | Giữa truyện |
| Chính 3 | Cẩu Tại | 1360–1364 | 1359 | 1330 | Cuối truyện |
| Chính 4 | `long-tang-clean-60` | 33–37 | 32 | 1 | Giọng tiên hiệp |
| Chính 5 | `kiem-dao-de-nhat-tien` | 12–16 | 11 | 1 | Cảnh giới, danh xưng |
| Chính 6 | `mo-ri-zhang-lang` | 720–724 | 719 | 689 | Hành động, sinh tồn |
| Chính 7 | `shu-shi-shou-ce` | 760–764 | 759 | 730 | Tên ngoại quốc, ký hiệu |
| Chính 8 | `kiem-lai` | 131–135 | 130 | 100 | Lời thoại, giọng văn |
| Chính 9 | `kiem-lai` | 881–885 | 880 | 850 | Mạch truyện, chia đoạn |
| Liên tục mới | Cẩu Tại | 1000–1039 | 999 | 999 | Đo độc lập 40 chương sau khi qua vòng chính |

**Mẫu chính có 45 vị trí duy nhất.** Dev và pilot không đóng góp điểm. Chín block được chọn có chủ đích để phủ các tình huống. Kiểm tra độ dài và loại nội dung bằng tác vụ cô lập khi được mở. Không mặc định mọi chương Kiếm Lai đều dài. Nếu thiếu trường hợp kiểm tra giới hạn thì dùng fixture riêng, không thay chương sau khi xem kết quả.

Đối với Long Tạng pilot, kế thừa đúng bản dịch seed 1–3 chung. Trên đĩa mới xác nhận snapshot 1. Chỉ dùng bộ 23 thuật ngữ lịch sử sau chương 3 nếu truy được nguồn và kiểm được digest. Nếu không, dùng snapshot 1 hợp lệ cho cả hai và ghi sai khác so với [pilot Qwen4](../../benchmarks/2026-12-30-qwen4-vs-gemma4-v2120-benchmark.md). Không lấy glossary cuối sách. Cả hai nhánh bắt đầu block Long Tạng 33–37 từ tiền nhiệm chuẩn 32, không nối đầu ra pilot.

### 3.2. Quyền đọc và chống rò rỉ

1. Dựng manifest mới trong vùng benchmark riêng. [Manifest hiện tại](../../../tools/hybrid_benchmark/v2120/manifest.py) chỉ nhận `v2120`, `v2130`, `v2131`. Giữ nguyên manifest và khóa cũ. Áp danh sách cho phép theo bộ, vòng, sách, chương và loại file cho mọi lối vào, kể cả replay, chấm, lookahead và resume. Từ chối mặc định.
2. Kiểm tra giao với [holdout Phase 3](../../../tools/phase3_sft/holdout.py), các dải eval/cross/continuous cũ, sách trùng và bản sao cùng URL/ID. **Không mở Cẩu Tại 1100–1139** kể cả khi thử nghiệm này thành công. Với vòng mới 1000–1039, trước Gate 4 chỉ đọc metadata có sẵn. Không đọc bytes để tạo hash trước quyền mở. Cấm dùng 40 chương làm nguồn prompt, mining, calibration hay dữ liệu train.
3. Trước sinh, khóa manifest metadata, thứ tự, mốc snapshot, cấu hình và digest của danh mục. Khi được mở đúng vòng, đối chiếu hash nguồn đã có, xác minh tiền nhiệm đã promote và snapshot chỉ gồm term biết đến thời điểm đó. Tác vụ cô lập chỉ đọc nguồn để đóng băng nhãn văn xuôi hoặc thông báo thuần. Niêm phong phụ lục hash và nhãn trước lần sinh đầu tiên. Thiếu nguồn, chương trùng, tiền nhiệm sai, snapshot có term tương lai hay lệch digest đều chặn.
4. Dùng clone mới mỗi nhánh và block dưới `.tmp-bench/hy-mt3-30b/<run-id>/`. Không sao chép bản dịch đích, trạng thái hoàn tất, glossary cuối sách, kết quả QA hoặc cache tương lai. Kiểm tra đường dẫn thực, junction, symlink và hardlink trước mọi ghi. Chỉ đọc tiền nhiệm được phép. Không ghi `books/*`. Trường hợp phát hiện xung đột trước chạy, sửa manifest có phiên bản mới và duyệt lại phạm vi.
5. Dịch tuần tự trong block. Hai model nhận cùng tiền nhiệm lúc bắt đầu. Từ chương thứ hai, dùng đuôi bản đã promote của chính nhánh. Không lấy bản dịch chuẩn của chương trước để bù khi model lỗi. Lookahead chỉ trong block và trong quyền đã mở. Giữ nguyên quy tắc cách ly lời tác giả. Cấm điều phối viên đọc chương nguyên văn hoặc chương dịch đầy đủ vào context.
6. Đây là thí nghiệm checkpoint gốc. Đối chiếu metadata của train/val Phase 3 và báo trùng theo sách, chương, nguồn tail. Khi đánh giá adapter tương lai, loại toàn bộ mẫu đã chọn và các dữ liệu phái sinh khỏi tập huấn luyện trước khi dựng dataset. Không gọi các chương này là tập độc lập cho adapter cũ nếu chưa chứng minh được.

## 4. Profile dịch và cách khóa cấu hình

**Dev trên Cẩu Tại 670–674.** Chạy G làm mốc, T thử ba prompt ở 8K. Dùng cùng raw, thông tin thể loại và danh sách thuật ngữ cho các cấu hình có glossary. Giữ nguyên chat template của từng model. T dùng chỉ dẫn tiếng Trung theo [mẫu Tencent](https://huggingface.co/tencent/Hy-MT3-30B-A3B), đích tiếng Việt, không chèn system prompt của Gemma.

| Mã | Đầu vào T | Câu hỏi |
|---|---|---|
| H1 | Yêu cầu dịch và văn bản nguồn | Chẩn đoán mức nền, không đủ điều kiện chọn vì thiếu glossary và tail |
| H2 | H1 + term bắt buộc có mặt trong đoạn + giọng thể loại, xưng hô, giữ số, tiêu đề, thoại, ngoặc | Tách tác dụng của glossary và giọng văn |
| H3 | H2 + phần đuôi hợp lệ trước đó trong vùng thông tin nền, yêu cầu chỉ dịch phần nguồn | Kiểm tra nối ý và nguy cơ chép lại đuôi |

H1 và H2 là phép loại bỏ thành phần trên dev, vẫn chạy chương theo thứ tự và kiểm tra tiền nhiệm. **H3 là ứng viên vận hành** vì giữ ngữ cảnh. Chạy H3 ở cả 8K và 16K với trần sinh 4.096. Nếu H3 thất bại do echo, chỉ sửa cách phân ranh giới trên dev một lần rồi chạy lại hai ứng viên. Đếm mọi lần thử. Không mang prompt bỏ tail sang vòng chính.

- Dùng tokenizer thật sau render và slot thực server báo. Đặt dự phòng 256 token ngoài ngân sách sinh. Với T, yêu cầu `prompt_tokens + 4096 + 256 ≤ slot`. Giảm ví dụ, term tùy chọn rồi rút gọn tail tại ranh giới câu. Không bỏ term bắt buộc, mất hết tail có sẵn hay cắt bản dịch để ép vừa. Nếu cần, chia span tại biên cảnh, đoạn, câu đã đóng ngoặc/thoại.
- Đo tỷ lệ token đích trên CJK nguồn từ các đoạn hoàn chỉnh ở dev. Khởi đầu bằng tối đa 1.000 CJK mỗi đoạn. Dùng chung các bản H3 hoàn chỉnh của lượt đầu ở 8K và 16K để đặt trần CJK bằng phần nguyên của `4096 / (1,15 × p95(token_đích / CJK_nguồn))`. Chỉ tính đoạn có CJK và có đầu ra hợp lệ. Nếu không có tỷ lệ hợp lệ thì dừng. Đo lại cả hai cấu hình với cùng hệ số trước khi chọn. Khóa hệ số, ngưỡng và cách ghép trước pilot. G giữ planner hiện tại. Ghi từng đoạn theo offset nguồn, hash, lý do cắt và token. Ghép phải phủ 100% nguồn đúng một lần.
- Khi chạm trần, kiểm tra lý do kết thúc, dòng cuối và độ phủ. Cho phép chia đôi span T lỗi một lần ở biên an toàn và sinh lại hai phần tuần tự. Không ghép phần cụt vào bản cuối. Còn lỗi thì đánh dấu thiếu local, ghi chi phí. Với cả hai model, giữ cùng giới hạn sửa nội dung của easy-v2. Tách lỗi lần đầu khỏi kết quả sau retry.
- Loại cấu hình H3 thiếu bản, sau đó ưu tiên ít lỗi nghĩa nặng hơn. Nếu cùng số lỗi và chênh điểm local từ 0,10 trở lên, chọn cấu hình điểm cao hơn. Nếu dưới 0,10 thì chọn cấu hình nhanh hơn, tiếp theo là ít lần phải chia lại, hòa hoàn toàn chọn 8K. Ghi rõ nếu 16K không đổi được số đoạn do trần đầu ra. Không chọn cấu hình bằng kết quả vòng chính.

## 5. Các cổng thực nghiệm

| Cổng | Phép đo và đầu ra | Điều kiện đi tiếp |
|---|---|---|
| Chuẩn bị CPU | Tạo manifest metadata, kiểm quyền đọc, fixture, công thức chấm và ledger. Chưa khởi động server GPU | Tất cả kiểm thử §9 đạt, có xác nhận riêng trước mỗi đợt GPU |
| 0 · Tương thích | Nạp từng model, xác nhận architecture, tokenizer, slot, template, sampler, KV, draft, dừng đúng EOS. Thử số, tên, ngoặc, thoại, tail, JSON patch hợp lệ và lỗi | Không crash, không mất nguồn âm thầm, không rò chỉ dẫn. Nếu T không sửa JSON được, ghi rõ giới hạn trước khi đánh giá local |
| Dev | Chạy §4, kiểm ổn định bằng hai lần lặp bổ sung trên chương đầu block cho G và H3 được chọn | Chốt prompt, ngân sách, lỗi và cấu hình kỹ thuật trước pilot |
| 1 · Long Tạng | Chạy G và T theo chế độ local §6.1. Chấm mù năm vị trí quy định, báo độ phủ cả 17 | Xét quy tắc sàng lọc dưới bảng. Khóa cấu hình cuối trước khi mở 45 |
| 2 · Local 45 | Chín block G/T, chấm D và L độc lập với cloud cứu dịch | Đủ cặp L, điểm trung bình và giới hạn lỗi local ở §7 đạt mới chạy hybrid. Nếu khoảng tin cậy rộng, giữ cờ chưa đủ bằng chứng |
| 3 · Hybrid 45 | Chạy lại G và T từ clone sạch, thêm A là agy thuần trên cùng nguồn. Chấm H0, H, A | Chỉ mở 40 mới khi chất lượng, độ phủ và điều kiện vận hành §7–8 đều đạt, có receipt khớp freeze |
| 4 · Liên tục 40 | Duy trì một run mỗi nhánh qua 40 chương, không reset sau năm chương. Lặp phép local và hybrid như vòng chính | Báo riêng, xét lại ngưỡng điểm, lỗi, chi phí và tốc độ. Kiểm drift tại mốc 20/40, không trộn với 45 |

**Sàng lọc tại Gate 1.** Đặt `ΔL = điểm T − điểm G`. Nếu dưới −0,70 hoặc có bỏ đoạn, đảo vai nghiêm trọng lặp lại ở ít nhất hai chương, dừng và phân loại nguyên nhân. Từ −0,70 đến dưới −0,30 chỉ cho một vòng chỉnh có giả thuyết rõ trên dev. Khi đó pilot cũ trở thành dev, phải khóa pilot khác không giao vòng chính trước khi chạy lại. Từ −0,30 trở lên, đủ bản và không tăng lỗi nặng thì đi tiếp. Trường hợp còn lại dừng phân tích lỗi. Không coi năm chương là bằng chứng tương đương.

## 6. Hai phép đo độc lập

### 6.1. Năng lực local

Cô lập khâu dịch bằng cách dựng một glossary đầu vào dùng chung cho từng chương, xuất phát từ snapshot đã khóa. Nếu cần mining thì làm một lần theo thứ tự trên nguồn hợp lệ, khóa kết quả trước khi G và T dịch, ghi chi phí chuẩn bị riêng. Không mượn kết quả từ bản dịch đích. Dùng cùng chính sách term bắt buộc, cùng style và cùng dữ liệu seed.

- **D** là bản ghép sau chuẩn hóa cơ học, trước sửa nội dung. Lưu cả span gốc, lỗi và mọi lần retry. Nếu các span sau đã dùng đuôi của span được sửa thì ghi lineage, không gắn nhãn D thuần cho kết quả đó.
- **L** là bản sau các sửa local cho phép, trước mọi cứu dịch cloud. Không gọi cloud để viết hoặc sửa văn xuôi. Khi sửa JSON thất bại, giữ bản trước sửa nếu đầy đủ và chấm đúng lỗi còn lại. Không dùng bản cloud thay L. Không ghép từ nhánh khác.
- Nếu một chương không có L hoàn chỉnh hoặc không thể promote hợp lệ, chặn các chương phụ thuộc trong block. Chạy tiếp block độc lập để chẩn đoán, đánh dấu không đủ độ phủ. Không lấy trung bình một tập chỉ có chương thành công để ra quyết định.

### 6.2. Chất lượng và chi phí vận hành

Chạy mới qua `BookOrchestrator` trên clone riêng. G và T cùng ép `hybrid / easy-v2 / selective / auto repair`, dùng chung chính sách glossary, quota, model cloud, giới hạn sửa và Streaming QA. Giữ hoạt động mining, retry, xác minh note, sửa ngoặc, cứu bằng agy, Pass 2 và monitor như bản sản xuất. Các thay đổi glossary do lịch sử riêng được ghi lại. Không dùng calibration Gemma để tự chọn nhánh T. A dùng `--engine agy` trên cùng đầu vào, seed hợp lệ và scope, chạy một lần để làm đối chứng chung.

- **H0** là bản thực tế trước final QA, có thể đã được cloud cứu. Lấy từ snapshot trước QA có hash hợp lệ. **H** là bản sau khi mọi batch, patch, Pass 2 và giao dịch QA hoàn tất. **A** là bản agy mới. Ghi riêng L của lượt vận hành nếu có, không đồng nhất với L kiểm soát ở §6.1.
- Theo dõi nguồn sinh từng span, số chương và phần trăm CJK được agy dịch thay. Đánh dấu tail đã chịu ảnh hưởng từ cloud. Nếu monitor đổi hẳn tuyến, báo vị trí và kết quả thực tế, không tính đoạn sau đổi tuyến là chất lượng local. Lượt chuyển tuyến không được dùng để chứng minh T tự duy trì chất lượng 40 chương.
- Lưu H0 và H dù cùng nội dung. Khi hash và ngữ cảnh chấm trùng, chấm một lần rồi tham chiếu lại. Nếu có thay đổi, chấm cả hai và đếm lỗi được sửa, lỗi mới và hồi quy. Phân rã phần cải thiện bằng `H − H0` theo chương, không lấy chênh giữa hai run khác lịch sử làm tác dụng thuần của QA.

## 7. Chấm mù và định nghĩa tương đương

### 7.1. Phiếu chấm

Dùng [rubric v2.12](2026-12-28-v2120-book-difficulty-and-easy-hybrid-design.md) và [logic phân xử](../../../tools/hybrid_benchmark/v2120/grading.py). Hai phiên agy native độc lập, không dùng lịch sử của phiên dịch/sửa. Người chấm nhận nguồn, glossary chuẩn, hướng dẫn thể loại và bản ẩn danh. Đảo nhãn theo chương và phiên, không để lộ model, độ trễ hay log sửa. Lưu khóa tách biệt đến khi chốt phiếu. Cùng nội dung và ngữ cảnh chấm chỉ tính một phiếu cho mỗi reviewer.

| Trục, thang 0–10 | Trọng số | Dấu hiệu cần soi |
|---|---:|---|
| Ngữ nghĩa | 25% | Phủ định, chủ thể, nhân quả, số lượng, mất hoặc thêm ý |
| Độ mượt | 25% | Trật tự câu, nhịp thoại, dịch từng chữ |
| Giọng thể loại | 20% | Từ Hán Việt, sắc thái, nhất quán giọng kể |
| Xưng hô | 15% | Vai vế, người nói và người nghe, thay đổi quan hệ |
| Ngữ pháp và ngoặc | 15% | Câu cụt, lẫn lời kể và thoại, payload hệ thống |

Kiểm tra schema, năm điểm hữu hạn, `len(findings) == errors`, mã và vị trí nguồn. Xử lý sai nghĩa lớn, sai tên chuẩn, đảo vai, bịa, bỏ ý lớn, hỏng cấu trúc, sai xưng hô nghiêm trọng theo rubric. Đếm mỗi sự kiện một lần trên một sản phẩm. Hai lần chấm khác số lỗi, tập mã, ngoặc, kết quả note hoặc lệch ít nhất 1 điểm thì gọi phiên phân xử thứ ba. Nếu thống nhất, lấy trung bình hai bộ điểm. Thiếu phân xử thì chưa đủ chứng cứ. Không loại phiếu vì `brackets_ok=false`.

Thông báo tác giả thuần kiểm đủ nghĩa, số, tiêu đề, phân cảnh, không chép tail, không thêm và không thiếu. Không đưa vào trung bình văn xuôi. Báo mẫu số văn xuôi, note và số lỗi riêng. Chương lẫn truyện với lời tác giả vẫn chấm văn xuôi. Mất payload ngoặc ở bản cuối luôn trượt.

### 7.2. Phân tích theo cặp

Đơn vị ghép là cùng sách, chương, vòng và giai đoạn sản phẩm. Tính `dᵢ = Tᵢ − Gᵢ` trên văn xuôi. Kết quả chính là trung bình theo chương, báo thêm trung bình chia đều theo đầu sách, từng block, thắng/hòa/thua theo dấu hiệu số và lỗi/1.000 CJK. Giữ đủ độ chính xác khi xét cổng. D chỉ dùng chẩn đoán, L kiểm soát và H vận hành là hai tiêu chí chính.

**Ngưỡng đề xuất cho thử nghiệm này** được khóa trước khi mở mẫu, tách khỏi [cổng phát hành cũ](../../../tools/hybrid_benchmark/v2120/score.py).

| Chỉ số trên vòng chính | Điều kiện |
|---|---|
| ΔL trung bình | Không dưới −0,20 điểm |
| ΔH trung bình | Không dưới −0,15 điểm |
| Δ ngữ nghĩa và Δ độ mượt tại cả L, H | Lần lượt không dưới −0,20 và −0,30 |
| Lỗi nghiêm trọng tại L và H | T không nhiều hơn G ở mỗi giai đoạn. Báo riêng bỏ ý, đảo vai, tên và xưng hô |
| H của T | Không thất bại note, QA kỹ thuật hoặc payload ngoặc. Báo cả lỗi tương ứng của G |
| Độ phủ | Có đủ mọi vị trí, nguồn gốc, phiếu và phân xử theo yêu cầu. Thiếu dữ liệu không quy thành 0 |

**Độ bất định.** Dùng bootstrap ghép cặp 10.000 lần, seed `20261231`. Mỗi lần lấy có hoàn lại chín block từ chín block gốc, giữ nguyên các chương và cả hai nhánh trong mỗi block, tính lại trung bình văn xuôi. Dùng cùng mẫu rút cho L, H. Báo khoảng percentile 95% cùng phân tích bỏ từng đầu sách. Chỉ có chín block và sáu sách được chọn có chủ đích nên đây là đánh giá độ nhạy trong phạm vi mẫu. Nếu một block không có văn xuôi hoặc kết quả đảo chiều khi bỏ một sách, ghi giới hạn và yêu cầu mẫu bổ sung trước khi kết luận rộng.

- **Tương đương trong biên đã chọn** khi cả khoảng L nằm trong [−0,20, +0,20] và cả khoảng H trong [−0,15, +0,15], đồng thời đạt các điều kiện còn lại.
- **Không kém trong biên** khi cả hai cận dưới đạt ngưỡng tương ứng và điều kiện phụ đạt, nhưng có cận trên vượt biên dương. Chỉ tuyên bố tốt hơn ở giai đoạn có cận dưới lớn hơn 0.
- **Chưa đủ bằng chứng** nếu điểm trung bình đạt mà khoảng còn cắt biên dưới, thiếu phiếu hoặc thiếu cặp. Không mở liên tục. Muốn đo thêm phải khóa mẫu độc lập mới, không đổi ngưỡng sau khi xem điểm.
- **Không qua cổng** nếu điểm trung bình hoặc điều kiện lỗi trượt. Phân biệt kết quả này với bằng chứng chắc chắn kém hơn. Nếu H đạt mà L trượt, ghi nhận mức phụ thuộc QA.
- Vòng 40 là một chuỗi liên thuộc duy nhất. Báo diễn biến mỗi 5 chương, so 10 đầu với 10 cuối, cặp trước/sau mốc monitor và lỗi lặp theo thực thể. Áp ngưỡng điểm và lỗi cho toàn chuỗi. Không dùng 40 chương như 40 phép đo độc lập để thu hẹp khoảng của vòng 45.

## 8. Chi phí, tốc độ và quyết định sử dụng

| Đại lượng | Cách tính đã khóa |
|---|---|
| Throughput từng nhánh | `3600 × tổng CJK nguồn duy nhất hoàn tất / tổng giây hoạt động`. Chỉ so tỉ lệ trên phạm vi đầy đủ giống nhau |
| Giây hoạt động | Wall-clock từ bắt đầu xử lý block sau warm-up đến khi QA ghi xong, gồm mining, retry, repair, cứu dịch, drain và Pass 2. Không cộng trùng thời gian chạy chồng. Tách tải model, nghỉ quota, chờ duyệt và chấm mù |
| Chi phí cloud | Tổng token vận hành của nhánh chia tổng token A cùng phạm vi. Dùng quy tắc usage của repo, không cộng lại token cache. Tách theo model, glossary, QA, retry, cứu dịch và monitor. Báo token chấm riêng |
| Phụ thuộc cloud | Số chương có cứu dịch, CJK được thay / tổng CJK duy nhất, số lần gọi Pass 2, lỗi mới sau QA |
| Ổn định | OOM, crash, restart, lặp, tràn slot, kết thúc do giới hạn, warning, bộ nhớ đỉnh, p50/p95 thời gian chương. Báo thêm prefill/decode để chẩn đoán |

**Đạt vận hành** khi đồng thời thỏa cả ba điều kiện sau trên cùng máy và cùng vòng đo.

1. Throughput hybrid T/G ≥ 0,90.
2. Tỷ lệ token cloud T/A ≤ 0,15 hoặc T/A ≤ G/A. Ghi rõ nếu chỉ đạt nhờ so với G nhưng vượt 15%. Đây là chi phí token tương đối, không suy thành tiền.
3. Tỷ lệ CJK được cloud dịch thay của T không vượt G, không OOM, không còn lỗi runtime hay usage chưa rõ.

Mẫu số thiếu hoặc bằng 0 thì chưa đủ bằng chứng. Ví dụ, T đạt 92% tốc độ G, T/A bằng 16% và G/A bằng 17% thì đạt hai điều kiện đầu. Nếu T cần dịch thay 4% nguồn trong khi G chỉ cần 1%, kết quả vẫn trượt điều kiện thứ ba.

Đối chiếu thêm các mốc lịch sử local ≥ 7,5, hybrid ≥ 8,0, A − H ≤ 1,0 và lỗi H ≤ A theo từng sách. Tỉ lệ tốc độ cũ dùng L0 legacy làm mẫu số. Thiết kế này dùng G easy-v2, không được ghi là đã qua cổng phát hành cũ. Báo riêng trường hợp cả hai model cùng yếu. Không tự động đổi mặc định khi qua thử nghiệm.

| Kết quả | Quyết định đề xuất |
|---|---|
| L và H không kém, vận hành đạt, 40 chương ổn định | Xem xét cho phép chọn Hy trên máy/thể loại đã đo, chưa cần train |
| H tốt nhưng L kém hoặc cloud cứu nhiều | Giữ Gemma, định vị lỗi gốc trước khi cân nhắc adapter |
| Chất lượng đạt nhưng chậm hoặc thiếu bộ nhớ | Tối ưu offload và batch trên dev hoặc sàng lọc Hy 7B |
| Lỗi chủ yếu ở thuật ngữ, văn phong có quy luật | Thử glossary và prompt trên dev trước, sau đó mới cân nhắc LoRA 1.8B/7B |
| Mất mạch, đảo nghĩa, cắt câu, bỏ đoạn | Kiểm tra template, slot và chia đoạn, dừng đề xuất thay model nếu lỗi còn lặp |

## 9. Điểm tích hợp, bằng chứng và kiểm thử

### 9.1. Ranh giới thay đổi khi triển khai

- [Runner](../../../src/dich_truyen_agent/orchestrator/runners/llama_server.py) quản lý model, server, sampler và telemetry. Xác thực tắt MTP và LoRA thực sự sau khi hợp nhất biến môi trường. Nếu backend bỏ qua tham số, dừng ở Gate 0. Kiểm tra ánh xạ CJK bias bằng fixture có Hán tự, dấu Việt, số và tên Latin. Ghi số ID chặn và tác dụng thực, không dựa riêng vào số lượng ID.
- [Planner](../../../src/dich_truyen_agent/orchestrator/easy_prompt.py) và [hybrid.py](../../../src/dich_truyen_agent/orchestrator/hybrid.py) truyền cùng profile đến lần dịch đầu, continuation, retry note và repair. Giữ hợp đồng patch, không gửi nội dung QA qua template chỉ biết dịch. Bản G không đổi hành vi.
- [Live runner](../../../tools/hybrid_benchmark/v2120/live_runner.py) có đường gọi dùng trực tiếp `16384` và `EASY_SAMPLING`. Tách cấu hình dùng chung giữa phép đo và đường vận hành, ghi request hiệu dụng. Không cho nhánh dự phòng tự tái sinh L bằng prompt Gemma hoặc lấy H0 thay L. Thêm suite riêng và bộ tính chênh theo cặp, không sửa điểm lịch sử.
- [Streaming QA](../../../src/dich_truyen_agent/orchestrator/streaming_qa.py) giữ một luồng ghi. Chỉ đọc kết quả sau drain và xác nhận hash đã audit. Không ghi đè snapshot khi resume. Các lượt agy dùng harness native, giữ quota floor và `useG1Credits=false`. Không gọi dịch qua API ngoài. Chỉ dừng server thuộc run và xác nhận đã dừng sau mỗi đợt.

### 9.2. Khối lượng chạy, hiện vật và khôi phục

Vòng chính trên Windows cần 90 lượt chương local và 135 lượt chương vận hành, tổng 225 lượt sinh cấp chương trước retry. Ở mức tối đa có 405 bản cần chấm trên 45 vị trí nếu D, L, H0, H của cả hai model và A đều khác nhau. Hai phiếu độc lập mỗi bản tương ứng tối đa 810 phiếu trước phân xử. Đây là số phiếu, không phải số lượt gọi API. Vòng 40 thêm 200 lượt chương nếu được mở. Dev, pilot, Mac và các lần thử tương thích tính riêng.

Sau pilot, dự phóng thời gian và token theo CJK thực tế, tỷ lệ bản trùng hash và phân xử. Trước Gate 3 cập nhật dự phóng bằng chi phí chấm của Gate 2. Đối chiếu quota, báo riêng phần chấm, phần vận hành và thời gian chờ. Không tự bớt chương hoặc bỏ lượt chấm thứ hai để lách giới hạn. Nếu không đủ quota thì tạm dừng có checkpoint.

| Hiện vật riêng trong thư mục run | Nội dung bắt buộc |
|---|---|
| `manifest.json`, `freeze.json`, `receipts/` | Phạm vi và quyền mở, commit, digest đầu vào, model và runtime, profile, seed, rubric, grader, hạn mức sửa, tiêu chí, trạng thái từng cổng |
| `events.jsonl` | Run, máy, vòng, block, nhánh, chương, span, attempt, phase, thời điểm, request digest, usage, kết thúc, lỗi, mã lý do retry |
| `artifacts/`, `lineage.jsonl` | Hash D/L/H0/H/A, source offsets, glossary và tail đầu vào, nguồn sinh, loại sửa, promote, audit và snapshot |
| `blind/`, `ratings/` | Ánh xạ nhãn riêng, phiếu độc lập, phân xử, mã lỗi và vị trí. Không đưa khóa vào prompt chấm |
| `metrics.json`, `decision.json` | Mẫu số và độ phủ, điểm theo cặp, khoảng, chi phí, tốc độ, số đo máy, lý do dừng và quyết định theo từng cổng |

Ghi ý định trước khi gọi, kết quả sau khi kiểm schema và commit giao dịch. Resume chỉ cùng freeze digest, dữ liệu đầu vào, máy, nhánh và lịch sử tiền nhiệm. Dùng khóa duy nhất theo run, block, nhánh, chương, phase, span và attempt. Đối chiếu journal với hash đã promote trước khi phát lại. Không tính đôi token hoặc thời gian. Nếu không biết cuộc gọi đã tiêu token chưa, ghi unknown và chặn kết luận chi phí. Lệch fingerprint thì tạo lượt mới. Mẫu đã dùng để chỉnh trở thành dev.

**Báo cáo công khai trong repo** chỉ chứa tổng hợp dưới `docs/benchmarks/`, phiên bản, digest, phạm vi, so sánh từng máy, trường hợp thất bại, khoảng bất định và quyết định. Không đưa nội dung truyện, bản dịch, prompt thực, khóa chấm, đường dẫn máy hoặc thông tin tài khoản vào Git.

### 9.3. Kiểm thử bắt buộc trước khi xin chạy GPU

- Fixture manifest phải đếm đúng 9 × 5 vị trí, phân biệt pilot 17 chạy/5 chấm, giữ hai tập 40 tách biệt. Thử đọc trái vòng qua lookahead, resume, replay, grading, alias và đường dẫn thoát clone. Không đọc byte tập niêm phong qua thao tác hash.
- Chặn model sai hash, kế thừa MTP Gemma, slot nhỏ hơn yêu cầu, sai template, sampler bị bỏ qua và tokenizer chặn dấu Việt. Kiểm tra đoạn dài, phân cảnh, lời thoại, ngoặc lồng, echo, output chạm trần và span thiếu/trùng.
- Mô phỏng JSON lỗi, cứu một phần, note thất bại, thiếu tiền nhiệm, D khác L, H0 trùng H và H xấu hơn H0. Xác minh không thay sản phẩm local bằng cloud. Thử crash giữa promote và commit, resume khi QA đang drain, quota pause và usage không rõ.
- Kiểm thử chấm thiếu cặp, phiếu sai schema, ngoặc false, bất đồng cần trọng tài, note thuần, ngưỡng đúng biên, khoảng cắt biên, mẫu số 0, đếm trùng token, thời gian chồng lấp và điều kiện mở 40. Tái tạo quyết định từ hiện vật đã khóa.
- Chạy kiểm tra offline, pytest, Ruff, đồng bộ harness, privacy và diff theo [hướng dẫn dự án](../../../AGENTS.md) khi có thay đổi mã. Hoàn tất phần CPU trước. Thông báo phạm vi, máy, tải model, quota và điều kiện dừng rồi chờ xác nhận trước từng đợt GPU. Phê duyệt tài liệu chưa cấp quyền chạy thử nghiệm.
