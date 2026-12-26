# Thiết kế v2.11.3 — Nâng chất lượng dịch hybrid trên Gemma 4 26B A4B

**Ngày** 26/12/2026 · **Trạng thái** Đã chốt phạm vi thiết kế, chưa triển khai · **Phạm vi** Đợt 0, 1 và 2 của lộ trình nâng chất lượng không fine-tuning. [Kế hoạch triển khai](../plans/2026-12-26-v2113-hybrid-balanced-quality.md).

## 1. Quyết định và mục tiêu

Một người dịch cả bộ truyện cần chạy liên tục hàng nghìn chương, đọc được bản xuất trên Kindle và biết phần nào thực sự do máy local xử lý. Bản dịch không được lưu chính thức khi đã biết nó bị cắt, mất phân cảnh hoặc dùng sai tên đã khóa. Một cách xưng hô có thể đúng trong ngữ cảnh không nên khiến hệ thống dịch lại cả chương.

**Chọn Balanced thiên về chất lượng, một engine hybrid và hai cấu hình.** Đo mốc v2.11.2 trước. Sau đó thay chính sách kiểm tra, rồi tối ưu dữ liệu đưa vào Gemma và kích thước đoạn dịch. Đo riêng từng thay đổi. Giữ `legacy` làm đối chứng và đường quay lại. Chỉ chuyển mặc định của lượt chạy mới sau khi đạt điều kiện ở mục 9. Các tham số và ngưỡng trong thiết kế là lựa chọn kỹ thuật đề xuất theo quyền tự quyết được giao.

### 1.1. Căn cứ

- [Nghiệm thu v2.11.1](../../benchmarks/2026-12-25-v2111-hybrid-acceptance.md) ghi nhận 6,58/10 ở chương 84–85 và 6,07/10 trên sáu chương mẫu của lát cắt dài. Các lần nghiệm thu khác nhau về model agy, glossary và số chương agy dịch thay. Điểm này chưa xác định chất lượng của v2.11.2.
- [Nghiệm thu v2.11.2](../../benchmarks/2026-12-25-gemma4-26b-step30-lora-smoketest.md#L24) chỉ xác nhận chương 1081 chạy qua ba chunk, không chuyển agy, mất hai dấu phân cảnh liền nhau. Chưa có điểm chấm mù đủ bộ. Từ bản này local mới bỏ `note` trong glossary rút gọn.
- [Đặc tả v2.11](2026-12-24-hybrid-llama-server-architecture-design.md#L221) cho phép một số lỗi tồn dư sau sửa. [Chính sách v2.11.2](2026-12-25-v2112-mechanical-hardening-and-step30-lora-gate-design.md) giữ số dấu phân cảnh thiếu ở mức chẩn đoán. Bản mới thay các quy tắc đó riêng cho `balanced`.
- Kiểm tra với dữ liệu giả cho thấy `魏檗` và `崔瀺` có thể bị tách đôi. Tên hai chữ chưa canonical có thể bị bỏ qua hoàn toàn. Tên canonical đúng 1/17 lần vẫn có thể đạt. Đây là ca hồi quy cho đợt 1, không phải số liệu tỷ lệ lỗi trên toàn bộ truyện.

### 1.2. Các phương án đã cân nhắc

| Phương án chất lượng | Lợi ích | Chi phí hoặc rủi ro |
|---|---|---|
| Chuyển agy cho mọi cảnh báo còn lại | Đơn giản, ưu tiên kiểm tra lại | Dương tính giả làm tăng token và có thể đổi những câu vốn đúng |
| **Balanced** | Chặn lỗi có bằng chứng, chỉ sửa vùng xác định được, giữ cảnh báo mơ hồ cho QA | Cần phân loại bằng chứng và ghi quyết định rõ ràng |
| Luôn thử lại local nhiều lần | Giảm lượt agy | Cùng model có thể lặp lại lỗi và làm chậm cả bộ |

| Cách tích hợp | Đánh đổi | Quyết định |
|---|---|---|
| Thay trực tiếp engine hiện tại | Ít nhánh, khó phát lại và khôi phục chính sách cũ | Loại |
| Tách `hybrid-v2` | Cô lập tốt, nhân đôi vòng dịch, quota và phục hồi | Loại |
| **Một engine, hai profile** | Dùng chung vòng đời workspace, kiểm thử được từng chính sách, cần giữ tương thích của legacy | Chọn |

### 1.3. Giới hạn

Giữ nguyên model, GGUF, MTP, KV-cache q8_0, cấu hình MoE, `temperature=0.2`, `top_p=0.95`, `top_k=64`, `min_p=0.05`, logit bias khi dịch và chế độ reasoning của đối chứng. Không thêm lượt model cho mỗi chunk sạch. Giữ các tùy chọn MTP/LoRA hiện có của người dùng. Không dùng API LLM bên ngoài. Chỉ dùng runner local loopback và phiên dịch agy hiện có.

V2.11.3 không có gióng đoạn song ngữ bằng quy hoạch động, semantic audit, thẻ cảnh sinh bằng model, BM25, từ điển ngoài, thay sampler hoặc huấn luyện. Các việc đó thuộc đợt 3 trở đi. V2.11.3 chỉ phát hiện dấu hiệu mất ý qua tín hiệu kết thúc, cấu trúc, độ dài và tên. Không tuyên bố phát hiện được mọi câu bị bỏ, đảo nghĩa hay sai chủ thể. Không biến một dự đoán giới tính thành dữ kiện bền vững.

## 2. Giao diện và tương thích

### 2.1. Cách dùng

Ví dụ sau minh họa giao diện dự kiến khi đã triển khai. Mỗi lệnh chạy trên một workspace thử nghiệm độc lập đã có phê duyệt crawl hợp lệ.

```powershell
$env:PYTHONUTF8 = "1"
$env:UV_CACHE_DIR = "$PWD\.uv-cache"
uv run python main.py orchestrate --workspace .tmp-bench/kl-legacy --engine hybrid --hybrid-quality-profile legacy --start-at translate --stop-after translate
uv run python main.py orchestrate --workspace .tmp-bench/kl-balanced --engine hybrid --hybrid-quality-profile balanced --start-at translate --stop-after translate
```

- Thêm `hybrid_quality_profile: Literal["legacy", "balanced"]` vào `OrchestratorConfig` và `RunPolicy`. CLI dùng `default=None` để phân biệt thiếu cờ với truyền tường minh. Lượt mới ưu tiên CLI, biến `DICH_TRUYEN_HYBRID_QUALITY_PROFILE`, tệp `.env` rồi mặc định bản phát hành. Chuẩn hóa khoảng trắng và chữ thường cho giá trị môi trường. Giá trị sai trả lỗi cấu hình trước khi gọi model.
- Giữ `--engine agy` là mặc định toàn hệ thống. Profile chỉ có hiệu lực trong `hybrid`. Phiên agy thuần không thay prompt, routing hay chính sách sửa. Nếu chọn profile trước khi chuyển engine, lưu lựa chọn và thông báo nó chưa có hiệu lực.
- Trong kỳ thử nghiệm, mặc định mới là `legacy`. Khi nghiệm thu đạt, đổi mặc định của **lượt tạo mới** thành `balanced` bằng một thay đổi phát hành có test. Không đọc kết quả benchmark ở runtime. Mặc định giải mã dữ liệu cũ thiếu trường luôn là `legacy`.
- Giữ `--hybrid-max-local-cjk`, `--seed-chapters` và `--hybrid-glossary-mode agy|local|off` theo nghĩa hiện hành. Seed và chương vượt giới hạn local dương đi thẳng agy, chịu kiểm tra cuối của profile trong hybrid. Không khởi động llama chỉ để kiểm tra một chương do agy dịch.

### 2.2. Cờ chia đoạn và phục hồi

[CLI](../../../src/dich_truyen_agent/cli.py) và [bộ giải cấu hình](../../../src/dich_truyen_agent/orchestrator/models.py#L380) hiện điền số 6.500 và 4.000 ngay cả khi không truyền cờ. Phải lưu thêm `hybrid_chunk_threshold_explicit` và `hybrid_chunk_target_explicit`. Đặt từng cờ theo việc người dùng thực sự truyền số qua CLI, môi trường, tệp cấu hình hoặc API nội bộ trước khi điền mặc định. Với API nội bộ, phân biệt các trường đã truyền khi khởi tạo và trường do resolver điền.

| Dữ liệu đầu vào | `legacy` | `balanced` |
|---|---|---|
| Không chỉ định kích thước | Vượt 6.500 CJK mới chia, mục tiêu 4.000 | Mọi chương đều qua bước dự toán, mục tiêu theo cảnh ở mục 6 |
| Chỉ truyền target | Giữ threshold cũ | Dùng target cố định, chia khi vượt target |
| Chỉ truyền threshold | Giữ target cũ | Dưới hoặc bằng threshold ưu tiên một lượt. Trên ngưỡng dùng mục tiêu theo cảnh, tối thiểu hai phần nếu có biên hợp lệ |
| Truyền cả hai | Như v2.11.2 | Threshold quyết định lúc chia, target quyết định vị trí. Vượt threshold thì tìm ít nhất hai phần |

Trong `balanced`, giới hạn context luôn được ưu tiên hơn mong muốn dịch một lượt. Các giá trị số phải dương. Ghi rõ lý do `threshold`, `adaptive`, `explicit_target`, `context_budget` hoặc `retry_split` trong kết quả chia.

[Resume](../../../src/dich_truyen_agent/orchestrator/orchestrator.py#L788) đọc chính sách đã lưu trước khi xét override. Quy ước sau áp dụng cả khi đổi engine.

| Tình huống | Hành vi |
|---|---|
| Run cũ, thiếu profile | Giải mã thành `legacy`. Bảo toàn các số cũ, coi số khác mặc định cũ là override nếu thiếu cờ nguồn gốc |
| Run mới, resume không truyền profile | Giữ profile, cờ nguồn gốc và giới hạn đã lưu. Thay đổi `.env` không làm đổi hành vi |
| Resume có override tường minh | Cho phép đổi profile hoặc kích thước từ chương chưa promote tiếp theo. Ghi giá trị cũ/mới, chương hiệu lực và lý do vào lịch sử override. Chỉ đặt cờ explicit cho tham số số được truyền |
| `hybrid → agy → hybrid` | Bảo toàn policy hybrid, lịch sử và các cờ tắt MTP/LoRA. Giữ cách bổ sung đường dẫn thiếu khi đổi engine |
| Sau promote hoặc khi đang chờ duyệt QA | Không dịch lại phần đã hoàn tất. Không thay hash hay bỏ qua quyết định đang chờ. Override dịch không thể thay đổi báo cáo đã khóa |

Lưu `hybrid_quality_revision` cùng profile, ban đầu `legacy-v2112` hoặc `balanced-v1`. Thay đổi thuật toán ảnh hưởng kết quả phải có revision mới. Nếu revision đã lưu không được hỗ trợ, chặn và chỉ rõ cách chọn lại profile tường minh. Ghi policy hiệu lực trước khi gọi model đầu tiên, kể cả khi run cũ không có override. Không bao giờ đổi hành vi chỉ vì mặc định phần mềm đổi.

## 3. Ranh giới thay đổi và luồng dữ liệu

[HybridTranslationPipeline](../../../src/dich_truyen_agent/orchestrator/hybrid.py) tiếp tục sở hữu vòng dịch, khóa, hạn mức, retry, lựa chọn runner và promote. Chọn chính sách một lần khi khởi tạo pipeline. Dùng hàm thuần cho chia đoạn, lựa chọn thuật ngữ và đánh giá. Tránh sao chép toàn bộ vòng lặp. Tên module mới dưới đây là gợi ý, ranh giới và kết quả là hợp đồng thiết kế.

| Thành phần | Trách nhiệm |
|---|---|
| `cli.py`, `orchestrator/models.py`, `orchestrator/orchestrator.py` | Giải và ghim cấu hình, resume, lịch sử override |
| `hybrid.py` | Điều phối theo thứ tự, thực thi quyết định, cập nhật đuôi ngữ cảnh, giới hạn lượt và gọi hai điểm promote |
| `hybrid_quality.py` và chính sách đánh giá | Giữ kết quả kiểm tra cơ bản, bổ sung bằng chứng, quyết định, trạng thái cảnh báo và so sánh trước/sau sửa |
| `hybrid_glossary.py` và bộ chọn glossary local | Tách nhận diện tên mới khỏi chọn tên đã biết. Không thay semantics của bộ glossary dùng chung |
| Bộ lập chunk và đóng gói prompt | Dự toán, biên văn bản, thứ tự ưu tiên, kích thước, dữ liệu đầu vào và lý do chia |
| `runners/llama_server.py` | Render đúng nội dung đã dự toán, gửi yêu cầu, trả trạng thái kết thúc và số đo. Không tự quyết định thành công nghiệp vụ |
| `qa.py`, `text_norm.py`, `workspace.py` | Kiểm tra văn bản thực sự được lưu, bảo toàn kiểm tra staging, chuẩn hóa, xung đột và tính nguyên tử |
| Công cụ benchmark, tracer | Tạo tập đối chứng cô lập, đo riêng mỗi giai đoạn và tổng hợp số liệu đã ẩn nội dung |

### 3.1. Dữ liệu tối thiểu

- `ChunkPlan` gồm chapter ID, khoảng nguồn nửa mở theo chỉ số ký tự trong chuỗi đã đọc, thứ tự, ID cha khi tách lại, cờ tiếp nối, số CJK, lớp cảnh, dấu phân cảnh, dự toán prompt/output, lý do chọn biên. ID ổn định theo chương và khoảng nguồn. Giữ riêng phần ngăn cách để ghép lại nguồn nguyên vẹn.
- `LocalCompletionResult` thêm `finish_reason: str | None`, `truncated: bool | None` và `requested_max_tokens: int | None` với mặc định tương thích fake runner. Dữ liệu không có là `null`, không suy ra `stop`.
- `Finding` gồm mã ổn định, mức độ, vùng nguồn và dòng đích nếu biết, bằng chứng, loại thao tác cho phép. Dòng đích đánh số từ 1 trên bản đã chuẩn hóa ứng với lần kiểm tra. Không gán một dòng giả cho lỗi chưa định vị được.
- `QualityDecision` gồm `PASS|REVIEW|FAIL`, danh sách finding, thao tác kế và lý do. `REVIEW` là trạng thái nội bộ được giải quyết trong lượt dịch. Không thêm exit code hoặc cổng phê duyệt thứ ba.
- Giữ `ChunkVerificationResult.ok` làm dữ liệu chẩn đoán tương thích. Trong balanced, chỉ một hàm quyết định được phép cho qua. Mọi lần sửa, thay alias hoặc chuẩn hóa thay đổi văn bản đều làm mất hiệu lực kết quả kiểm tra cũ.

### 3.2. Đường đi của một chương

```mermaid
flowchart TD
    A["Khóa workspace, kiểm tra tiền nhiệm và policy"] --> B{"Seed hoặc quá dài?"}
    B -->|"Có"| C["agy dịch cả chương theo thang retry"]
    B -->|"Không"| D["Mining như cũ, dựng glossary và lập chunk"]
    D --> E{"Đủ context?"}
    E -->|"Có"| F["Gemma dịch"]
    E -->|"Không"| G["Rút gọn hoặc tách có giới hạn"]
    G -->|"Tách được"| E
    G -->|"Không còn biên"| H["agy dịch chunk"]
    F --> I["Chuẩn hóa và đánh giá"]
    H --> I
    I -->|"Đạt"| J{"Đủ chunk?"}
    I -->|"Có thể sửa"| K["Vá cục bộ và kiểm tra lại"]
    K --> I
    I -->|"Cụt và còn lượt"| G
    I -->|"Local hết lượt"| H
    I -->|"agy còn lỗi chặn"| C
    J -->|"Chưa"| E
    J -->|"Đủ"| L["Ghép và kiểm tra toàn chương"]
    C --> L
    L -->|"Còn lỗi và còn lượt"| C
    L -->|"Hết lượt, còn lỗi"| M["Blocked, giữ chương trước"]
    L -->|"Đạt"| N["Staging, kiểm tra glossary và promote nguyên tử"]
```

Mọi cạnh gọi agy đi qua kiểm tra quota hiện có. Vòng lặp chỉ tiếp tục khi đã giảm kích thước đoạn, tiêu một lượt hợp lệ hoặc chuyển tuyến. Chỉ cập nhật `prev_tail` sau khi chấp nhận chunk. Chunk đầu nhận tối đa 2.500 ký tự cuối chương trước, phần tiếp nhận 1.500 ký tự cuối phần vừa đạt. Giữ dịch tuần tự kể cả khi tách lại. Khi chuyển sang dịch lại cả chương, hủy chuỗi đuôi tạm và quay về tiền nhiệm đã promote.

## 4. Đợt 0 — Đo mốc và tạo phép so sánh công bằng

### 4.1. Workspace và dữ liệu

**39 chương, 8 dải độc lập về trạng thái khởi tạo.** Chỉ 17 chương Kiếm Lai dùng để phát triển. 12 chương Kiếm Lai và 10 chương Cẩu Tại Sơ Thánh Ma Môn Đương Nhân Tài dành cho nghiệm thu sau khi khóa cấu hình. Hai truyện cùng style `tien_hiep` nhưng độ dài trung vị trong `reports/crawl.yaml` lần lượt là 9.864 và 2.453 ký tự. Cẩu Tại giúp kiểm tra liệu việc chia nhỏ và lặp ngữ cảnh có làm giảm tốc độ ở chương thường chỉ cần dịch một lượt. Dữ liệu này chưa cho phép kết luận về các thể loại khác.

Dùng [công cụ clone](../../../tools/clone_book_benchmark.py#L79) qua lớp gọi dành cho benchmark. Helper hiện tại xóa thư mục đích đã tồn tại. Lớp gọi phải tạo thư mục cha duy nhất dưới `.tmp-bench/`, kiểm tra đường dẫn thực và chỉ truyền đích con chưa tồn tại. Từ chối đích trùng, nằm trong, chứa hoặc trỏ qua liên kết tới nguồn hay `books/*`. Không tái sử dụng đích để ghi đè lần chạy trước. Chỉ đọc từ workspace nguồn, không ghi báo cáo, checkpoint, lock, staging hoặc thay trạng thái trong đó.

| Lát cắt | Khởi tạo | Mục đích |
|---|---|---|
| Kiếm Lai 4–8 | Tiền nhiệm 3, glossary đã đóng băng sau ba chương seed | Chương ngắn, tên hiếm, chi phí khi chia nhỏ |
| Kiếm Lai 84–85 | Tiền nhiệm 83, snapshot chương 50 | Vai thoại, trẻ em và chuyển cảnh |
| Kiếm Lai 1075–1084 | Tiền nhiệm 1074, snapshot chương 1050 | Glossary lớn, cổ văn, chương dài, cặp dấu phân cảnh ở 1081 |
| Kiếm Lai độc lập, 12 chương | Ba dải bốn chương, chọn và khóa trước vòng phát triển. Dùng snapshot gần nhất trước đầu mỗi dải | Chương ngắn, trung bình và dài chưa dùng để điều chỉnh |
| Cẩu Tại 1500–1504 · `gou_zai_tail` | Tiền nhiệm 1499, `chapter-1470.yaml`, 2.469 mục trước khi lọc | Đo hiệu quả dịch một lượt, số lần chia không cần thiết, độ ổn định tên và tốc độ qua năm chương |
| Cẩu Tại 1515–1519 · `gou_zai_edge` | Tiền nhiệm 1514, `chapter-1485.yaml`, 2.495 mục trước khi lọc | Chuyển ngắn → dài → ngắn, dự toán output, `prev_tail` lớn hơn nguồn, báo nhầm mất nội dung |

Dùng 17 chương thuộc ba dải Kiếm Lai đầu bảng để phát triển. Báo riêng sáu chương 1075, 1077, 1078, 1080, 1083, 1084 để đối chiếu lịch sử. Không so điểm sáu chương này với trung bình cả mười. Kiểm tra trạng thái, hash và thứ tự toàn bộ tiền nhiệm mà bản clone cần. Thiếu tiền nhiệm thì dừng lát cắt. Thiếu snapshot thì tái tạo từ dữ liệu lịch sử có nguồn gốc xác nhận được hoặc đánh dấu chưa đủ đối chứng. Không dùng glossary cuối truyện rồi coi như dữ liệu đúng thời điểm. Tạo lại báo cáo crawl và đi qua cổng phê duyệt thật trên clone nếu phạm vi hoặc hash thay đổi.

Chọn 12 chương Kiếm Lai từ các dải chưa dùng, không giao nhau hoặc trùng dữ liệu đã dùng để tối ưu. Ba dải đề cử là 74–77, 90–93 và 1092–1095, tương ứng snapshot 50, 50 và 1050. Xác minh lịch sử sử dụng, độ dài và mật độ thoại bằng thống kê cô lập trước khi khóa. Nếu phát hiện trùng, thay cả dải bằng bốn chương liên tiếp cùng nhóm độ dài đã xác minh và ghi lý do trước khi chạy. Không tự thay mẫu theo điểm. Nếu thiếu snapshot sau chương 3, tạo lại ba seed bằng luồng native trên clone riêng khởi đầu ở chương 1, đóng băng cả tiền nhiệm và glossary cho mọi nhánh. Ghi rõ đây là đối chứng tái tạo.

#### Quy ước riêng cho Cẩu Tại

Dùng slug `gou-zai-chu-sheng-mo-men-dang-ren-cai`. [Quy ước holdout Phase 3](../../../tools/phase3_sft/holdout.py#L14) loại 1494–1543 khỏi cả train, validation và nguồn đuôi của dữ liệu huấn luyện. Giữ nguyên `EVAL_SLICES`, tái sử dụng `gou_zai_tail`. Dải biên chỉ bổ sung trong manifest v2.11.3. Chọn snapshot 1485 để giữ độ trễ 30 chương như dải 1500, không mang glossary sinh từ dải 1500 sang dải 1515. Mỗi dải bắt đầu ở clone và phiên mới, cùng tiền nhiệm đã kiểm tra hash cho mọi nhánh. Bản dịch lịch sử chỉ cung cấp ngữ cảnh đầu, không thay bản agy đối chứng mới.

| Chương theo thứ tự | Ký tự nguồn theo báo cáo crawl | Tổng |
|---|---|---:|
| 1500–1504 | 2.207 / 2.415 / 2.341 / 2.274 / 2.302 | 11.539 |
| 1515–1519 | 201 / 8.725 / 7.991 / 7.728 / 116 | 24.761 |

Tổng 36.300 là số ký tự gồm dấu câu, không dùng làm số CJK hay token. Đếm CJK thật khi chạy. Báo riêng số chunk/chương, tỷ lệ một lượt, số lần chia lại, token prompt, cache, sửa, chuyển agy, lỗi chuyển vai tại biên, thời gian và tỷ lệ báo nhầm `dropped_content`. Dùng cùng quy tắc xử lý đuôi như vận hành thật, không cắt ngắn giả tạo cho hai chương cực ngắn.

Báo cáo QA lịch sử của chương 1500–1504 có 214 cảnh báo, trong đó 200 ký tự residue có chi tiết gồm 100 dấu `【` và 100 dấu `】`. Kiểm tra [chuẩn hóa](../../../src/dich_truyen_agent/text_norm.py#L26) thành `[` và `]`, giữ thứ tự, cân bằng và nội dung bên trong. Không dùng 200 làm số dấu bắt buộc ở bản dịch mới. Kiểm thử giả xác nhận payload giữ nguyên qua chuẩn hóa, người chấm kiểm tra phần nghĩa trong ngoặc ở bản dịch thực. Tách cảnh báo lịch sử của tiền nhiệm khỏi số liệu các chương đang đo, vẫn giữ mọi cổng QA vận hành.

Lưu manifest trước khi chạy gồm phiên bản code, digest đầu vào, snapshot, stop-list, style thực dùng, phiên bản model và server, cờ runtime, cấu hình hiệu lực, cấu hình sampling, dải chương và seed nếu hỗ trợ. Đặt riêng artifact chứa văn bản dưới đường dẫn thử nghiệm bị gitignore. Phiên điều phối chỉ nhận số liệu và mã định danh. Dịch và đọc toàn văn để chấm sử dụng tác vụ cô lập theo quy ước dự án.

### 4.2. Ma trận thực nghiệm

| Nhánh | Thay đổi so với nhánh trước | Cách đánh giá |
|---|---|---|
| L0 | v2.11.2 gốc, sau đó kiểm tra `legacy` cùng input | So prompt, quyết định và tuyến trên fixture cố định. Không đòi văn bản model ngẫu nhiên trùng từng byte |
| B1 | Chỉ thay checker, ngân sách và retry | Phát lại bản L0 trước để so quyết định, sau đó chạy đầy đủ để đo chi phí thật |
| B2a | Giữ danh sách thuật ngữ chunk và thay vị trí trước/sau nguồn | So với đối chứng cùng danh sách và cùng thứ tự. Đo cả cache hit |
| B2b | Chọn tên, thêm note và nguyên tắc văn phong | Tách thử chọn tên, note, style trên mẫu nhỏ trước khi ghép |
| B2c | Thay cách chia | So chia cũ, threshold và target cùng 2.000, rồi thích ứng. So theo chương và vùng nguồn |
| B2d | Thêm ứng viên tên mới | Đo riêng lượng mining, số tên đúng mới, số chấp nhận nhầm |
| A | agy thuần | Một đối chứng chung cho cùng phạm vi, cùng trạng thái ban đầu và model agy được ghim |

Dùng biến thể trong công cụ đo hoặc các mốc code, không công khai thêm profile cho từng phép thử. Khi thay một biến, cố định đuôi đầu vào, glossary, kết quả mining, profile style và các biến còn lại. Có thể dùng chương 5, 84, 1081 làm vòng lọc nhanh. Chạy L0, B1, tổ hợp được chọn và A trên đủ 17 chương theo thứ tự trong từng dải. Khóa revision, commit, ngưỡng, prompt và manifest sau khi chọn trên 17 chương. Sau đó mới chạy L0, bản chọn và A trên 22 chương độc lập. Không chạy B1/B2, chọn sampler, thử prompt hay khai thác ví dụ từ hai dải Cẩu Tại. Ghi lại mọi lần mở tập. Nếu dùng kết quả để chỉnh, đánh dấu mẫu đã dùng và khóa tập mới trước vòng nghiệm thu tiếp theo. Không cộng token thí nghiệm vào chi phí vận hành một lượt. Nếu tái dùng kết quả cũ phải khớp manifest các đầu vào có ảnh hưởng.

### 4.3. Chấm mù

Trước khi xem output hoặc điểm, tác vụ đọc cô lập phân loại riêng chương 1515 và 1519 theo nguyên tác thành `prose` hoặc `author_note`, lưu nhãn cùng căn cứ ngắn trong manifest. Mặc định là văn xuôi nếu còn nghi ngờ hoặc có nội dung truyện. Chỉ thông báo thuần túy đã xác nhận mới được miễn điểm văn học. Với mỗi thông báo, vẫn chạy mọi nhánh, yêu cầu bản hoàn chỉnh và chấm đạt/trượt về đầy đủ ý, số liệu, tiêu đề, phân cảnh, không lẫn đuôi trước và không phát sinh nội dung ngoài nguồn. Trượt bất kỳ mục bắt buộc nào thì chưa đạt. Vẫn tính chi phí, thời gian, lỗi và độ phủ. Nhãn miễn chấm là `note_checked`, không ghi điểm 0, `not_measured` hoặc bỏ qua chương. Dùng cùng nhãn cho mọi nhánh. Ghi riêng QA theo dải và theo truyện.

Đánh giá song song về mặt số liệu ba sản phẩm gồm bản local đã chuẩn hóa trước sửa, bản sau xử lý local và bản hybrid cuối. Chỉ so điểm local trên chương có bản local hoàn chỉnh trước khi agy can thiệp. Đo riêng những chunk có đầu vào đã chịu ảnh hưởng của bản dịch agy ở chunk trước. Nếu thiếu bản local hoàn chỉnh, chạy nhánh đo local cô lập với dữ liệu đầu cố định và không promote ra workspace sản xuất. Nếu chạy cô lập vẫn không tạo được bản đầy đủ sau giới hạn local ở mục 5.4, ghi `local_failed`, điểm `null` và tính vào mẫu số tỷ lệ thất bại. Nếu chưa chạy, ghi `not_measured`, cũng để điểm `null`. Chỉ ghi 0 khi người chấm đã chấm 0 trên một bản đầy đủ. Cả `local_failed` lẫn `not_measured` trên tập bắt buộc đều ngăn chuyển mặc định dù agy cứu thành công. Báo riêng điểm trung bình các bản đo được để chẩn đoán, kèm số đã chấm trên tổng số chương. Không dùng trung bình thiếu mẫu để nghiệm thu.

Ẩn tên hệ thống, đổi ngẫu nhiên thứ tự theo chương, chấm độc lập với hệ thống sinh và giữ thang 10. Trọng số gồm ngữ nghĩa 25%, độ mượt 25%, giọng tiên hiệp 20%, xưng hô 15%, ngữ pháp/ngoặc 15%. Chấm thêm số lỗi nghiêm trọng trên 1.000 CJK. Đánh giá lần hai các bất đồng về lỗi nghiêm trọng hoặc chênh từ một điểm giữa hai lần chấm. Ghi kết quả phân xử. Báo trung bình theo chương, chênh lệch theo cặp, thắng/hòa/thua và độ biến động. Phân biệt chương chưa đo với điểm 0.

## 5. Đợt 1 — Chặn lỗi đã biết và kiểm soát chi phí sửa

### 5.1. Bảo vệ ngân sách sinh

[Runner hiện hành](../../../src/dich_truyen_agent/orchestrator/runners/llama_server.py#L695) ép sàn 2.048 kể cả khi context không còn đủ. Trong balanced, đóng gói prompt **một lần** trước khi gửi và dùng chính đối tượng này để dự toán. Gọi `C` là context hữu dụng của slot. Dùng giới hạn thấp hơn giữa cấu hình và giá trị thực server công bố nếu có. Khi gắn server ngoài, ghi nguồn của `C`. Nếu chưa biết giá trị thực, dùng cấu hình và xử lý lỗi vượt context như dưới đây.

| Biến | Quy tắc khởi điểm cho balanced-v1 |
|---|---|
| `P` | Đếm bằng tokenizer của target và đúng template nếu runner có đường đếm đã kiểm chứng. Mặc định dùng bộ ước lượng hiện có trên toàn bộ messages, gồm phần dự phòng template 128 token, nhân 1,10 và làm tròn lên |
| `R` | `ceil(max(512, 1.6 × CJK + 128, 0.8 × số ký tự nguồn + 128))`. Đây là dự phòng đầu ra, chưa phải tỷ lệ đo. Hiệu chỉnh hệ số CJK theo phân vị 95 của mẫu L0 đầy đủ trước khi khóa revision |
| `S` | 512 token dự phòng cho sai số |
| `M` | `min(giới hạn yêu cầu, C − P − S)`, giới hạn dịch mặc định 12.288. Không ép sàn |

Chỉ gửi lượt dịch khi `M ≥ R` và dùng `max_tokens=M`. Ví dụ với `C=16.384`, `P=12.000`, nguồn 3.000 CJK trong 3.600 ký tự, ta có `M=3.872` và `R=4.928`. Phải thu gọn hoặc tách trước khi gửi. Bỏ ví dụ bổ sung, ghi chú ít liên quan rồi các thuật ngữ tùy chọn theo mục 6. Không cắt nguồn, tên bắt buộc hay phần chỉ dẫn định dạng. Không đủ chỗ sau rút gọn thì tách ở biên an toàn. Nếu vẫn không có biên, chuyển agy cho khoảng đó. Với bản vá, áp dụng cùng `P, C, S`, giới hạn 2.048 và dự phòng theo tổng độ dài dòng cần thay cùng chi phí JSON. Nếu không đủ, bỏ qua vá và chuyển tuyến lỗi chặn.

Giữ `finish_reason` của choice đầu, cờ cắt do server cung cấp và giới hạn thực gửi. `length` hoặc `truncated=true` là lỗi chặn kể cả khi độ dài trông hợp lệ. Nếu thiếu lý do kết thúc, chạm giới hạn sinh thì xử lý như bị cắt, dưới giới hạn thì kiểm tra cuối câu, độ dài và cấu trúc. Nếu câu gốc cũng bỏ lửng, không tự buộc thêm dấu. Phân biệt lỗi context do server trả rõ ràng với lỗi transport. Lỗi context chỉ kích hoạt tách có giới hạn, không restart llama. Lỗi mạng và tiến trình giữ bộ ngắt sau ba lần crash. Không áp dụng JSON bị cắt hoặc không hợp lệ.

### 5.2. Bảng quyết định

Chạy trên bản đã chuẩn hóa theo đúng pipeline lưu trữ. Bỏ qua header khi kiểm tra thân chương, giữ dòng đầu của chunk tiếp nối. Dùng thứ tự ưu tiên lỗi chặn, lỗi cần xem, rồi đạt. Một lỗi nhẹ không thể miễn trừ lỗi nặng.

| Dấu hiệu | Quyết định đầu | Hành động sau |
|---|---|---|
| Output trống, bị cắt, vượt context, `dropped_content` theo ngưỡng cũ hoặc tỷ lệ ngoài biên cứng hiện hành | FAIL | Bỏ kết quả thiếu, tách lại nếu an toàn, sau đó chuyển agy. Không sửa vài dòng để cứu bản cụt |
| Header sai hoặc lặp, ký tự Hán/Hangul/Kana, alias cấm đã xác nhận | FAIL | Chuẩn hóa xác định được, kiểm tra lại, vá dòng nếu còn lỗi rồi chuyển tuyến |
| Số phân cảnh thiếu/thừa sau ghép, ngoặc lệch không do biên hợp lệ | FAIL | Dựng lại dấu ở biên do bộ chia quản lý. Trường hợp còn lại chỉ sửa khi xác định được vị trí, nếu không chuyển tuyến |
| Tên đã khóa bị thay bằng alias cấm, hoặc tên nhân vật đã xác nhận hoàn toàn vắng dù lặp nhiều lần và có bằng chứng thay sai | FAIL | Không áp dụng miễn trừ `≤2`. Sửa đúng vị trí có bằng chứng, nếu chưa định vị được thì chuyển tuyến |
| Tên xuất hiện ít hơn kỳ vọng, nghi lược chủ ngữ, thiếu tên nhưng chưa có bằng chứng dịch sai | REVIEW | Kiểm tra lại theo mục 5.3, ghi cảnh báo cấp chương nếu còn nghi vấn. Không tự thêm tên vào câu |
| Đại từ hiện đại rõ ràng trong giọng archaic theo bộ dò cụm hiện hành, ví dụ “anh ta”, “cô ấy”, “chúng tôi” | REVIEW ưu tiên | Thử một lượt sửa có vị trí. Nếu còn cụm bị profile cấm rõ ràng, nâng FAIL. Không dùng quy tắc này cho giọng hiện đại |
| Từ đa nghĩa, nghi sai giới tính, tỷ lệ thấp nhưng trên ngưỡng cứng, thiếu dấu cuối chưa chắc chắn | REVIEW | Lưu bằng chứng. Chỉ chuyển lỗi đã xác nhận sang FAIL, còn lại tới QA |
| Không còn lỗi chặn, mọi REVIEW đã có quyết định | PASS | Chấp nhận sạch hoặc kèm cảnh báo có mã. Sau cùng vẫn phải qua cổng chương |

Giữ kiểm tra độ dài hiện tại để đối chứng, gồm tỷ lệ ký tự Việt/độ dài nguồn 1,5–6,0 từ 200 CJK và điều kiện `dropped_content` từ 1.000 CJK. Với thân từ 200 CJK, ghi số liệu thử ở mức dưới 2,90 ký tự Việt/CJK hoặc dưới 78% số đoạn khi có từ tám đoạn nguồn. Chỉ các ngưỡng thử này ở chế độ quan sát, không phát sinh QA warning tự động. Đo báo nhầm trước khi thay đổi mức độ. Đếm phân cảnh độc lập với số đoạn văn xuôi.

Thêm lớp ký tự Hangul, Kana và CJK mở rộng cho kiểm tra balanced, giữ lớp dấu câu và ký tự toàn chiều rộng mà QA cũ đã bắt. Đặt biểu thức dùng chung ở tầng chuẩn hóa văn bản để tránh QA phụ thuộc runner. Không đổi tập token logit bias. Dùng kiểm tra ngoặc cong mở/đóng đúng thứ tự, kể cả `‘…’` và dấu nháy giữa hai chữ. Đối chiếu phạm vi cả chương trước khi chặn vì biên đoạn. Ngoặc nguồn bất thường được đánh dấu riêng, không tự tạo lời thoại.

### 5.3. Kiểm tra tên trước khi có bộ gióng đoạn của đợt 3

Dùng snapshot glossary sau mining. Khớp dài nhất tại từng vị trí nguồn, không xóa các lần độc lập của tên ngắn. Ghi từng khoảng nguồn, không phụ thuộc việc đích đã thỏa hay chưa. Ưu tiên canonical và character đã biết kể cả tên hai chữ bị jieba tách. Giữ quy tắc lọc từ phổ thông cho tên chưa xác nhận. Đích dùng Unicode NFC, casefold, biên từ, biến thể i/y không mơ hồ theo quy tắc dự án và chỉ cho phép lược danh từ loại ở nhóm phù hợp. Không chấp nhận tên ngắn khớp bên trong một tên dài khác.

Đếm `n_src`, `n_expected`, `n_rejected` theo chunk, theo cảnh có cùng mốc phân cách và toàn chương. Không tính trùng các khoảng chồng lấn. Định danh ở v2.11.3 là **khóa nguồn chính xác** trong snapshot glossary. [GlossaryTerm](../../../src/dich_truyen_agent/models.py#L490) chưa có ID nhân vật dùng chung hoặc danh sách alias được duyệt. Đếm riêng từng khóa, chỉ nhận `translation` và các biến thể chính tả nêu trên. Không suy diễn đồng nhất từ `note`, tên Việt trùng hoặc dự đoán của model. Khi nhiều khóa cùng một tên đích, ghi nhận số lần chung là mơ hồ, không gán lặp một lần khớp cho nhiều người, không tự gộp hay nâng FAIL chỉ dựa vào số đếm. Chưa thêm schema, từ điển alias hoặc quy trình xác nhận mới. Với `n_src ≥ 2` và `n_expected / n_src < 0.5` hoặc tên quan trọng hoàn toàn vắng, tạo REVIEW kể cả khi có một lần đúng. Cảnh báo tên phải đi tới QA nếu chưa phân xử được. Alias cấm được kiểm tra độc lập kể cả khi tỷ lệ đúng cao.

Ví dụ `魏檗` xuất hiện 17 lần nhưng chỉ có một “Ngụy Bách”. Nếu “Ngụy Bấn” nằm trong alias cấm có phạm vi rõ thì FAIL. Nếu chưa có dữ liệu alias, tỷ lệ 1/17 tạo REVIEW có đếm và vị trí. Không thể suy ra 16 lỗi chỉ bằng phép đếm. Không tự sửa đại từ hợp lệ. Không mở gói sửa gồm toàn bộ chương khi thiếu ánh xạ. Ghi riêng sự kiện phát hiện, xác nhận và sửa thành công.

**Ngoại lệ chặn vì xung đột dữ liệu.** Trước khi thay alias, dựng bản đồ từ toàn bộ mục liên quan đến chương, kể cả hai tên ở hai chunk khác nhau. Nếu A và B đều có trong nguyên tác, tên bị cấm cho A đồng thời là tên chuẩn của B và chuỗi này thực sự xuất hiện theo [điều kiện khớp của cổng glossary](../../../src/dich_truyen_agent/glossary.py#L519), trả `FAIL / glossary_alias_collision`. Không thay thành tên A, không yêu cầu model né tên B, không thử lại cùng dữ kiện. Đây là lỗi cấu hình glossary, trả `blocked`, exit 3 trước promote. Ghi hai khóa, tên xung đột, dòng và phiên bản glossary vào báo cáo chi tiết cục bộ. Giữ staging để đối chiếu. Chỉ dịch tiếp chương này sau khi dữ liệu glossary hoặc quyết định xung đột được chỉnh theo quy trình hiện có và kiểm tra lại. Không nới cổng [QA](../../../src/dich_truyen_agent/qa.py#L374) hoặc cho phép bỏ qua bằng `-y`. Nếu chuỗi chỉ trùng sau khi gấp i/y hoặc đổi hoa thường, ngăn tự sửa và ghi REVIEW trừ khi cổng cứng hiện có bắt được. Nếu không có B liên quan và alias chỉ trỏ về một tên đã biết, giữ quy tắc sửa và kiểm tra lại thông thường.

### 5.4. Giới hạn thử lại và tính toàn vẹn

- Chia trước khi sinh phải tạo hai khoảng con ngắn hơn và có văn xuôi. Khi quá dài, ưu tiên gần trung điểm theo CJK, dùng ký tự nếu không có CJK. Nếu hai phía đều không có biên an toàn, đi agy. Sau một lần sinh bị cắt hoặc hụt nặng, chỉ tách lại **một cấp** cho mỗi khoảng đã lập kế hoạch. Nếu một con vẫn cụt, chuyển riêng con cho agy. Không lặp cùng prompt bị cắt.
- Mỗi khoảng cuối có tối đa một lượt vá local, một lượt agy dịch chunk và một lượt vá sau agy chỉ cho lỗi định vị chắc chắn. Tổng số lượt vá trên khoảng không vượt `max_repair_attempts`. Dùng hợp các dòng mục tiêu, tối đa 15 dòng duy nhất, không tính dòng ngữ cảnh chỉ đọc. Bản vá thiếu JSON hợp lệ, sai chỉ số, trùng dòng, rỗng hoặc chứa xuống dòng bị loại toàn bộ. Không tính kết quả rỗng là sửa thành công.
- Chấp nhận bản vá nếu giảm lỗi mục tiêu và không tạo lỗi chặn mới, mất tên đã đúng, mất dấu hoặc hỏng cấu trúc. Nếu không, quay lại bản trước và xử lý lỗi còn tồn. Sau mọi thay thế alias, kể cả thay tất định cuối cùng, kiểm tra lại trước khi nối.
- Nếu agy dịch chunk còn FAIL sau hạn mức, hoặc bản ghép chương còn FAIL, dùng thang agy toàn chương của [hybrid.py](../../../src/dich_truyen_agent/orchestrator/hybrid.py#L666). Giữ số lần theo `max_chapter_attempts` và trần `AttemptJournal` hiện có. Kiểm tra trước cả hai điểm gọi `promote_chapter_translation`, kể cả seed, extreme và fallback. Với whole-chapter agy, lỗi chặn đi tới lượt tiếp theo của thang hiện có, không quay ngược về dịch local. Hết lượt trả `blocked`, exit 3. Không ghi đè chương hoặc tiếp tục sang chương sau.
- Dùng chung bước tạo văn bản chuẩn hóa giữa kiểm tra và promotion. Đánh giá lại phần thân thực sự sẽ lưu, không tự sửa proposal YAML. Giữ `verify_staged_chapter`, xác thực proposal/alias trên dữ liệu thật và các điều kiện của [workspace.py](../../../src/dich_truyen_agent/workspace.py#L448). Lỗi ghi đĩa, sai đường dẫn, lock hoặc hash là lỗi vận hành, không tiêu thêm lượt dịch để sửa.

## 6. Đợt 2 — Dữ liệu ngữ cảnh và chia đoạn

### 6.1. Chọn biên và bảo toàn nguồn

Dùng các đơn vị đoạn văn có offset trên chuỗi nguồn. Quét dấu chuyển cảnh và độ sâu hội thoại trước khi tính điểm. Chỉ coi dòng độc lập đúng dạng phân cảnh đã hỗ trợ là mốc. Mỗi nhóm dấu liên tiếp trở thành một đơn vị cấu trúc. Ở biên chia, bộ ghép giữ quyền sở hữu nhóm dấu và chèn lại đúng số dòng, theo dạng chuẩn hóa cho phép. Không gửi lại nhóm đó cho cả hai phía. Dấu nằm trong chunk vẫn nằm trong nguồn và được kiểm tra. Lưu mã mốc và kiểm tra thứ tự mốc khi ghép. Nếu các dấu giống nhau trong một chunk và không có đủ neo, chỉ kết luận về số lượng. Đưa nghi vấn sai vị trí vào QA.

Phân loại trên cửa sổ tối đa 3.500 CJK tính từ đầu phần còn lại, dừng ở mốc chuyển cảnh nếu có. Dùng thứ tự ưu tiên từ trên xuống. Ngưỡng dưới đây là giá trị thử đầu tiên để tái lập A/B.

| Lớp | Tín hiệu khởi điểm | Target CJK |
|---|---|---:|
| Cổ văn | Có `诗曰`, `词曰`, `诏曰`, `碑文` hoặc từ 200 CJK có ít nhất 6% ký tự thuộc `之乎者也矣焉哉岂孰吾汝尔乃遂既` | 1.400 |
| Nhiều vai | Ít nhất ba nhân vật khác nhau và ba dòng thoại, hoặc ít nhất bốn dòng thoại liên tiếp không có lời dẫn | 1.800 |
| Thoại | Từ 30% dòng văn xuôi chứa thoại | 2.200 |
| Kể | Các trường hợp còn lại | 3.200 |

Đếm dòng không rỗng, bỏ tiêu đề và mốc. Dòng thoại thuần có cặp ngoặc bao trọn nội dung. Tên lấy từ snapshot đã biết, không đoán số người bằng đại từ. Lớp cảnh chỉ định kích thước, không tự gửi agy. Với profile ngoài archaic, bỏ tín hiệu mật độ hư từ cổ, vẫn hỗ trợ mốc thơ rõ ràng.

Ưu tiên biên cảnh trong ±25% target, sau đó biên đoạn đã đóng thoại gần mục tiêu nhất. Nếu bằng nhau chọn biên sớm. Tránh để đuôi dưới 25% target bằng cách gộp khi tổng không quá 125% target và đủ context, nếu đã buộc chia thì cân bằng hai phần. Đoạn dài đơn lẻ cho phép cắt sau dấu kết câu ngoài ngoặc. Không có biên an toàn thì giữ nguyên nếu đủ ngân sách, nếu không chuyển agy. Không tạo chunk rỗng hoặc chỉ chứa dấu. Mọi lựa chọn phải qua kiểm tra ngân sách cuối. So sánh việc ghép lại các lát nguồn và mốc với nguyên văn trước khi gọi model, thiếu hoặc trùng ký tự thì báo lỗi nội bộ.

### 6.2. Prompt local

`legacy` giữ cách đóng gói hiện tại. `balanced` dùng system ổn định trong một cấu hình style và đặt bảng ngắn sát phần sinh. Đuôi trước chỉ dùng để tham chiếu. Chỉ dịch phần được phân định là nguồn. Cấu trúc đề xuất được minh họa dưới đây.

```text
SYSTEM
  Vai trò dịch giả, văn phong, nguyên tắc dịch đủ, định dạng đầu ra
USER
  Chương và quy tắc tiêu đề hoặc phần tiếp nối
  Ngữ cảnh trước, không dịch lại
  Nguồn cần dịch
  Tên và thuật ngữ đang xuất hiện
  Người nói, người nghe và quy ước ngôi kể có bằng chứng
  Chỉ xuất bản dịch của vùng nguồn
```

Ngân sách sau nguồn khởi điểm 600 token gồm cả chỉ dẫn cuối. Đo trên nội dung thực sự render. Ưu tiên giữ các mục theo thứ tự sau.

1. Chỉ dẫn cuối, tên canonical và nhân vật đã biết, dạng Việt, alias cấm liên quan, ngôi kể đã khóa. Sắp theo vị trí xuất hiện đầu tiên, ở cùng vị trí ưu tiên cụm dài.
2. Quy ước thoại có hướng đã ghi trong glossary khi người liên quan có mặt. Giữ dạng tự do nếu dữ liệu chưa cấu trúc, không suy diễn cặp mới.
3. Thuật ngữ còn lại theo số lần xuất hiện giảm dần, rồi thứ tự nguồn và tên để tái lập được.
4. Ghi chú nhân vật đã có, ưu tiên thông tin nhận dạng và quan hệ. Chọn tối đa một mệnh đề hoàn chỉnh có liên quan, tối đa 80 ký tự. Không cắt ngang phủ định. Bỏ qua nếu chỉ có thông tin mơ hồ hoặc lộ diễn biến ngoài cảnh.

Loại mục tùy chọn từ cuối, không cắt chuỗi giữa một mục. Nếu nhóm bắt buộc vượt 600, tách ở biên an toàn rồi tính lại. Nếu không tách được mà vẫn vừa context, cho phép vượt ngân sách mềm và ghi `required_glossary_overflow`. Nếu không vừa context, chuyển agy. Không tự chuyển “y” thành “y/hắn”, không cấm toàn bộ đại từ nữ trong cảnh có nam. Dữ liệu glossary và nguồn được phân tách rõ với chỉ thị.

Bộ dựng style balanced dùng nội dung `style.yaml` của workspace. Quy tắc dịch văn học dùng chung nên được trích thành khối có phiên bản từ [nguồn hướng dẫn dịch](../../../.harness/source/agents/translator.md), chỉ gồm văn phong, cách dùng đại từ, nguyên tắc giữ nghĩa và định dạng đầu ra. Không đưa hướng dẫn tool, đường dẫn hoặc yêu cầu YAML vào local. Thêm quy tắc trẻ em cho tiên hiệp khi chưa có quy ước riêng, ưu tiên “con bé”, “cô bé”, “tiểu cô nương” theo vai. Tôn trọng khóa riêng và profile hiện đại. Thử ví dụ đúng/sai ngắn trong system, bỏ ví dụ tùy chọn trước khi tách vì context. Không tự sửa `style.yaml` của workspace cũ. Giữ khác biệt dưới dạng bổ sung chỉ khi render balanced, không để thay đổi template dùng chung làm nhiễu đối chứng. Ghi digest style hiệu lực.

### 6.3. Khai thác tên hiếm

Giữ [glossary đầy đủ](../../../src/dich_truyen_agent/glossary.py#L242) cho kiểm tra và agy. Chỉ giảm nhiễu hai chữ ở bản gửi local. Khớp từ điển đã biết trước khi dùng jieba. Nếu thêm từ cho phân tách, dùng bộ tách riêng theo workspace. Không thay đổi từ điển toàn tiến trình.

Ở [bước khai thác cửa sổ](../../../src/dich_truyen_agent/orchestrator/hybrid_glossary.py#L147), bổ sung ứng viên khi họ một hoặc hai chữ đi cùng một đến hai chữ tên và ít nhất một tín hiệu mạnh. Tín hiệu gồm động từ thoại/hành động ngay sau tên, hậu tố xưng hô, hoặc chữ hiếm kết hợp POS họ người. Dùng danh sách họ cục bộ có nguồn gốc rõ, tối thiểu hỗ trợ `魏`, `崔`, `欧阳`, `司马` trong fixture. Tránh nuốt động từ vào tên, ưu tiên họ kép, lấy khoảng ngắn nhất phù hợp trước động từ. Trường hợp tách `nr` + `x/zg` với động từ sau tên được xét ngay lần đầu. Không dựa riêng vào một chữ ngoài bảng phổ thông.

Loại trùng với glossary, danh sách từ chối đã xác nhận và ứng viên cũ. Giới hạn phần bổ sung ở 20 ứng viên mỗi cửa sổ, xếp theo số tín hiệu, tần suất và vị trí. Đo chi phí khi vượt biên batch. Chỉ gửi trong lượt mining được cấu hình, không mở lượt xác nhận riêng. `off` không mining, `local` giữ khai thác sau promote, `agy` giữ trước cửa sổ. Chỉ đưa thuật ngữ đã được quy trình hiện hữu xác nhận vào glossary. Với ứng viên bổ sung, chỉ nhận mục thuộc batch đã gửi. Cho phép bỏ qua ứng viên thiếu dữ kiện trong cả hai danh sách `accepted` và `rejected`. Mục thiếu, có mặt ở cả hai, phản hồi hỏng hoặc tên hiếm bị bác chỉ trên một snippet ngắn được giữ để xét lại ở cửa sổ sau, không ghi vào stop-list. Không hồi tố các quyết định đã lưu. Không sửa dữ liệu đã có, không backfill tự động. Không thay snapshot giữa các chunk của cùng chương.

## 7. Báo cáo, cảnh báo và phục hồi

### 7.1. Ghi nhận quyết định

Giữ các trường thống kê cũ cho người đọc hiện tại. Thêm khối `hybrid_summary.quality` có phiên bản schema và một luồng sự kiện trong `reports/runs/<run_id>/hybrid-quality.jsonl`. Mỗi sự kiện có ID, run, chapter, lần xử lý, offset, profile/revision, tuyến, giai đoạn, số token quan sát được, lý do kết thúc, mã lỗi trước/sau, thao tác và thời gian. Gắn ID invocation để đối chiếu với tracer, không cộng chi phí lại từ cả hai nguồn. Không ghi toàn văn, prompt, thông tin xác thực, đường dẫn máy hoặc snippet chương vào luồng này.

```json
{
  "schema_version": 1,
  "chapter_id": 84,
  "profile": "balanced",
  "revision": "balanced-v1",
  "range": [4200, 6032],
  "route": "local",
  "step": "repair",
  "decision_before": "FAIL",
  "codes_before": ["rejected_alias"],
  "patch_applied": true,
  "codes_after": [],
  "decision_after": "PASS",
  "resolved": true
}
```

Ví dụ là trích đoạn sự kiện giả. Đếm `attempted` khi thực sự gọi sửa, `patch_applied` khi bản vá hợp lệ được giữ, `resolved` khi hết lỗi mục tiêu và không phát sinh lỗi chặn, `accepted_with_warning` khi phần còn lại được ghi cảnh báo, `escalated` khi chuyển tuyến. Một lượt trả `[]` không tăng `resolved`. Trong balanced, `local_surgical_repairs.succeeded` phản ánh `resolved`. Khi so với legacy, dùng bộ đếm mới độc lập và hiển thị mẫu số.

Ghi riêng chi phí mọi lần thử, kể cả kết quả bị loại. Với tỷ lệ nội dung do agy dịch, tính hợp các khoảng nguồn trên bản cuối, chương dịch lại toàn bộ chỉ tính một lần. Tổng token agy vẫn tính mọi invocation, gồm seed, mining, chuyển chunk, fallback và retry. Không cộng input đã cache hai lần. Tách throughput dịch văn xuôi khỏi trung bình gồm JSON.

### 7.2. QA và tính bền vững

- Đọc `glossary-adherence-warnings.yaml` theo định dạng cũ cho các chương legacy. Với balanced, gộp cả cảnh báo thiếu tên và cảnh báo chưa được QA hiện hành biểu diễn vào `reports/hybrid-quality-warnings.yaml`. Mỗi mục của `chapters` khóa theo ID chương, chứa hash bản đã promote, revision và danh sách mã, đếm, vị trí. Không lưu snippet. Kể cả chương sạch cũng ghi danh sách rỗng để phân biệt với chương legacy. Với mục khớp hash, QA lấy cảnh báo mới thay cho dòng adherence cũ của chương đó, loại trùng theo loại lỗi và vị trí. Mục lệch hash không được dùng cho văn bản khác. Không hạ mức lỗi hiện có. Dữ liệu thử nghiệm chỉ nằm trong telemetry.
- Ghi cảnh báo như một `PromotionTargetWrite` trong [journal hiện có](../../../src/dich_truyen_agent/workspace.py#L580). Truyền dữ liệu quyết định từ pipeline, kiểm tra hash của văn bản đã đánh giá bằng `dest_after_sha`. Giữ văn bản đầu tiên và state cuối cùng. Ghi mọi target trung gian kể cả khi không có proposal YAML, vì [vòng ghi hiện tại](../../../src/dich_truyen_agent/workspace.py#L704) chỉ chạy khi có proposal. Với balanced, bỏ thao tác sửa tệp cảnh báo sau promote. Nếu có mục adherence cũ của chương, xóa riêng khóa này trong payload của cùng journal, giữ các chương khác. Nếu thay bản balanced bằng tuyến cũ thì bỏ mục balanced của chương trong cùng giao dịch. Không ghi thêm tệp khi chưa từng dùng balanced. Thử failpoint sau văn bản và trước state, khôi phục bằng journal trước khi đọc QA. Tệp mới hỏng hoặc hash lệch không giải thích được phải được QA báo rõ. `-y` chỉ tự duyệt báo cáo sạch.
- Không đổi định dạng checkpoint LangGraph. Đơn vị tiếp tục vẫn là chương chưa hoàn tất. Không giữ KV-cache hay dùng lại bản dịch dở qua resume. Giữ log lượt cũ với ID lần xử lý riêng. Bắt đầu lại từ chương trước đã promote, tránh lặp promotion hoặc đếm trùng kết quả cuối. Khi tiếp tục cùng policy, tái sử dụng mining đã ghi thành công. Khi đổi profile, giữ glossary và stop-list đã xác nhận, áp dụng quy tắc mới cho cửa sổ chưa khai thác. So sánh A/B phải dùng clone độc lập.
- Quota được kiểm tra trước lượt agy và xử lý lại khi runner báo cạn. Giữ sàn 5 giờ và tuần, nhả lock trước khi chờ, giữ `--no-quota-wait` và `useG1Credits=false`. Không tự chuyển qua khi có FAIL để tiết kiệm token. Giải phóng đúng reservation bị ngắt, không hoàn lại lượt thất bại thực sự. Mã thoát hiện hành gồm 0 hoàn thành, 2 tạm dừng, 3 bị chặn, 1 lỗi ngoài dự kiến.

## 8. Kiểm chứng và phạm vi phát hành

| Nhóm kiểm thử | Ca bắt buộc | Bằng chứng mong đợi |
|---|---|---|
| CLI và RunPolicy | Lượt mới, giá trị sai, CLI so với env, số mặc định truyền tường minh, run cũ thiếu trường, override, đổi engine và MTP/LoRA tắt | Quyết định lặp lại được sau resume. Legacy giữ điều kiện cũ |
| Runner giả | `length`, cờ cắt, thiếu trường, HTTP 400 do vượt context có lý do rõ, transport lỗi, budget sát biên, prompt quá lớn | Không gửi vượt dự toán, không nhầm overflow với crash, không chấp nhận output cụt |
| Chia đoạn | Chương 2.448 và 6.000 CJK, thoại lồng, đoạn cực dài, một dòng, cặp dấu liên tiếp, chỉ có dấu, cắt lại sau lỗi | Ghép nguyên văn nguồn, không lặp header, giới hạn số lần, không tiến sai đuôi. Chương không có văn xuôi không gửi chunk rỗng, chuyển kiểm tra toàn chương |
| Tên và prompt | Hai tên hiếm, 0/17, 1/17, đúng 17/17, đại từ hợp lệ, alias trùng tên người khác, tên lồng, i/y, trẻ em, đô thị | Phân biệt lỗi và nghi vấn. Không bỏ tên bắt buộc, không trộn workspace, không sửa dữ liệu khóa |
| Bản vá | Không đổi gì, JSON cụt, hai patch cùng dòng, 15 và 16 dòng, vá sinh lỗi mới, agy còn lỗi | Không đếm khống, không vòng lặp, đánh giá lại sau mọi thay đổi |
| Tích hợp offline | Fake local/agy cho chunk, whole, seed, extreme, fallback, lỗi staging, cạn quota, crash giữa promote và ghi báo cáo | Chỉ chương đạt mới được lưu. Không mất cảnh báo, không bỏ qua cổng, không dịch lại tiền nhiệm |
| Hồi quy | Hai profile chạy cùng fixture, agy thuần, CLI cũ, QA/export, chuyển engine, snapshot và sổ lượt | Giữ các test legacy. Thêm test đối xứng cho balanced thay vì xóa trường hợp cũ |
| Benchmark | Clone tồn tại, trùng nguồn, thiếu snapshot hoặc tiền nhiệm, cấu hình lệch, thống kê thiếu | Dừng an toàn trước ghi đè, không báo thành công từ dữ liệu thiếu |
| Cẩu Tại | 1500–1504, 1515–1519, tiền nhiệm dài hơn nguồn, `【…】`, hai nhãn hợp lệ của 1515/1519, cấu hình chưa khóa | Không rò rỉ tập nghiệm thu, không mất nội dung trong ngoặc, không trộn điểm hai truyện hoặc loại chương thất bại |

Khi triển khai, chạy bộ test offline, lock check, Ruff, kiểm tra đồng bộ adapter và privacy theo hướng dẫn dự án. Đồng bộ phiên bản 2.11.3 trong `pyproject.toml`, `uv.lock`, `__init__.py`, user agent và test phiên bản. Cập nhật `.env.example`, `ARCHITECTURE.md`, nguồn hướng dẫn trong `.harness/source` rồi sinh lại adapter. Không chỉnh trực tiếp tệp được sinh. Tên module, cấu trúc fixture, định dạng trình bày báo cáo và thứ tự refactor nằm trong quyền quyết định của người triển khai miễn đáp ứng hợp đồng dữ liệu và kiểm thử trên.

## 9. Quyết định chuyển mặc định

Đây là điều kiện đổi mặc định, chưa phải kết quả đo. Tính riêng cho 17 chương phát triển Kiếm Lai, 12 chương nghiệm thu Kiếm Lai và 10 chương nghiệm thu Cẩu Tại. Mỗi nhóm phải đạt, đồng thời báo riêng từng dải. So sánh cùng phạm vi, điều kiện đầu và phần cứng. Không bù điểm, tốc độ hay chi phí giữa hai truyện.

| Điều kiện | Ngưỡng và cách tính |
|---|---|
| Tính đúng | Tất cả test bắt buộc đạt. Không có lỗi QA nghiêm trọng, bản cụt được lưu, mất đoạn/phân cảnh hoặc tên canonical dịch sai đã xác nhận ở bản cuối |
| Độ phủ phép đo | 39/39 chương có kết quả hợp lệ cho local sau sửa, hybrid cuối và agy tham chiếu. Mỗi nhánh có 37–39 điểm văn học và 0–2 thông báo đã kiểm đạt theo nhãn khóa. Không còn `local_failed` hoặc `not_measured` |
| Chất lượng | Local sau sửa ≥ 7,5/10, hybrid cuối ≥ 8,0/10, điểm agy trừ hybrid ≤ 1,0 trên cùng mẫu chấm mù đủ dữ liệu |
| Chi phí | Tổng token agy của hybrid chia tổng token agy thuần ≤ 15% cho các lát cắt đo từ cùng trạng thái ban đầu, gồm mining và mọi lượt gọi trong phạm vi. Báo riêng chi phí khởi tạo từ seed, input cache, output và quota quan sát được. Không chặn cứu bản dịch lỗi vì con số này |
| Tốc độ | CJK nguyên tác đã hoàn tất trên giây ≥ 80% mốc v2.11.2 cho Kiếm Lai và ≥ 90% cho Cẩu Tại (tổng CJK hoàn tất chia tổng giây từng nhóm, so với L0) cùng phần cứng. Tính mọi lần thử, mining, sửa và fallback. Loại thời gian chờ reset quota hoặc duyệt thủ công, báo riêng thời gian chờ |
| Khả năng vận hành | Không đổi profile ngầm khi resume, không ghi vượt phạm vi, không tăng lỗi nghiêm trọng ở bất cứ lát cắt nào. Báo riêng tỷ lệ chương có cảnh báo khiến `-y` tạm dừng |

Nếu chưa đạt hoặc thiếu bằng chứng, có thể phát hành `balanced` dưới dạng tùy chọn và giữ `legacy` mặc định. Đánh giá lỗi còn lại trước khi đưa gióng đoạn và audit vào v2.12.0. Muốn quay lại chính sách cũ, chọn `--hybrid-quality-profile legacy` cho lượt mới hoặc trên resume hợp lệ. Không hạ phiên bản dữ liệu, không xóa glossary hoặc dịch lại chương đã promote. Không thay đổi phiên bản mặc định giữa một lượt đang chạy.
