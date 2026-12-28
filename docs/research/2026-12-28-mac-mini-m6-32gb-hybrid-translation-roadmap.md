# Chọn hướng dịch hybrid trên Mac mini M6 32 GB

**Ngày tổng hợp 28/12/2026 · Mốc mã nguồn v2.11.2 · Trạng thái đề xuất, chưa đo trên máy đích**

## Quyết định nên đưa ra trước

**Giữ Gemma 4 26B A4B làm đối chứng, đo trên Mac bằng llama.cpp Metal rồi thử MLX-LM với cùng họ model.** Dùng bản dịch của ba chương Kiếm Lai 5, 84 và 1081 để quyết định có đáng đầu tư tiếp vào MLX-LM hay chuyển trọng tâm sang model khác. Hoãn huấn luyện đến khi biết lỗi nào còn lặp lại sau khi đã cải thiện ngữ cảnh và kiểm tra bản dịch.

Ưu tiên **đúng nghĩa, đủ ý, đúng vai và nhất quán xuyên truyện**. Giữa các cấu hình đạt yêu cầu và có chất lượng tương đương, chọn cấu hình dịch được nhiều chữ nguồn đạt chuẩn hơn mỗi giờ. Theo dõi quota cloud và độ ổn định trong mọi lần đo. Giữ quyền chuyển đoạn khó cho `agy` kể cả khi đã vượt mục tiêu tiết kiệm token.

| Câu hỏi trên máy thực tế | Phép thử quyết định | Hành động tiếp theo |
|---|---|---|
| Mac có chạy ổn bản hiện tại không? | Dịch ba chương đối chứng, đo bộ nhớ, lỗi và khả năng tiếp tục sau khi dừng | Nếu chưa ổn, xử lý tương thích Metal và dung lượng trước khi đổi model |
| MLX-LM có đáng làm backend chính không? | So Gemma 26B trên MLX-LM và llama.cpp, bao gồm công sửa lỗi, chất lượng và tốc độ toàn quy trình | Chọn MLX-LM khi kiểm soát token, cache hoặc khả năng huấn luyện mang lại lợi ích đo được. Nếu chưa có lợi, giữ llama.cpp |
| Có cần đổi model hoặc huấn luyện không? | Chấm mù bản local sau sửa, bản hybrid cuối và bản `agy` thuần trên cùng nguồn | Thử model khác nếu sai nghĩa nhiều. Thử LoRA nếu lỗi văn phong, xưng hô hoặc tuân thủ hướng dẫn lặp lại dù đã đủ ngữ cảnh |

## Bằng chứng và giới hạn

### Những gì dự án đã đo

- [Sàng lọc Kiếm Lai 4–8](../benchmarks/2026-12-24-local-llm-shortlist-kiem-lai.md) ghi nhận Gemma 4 26B đạt **8,05/10**, Gemma 4 12B đạt **7,55** và `agy` đạt **9,15**. Hai bản Gemma cùng đạt 7/10 về ngữ nghĩa. Bản 12B sót 23 chữ Hán ở lần đo trước khi có bộ lọc hiện nay. Cần đo lại trước khi quyết định train.
- [Nghiệm thu hybrid v2.11.1](../benchmarks/2026-12-25-v2111-hybrid-acceptance.md) ghi nhận **6,58 so với 8,79** ở chương 84–85 và **6,07 so với 9,00** trên sáu chương được chấm trong dải 1075–1084. QA cơ học không ghi lỗi nghiêm trọng nhưng người chấm vẫn tìm thấy sai nghĩa, nhầm giới tính và thiếu nội dung. Điểm trên các tập khác nhau không thể dùng để kết luận một phiên bản tốt hơn phiên bản kia.
- [Thử nghiệm v2.11.2 trên chương 1081](../benchmarks/2026-12-25-gemma4-26b-step30-lora-smoketest.md) hoàn thành ba đoạn bằng local, vẫn mất hai dấu phân cảnh liên tiếp. Chưa có điểm chấm mù đủ bộ cho phiên bản này. Thử nghiệm adapter đi kèm chỉ đo khả năng nạp và tốc độ trên RTX 4070 SUPER.

### Những gì đã biết về M6

[Apple công bố](https://support.apple.com/en-us/128108) bản M6 32 GB có GPU 12 nhân, băng thông 170 GB/s và tùy chọn SSD 512 GB. CPU, GPU và macOS dùng chung bộ nhớ. Dung lượng tệp model chỉ là một phần của lượng RAM cần khi chạy.

| Tham khảo ngoài dự án | Kết quả công bố | Cách sử dụng |
|---|---|---|
| [M6 32 GB, LM Studio, văn xuôi Đức và Anh](https://github.com/HDZucht/Mac-Mini-M6-LLM-benchmarks) | Gemma 4 26B QAT khoảng 45–48 token/s, 12B QAT khoảng 18–19 token/s | Có lý do giữ 26B trong vòng thử dù 12B dễ huấn luyện hơn. Mức tăng tốc khi dự đoán trước token thay đổi theo loại văn bản |
| [M6 32 GB, Qwen3.8-27B, nhiều engine](https://github.com/elorente2/bench-mini-m6) | Ở ngữ cảnh 18K, Splash đạt 44,8 token/s và Mirai đạt 39,6 token/s | Hai bản lượng tử hóa khác nhau. Kết quả gợi ý nên đo prompt dài và thời gian đến token đầu tiên |
| [Thử nghiệm cộng đồng với Qwen4 và Splash trên M6 32 GB](https://www.reddit.com/r/Qwen_AI/comments/1ydlwpm/running_qwen435ba3b_on_a_32gb_m6_mac_mini_at_6379/) | Q4_K_M chạy được khi đọc một phần trọng số từ SSD, khoảng 63,5–69,3 token/s ở 20K | Căn cứ để thử tính khả thi. Cần theo dõi áp lực bộ nhớ, swap và tốc độ đọc SSD khi dịch dài |

Các số trên đo tốc độ sinh token ở tác vụ khác. Chưa có cơ sở để suy ra số chương dịch mỗi ngày, chất lượng Trung–Việt hay thời gian huấn luyện trên máy của người dùng.

## Kiến trúc đề xuất ở mức tổng quan

Giữ một bộ điều phối LangGraph trên Mac, một model lớn hoạt động tại một thời điểm và các phiên `agy` độc lập. Dịch tuần tự để chương sau nhận đúng ngữ cảnh đã duyệt. Giữ các cổng kiểm tra, checkpoint, quota, QA và xuất sách hiện có.

| Thành phần | Lợi ích | Đánh đổi |
|---|---|---|
| Backend local có thể thay thế | So sánh các engine trên cùng quy trình, giữ đường quay lại cấu hình cũ | Phải kiểm tra khác biệt về tokenizer, giới hạn đầu ra, bộ lọc và cách báo số liệu |
| Bộ nhớ nhân vật, quan hệ và thuật ngữ theo thời điểm | Giảm nhầm vai, đưa đúng dữ kiện vào từng cảnh, rút ngắn prompt | Một dữ kiện suy đoán sai có thể lan qua nhiều chương. Chỉ lưu lâu dài thông tin có bằng chứng và mốc hiệu lực |
| Local dịch và sửa, `agy` kiểm tra độc lập và dịch lại khi cần | Phát hiện lỗi ngữ nghĩa mà QA cơ học bỏ lọt | Tăng độ trễ và quota. Khi vận hành, kiểm tra cả đoạn rủi ro và một mẫu ngẫu nhiên trong nhóm được cho là sạch |
| Huấn luyện ngoại tuyến từ bản sửa đã duyệt | Có thể cải thiện văn phong và cách dùng thuật ngữ qua nhiều bộ truyện | Chiếm RAM và thời gian dịch, dễ học thuộc. Tách lịch train khỏi lịch dịch, giữ adapter cũ để phục hồi |

### Engine và model nên đưa vào vòng thử

| Thứ tự | Tổ hợp | Ưu điểm | Hạn chế và lý do giữ hoặc loại |
|---|---|---|---|
| 1 | [llama.cpp Metal](https://github.com/ggml-org/llama.cpp/blob/master/docs/build.md) + [Gemma 4 26B QAT GGUF](https://huggingface.co/unsloth/gemma-4-26B-A4B-it-qat-GGUF/tree/main), 14,2 GB | Tái sử dụng runner và bộ lọc hiện có, ít thay đổi nhất | [Runner hiện tại](../../src/dich_truyen_agent/orchestrator/runners/llama_server.py#L346) mặc định giữ expert của 13 lớp đầu trên CPU ở máy 32 GB. Đo với `--llama-n-cpu-moe 0` và xác nhận Metal thực sự hoạt động |
| 2 | [MLX-LM](https://github.com/ml-explore/mlx-lm) + [Gemma 4 26B QAT-aligned](https://huggingface.co/mlx-community/gemma-4-26B-A4B-it-qat-q4_0-mlx-aligned), 15,8 GB | Tùy chỉnh xác suất token, đếm token, quản lý cache và theo dõi từng lượt sinh. Hướng đầu tư dài hạn nếu phép đo ủng hộ | Phải xây bộ lọc theo tokenizer MLX và kiểm tra lại cache. GGUF và MLX khác bản chuyển đổi nên chênh lệch không thể quy hết cho engine |
| 3 | [Splash](https://github.com/incoai/splash) + [Qwen4-35B-A3B](https://huggingface.co/Qwen/Qwen4-35B-A3B) Q4_K_M | Metal chuyên biệt, dự đoán trước nhiều token và đọc chọn lọc bảng n-gram từ SSD | [API Splash](https://github.com/incoai/splash/blob/main/docs/api.md) trả HTTP 400 với `logit_bias` khác rỗng. Phải đo chữ Hán sót và chi phí sửa sau khi thay cơ chế lọc. Chưa có điểm dịch truyện của dự án |
| 4 | llama.cpp + [Hy-MT3-30B-A3B](https://huggingface.co/tencent/Hy-MT3-30B-A3B), [Q4_K_M 19,5 GB](https://huggingface.co/tencent/Hy-MT3-30B-A3B-GGUF/tree/main) | Chuyên dịch, hỗ trợ tiếng Việt, hướng dẫn thuật ngữ và văn phong | Tencent khuyến nghị ngữ cảnh 8.192 token và đầu ra 4.096 token. Cần đo nguy cơ mất mạch thoại khi chia nhỏ. Chưa xác nhận khả năng sửa JSON |

Chỉ mở rộng sang [Mirai/uzu](https://github.com/trymirai/uzu) nếu cần đối chứng model dense hoặc [inferd](https://github.com/Incept5-AI/inferd) nếu Qwen4 có chất lượng tốt nhưng gặp giới hạn với Splash. Với một luồng dịch tuần tự, ưu tiên đo hiệu quả tái sử dụng ngữ cảnh trước khi đầu tư vào các hệ thống phục vụ nhiều yêu cầu đồng thời như [oMLX](https://github.com/jundot/omlx) hay [vLLM-Metal](https://vllm.ai/blog/2026-09-22-vllm-metal-v0-28-0).

## Lộ trình đo và lựa chọn trên máy thật

### 1. Lập mốc đối chứng trên Mac

Chạy v2.11.2 với Gemma 26B GGUF, một luồng, ngữ cảnh 16.384 token. Tắt LoRA và MTP ở lượt đầu để tách ảnh hưởng. Lưu phiên bản macOS, engine, model, lượng tử hóa, cấu hình và trạng thái đầu vào. Dùng bản sao thử nghiệm riêng, không sửa `books/*`. Đo cả lượt khởi động mới và lượt đã có cache.

| Chương lọc nhanh | Điều cần quan sát |
|---|---|
| Kiếm Lai 5 | Chất lượng văn phong, tên và xưng hô ở đầu truyện |
| Kiếm Lai 84 | Độ liền mạch khi chuyển đoạn, đủ ý và đúng chủ thể |
| Kiếm Lai 1081 | Glossary lớn, nguy cơ cụt đầu ra và mất hai dấu phân cảnh liên tiếp |

Mỗi chương phải có tiền nhiệm và snapshot glossary đúng thời điểm như [quy trình Balanced](../superpowers/specs/2026-12-26-v2113-hybrid-balanced-quality-design.md). Dùng phiên dịch và chấm cô lập theo quy ước dự án. Nếu chưa tái lập được đầu vào, đánh dấu phép so sánh chưa hợp lệ.

### 2. Sàng lọc và sửa nguyên nhân gây mất chất lượng

Thử từng tổ hợp theo thứ tự trên. Giữ cùng nguồn, ngữ cảnh, glossary và tiêu chí chấm. Cho phép template phù hợp từng model và ghi lại khác biệt. Chấm mù riêng bản local sau sửa, bản hybrid cuối và bản `agy` thuần. Ghi phần nguồn được cloud dịch thay để tránh đánh giá quá cao model local.

| Hiện tượng lặp lại | Ưu tiên xử lý |
|---|---|
| Cụt câu, thiếu đoạn hoặc mất phân cảnh | Đếm token thật, giữ đủ ngân sách đầu ra, kiểm tra cấu trúc và chia lại theo cảnh |
| Sai xưng hô ở ranh giới đoạn | Kiểm tra đuôi trước, người nói và quan hệ nhân vật trước khi huấn luyện |
| Sai cổ văn hoặc đảo nghĩa dù có đủ ngữ cảnh | Đối chứng model khác và để `agy` kiểm tra các vùng nghi vấn |
| Dịch đúng ý nhưng văn phong máy móc trên nhiều truyện | Thử QLoRA trên các cặp nguồn và bản sửa đã duyệt |
| Chất lượng đạt nhưng chậm | Đo riêng thời gian đọc prompt, sinh văn xuôi, sửa và chuyển cloud. Tối ưu khâu tốn nhiều thời gian nhất |

### 3. Chỉ huấn luyện khi xác định được lỗi cần học

**Ưu tiên [Gemma 4 12B IT QAT MLX](https://huggingface.co/mlx-community/gemma-4-12B-it-qat-4bit/tree/main) trước**, bản khoảng 11 GB. Model dense có điểm nền đáng thử và dư địa bộ nhớ cao hơn 26B. Kiểm tra khả năng nạp, huấn luyện và nạp lại adapter trên phiên bản MLX-LM thực tế. [Nghiên cứu 12B trước đây](2026-12-26-dense-model-sft-feasibility-and-local-training.md) ước tính trên CUDA, không dùng số giờ hoặc giới hạn VRAM đó để dự báo M6.

QLoRA giữ trọng số nền đã lượng tử hóa và chỉ cập nhật adapter nhỏ. RAM còn phải chứa các giá trị trung gian, gradient, trạng thái bộ tối ưu và logits. Với [vocabulary 262.144 của Gemma 12B](https://huggingface.co/google/gemma-4-12B-it/blob/main/config.json), riêng một tensor logits BF16 ở 8.192 token, batch 1 đã chiếm 4 GiB. Dung lượng model khi suy luận không đủ để kết luận có train được ở 8K.

- **Thử bộ nhớ** với batch 1, rank 8, một số lớp cuối, gradient checkpointing và mẫu ngắn hoàn chỉnh. Đo cả bước cập nhật trọng số và validation. Tăng từ 1K lên 2K rồi 4K khi ổn định. Chỉ thử 8K nếu còn dư địa. Theo dõi Memory Pressure, mức tăng swap, bộ nhớ đỉnh và thời gian mỗi bước.
- **Thử chất lượng** với rank 16 sau khi có mốc 12B chưa train trên cùng backend. So sánh trên dữ liệu độc lập. Không chọn adapter chỉ vì loss giảm. Nếu có giá trị, thử 26B với attention trước, giữ nguyên router và các expert được định tuyến theo [khuyến nghị Gemma](https://gemma.ai/tuning/best-practices/). Adapter 12B không dùng chung cho 26B.
- **Bảo toàn mẫu** trong [dataset Phase 3](2026-12-26-phase3-gcp-build-report-and-resume-runbook.md#L54) gồm 2.419 mẫu train và 101 mẫu validation, trung vị ước tính 7.165 token. [Trainer MLX-LM](https://github.com/ml-explore/mlx-lm/blob/main/mlx_lm/tuner/trainer.py) cắt phần cuối mẫu quá dài. Phải gióng lại nguồn và bản dịch, đếm bằng tokenizer đích, giữ đầy đủ phần trả lời và [tách chương nghiệm thu](../../tools/phase3_sft/holdout.py). [Mask prompt](https://github.com/ml-explore/mlx-lm/blob/main/mlx_lm/LORA.md) chỉ loại phần hướng dẫn khỏi phép tính loss.

### 4. Khóa cấu hình và nghiệm thu

Theo [đặc tả Balanced, mục 4 và 9](../superpowers/specs/2026-12-26-v2113-hybrid-balanced-quality-design.md), dùng **17 chương Kiếm Lai để phát triển**, sau đó khóa cấu hình trước khi mở **12 chương Kiếm Lai và 10 chương Cẩu Tại độc lập**. Xác minh các dải đề cử chưa được dùng để chỉnh model. Nếu đã dùng kết quả để tinh chỉnh thì phải chọn lại tập độc lập. Báo riêng từng nhóm, không bù điểm giữa hai truyện.

| Tiêu chí đổi mặc định | Mục tiêu của thiết kế Balanced, chưa phải kết quả |
|---|---|
| Tính toàn vẹn | 39/39 chương có kết quả hợp lệ cho ba nhánh, xử lý thông báo tác giả theo nhãn đã khóa. Không lưu bản cụt, mất đoạn, mất phân cảnh hay sai tên đã khóa được xác nhận |
| Chất lượng | Local sau sửa ≥ 7,5/10, hybrid cuối ≥ 8,0/10, điểm agy trừ hybrid ≤ 1,0 |
| Tốc độ | Chữ Hán nguồn hoàn tất mỗi giây ≥ 80% mốc v2.11.2 trên cùng Mac cho Kiếm Lai và ≥ 90% cho Cẩu Tại. Tính cả lần thử lại, mining, sửa và chuyển cloud. Báo riêng thời gian chờ quota hoặc duyệt |
| Quota | Tổng token agy trong lượt hybrid ≤ 15% so với agy thuần trên cùng phạm vi. Tính cả kiểm tra cloud nếu dùng khi vận hành. Tách chi phí chấm mù thí nghiệm |
| Vận hành | Thử dừng và tiếp tục từ checkpoint, xác nhận không đổi cấu hình ngầm hoặc ghi vượt phạm vi. Báo số chương làm lượt tự động tạm dừng |

Nếu chất lượng đạt nhưng chưa đạt tốc độ hoặc quota, giữ cấu hình ở chế độ thử nghiệm và đo nguyên nhân trước khi đổi mặc định. Thử từng tối ưu cache, kích thước đoạn và dự đoán trước token. Chấm lại khi đầu ra có thể thay đổi.

## Phiếu ghi kết quả vòng đầu

Dùng một bản sao bảng này cho từng chương và từng trạng thái cache. Ghi “chưa đo” khi engine không cung cấp số liệu. Không ghi nội dung truyện vào báo cáo.

| Tổ hợp | Điểm local / hybrid / agy | Lỗi nghĩa, tên, thiếu ý | CJK nguồn/giờ | Token agy / % nguồn agy dịch thay | RAM đỉnh / tăng swap | Quyết định |
|---|---|---|---|---|---|---|
| Gemma 26B · llama.cpp | — | — | — | — | — | Mốc đối chứng |
| Gemma 26B · MLX-LM | — | — | — | — | — | Chưa đo |
| Qwen4 · Splash | — | — | — | — | — | Chưa đo |
| Hy-MT3 · llama.cpp | — | — | — | — | — | Chưa đo |
| Gemma 12B · MLX-LM trước/sau LoRA | — | — | — | — | — | Khi cần huấn luyện |

**Đầu ra cần có sau vòng đầu** là một cấu hình đối chứng chạy ổn trên M6, danh sách lỗi còn lặp lại và tối đa hai ứng viên để đo sâu. Nếu cải thiện ngữ cảnh đã giải quyết phần lớn lỗi, dành thời gian cho nghiệm thu và vận hành trước khi đầu tư vào LoRA.
