# Chọn model dịch Trung → Việt và hướng tinh chỉnh trên Windows, Mac

**Tổng hợp ngày 31/12/2026 · Phạm vi dịch tiểu thuyết dài · Ưu tiên chất lượng trước tốc độ**

**Kết quả cập nhật ngày 01/01/2027.** Hy-MT3-30B-A3B đã qua smoke trên Windows, trượt dev và dừng ở vòng thử prompt T20-R1 vì cả ba cấu hình có ngữ cảnh đều thiếu độ phủ hợp lệ. Giữ Gemma 4 26B-A4B QAT làm mốc của project. Các phần dưới ghi lại giả thuyết và phương án ban đầu. T20-R1 có phạm vi 30B trên Windows. [Kết quả T20-R1](../benchmarks/2027-01-01-hy-mt3-t20-r1-potential.md)

Bản thiết kế đối chứng 30B quy định cách đo chất lượng local, chất lượng sau cloud QA và chi phí vận hành. Dữ liệu thu được thuộc các vòng smoke và dev trên Windows. [Bản thiết kế đối chứng 30B](../superpowers/specs/2026-12-31-hy-mt3-30b-a3b-vs-gemma4-benchmark-design.md)

## 1. Bằng chứng công khai nói được gì?

Đọc [bảng TinyTranslate](https://dkaraush.github.io/tinytranslate/benchmark.html) theo hàng nguồn `zh`, cột đích `vi`, tập FLORES-200. Để tái lập, dùng [bản HTML đã đối chiếu](https://github.com/dkaraush/tinytranslate/blob/7a5531ca12c0712394664dd7dc9f94d888c9a6c5/benchmark.html), lấy `report.models[id].panels[metric + "_flores"].cells["zh-vi"]`. Mỗi ô lưu điểm và số mẫu. SHA-256 của trang đã đọc là `965dbe0b9666a0d803b929a2515d75dbfc68fc7e432b61043aa45ecd079462da`.

| Model | MetricX ↓, 200 mẫu | COMET-22 × 100 ↑, 200 mẫu | Gemma 4 chấm ↑, 5 mẫu | Vai trò đề xuất |
|---|---:|---:|---:|---|
| [Hy-MT3 30B-A3B](https://huggingface.co/tencent/Hy-MT3-30B-A3B) | 1,569 | 89,26 | 100,0 | Đo năng lực trước fine-tune |
| [Hy-MT3 7B](https://huggingface.co/tencent/Hy-MT3-7B) | 1,709 | 89,16 | 99,8 | Ứng viên tinh chỉnh chủ lực |
| [TranslateGemma 12B](https://huggingface.co/google/translategemma-12b-it) | 1,785 | 88,54 | 97,4 | Thử trên Mac nếu văn phong tốt hơn |
| [Hy-MT3 1.8B](https://huggingface.co/tencent/Hy-MT3-1.8B) | 1,911 | 88,57 | 90,0 | Thử dữ liệu và quy trình LoRA đầu tiên |
| [TranslateGemma 4B](https://huggingface.co/google/translategemma-4b-it) | 2,022 | 87,89 | 96,0 | Đối chứng khác họ |
| [TinyTranslate](https://github.com/dkaraush/tinytranslate) | 2,044 | 88,26 | 98,0 | Bản dịch đối chiếu trên CPU |
| [Apple Translate](https://developer.apple.com/documentation/translation) | 2,051 | 88,11 | 85,6 | Chưa thấy quy trình tinh chỉnh công khai phù hợp |
| [Mozilla Bergamot](https://github.com/mozilla/translations) | 2,771 | 86,89 | 82,2 | Có công cụ huấn luyện, ưu tiên thấp |
| [Google ML Kit](https://developers.google.com/ml-kit/language/translation) | 6,561 | 76,91 | 75,6 | Chưa thấy quy trình tinh chỉnh công khai phù hợp |

Hy 7B chỉ cách 30B khoảng 0,10 điểm COMET trên mẫu này. Chưa có phân phối điểm từng câu để kết luận hai bản ngang nhau. Cột chấm bởi Gemma 4 có năm mẫu mỗi chiều. **Gemma 4 ở cột này là giám khảo.** Bảng thiếu bản dịch của Gemma 4 26B QAT, thiếu thước đo liên chương, tên Hán Việt, xưng hô, điển tích và chi phí sửa lỗi. Chưa xác nhận các checkpoint trong bảng dùng đúng bản lượng tử hóa sẽ chạy trên máy.

### Mốc nội bộ cần giữ đúng phiên bản

- [Sàng lọc Kiếm Lai](../benchmarks/2026-12-24-local-llm-shortlist-kiem-lai.md) ghi nhận Gemma 4 26B đạt 8,05/10, Gemma 4 12B đạt 7,55, HY-MT1.5-7B đạt 3,55. HY-MT1.5 và Hy-MT3 là hai thế hệ khác nhau.
- [Đối chứng Long Tạng, easy-v1](../benchmarks/2026-12-30-qwen4-vs-gemma4-v2120-benchmark.md) ghi nhận Gemma 8,11 và Qwen4 7,08 trên năm chương được chấm. Việc sửa tokenizer và offload có ảnh hưởng lớn đến độ sạch, tốc độ.
- [Nghiệm thu easy-v2 và Streaming QA](../benchmarks/2026-12-30-v2131-streaming-qa-acceptance.md) báo local 7,59–8,08, hybrid 8,20–8,50, token cloud bằng 14,10–15,22% nhánh agy. Một số nhóm trượt cổng về lỗi, ngoặc, khoảng cách hoặc chi phí. Tập liên tục cũ vẫn đóng. Cần chạy lại Gemma trên chính mẫu đối chứng mới.

## 2. TinyTranslate đáng dùng ở đâu?

**Đã kiểm tra trên Windows.** Ở revision [7a5531c](https://github.com/dkaraush/tinytranslate/tree/7a5531ca12c0712394664dd7dc9f94d888c9a6c5), đã đối chiếu các blob và nạp thành công WebAssembly một luồng cùng năm gói `core`, `zh`, `zh_in`, `vi`, `vi_out` bằng Node.js trên CPU. Tổng tải nén 44,44 MiB. Phép thử chỉ xác nhận khởi tạo bộ dịch. Tốc độ, RAM đỉnh và chất lượng tiểu thuyết chưa đo.

[Runtime Rust](https://github.com/dkaraush/tinytranslate/blob/7a5531ca12c0712394664dd7dc9f94d888c9a6c5/src/lib.rs) dùng TTPACK03, có [C API](https://github.com/dkaraush/tinytranslate/blob/7a5531ca12c0712394664dd7dc9f94d888c9a6c5/include/tinytranslate.h). Có thể bọc bằng thư viện native riêng. Runner GGUF hiện tại không nạp trực tiếp định dạng này. Gói thực có `max_len=512`, thân nguồn tối đa 480 token, mục tiêu gom đoạn 520 ký tự, beam mặc định 4. [Bộ chia đoạn](https://github.com/dkaraush/tinytranslate/blob/7a5531ca12c0712394664dd7dc9f94d888c9a6c5/src/tg_html.rs) có thể gom nhiều đoạn ngắn, nhưng mỗi lần giải mã độc lập. Cờ giới tính và độ trang trọng chỉ mô tả một phần quan hệ trong lời thoại.

1. **Ưu tiên thử đối chiếu cho QA.** Chạy CPU trên vùng rủi ro từ [qa_alignment.py](../../src/dich_truyen_agent/orchestrator/qa_alignment.py), đo số lỗi thật phát hiện thêm, cảnh báo sai, độ trễ và token cloud tăng thêm. Bất đồng ngữ nghĩa cần người hoặc QA song ngữ xác minh. Không tự động thay câu của bản chính bằng câu đối chiếu.
2. **Thử dịch nháp hoặc phân luồng sau.** Khóa thuật ngữ bằng placeholder, kiểm tra vị trí, số lần và cách khôi phục. Giới hạn mã emoji 32 và liên kết độc lập 16 mỗi đoạn cần được thử với tên lặp. Chỉ có lợi về tốc độ khi tổng thời gian biên tập, dịch lại và kiểm tra giảm. Cần chấm riêng tính liền mạch ở ranh giới.
3. **Hoãn tự xây trainer.** Đọc tensor thực theo [format.rs](https://github.com/dkaraush/tinytranslate/blob/7a5531ca12c0712394664dd7dc9f94d888c9a6c5/src/format.rs) cho thấy 10 adapter encoder Trung và 5 adapter decoder Việt, rank 128, chiều 640. Kể cả norm, hai phía lần lượt có 1.644.800 và 822.400 tham số. [DepthLoRA](https://github.com/dkaraush/tinytranslate/blob/7a5531ca12c0712394664dd7dc9f94d888c9a6c5/src/model.rs#L249-L268) dùng RMSNorm và SiLU, ma trận up/down đã ở Q4. Đây là adapter phi tuyến riêng. Chưa thấy checkpoint gốc độ chính xác cao, trainer và công cụ xuất lại pack trong revision đã xem. Phải tái hiện tokenizer, forward, kiểm tra sai lệch so với Rust rồi mới thử cập nhật decoder Việt, sau đó hai phía và đo lại sau đóng gói. Giải lượng tử không phục hồi độ chính xác đã mất.

Tác giả ghi [Apache 2.0 cho cả mã lẫn model](https://github.com/dkaraush/tinytranslate#license). Khi phân phối lại, kiểm tra nghĩa vụ kèm giấy phép, thông báo và thay đổi theo [điều 4](https://www.apache.org/licenses/LICENSE-2.0). Quyền sử dụng dữ liệu truyện cần được kiểm tra riêng.

## 3. Hy-MT3 và TranslateGemma trên hai máy

Máy Windows đã kiểm tra có i7-14700F, RTX 4070 SUPER 12 GB, RAM 64 GB và WSL2 Ubuntu 24.04. Mac mini M6 32 GB là cấu hình đích đã trao đổi, chưa đo trực tiếp. Mọi cấu hình dưới đây là **điểm khởi đầu cho thử nghiệm**. Dung lượng file chỉ phản ánh trọng số lưu trữ.

### Hy-MT3

[Tencent](https://github.com/Tencent-Hunyuan/Hy-MT3) phát hành checkpoint Apache 2.0, template cho thuật ngữ, văn phong, ngữ cảnh, delimiter và cấu trúc. Cần kiểm tra riêng khả năng trả JSON patch của project. Theo [model card](https://huggingface.co/tencent/Hy-MT3-30B-A3B), context dịch khuyến nghị 8.192, đầu ra 4.096. Model 30B-A3B dùng sampler khác hai bản dense.

| Bản | Kiến trúc và trọng số BF16 xấp xỉ | Thử trên Windows | Thử trên Mac |
|---|---|---|---|
| [1.8B](https://huggingface.co/tencent/Hy-MT3-1.8B/blob/main/config.json) | HunYuanDenseV1, 32 lớp, 3,58 GB | NF4 QLoRA, rank 16, 2K rồi 4K | LoRA BF16 hoặc MLX 8-bit, 4K rồi 8K nếu đủ RAM |
| [7B](https://huggingface.co/tencent/Hy-MT3-7B/blob/main/config.json) | HunYuanDenseV1, 32 lớp, 15,01 GB | NF4 QLoRA, rank 8–16, 1K rồi 2K | MLX 4-bit, rank 16, 2K rồi 4K, thử 6-bit sau |
| [30B-A3B](https://huggingface.co/tencent/Hy-MT3-30B-A3B/blob/main/config.json) | HYV3 MoE, 128 expert, khoảng 60 GB | Đo GGUF Q4_K_M với CPU offload | Đo cùng GGUF bằng Metal, theo dõi swap |

[Hướng dẫn training của Tencent](https://github.com/Tencent-Hunyuan/Hy-MT3/blob/b163a1fc94a53895259ade29bf06b92d471c65e8/train/README.md) có DeepSpeed, LLaMA-Factory, LoRA và merge. Cấu hình LoRA ZeRO-2 không offload nêu tối thiểu 1 × 24 GB, 1 × 80 GB và 8 × 80 GB tương ứng. **Cả hai máy đều nằm ngoài các cấu hình tham khảo đó.** Các đề xuất giảm bộ nhớ cần được chứng minh bằng một vòng train thực.

- Windows dùng [Transformers HunYuanDenseV1](https://huggingface.co/docs/transformers/model_doc/hunyuan_v1_dense) và [PEFT + bitsandbytes](https://huggingface.co/docs/peft/developer_guides/quantization). Thử batch 1, tích lũy 8–16, gradient checkpointing, chỉ các projection Q/K/V/O. Với 7B và rank 16, bốn projection trên 32 lớp có khoảng 13,63 triệu tham số adapter. So với [cấu hình Tencent](https://github.com/Tencent-Hunyuan/Hy-MT3/blob/main/train/llama_factory_support/hy_dense_7b_lora_sft.yaml), đây là thay đổi đáng kể.
- Mac có [mã HunYuanDenseV1 trong MLX-LM](https://github.com/ml-explore/mlx-lm/tree/bd0c171d51c5791b9640688ae23b915cf3fdf4b5/mlx_lm/models/hunyuan_v1_dense) và các bản cộng đồng [1.8B](https://huggingface.co/netprojects/Hy-MT3-1.8B-MLX-4bit), [7B](https://huggingface.co/netprojects/Hy-MT3-7B-MLX-4bit). Kiểm tra [trainer LoRA](https://github.com/ml-explore/mlx-lm/blob/main/mlx_lm/LORA.md) nhận đúng tầng, có gradient, cập nhật trọng số, lưu và nạp lại được. Chưa xác nhận adapter PEFT và MLX đổi qua lại trực tiếp.
- Trên cả hai máy, đo một bước forward, backward, optimizer, validation ở độ dài đích, sau đó thử 50–100 bước. Ghi bộ nhớ đỉnh, swap, tốc độ, loss và so đầu ra trước/sau merge, lượng tử hóa và xuất GGUF. Chỉ tăng sequence khi chuỗi trả lời còn nguyên và không có áp lực bộ nhớ kéo dài.

### TranslateGemma

[4B](https://huggingface.co/google/translategemma-4b-it) và [12B](https://huggingface.co/google/translategemma-12b-it) thuộc Gemma 3 đa phương thức. Kiểm tra [điều khoản Gemma](https://gemma.ai/resources/terms/) và quyền tải, dùng đúng processor/template, đóng băng vision khi thử tác vụ chữ. Có bản MLX cộng đồng [4B](https://huggingface.co/mlx-community/translategemma-4b-it-4bit) và [12B](https://huggingface.co/mlx-community/translategemma-12b-it-4bit). Ưu tiên 4B để so sánh nếu Hy gặp lỗi văn phong. Chỉ tăng lên 12B khi mẫu truyện cho thấy lợi ích, vì trọng số BF16 khoảng 24,37 GB trước khi tính bộ nhớ training. Xem thêm [roadmap Mac](2026-12-28-mac-mini-m6-32gb-hybrid-translation-roadmap.md).

## 4. Dữ liệu có thể tái sử dụng và nguy cơ rò rỉ

Đã kiểm checksum hai file so với manifest Phase 3 và đếm metadata theo cặp sách, chương. [Trình dựng dữ liệu](../../tools/phase3_sft/build_dataset.py) hiện tạo mẫu hội thoại cho Gemma. Trong 2.520 mẫu có 2.419 train và 101 validation, gồm tổng cộng 2.400 mẫu dịch và 120 mẫu sửa JSON. Trung vị 7.165 token ước tính theo cách đếm cũ.

| Mẫu dịch thuộc train | Số mẫu |
|---|---:|
| Kiếm Lai | 1.155 |
| Cẩu Tại | 1.014 |
| Kiếm Đạo Đệ Nhất Tiên | 58 |
| Vạn Cổ Đệ Nhất Thần | 34 |
| Khai Cục Hoang Cổ Thánh Thể | 27 |
| Thiên Công Khai Vật | 15 |
| **Tổng** | **2.303 mẫu từ 1.870 chương** |

Hai truyện đầu chiếm 94,2%. Có 8/15 chương dev Cẩu Tại, 8/15 chương eval Cẩu Tại và 5/5 chương Kiếm Đạo của v2.13.1 xuất hiện trong các mẫu dịch train. Điều này ảnh hưởng việc đánh giá model học từ tập này về sau. Việc xuất hiện trong file train chưa chứng minh một model nguyên bản đã học các chương đó.

**Trước khi fine-tune**, lập danh sách loại trừ theo định danh nguồn và bản trùng, gồm [holdout Phase 3](../../tools/phase3_sft/holdout.py), các bộ đánh giá cũ, mới và nguồn ngữ cảnh liên quan. Tách theo sách/chương trước khi chia đoạn. Dành riêng một đầu truyện hoàn toàn ngoài training. Không đưa văn bản, lời sửa hoặc glossary trích từ tập chấm vào train hay validation.

Gióng các cặp Trung–Việt đã duyệt, kiểm tra thiếu/thừa, số, tên, cảnh và lời thoại. Lưu nguồn gốc, trạng thái duyệt, thể loại, glossary và ngữ cảnh có sẵn tại thời điểm dịch. Render riêng theo tokenizer đích. Nếu vượt giới hạn, chia lại cả hai phía đồng bộ. Loại mẫu patch JSON khỏi lượt dịch đầu. Thử 2.000–5.000 cặp sạch trước khi mở rộng. Chưa đo được số cặp đạt chuẩn sau gióng.

**Điều kiện tiếp tục.** Chỉ mở rộng khi chấm mù trên sách chưa thấy cho kết quả tốt hơn bản gốc, không tăng lỗi nghĩa nặng và còn giữ lợi ích sau khi xuất sang runtime thật. Nếu mục tiêu là chất lượng cuối, so thêm với Gemma hiện hành sau cùng mức QA. Loss giảm hoặc điểm FLORES cao không đủ để quyết định thay model.
