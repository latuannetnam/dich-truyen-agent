# Hy-MT3-30B-A3B · T20-R1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Quyết định có đáng nghiên cứu tiếp Hy-MT3 Q4_K_M cho dịch truyện Trung → Việt sau đúng một vòng sửa cách đo, thử prompt và đối chiếu với Gemma 4 26B-A4B QAT trên tập dev.

**Architecture:** Chạy nghiên cứu riêng trong `tools.hybrid_benchmark.hy30`, đọc bằng chứng T20 cũ ở chế độ chỉ đọc. Dùng lại pipeline local, trình quản lý server, ledger và chấm mù. Khóa phương pháp trước khi sinh, khóa một ứng viên trước khi chạy đủ năm chương và kết thúc bằng báo cáo tổng hợp.

**Tech Stack:** Python 3.13, uv, pytest, SQLite, PowerShell, Windows RTX 4070 SUPER 12 GB, llama-server loopback và agy native cô lập.

---

## 1. Quyết định cần đưa ra

T20-R1 trả lời ba câu hỏi theo thứ tự.

1. Sau khi loại lỗi nhận diện cắt cụt và ngăn chép chỉ dẫn, Hy có thể tự dịch đủ năm chương, gồm chương 672 có 45 cặp ngoặc đặc biệt, với ngữ cảnh nối tiếp hay không?
2. Khi chấm lại cùng Gemma, chênh lệch còn nằm ở sai nghĩa, bỏ ý, đảo vai hay chủ yếu ở văn phong, xưng hô và thuật ngữ?
3. Với chất lượng đó, thời gian, số lượt dịch lại và mức phụ thuộc sửa cục bộ có đáng để mở một nghiên cứu khác không?

**Điểm dừng bắt buộc** là quyết định trên dev. T20 cũ vẫn mang `dev=fail`. R1 không cấp receipt mở pilot, không chọn model production. Long Tạng, tập 45, Mac, các dải 1000–1039 và 1100–1139, huấn luyện và tạo tập train đều nằm ngoài phạm vi. Năm chương này đã được quan sát và dùng chọn prompt. Chúng chỉ cho phép kết luận về tiềm năng trên mẫu dev.

Tham chiếu [đặc tả gốc §4–7](../specs/2026-12-31-hy-mt3-30b-a3b-vs-gemma4-benchmark-design.md), [kế hoạch T20](2026-12-31-hy-mt3-30b-a3b-vs-gemma4-benchmark.md), [runbook](../../runbooks/hy-mt3-30b-benchmark.md) và [mẫu prompt Tencent](https://huggingface.co/tencent/Hy-MT3-30B-A3B).

### Bằng chứng cần giải thích

| T20 cũ, run `win-hy30-02` | Điều đã đo | Phép kiểm R1 |
|---|---|---|
| Gemma G | 5/5, 8,66 điểm, 8 lỗi nặng, 284 giây | Kiểm lại hash bản L, chấm lại trong từng đợt |
| H2 8K | 5/5, 4,615 điểm, 32 lỗi nặng, 1.275 giây | Đo rò rỉ chỉ dẫn, 5 trục và từng nhóm lỗi |
| H2 chương 671, 673 | 27 dòng dạng glossary, cùng các nhãn chỉ dẫn | Tính cả lượt đầu có lỗi và bản cuối còn lỗi |
| H1 và hai H3 ban đầu, trần 1.000 CJK | Dừng sau 2/5, cảnh báo mất ngoặc ở 672 | Đếm cặp, kiểm số, thứ tự và nội dung sau sửa |
| H3 8K và 16K, trần 2.076 CJK | `split_child_truncated`, nguồn và nửa phải cùng kết thúc bằng dấu hai chấm | Tái hiện trên CPU, lưu bằng chứng từng lần sinh |

Kiểm thử tổng hợp đã tái hiện báo động giả. Log cũ thiếu ký tự cuối và lý do kết thúc từng lần sinh lỗi. Giữ nguyên mức bất định về nguyên nhân lịch sử. Với R1, 2.076 CJK chỉ là ca hồi quy CPU. Chọn 1.000 CJK và 8K để giữ cùng điều kiện qua các prompt và giới hạn chi phí. Bỏ lượt 16K trong vòng này vì cả hai slot từng gặp cùng kiểu lỗi, 16K cũng giữ trần sinh 4.096.

## 2. Phạm vi, phương pháp và ngân sách khóa trước

| Thuộc tính | Giá trị |
|---|---|
| Nguồn | Cẩu Tại, block dev từ `suite.BLOCKS`, tiền nhiệm 669, snapshot glossary 640 |
| Parent chỉ đọc | `.tmp-bench/hy-mt3-30b/win-hy30-02/` |
| Run riêng | `.tmp-bench/hy-mt3-30b/win-hy30-r1-01/` với `screen/`, `confirm/`, `ledger.sqlite`, `report.json` |
| Sản phẩm | Bản L sau sửa local. D và D có tail đã sửa chỉ để chẩn đoán |
| Hy | GGUF Q4_K_M cùng SHA-256, template, binary, offload và CJK bias với Gate 0 đã đạt, MTP và LoRA tắt |
| Sinh | temperature 0,7, top-p 1, top-k tắt, min-p 0, repeat penalty 1, max 4.096, dự phòng 256 token. Kiểm `prompt_tokens ≤ 3840` bằng tokenizer server |
| Gemma | Tái sử dụng đúng 5 bản L đã xác minh của G. Dùng lại thời gian lịch sử và ghi rõ nguồn. Chấm lại cùng Hy |
| Chính sách | Mỗi cấu hình có clone riêng, tuần tự từ 670, tail từ chính nhánh đó, cùng glossary đầu vào. Không dùng cloud cứu dịch, không mining, không Streaming QA |
| Điều phối | Chạy trực tiếp trong phiên. Đợi duyệt riêng từng đợt GPU, báo PID đã dừng sau mỗi đợt. Chỉ tiến trình cô lập đọc nội dung, điều phối viên nhận JSON tổng hợp |

### Ma trận thử nghiệm

Mỗi dòng kế thừa dòng trước, chỉ thêm thành phần ghi trong bảng. Tất cả dùng cùng bộ kiểm tra, ngân sách retry và định dạng cuối. Tên R1–R4 bên dưới là mã prompt trong thí nghiệm T20-R1.

| Prompt | Thành phần khác biệt | Câu hỏi | Được chọn |
|---|---|---|---|
| R1 | Term theo mẫu Tencent, từng cặp `nguồn 翻译成 đích`, lệnh dịch cuối, bỏ tail | Chỉ dẫn và glossary còn lọt vào bản dịch không? | Chỉ đối chứng |
| R2 | Thêm đuôi bản dịch hợp lệ trong vùng `〖背景信息〗` | Ngữ cảnh giúp nối ý và xưng hô đến đâu? | Có |
| R3 | Thêm yêu cầu giữ đúng số lượng, thứ tự, số và nội dung từng cặp ngoặc | Có giảm lỗi cấu trúc và nội dung bên trong không? | Có |
| R4 | Thêm chỉ dẫn ngắn về giọng tiên hiệp và vai vế từ style, glossary | Có tăng điểm thể loại và xưng hô mà vẫn giữ nghĩa không? | Có |

Sàng lọc dùng seed 20261231, chương 670–672. Xác nhận dùng seed 20261232, clone mới từ 669, chạy lại 670–674 với duy nhất prompt thắng. Báo riêng ba chương lặp và hai chương mở rộng. Cả năm đều là dev. Một seed mới kiểm tra độ nhạy bước đầu. Không suy ra tác dụng thuần của từng thay đổi khi tail và lịch sử sửa giữa các nhánh đã khác nhau.

### Giới hạn tài nguyên đề xuất

| Đợt | Khối lượng tối đa theo thiết kế | Dự trù thời gian GPU | Gọi agy chấm | Token agy dự trù |
|---|---|---:|---:|---:|
| A · CPU, fixture tổng hợp | Kiểm thử và xác minh dữ liệu dẫn xuất | 0 | 0 | 0 |
| B · Screen | 4 × 3 = 12 lượt chương Hy | 50–95 phút | 6–9 | 0,30–0,85 triệu |
| C · Confirm có điều kiện | 1 × 5 = 5 lượt chương Hy | 20–40 phút | 10–15 | 0,30–0,85 triệu |
| Tổng nếu chạy đủ | 17 lượt chương Hy, tải thêm 0 byte | 70–135 phút | 16–24 | 0,60–1,70 triệu |

Ước lượng thời gian từ H2 21,2 phút/5 chương và H3 8K ban đầu 13,9 phút cho hai chương cùng một phần chương 672. Chưa cộng thời gian chấm, chờ quota và phát triển. Chi phí chấm tính theo bundle một chương, hai reviewer và tối đa một judge cho ID bất đồng. T20 cũ dùng 961.005 token cho 20 cuộc gọi gồm 5 nhãn. R1 xác minh và dùng lại nhãn. Dự toán token có sai số theo độ dài bundle. Nếu không còn ứng viên ngay sau kiểm tra local thì dừng trước khi chấm.

Trước mỗi đợt báo máy, số lượt chương, tải 0 byte, dự toán trên, xác nhận của người dùng và trạng thái quota. Giới hạn số cuộc gọi thực tế gồm cả lần lỗi. Theo dõi usage sau từng lượt. Tạm dừng trước lượt kế tiếp khi dự báo vượt ngân sách đã duyệt, chạm quota floor, thiếu usage hoặc cần tải lại model. Không tạo lịch chạy.

## 3. Bản đồ triển khai

| Tệp | Trách nhiệm |
|---|---|
| `tools/hybrid_benchmark/hy30/potential.py` mới | CLI nghiên cứu riêng, kiểm parent, khóa cấu hình, điều phối hai đợt, quyết định và báo cáo |
| `tools/hybrid_benchmark/hy30/prompt.py` | Thêm renderer R1–R4 và kiểm rò rỉ, giữ hợp đồng H1–H3 |
| `tools/hybrid_benchmark/hy30/spans.py` | Phân biệt chạm giới hạn với dấu câu hợp lệ, giữ dấu vết retry |
| `tools/hybrid_benchmark/hy30/local.py` | Kích hoạt chính sách theo profile nghiên cứu, kiểm trước khi promote |
| `tools/hybrid_benchmark/hy30/t20.py` | Tái sử dụng `run_arm`, `Grader`, `_rate`, thêm tùy chọn ghi telemetry và chọn profile |
| `tools/hybrid_benchmark/hy30/grading.py` | Đổi nhãn và thứ tự theo từng phiên chấm, ánh xạ về đúng hash |
| `tests/hy30/test_potential.py` mới và `test_spans.py`, `test_prompt.py`, `test_local.py`, `test_t20.py`, `test_grading.py` cùng thư mục | Kiểm thử hồi quy, fake transport, quyết định và resume |
| `docs/runbooks/hy-mt3-30b-benchmark.md` | Bổ sung lệnh đã kiểm chứng và cách đọc kết quả R1 |
| `docs/benchmarks/2027-01-01-hy-mt3-t20-r1-potential.md` | Báo cáo tổng hợp sau khi có quyết định, ghi ngày chạy thực tế trong nội dung |

Phạm vi ghi giới hạn ở benchmark, test, tài liệu và run riêng. Bảo vệ `books/*`, `.env`, `src/`, calibration, `v2120/v2130/v2131`, CLI sản xuất và hooks. Không commit dữ liệu riêng, đường dẫn máy, log, số dư, prompt thực hay nội dung truyện.

## 4. Đợt A · Việc cần làm trước khi chạy thật

### A1 · Chốt mã nền và xác minh parent

- [ ] Chạy từ gốc repo. Ghi HEAD và thay đổi sẵn có, gồm những tệp T19/T20 còn untracked. Giữ chúng khi tạo môi trường thực thi. Ghi digest nội dung mã benchmark đang dùng, cả file untracked, bên cạnh HEAD.

```powershell
$env:PYTHONUTF8=1
$env:UV_CACHE_DIR="$PWD\.uv-cache"
git status --short --branch
git rev-parse HEAD
git config --get core.hooksPath
uv lock --check --offline
uv run --offline python -m pytest -q tests/hy30
uv run --offline python -m tools.hybrid_benchmark.hy30 status --run win-hy30-02
```

- [ ] Đối chiếu mốc trước thay đổi là 106 test, smoke pass và dev fail. Mọi sai lệch phải được giải thích trước khi dùng parent.
- [ ] Thêm test fixture giả cho parent hợp lệ, đổi một byte artifact G, sai ID, receipt dev bị thay, snapshot hoặc tiền nhiệm thay đổi, link/junction, run con trùng parent. Chạy `uv run --offline python -m pytest -q tests/hy30/test_potential.py -k parent` và xác nhận ca đỏ trước khi nối logic.
- [ ] Trong `potential.py` dùng `check_trusted_root`, `safe_file`, `verified_smoke` và đoạn kiểm sau. Chỉ chấp nhận run ID hợp lệ, hai root tách biệt và parent cố định.

```python
inputs, smoke, configs = verified_smoke(parent, "win-hy30-02")
dev = read_json(parent / "dev-evidence.json")
receipt = load_and_verify_receipt(
    parent, "dev", expected_run_id="win-hy30-02",
    expected_machine="windows", expected_freeze=smoke["freeze"],
    expected_prev_digest=smoke["receipt_digest"], evidence=dev, require_pass=False,
)
if receipt["status"] != "fail" or dev["status"] != "fail" or dev["candidate"] is not None:
    raise PermissionError("unexpected parent decision")
```

- [ ] Xác minh `appendices/dev.json` theo `seal_appendix`, `snapshot-digests.json`, G profile, 5 ID 670–674 và `_artifact` đối chiếu `ratings.json` theo content hash. So sánh hash nguồn, nhãn, style, glossary đã lọc và tiền nhiệm giữa clone G cũ và clone R1 trước khi dùng lại. Dừng khi thiếu bằng chứng. Ghi rõ các hash được đối chiếu cục bộ và phần nào được receipt ràng buộc.
- [ ] Khóa `protocol.json` bất biến gồm parent digest, hash mã, đầu vào, seed, prompt, sampler, thứ tự chọn, ngân sách, rubric, bộ lọc và ngưỡng. Chạy lại test parent đến khi xanh. Chỉ mở `Ledger` ở run con.

### A2 · Sửa nhận diện cắt cụt và ghi đủ chi phí

- [ ] Trong `test_spans.py` tái tạo ca dấu hai chấm bằng nguồn tổng hợp. Mở rộng `is_truncated_output` với tham số keyword tùy chọn `source_span`. Test cả `stop`, `length`, cờ truncated, 4.096 token và đầu ra rỗng.

```python
def test_source_colon_is_valid_only_for_normal_stop():
    args = dict(source_span="他问：", text="Anh hỏi:", truncated=False,
                completion_tokens=32)
    assert not is_truncated_output(**args, finish_reason="stop")
    assert is_truncated_output(**args, finish_reason="length")
    assert is_truncated_output(**{**args, "source_span": "他问。"}, finish_reason="stop")
    assert is_truncated_output(**{**args, "truncated": True}, finish_reason="stop")
    assert is_truncated_output(**{**args, "completion_tokens": 4096}, finish_reason="stop")
```

- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_spans.py`. Xác nhận lỗi thiếu tham số. Trong `spans.py`, sau các điều kiện mạnh và trước kiểm dấu câu yếu, áp dụng ngoại lệ hẹp sau.

```python
if not stripped:
    return True
if (finish_reason == "stop" and source_span
        and source_span.rstrip().endswith(("：", ":"))
        and stripped.endswith(("：", ":"))):
    return False
```

- [ ] Truyền đúng lát nguồn `raw_text[lo:hi]` cho mẹ, con trái và con phải ở R1. Ưu tiên điểm cắt kín câu gần nhất trong cùng ngân sách khi có thể, giữ đủ offset, không vượt trần, không cắt giữa ngoặc hoặc thoại. Kiểm cả trường hợp không còn điểm thay thế. Với tín hiệu mạnh, hủy bản lỗi và chỉ cho chia đôi một lần. Giữ kiểm QA sau sinh.
- [ ] Trong `local.py`, ghi sự kiện trước khi trả lỗi. Trong `t20.py`, lưu từng attempt gồm chương, offset, chỉ số lần, lý do, loại dấu cuối nguồn/đích, finish reason, cờ truncation, token vào/ra, slot, giây, hash, trạng thái sửa và số ngoặc. Không ghi chuỗi nội dung vào sự kiện. Tổng mọi attempt kể cả lượt bị loại, tránh cộng lại kết quả ghép.
- [ ] Test giả lập mẹ bị cắt, trái thành công, phải lỗi. Yêu cầu 3 attempt, 1 lần chia, đủ chi phí, không promote và không chạy chương kế. Chạy `uv run --offline python -m pytest -q tests/hy30/test_spans.py tests/hy30/test_local.py tests/hy30/test_t20.py` đến khi xanh.

### A3 · Prompt, rò rỉ và bảo toàn ngoặc

- [ ] Thêm test đỏ cho bốn profile trong `test_prompt.py`. Kiểm R1 bỏ tail, R2–R4 có tail khi hợp lệ, continuation lấy đoạn vừa dịch, note bỏ tail, không mất term bắt buộc, nhãn trùng nguồn có fence riêng. Chạy `uv run --offline python -m pytest -q tests/hy30/test_prompt.py`.
- [ ] Trong `prompt.py`, tách định dạng cặp term từ dữ liệu có cấu trúc, dùng cùng lựa chọn term hiện tại. Một user message, không system prompt. Dựng các phần theo thứ tự dưới đây. Chọn fence có đánh số nếu đụng nội dung nguồn, term hoặc tail.

```python
parts = []
if mode != "R1" and effective_tail:
    parts.extend(["〖背景信息〗", effective_tail, "背景仅供参考，不得复述。"])
if pairs:
    parts.append("参考下面的翻译：")
    parts.extend(f"{src} 翻译成 {dst}" for src, dst in pairs)
if mode in {"R3", "R4"}:
    parts.append("逐一保留每对【】及其顺序、数字和单位，翻译括号内全部内容。")
if mode == "R4":
    parts.append("使用越南仙侠小说文风，保持叙述人称、人物辈分和对话称谓一致。")
    parts.extend(pronoun_rules)
parts.extend(["只把下方原文翻译成越南语，只输出译文，保留标题和段落。",
              "〖待翻译文本〗", raw_span])
messages = [{"role": "user", "content": "\n".join(parts)}]
```

- [ ] Dùng mapping thuật ngữ đã lọc cho `pairs`. Tạo `pronoun_rules` từ narrator/dialogue của nhân vật thực sự có mặt, giữ nguyên tên và đại từ Việt. Kiểm style của block trước khi áp dụng câu chỉ dẫn tiên hiệp. R3/R4 bảo toàn từng vùng rồi chuẩn hóa sang `[…]` bằng đường xử lý hiện có. Giữ phần văn bản bên trong mỗi cặp ngoặc để model dịch.
- [ ] Trong `local.py` kiểm đầu ra trước khi đưa vào tail và kiểm lại sau patch. Phát hiện nhãn đặc trưng kèm chỉ dẫn, nhiều dòng mapping trùng glossary hoặc chép nguyên đoạn tail dài. Chuẩn hóa khoảng trắng, đối chiếu nguồn, loại trừ câu lặp hợp lệ. Cờ yếu đứng riêng đưa vào chẩn đoán. Cờ mạnh cần nhãn kèm chỉ dẫn, ít nhất 2 dòng mapping khác nhau khớp glossary hoặc prefix trùng tail ít nhất 120 ký tự và 2 câu không có dấu hiệu lặp tương ứng trong nguồn.
- [ ] Kiểm số cặp, đóng/mở, thứ tự, số và đơn vị theo từng vùng. Dùng kiểm tra CPU làm cảnh báo cho biến thể số viết bằng chữ. Phiếu mù xác định mất nghĩa dù số cặp khớp. Cho tối đa một lần dịch lại với chỉ dẫn cô đọng khi rò rỉ chắc chắn, giữ term, tail hợp lệ và trần token. Giữ giới hạn một lần sửa local hiện hành. Nếu sau sửa còn rò rỉ chắc chắn hoặc mất cấu trúc thì dừng nhánh tại chương đó, lưu lý do. Không tự xóa dòng nghi vấn.
- [ ] Kiểm fixture có 45 cặp, thiếu 1, thừa 1, đảo hai số, nhãn nằm trong truyện, 2 dòng glossary giả, đoạn tail lặp, một câu thoại lặp hợp lệ. Chạy lại `uv run --offline python -m pytest -q tests/hy30/test_prompt.py tests/hy30/test_local.py`. Các ca cũ H1–H3 vẫn phải xanh.

### A4 · Điều phối, cô lập và phục hồi

- [ ] Thêm test CLI giả trong `test_potential.py` cho `screen`, `confirm`, `report`. Kiểm không chấp nhận stage khác, không mở confirm khi thiếu lựa chọn, không ghi parent, không đi tới pilot. Chạy `uv run --offline python -m pytest -q tests/hy30/test_potential.py -k 'stage or resume or lock'`.
- [ ] Định nghĩa lệnh riêng `python -m tools.hybrid_benchmark.hy30.potential` với `--run`, `--step screen|confirm|report`, `--resume`. Khởi tạo đường import `src` giống `hy30/__main__.py`. Lệnh báo cáo chỉ đọc bằng chứng và ghi tổng hợp. Tách phase trong ledger, tên arm, thư mục artifact, blind mapping và ID chấm giữa screen và confirm.
- [ ] Tạo clone đúng block dev bằng `clone_block`. Tổng quát hóa `first_chapter_clone` để lọc prefix liên tiếp 670–672 cho screen, gồm tiền nhiệm 669 trong catalog và state. Kiểm tập file thực tế và cấm chạy tiếp 673 dù người gọi cung cấp cả block. Confirm tạo clone mới đủ 5. Gọi `run_arm` qua factory benchmark và `local_only=True`.
- [ ] Tái sử dụng `_runtime`, `count_prompt`, `start_owned_server` và `stop_owned_server` trong `try/finally`. Kiểm port 18473, GPU và quyền sở hữu. Nếu bận thì dừng trước sinh. Test server lạ, crash khi nạp, lỗi giữa đoạn và dừng PID thất bại. Xác minh mọi PID của lượt đã dừng trước khi mở arm kế tiếp.
- [ ] Giữ lock ledger toàn đợt. Chặn mở trùng và thay đổi profile, seed, mã nguồn hoặc digest khi resume. Chỉ tái sử dụng arm đã có đủ profile, hash và trạng thái kết thúc hợp lệ. Bảo toàn lượt gián đoạn, cộng chi phí đã phát sinh. Nếu phải chạy lại ngoài hạn mức thì tạm dừng. Với intent agy thiếu result, đối soát trước mọi lần gọi lại.
- [ ] Chạy lại nhóm test điều phối, kiểm exit 0 hoàn thành nghiên cứu kể cả kết luận dừng, 2 tạm dừng, 3 vi phạm điều kiện hoặc bằng chứng không hợp lệ, 1 lỗi runtime. Tách kết luận nghiên cứu khỏi exit code bằng trường `decision`.

### A5 · Chấm mù và khóa quy tắc chọn

- [ ] Trong `test_grading.py`, test hai phiên nhận thứ tự/nhãn riêng và trả về đúng content hash. Test 2 bản giống nhau chỉ chấm một lần trong cùng ngữ cảnh, judge chỉ nhận ID bất đồng, thiếu phiếu chặn quyết định. Chạy `uv run --offline python -m pytest -q tests/hy30/test_grading.py`.
- [ ] Dùng `Grader.call`, `_rate` và `grade_blind_bundle`. Tạo mapping riêng theo đợt, chương, vai trò trước từng lần gọi, đổi về khóa nội bộ sau kiểm độ phủ. Giữ seed và mapping riêng tư có thể replay. Nếu hai hoán vị trùng khi có từ hai bản, xoay thứ tự phiên thứ hai. Không gửi model, thời gian hay lịch sử sửa cho reviewer. Xác minh hash nội dung và ngữ cảnh trước chấm.
- [ ] Chấm chung G với các bản đủ điều kiện trong một bundle/chương. Hai phiên agy native riêng, dùng cùng rubric v2.12. Judge xử lý bất đồng theo `needs_judge`. Giữ phiếu `brackets_ok=false`. Năm trục nghĩa, mượt, thể loại, xưng hô, ngữ pháp/ngoặc có trọng số 25/25/20/15/15. Báo số lỗi theo mã, vị trí và số chương bị ảnh hưởng.
- [ ] Kiểm thử quyết định bằng dữ liệu tổng hợp. Gọi `choose_h3` trên danh sách đã lọc, thêm khóa tên ổn định khi hòa hoàn toàn. Chỉ R2–R4 đủ 3/3, sạch rò rỉ, đủ phiếu, không mất payload, điểm trung bình ≥ 7,0 và kém G tối đa 1,5 điểm mới được xét. So sánh trên cùng ba chương, dùng số chưa làm tròn. Ưu tiên ít lỗi nặng, rồi điểm, rồi thời gian và số lần chia theo quy tắc chênh 0,10 của T20.
- [ ] Viết test biên trước khi cài đặt kết luận sau. `valid` yêu cầu đủ bằng chứng kỹ thuật và phiếu cho các bản hoàn thành. `complete` đếm chương hợp lệ, `clean` yêu cầu không lọt chỉ dẫn và không mất payload. `errors` là tổng lỗi nặng đã phân xử. Phân biệt lỗi hạ tầng với thất bại chất lượng.

```python
def verdict(*, valid, complete, clean, score, gemma, errors, gemma_errors):
    if not valid:
        return "inconclusive"
    if complete != 5 or not clean:
        return "stop_structure"
    if score < 7.0 or gemma - score > 1.5:
        return "stop_quality"
    if score < 8.0 or errors > gemma_errors:
        return "limited_potential"
    if score < 8.5:
        return "promising"
    return "strong_dev_signal"
```

```python
def test_verdict_boundaries():
    base = dict(valid=True, complete=5, clean=True, gemma=8.5,
                errors=8, gemma_errors=8)
    for score, expected in [(6.99, "stop_quality"), (7.0, "limited_potential"),
                            (8.0, "promising"), (8.5, "strong_dev_signal")]:
        assert verdict(score=score, **base) == expected
    assert verdict(score=8.9, **{**base, "clean": False}) == "stop_structure"
    assert verdict(score=8.9, **{**base, "valid": False}) == "inconclusive"
    assert verdict(score=7.0, **{**base, "gemma": 8.51}) == "stop_quality"
    assert verdict(score=8.9, **{**base, "errors": 9}) == "limited_potential"
```

- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_grading.py tests/hy30/test_potential.py`. Bổ sung test R1 thắng điểm vẫn không được chọn, tất cả thiếu bản, đồng điểm, sai số 0,10, quota pause, thiếu usage và replay hai lần không gọi agy.

### A6 · Kiểm chứng trước GPU

- [ ] Chạy xuyên suốt bằng fake transport cho 3 nhánh kết thúc gồm dừng sớm, đủ xác nhận và lỗi hạ tầng. Xác minh tổng tối đa 17 lượt chương theo ma trận, 24 cuộc gọi chấm, không gọi cloud dịch. Kiểm ngắt trước khi vượt ngân sách và khóa parent.
- [ ] Chạy các lệnh sau, yêu cầu tất cả xanh. Offline check phải báo GPU, agy, đọc sealed và ghi nguồn đều bằng 0.

```powershell
uv run --offline python -m pytest -q tests/hy30
uv run --offline python -m pytest -q
uv run --offline ruff check tools/hybrid_benchmark/hy30 tests/hy30
uv run --offline ruff format --check tools/hybrid_benchmark/hy30 tests/hy30
uv run --offline python tools/sync_harness_adapters.py --check
uv run --offline python tools/check_privacy_hygiene.py
uv run --offline python -m tools.hybrid_benchmark.hy30 offline-check --run cpu-check
uv run --offline python -m tools.hybrid_benchmark.hy30.potential --help
git diff --check
```

- [ ] Cập nhật runbook theo CLI đã kiểm chứng. Kiểm `git diff --cached --name-only` trước mỗi commit. Chia thay đổi theo nhóm kiểm hồi quy, prompt, runner và đánh giá. Chỉ stage phần của R1, tách thay đổi đã tồn tại khi bắt đầu.

## 5. Đợt B · Sàng lọc trên Windows

Các lệnh `potential` dưới đây là giao diện cần xây dựng ở A4. Thực hiện trực tiếp trong phiên sau khi qua A6 và được duyệt đợt B.

- [ ] Kiểm file model 19.502.694.048 byte, SHA-256 `6e301af0e6d374ff16953dd61665c53e2993ef0b439e2d5ee28f1b6f6570bfea`, server loopback trống, quota agy đủ và runtime trùng Gate 0. Ghi số đo VRAM trước khi nạp.

```powershell
$env:PYTHONUTF8=1
$env:UV_CACHE_DIR="$PWD\.uv-cache"
$env:HY30_GGUF="$PWD\.tmp-bench\hy-mt3-30b\models\Hy-MT3-30B-A3B-Q4_K_M.gguf"
uv run --offline python -m tools.hybrid_benchmark.hy30.potential --run win-hy30-r1-01 --step screen
```

- [ ] Kiểm bốn nhánh chạy lần lượt, chương 670–672 đúng thứ tự. Sau mỗi nhánh báo số bản hợp lệ, lý do dừng, số lần rò rỉ và PID đã dừng. Nhánh thiếu bản bị loại. Khi không có R2–R4 sạch và đủ bản, ghi `stop_structure` nếu do chất lượng, `inconclusive` nếu do hạ tầng.
- [ ] Nếu còn ứng viên, chấm mù từng chương với G và các nhánh hoàn thành, gồm R1 nếu đủ bản. Ghi `screen/selection.json` bất biến, đủ điểm từng ứng viên và lý do chọn hoặc loại. Nếu không đạt ngưỡng điểm, ghi `stop_quality` và đi thẳng tới báo cáo.
- [ ] Khi chấm xong, nếu mọi ứng viên còn lại đều mất payload, ghi `stop_structure`. Nếu thiếu phiếu hoặc phân xử, ghi `inconclusive`. Khi có ứng viên, báo 3 cặp điểm, chênh lệch, lỗi, chi phí thực, ước lượng còn lại và chờ xác nhận đợt C. Giữ nguyên cấu hình thắng.

## 6. Đợt C · Xác nhận một ứng viên

- [ ] Kiểm lại digest của protocol, lựa chọn, parent, mã và model. Dùng lại biến môi trường đợt B. Sau xác nhận đợt C, chạy trực tiếp.

```powershell
uv run --offline python -m tools.hybrid_benchmark.hy30.potential --run win-hy30-r1-01 --step confirm
```

- [ ] Chạy 670–674 từ clone mới, seed 20261232. Không đổi prompt, cap hay sampler giữa lượt. Dừng tại chương thiếu bản, ghi lý do và các chương phụ thuộc. Không chuyển sang ứng viên xếp sau.
- [ ] Khi đủ bản, chấm mù lại 5 cặp Hy/G. Báo `ΔL = mean(Hy_i − G_i)`, mức chênh từng trục, lỗi nặng/1.000 CJK, số chương thắng/hòa/thua, chi phí sửa và CJK nguồn hoàn tất/phút. Báo riêng thay đổi trên 670–672 khi đổi seed và kết quả 673–674.
- [ ] Kiểm toàn bộ PID của run đã dừng. Khi pause, tiếp tục đúng lệnh của đợt đó với `--resume` trong phạm vi được duyệt. Không dùng lại bằng chứng sai hash hoặc tự gọi lại lượt chưa đối soát.

## 7. Báo cáo và đóng nghiên cứu

- [ ] Chạy sau khi có quyết định đợt B hoặc C. Tái tính từ hiện vật, kiểm digest, không khởi động GPU hoặc gọi agy.

```powershell
uv run --offline python -m tools.hybrid_benchmark.hy30.potential --run win-hy30-r1-01 --step report
uv run --offline python -m tools.hybrid_benchmark.hy30 status --run win-hy30-02
```

- [ ] Ghi `report.json` riêng tư và báo cáo Markdown tổng hợp. So sánh với G chấm cùng đợt, ghi G 8,66 và H2 4,615 cũ ở cột lịch sử riêng. Tách số chương được yêu cầu, đã chạy, hợp lệ và được chấm. Không thay dữ liệu thiếu bằng 0. Ghi thời gian khởi động, dịch, sửa, chấm, tổng token và lượt bị hủy. Xác nhận parent vẫn `smoke=pass, dev=fail`.
- [ ] Báo riêng lỗi do bộ đo, rò rỉ prompt, thiếu cấu trúc và lỗi văn học còn lại. Phân biệt sáng kiến có thể kiểm bằng dev với bằng chứng chưa đủ để suy rộng sang truyện khác. Kết luận bằng một dòng dưới đây.

| Kết luận | Ý nghĩa |
|---|---|
| `inconclusive` | Thiếu bằng chứng kỹ thuật, nêu chính xác phần bị thiếu |
| `stop_structure` | Cấu hình không giữ được chuỗi dịch hợp lệ hoặc còn lỗi cấu trúc |
| `stop_quality` | Dưới 7,0 hoặc kém Gemma trên 1,5 điểm trong cùng đợt |
| `limited_potential` | Có cải thiện nhưng điểm dưới 8,0 hoặc lỗi nặng vượt Gemma. Báo nhóm lỗi còn lại |
| `promising` | Từ 8,0 đến dưới 8,5 và qua điều kiện phụ. Đáng cân nhắc nghiên cứu tiếp |
| `strong_dev_signal` | Từ 8,5 và qua điều kiện phụ. Tín hiệu tốt trên dev, chưa xác lập tương đương |

- [ ] Kiểm privacy, đường dẫn và các tệp thay đổi. Dừng sau báo cáo, kể cả khi đạt mức cao nhất.
