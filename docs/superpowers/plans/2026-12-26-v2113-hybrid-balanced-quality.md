# Hybrid v2.11.3 Balanced Quality Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Nâng chất lượng dịch local và đo riêng hiệu quả của hybrid trên 29 chương Kiếm Lai và 10 chương Cẩu Tại trước khi quyết định đổi mặc định.

**Architecture:** Một vòng điều phối, hai chính sách `legacy` và `balanced`. Tách hàm quyết định thuần khỏi runner và lưu trữ, giữ nguyên cơ chế quota, checkpoint, khóa và promotion journal. Dùng công cụ benchmark ngoài engine để khóa mẫu, chạy trên clone và tính điều kiện nghiệm thu.

**Tech Stack:** Python ≥3.13, uv, Pydantic 2, PyYAML, jieba, httpx, pytest, LangGraph/SQLite, PowerShell, agy native và llama-server loopback b13689.

**Spec:** [Thiết kế v2.11.3, mục 1–9](../specs/2026-12-26-v2113-hybrid-balanced-quality-design.md). Đọc cả hai tài liệu trước khi triển khai.

## Global Constraints

- Đợt 0 tạo mốc đối chứng. Đợt 1 sửa độ tin cậy. Đợt 2 thay prompt và cách chia. Không làm đợt 3–5, không thêm dependency ML, không fine-tuning.
- Giữ Gemma 4 26B A4B QAT UD-Q4_K_XL, MTP, q8_0, MoE, `temperature=0.2`, `top_p=0.95`, `top_k=64`, `min_p=0.05`, logit bias và reasoning của đối chứng. Không thêm lượt model cho chunk sạch.
- Giữ `--engine agy` mặc định. Hybrid dùng `legacy-v2112` khi thiếu policy cũ và trong thử nghiệm. `balanced-v1` chỉ bật tường minh tới khi qua mục 9.
- Không sửa `books/*`. Dữ liệu thực chỉ đi vào tác vụ cô lập trên clone mới dưới `.tmp-bench/`. Điều phối viên chỉ xem metadata và số liệu. Không dùng API LLM ngoài, không bật G1 credits, không đưa toàn văn, khóa, tên người dùng hay đường dẫn máy vào Git.
- Dịch tuần tự, không qua khoảng trống, không bỏ qua phê duyệt. Giữ sàn quota 5 giờ/tuần hiện có. Chi phí 15% là chỉ số nghiệm thu, không cho phép lưu bản sai.
- 17 chương Kiếm Lai để phát triển. Khóa danh sách 12 chương Kiếm Lai và 10 chương Cẩu Tại trước tối ưu. Chỉ mở chúng sau khóa cấu hình. Không thay `tools/phase3_sft/holdout.py`, không trộn dữ liệu đánh giá vào train, validation hoặc ví dụ.
- Chạy ở gốc repo. Đặt hai biến sau trong từng phiên PowerShell. Các lệnh commit trong kế hoạch dành cho lúc triển khai, chỉ stage đúng đường dẫn liệt kê và giữ hook `.githooks`.

```powershell
$env:PYTHONUTF8 = "1"
$env:UV_CACHE_DIR = "$PWD\.uv-cache"
```

## Review Focus

1. Hai truyện có thể trùng số chương. Khóa mọi kết quả theo `(book_slug, chapter_id)` và từ chối thiếu/trùng. Task 1 và 4.
2. Clone qua junction hoặc thư mục đã tồn tại có thể xóa dữ liệu. Kiểm tra đường dẫn thực trước mọi thao tác ghi. Task 2.
3. Resume với `--hybrid-chunk-target 4000` tường minh không được chuyển thành adaptive, kể cả sau đổi engine. Task 5.
4. Alias cấm của A là tên đúng của B ở chunk khác. Dừng trước khi thay hàng loạt, không đốt thêm lượt dịch. Task 7 và 12.
5. Chương 1515/1519 có thể ngắn hơn đuôi liền trước. Không sao chép đuôi, không đánh đồng thông báo đã kiểm với bản dịch thiếu. Task 4, 14 và 17.

---

## Bản đồ thay đổi

| Nhóm | Tệp chính | Kết quả |
|---|---|---|
| Đo lường | `tools/hybrid_benchmark/{manifest,workspace,run,score,cli}.py` | Khóa dải, clone an toàn, phát lại, chấm mù và quyết định theo nhóm |
| Cấu hình | `cli.py`, `orchestrator/{models,orchestrator}.py` | CLI, cấu hình hiệu lực, revision và lịch sử resume |
| Quy tắc | `orchestrator/{hybrid_terms,hybrid_policy,hybrid_quality}.py` | Bằng chứng, mức lỗi, điều kiện sửa và chặn |
| Suy luận | `orchestrator/runners/llama_server.py`, `orchestrator/{hybrid_budget,hybrid_chunks,hybrid_prompt}.py` | Một prompt đã dự toán, chia an toàn, giới hạn sinh |
| Điều phối | `orchestrator/{hybrid,hybrid_glossary,tracer}.py`, `workspace.py`, `qa.py`, `text_norm.py` | Thực thi policy, mining, log, lưu cảnh báo và phục hồi |
| Phát hành | `tests/`, `docs/benchmarks/`, metadata và nguồn hướng dẫn | Hồi quy hai profile, bằng chứng nghiệm thu và đường quay lại |

Tệp sản phẩm trong bảng thuộc `src/dich_truyen_agent/`. Các task dưới đây ghi đường dẫn đầy đủ. Mỗi ví dụ test ghi những điều kiện bắt buộc phải kiểm tra, thêm import từ module được chỉ định. Các fixture mô tả trong mỗi task phải được tạo trong cùng tệp test, chỉ dùng dữ liệu giả và `tmp_path`. Nếu cần fake pipeline, tái dùng `_setup_workspace`, `_FakeManager`, `_FakeLocalRunner` và `_make_pipeline` trong `tests/test_hybrid_orchestrator.py`. Không import test từ module sản phẩm.

Thứ tự thực hiện là thứ tự task. Mốc L0 cần xong trước khi thay hành vi. Các lệnh benchmark dùng giao diện **sẽ xây dựng** trong kế hoạch. Nếu thiếu bản đo thực, tiếp tục kiểm thử offline và ghi trạng thái chưa nghiệm thu. Chưa được mở tập độc lập hay đổi mặc định khi thiếu bằng chứng đầu vào.

## Đợt 0 — Đo baseline

### Task 1: Khóa 8 dải benchmark và trạng thái mở tập

**Files:**
- Create: `tools/hybrid_benchmark/__init__.py`, `tools/hybrid_benchmark/manifest.py`, `tests/test_hybrid_benchmark_manifest.py`
- Test: `tests/test_hybrid_benchmark_manifest.py`

**Interfaces:**
- Consumes: `EVAL_SLICES`, `HOLDOUT_RANGES` từ `tools/phase3_sft/holdout.py`, thông tin tiền nhiệm và snapshot ở §4.1.
- Produces: `SliceSpec(key: str, book: str, start: int, end: int, snapshot: str, group: str)`, `default_slices() -> tuple[SliceSpec, ...]`, `validate_manifest(slices: tuple[SliceSpec, ...]) -> None`, `require_open(group: str, frozen_digest: str | None, actual_digest: str) -> None`.

- [ ] **Step 1. Viết test đỏ.** Dùng `dataclasses.replace` để tạo dải lặp, dải sai snapshot và dải cuối trùng chương. Dùng hai slug với cùng ID để kiểm tra khóa ghép.

```python
def test_eight_ranges_and_holdout_lock():
    rows = default_slices()
    assert len(rows) == 8
    assert sum(x.end - x.start + 1 for x in rows) == 39
    assert sum(x.end - x.start + 1 for x in rows if x.group == "kl_dev") == 17
    assert [(x.start, x.end, x.snapshot) for x in rows if x.group == "gz_eval"] == [
        (1500, 1504, "chapter-1470.yaml"), (1515, 1519, "chapter-1485.yaml")]
    with pytest.raises(ValueError):
        validate_manifest(rows[:-1] + (rows[0],))
    for digest in (None, "mismatch"):
        with pytest.raises(ValueError):
            require_open("gz_eval", digest, "frozen")
```

- [ ] **Step 2. Xác nhận lỗi.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_benchmark_manifest.py`. Ca mới phải thất bại vì chưa có manifest được kiểm chứng.

- [ ] **Step 3.** Định nghĩa tuple bất biến theo §4.1 trong `manifest.py`. Dùng khóa `kl_dev`, `kl_eval`, `gz_eval`, dải inclusive. Kiếm Lai 4–8 dùng `seed-0003.yaml` của lần đóng băng, 84–85 và 1075–1084 lấy từ Phase 3. Đề cử 74–77, 90–93, 1092–1095 cho `kl_eval` theo §4.1. Với ba dải độc lập của Kiếm Lai, dùng lần lượt `chapter-0050.yaml`, `chapter-0050.yaml` và `chapter-1050.yaml` nếu chưa đổi mẫu. Ghi rõ snapshot và nguồn xác minh khi phải chọn dải thay thế.

- [ ] **Step 4.** Kiểm tra 17/12/10, các ID không lặp trong cùng truyện, snapshot trước đầu dải, đủ predecessor. Giữ hai khóa riêng cho digest danh sách và digest cấu hình đã chọn. `require_open` chỉ cho `kl_dev` chạy chưa khóa cấu hình. Với tập khác, kiểm tra digest trước mọi lượt dịch, ghi lịch sử mở và cấm dùng chế độ thử B1/B2.

- [ ] **Step 5. Kiểm tra lại.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_benchmark_manifest.py`. Mong đợi toàn bộ test qua, kể cả hồi quy cũ.

- [ ] **Step 6. Commit.**

```powershell
git add -- tools/hybrid_benchmark/__init__.py tools/hybrid_benchmark/manifest.py tests/test_hybrid_benchmark_manifest.py
git commit -m "test(benchmark): define frozen v2113 cross-book slices" -- tools/hybrid_benchmark/__init__.py tools/hybrid_benchmark/manifest.py tests/test_hybrid_benchmark_manifest.py
```

### Task 2: Clone riêng, không xóa hoặc thay nguồn

**Files:**
- Create: `tools/hybrid_benchmark/workspace.py`, `tests/test_hybrid_benchmark_workspace.py`
- Modify: `tools/clone_book_benchmark.py`
- Test: `tests/test_hybrid_benchmark_workspace.py`, `tests/test_clone_book_benchmark.py`

**Interfaces:**
- Consumes: `SliceSpec` từ Task 1, `clone_book_for_benchmark(source_dir, target_dir, new_slug, reset_glossary=True, *, start_chapter=1, end_chapter=None, glossary_snapshot=None)`.
- Produces: `check_target(source: Path, root: Path, target: Path) -> Path`, `prepare_slice(source: Path, root: Path, spec: SliceSpec, snapshot: Path) -> Path`. Thêm keyword `require_new: bool = False` cho helper cũ, luôn bật ở luồng mới.

- [ ] **Step 1. Viết test đỏ.** Dùng fixture clone từng dải hiện có. Thêm trường hợp cha qua symlink/junction trỏ về nguồn, tiền nhiệm bị sai hash, snapshot thiếu, chưa duyệt crawl và ngắt giữa lúc tạo thư mục.

```python
def test_existing_destination_survives(tmp_path):
    src = tmp_path / "books" / "source"
    root = tmp_path / ".tmp-bench"
    dst = root / "existing"
    src.mkdir(parents=True)
    dst.mkdir(parents=True)
    marker = dst / "keep"
    marker.write_text("intact", encoding="utf-8")
    for invalid in (dst, src, src / "sub", src.parent, root.parent / "other"):
        with pytest.raises(ValueError):
            check_target(src, root, invalid)
    assert marker.read_text(encoding="utf-8") == "intact"
```

- [ ] **Step 2. Xác nhận lỗi.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_benchmark_workspace.py tests/test_clone_book_benchmark.py`. Ca mới phải thất bại vì chưa có chế độ tạo đích mới an toàn.

- [ ] **Step 3.** Trong `workspace.py` giải đường dẫn thật, yêu cầu root chính là `.tmp-bench` của repo thử, chống junction thoát root, giao với nguồn và `books`. Kiểm tra cả canonical_path của mọi file sao chép. Tạo thư mục cha duy nhất bằng `tempfile.mkdtemp`. Với `require_new=True` gọi `mkdir(exist_ok=False)` và tuyệt đối không chạy `rmtree` kể cả khi đích xuất hiện sau bước kiểm tra.

- [ ] **Step 4.** Gọi helper với `reset_glossary=False` và snapshot đã xác nhận, giữ tiền nhiệm, cắt catalog tới cuối dải. Kiểm tra lại hash, status, glossary được lọc, style, stop-list và báo cáo crawl. Chỉ mang theo dữ liệu lịch sử trước lát cắt đã xác minh, nếu không có thì dùng stop-list rỗng như nhau. Không copy QA cũ. Thực thi quy tắc duyệt crawl và dừng khi thiếu bằng chứng. Bootstrapping ba seed chỉ trên clone riêng khi không có snapshot chương 3.

- [ ] **Step 5. Kiểm tra lại.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_benchmark_workspace.py tests/test_clone_book_benchmark.py`. Mong đợi toàn bộ test qua, kể cả hồi quy cũ.

- [ ] **Step 6. Commit.**

```powershell
git add -- tools/hybrid_benchmark/workspace.py tools/clone_book_benchmark.py tests/test_hybrid_benchmark_workspace.py tests/test_clone_book_benchmark.py
git commit -m "feat(benchmark): isolate range clones and preserve previous chapters" -- tools/hybrid_benchmark/workspace.py tools/clone_book_benchmark.py tests/test_hybrid_benchmark_workspace.py tests/test_clone_book_benchmark.py
```

### Task 3: Thu số liệu L0 và tách dữ liệu chấm khỏi telemetry

**Files:**
- Create: `tools/hybrid_benchmark/run.py`, `tests/test_hybrid_benchmark_run.py`
- Modify: `src/dich_truyen_agent/orchestrator/hybrid.py`, `src/dich_truyen_agent/orchestrator/tracer.py`
- Test: `tests/test_hybrid_benchmark_run.py`, `tests/test_orchestrator_tracer.py`

**Interfaces:**
- Consumes: `SliceSpec`, `prepare_slice`, `ActivityTracer.record_invocation(invocation_data: dict[str, Any]) -> None`, `BookOrchestrator.start`.
- Produces: `record_stage(root: Path, book: str, chapter: int, stage: str, text: str) -> Path` cho artifact riêng. `run_slice(spec: SliceSpec, branch: str, workspace: Path, output: Path, *, frozen_digest: str | None) -> Path` trả summary. `summarize_calls(calls: list[dict]) -> dict`.

- [ ] **Step 1. Viết test đỏ.** Fake kết quả gồm chunk lỗi, agy cứu chunk rồi dịch lại chương. Kiểm tra ID lặp, artifact trước/sau sửa, không ghi bản hỗn hợp thành local, không có văn bản trong summary.

```python
def test_cost_uses_every_distinct_call_once():
    calls = [dict(id="a", backend="agy", input_tokens=100, cached_tokens=70,
                  output_tokens=12), dict(id="b", backend="agy", input_tokens=8,
                  cached_tokens=0, output_tokens=2)]
    totals = summarize_calls(calls + calls[:1])
    assert totals["agy_total"] == 122
    assert totals["agy_cached"] == 70
    assert "text" not in totals
```

- [ ] **Step 2. Xác nhận lỗi.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_benchmark_run.py tests/test_orchestrator_tracer.py`. Ca mới phải thất bại vì thiếu phép tổng hợp và thu bản dịch theo giai đoạn.

- [ ] **Step 3.** Thêm callback quan sát mặc định `None` vào pipeline, trong công cụ đo gắn callback vào constructor khi tạo pipeline cho clone, giới hạn trong context manager của tiến trình benchmark. Bắt bản local sau chuẩn hóa, sau xử lý local trước agy và bản cuối, phân biệt đầu vào có đuôi từ agy. Chỉ ghi text ở thư mục riêng của clone theo khóa sách/chương/lần thử. Không đổi payload và tuyến của legacy. Khi thiếu bản local sạch, chạy lại riêng chỉ local, giữ cùng đầu vào đã đóng băng, không promote dở.

- [ ] **Step 4.** Dùng `BookOrchestrator.start` trên clone, gọi `require_open` trước khi cấp đích. Khi áp dụng callback benchmark, luôn khôi phục constructor gốc lúc rời context manager kể cả khi có exception. Chạy tuần tự từ tiền nhiệm theo các nhánh L0, A, B1, B2a–d và selected. L0 dùng mặc định cũ trước Task 5, kiểm tra parity với commit `3044d0d` trên fixture cố định. A dùng agy thuần mới. Ghi khóa manifest, hash model, server, template, style, glossary, stop-list, seed, thời gian chờ và thời gian thực. ID invocation duy nhất cho từng call, gắn retry với khoảng nguồn. Chi phí = input gồm cache + output. Nếu thiếu telemetry, báo thiếu, không thay bằng 0.

- [ ] **Step 5. Kiểm tra lại.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_benchmark_run.py tests/test_orchestrator_tracer.py`. Mong đợi toàn bộ test qua, kể cả hồi quy cũ.

- [ ] **Step 6. Commit.**

```powershell
git add -- tools/hybrid_benchmark/run.py src/dich_truyen_agent/orchestrator/hybrid.py src/dich_truyen_agent/orchestrator/tracer.py tests/test_hybrid_benchmark_run.py tests/test_orchestrator_tracer.py
git commit -m "feat(benchmark): trace isolated local and hybrid baselines" -- tools/hybrid_benchmark/run.py src/dich_truyen_agent/orchestrator/hybrid.py src/dich_truyen_agent/orchestrator/tracer.py tests/test_hybrid_benchmark_run.py tests/test_orchestrator_tracer.py
```

### Task 4: Chấm mù và tính cổng theo từng nhóm

**Files:**
- Create: `tools/hybrid_benchmark/score.py`, `tools/hybrid_benchmark/cli.py`, `tests/test_hybrid_benchmark_score.py`
- Test: `tests/test_hybrid_benchmark_score.py`

**Interfaces:**
- Consumes: `SliceSpec`, `run_slice` và dòng kết quả theo khóa sách/chương/nhánh. Tham khảo cách ẩn nhãn trong `tools/phase3_sft/eval_holdout_ab.py`, không dùng đường dẫn bản dịch lịch sử làm đối chứng mới.
- Produces: `chapter_score(values: tuple[float, float, float, float, float]) -> float`, `passes_group(group: str, metrics: dict) -> bool`, `evaluate(rows: list[dict], slices: tuple[SliceSpec, ...]) -> dict`, `main(argv: list[str] | None = None) -> int`.

- [ ] **Step 1. Viết test đỏ.** Thêm fixture đủ 39 khóa, kiểm tra từng trường hợp thiếu nhánh, điểm thực 0, thông báo đã kiểm, bản local_failed, hai truyện trùng ID, thay chữ bên trong ngoặc và một nhóm không đạt dù trung bình toàn bộ đạt.

```python
def test_thresholds_are_per_group():
    m = dict(complete=True, errors=0, local=7.5, hybrid=8.0, agy=9.0,
             cost_ratio=0.15, throughput_ratio=0.80, operational_ok=True)
    assert chapter_score((10, 0, 0, 0, 0)) == 2.5
    assert passes_group("kl_dev", m) and passes_group("kl_eval", m)
    assert not passes_group("gz_eval", m)
    assert passes_group("gz_eval", dict(m, throughput_ratio=0.90))
    for change in (dict(complete=False), dict(errors=1), dict(cost_ratio=0.151),
                   dict(agy=9.01), dict(hybrid=7.99), dict(local=7.49)):
        assert not passes_group("kl_eval", dict(m, **change))
```

- [ ] **Step 2. Xác nhận lỗi.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_benchmark_score.py`. Ca mới phải thất bại vì chưa có quy tắc tính điểm và điều kiện riêng cho Cẩu Tại.

- [ ] **Step 3.** Ẩn nhãn, đảo theo chương bằng seed lưu riêng. Chấm bằng tác vụ native cô lập, giữ khóa giải mù ngoài bundle. Trọng số 25/25/20/15/15, kiểm tra miền 0–10, phân xử bất đồng nghiêm trọng hoặc lệch ≥1. Chỉ cho phép `note_checked` với nhãn `author_note` đã khóa ở 1515/1519 và đủ kiểm tra §4.3. Văn xuôi, thiếu dữ liệu và lỗi local tuân thủ §4.3. Không gán điểm 0 cho dữ liệu thiếu.

- [ ] **Step 4.** Tính trung bình chương đủ cặp, tỷ lệ tổng token, tỷ lệ thông lượng bằng tổng CJK chia tổng giây hoạt động mỗi nhánh. Thiếu mẫu, mẫu số 0, giá trị không hữu hạn hoặc digest lệch thì chưa đạt. Báo từng dải, riêng sáu chương lịch sử, rồi ba nhóm. Chỉ cho qua khi cả ba đều đạt và mọi ca hồi quy bắt buộc qua.

- [ ] **Step 5.** Xây CLI `python -m tools.hybrid_benchmark.cli` theo hợp đồng vận hành bên dưới. Ghi JSON cục bộ dưới `.tmp-bench/v2113/`, ID lượt duy nhất, chỉ in số liệu. `freeze` yêu cầu đủ bằng chứng dev và nhãn, `evaluate` không tự đổi mặc định. Test fake chạy từ manifest tới quyết định cuối và từ chối đánh giá khi thiếu một nhóm.

- [ ] **Step 6. Kiểm tra lại.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_benchmark_score.py`. Mong đợi toàn bộ test qua, kể cả hồi quy cũ.

- [ ] **Step 7. Commit.**

```powershell
git add -- tools/hybrid_benchmark/score.py tools/hybrid_benchmark/cli.py tests/test_hybrid_benchmark_score.py
git commit -m "feat(benchmark): score blind pairs and enforce independent book gates" -- tools/hybrid_benchmark/score.py tools/hybrid_benchmark/cli.py tests/test_hybrid_benchmark_score.py
```


### Mốc đo L0 trước Task 5

Mọi subcommand ở đây là hợp đồng của Task 4, chạy từ repo sau khi hoàn thiện công cụ. Dùng `--root .tmp-bench/v2113` mặc định. Không đưa tham số khóa bí mật lên CLI. `prepare` đọc metadata, kiểm tra snapshot và history, ghi `manifest.json` cùng digest danh sách. Chọn và ghi lý do thay dải Kiếm Lai nếu ca đề cử trùng lịch sử điều chỉnh. Tệp `labels.json` do tác vụ cô lập lập từ nguồn 1515/1519, trước khi xem output, gồm khóa sách/chương, nhãn, căn cứ ngắn và hash nguồn. Nếu không xác nhận là thông báo, giữ `prose`.

- [ ] Tạo manifest và kiểm tra danh sách đã khóa.

```powershell
uv run python -m tools.hybrid_benchmark.cli prepare --books books
```

Kỳ vọng `slices=8 kl_dev=17 kl_eval=12 gz_eval=10`, hash tiền nhiệm hợp lệ cho cả tám dải. Kiểm tra `chapter-1470.yaml` và `chapter-1485.yaml` đúng lần lượt 2.469 và 2.495 mục trên dữ liệu hiện tại trước lọc. Nếu nguồn đã đổi, ghi nhận sai khác và tạo manifest mới có lý do.

- [ ] Chạy mốc cũ và đối chứng mới qua clone riêng, lưu L0 trước khi thay hành vi.

```powershell
uv run python -m tools.hybrid_benchmark.cli run --group kl_dev --branches L0,A
```

Mong đợi 17 kết quả mỗi nhánh, bao gồm trạng thái thất bại thực nếu có. Tách thời gian chờ quota, giữ attempt log. Mỗi `run` nhận danh sách nhánh, đọc manifest và tự cấp đích mới. Không tái sử dụng artifact khác digest. Dùng cùng harness đo cho L0 và các biến thể, lưu commit L0 để tái lập trong lượt độc lập bằng profile legacy sau kiểm tra parity.

## Đợt 1 — Chính sách và phục hồi

### Task 5: Profile CLI, revision và khôi phục cấu hình

**Files:**
- Modify: `src/dich_truyen_agent/cli.py`, `src/dich_truyen_agent/orchestrator/models.py`, `src/dich_truyen_agent/orchestrator/orchestrator.py`, `.env.example`
- Test: `tests/test_orchestrator_models.py`, `tests/test_orchestrator_policy_resume.py`, `tests/test_hybrid_orchestrator.py`

**Interfaces:**
- Consumes: `OrchestratorConfig.resolve_hybrid_settings`, `RunPolicy.from_config`, `BookOrchestrator.resume` và §2.
- Produces: `resolve_quality_policy(saved: dict, overrides: dict) -> dict` trong `orchestrator/models.py` trả bốn trường profile, revision và hai cờ explicit cùng số override được truyền. Thêm `explicit_quality_profile: str | None = None` vào resolver.

- [ ] **Step 1. Viết test đỏ.** Dùng monkeypatch đặt env trái với policy cũ. Mở rộng test CLI start/resume cho cờ sai, khoảng trắng, ngưỡng bằng mặc định, đổi agy → hybrid hai lần, LoRA và MTP none.

```python
def test_resume_preserves_explicit_default(monkeypatch):
    monkeypatch.setenv("DICH_TRUYEN_HYBRID_QUALITY_PROFILE", "balanced")
    assert resolve_quality_policy({}, {})["hybrid_quality_profile"] == "legacy"
    saved = dict(hybrid_quality_profile="balanced", hybrid_quality_revision="balanced-v1",
                 hybrid_chunk_target_cjk=4000, hybrid_chunk_target_explicit=True)
    assert resolve_quality_policy(saved, {})["hybrid_chunk_target_explicit"] is True
    with pytest.raises(ValueError):
        resolve_quality_policy(dict(saved, hybrid_quality_revision="unknown"), {})
```

- [ ] **Step 2. Xác nhận lỗi.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_orchestrator_models.py tests/test_orchestrator_policy_resume.py tests/test_hybrid_orchestrator.py`. Ca mới phải thất bại vì chưa có trường ghim profile hoặc explicit.

- [ ] **Step 3.** Thêm cờ CLI `--hybrid-quality-profile` choices `legacy`, `balanced`, default `None`, biến `DICH_TRUYEN_HYBRID_QUALITY_PROFILE`, hai cờ explicit và revision ở cả config và policy. Áp thứ tự CLI, env, .env, mặc định mới. Với Python trực tiếp dùng tập trường truyền vào trước khi điền số mặc định. Không thay hành vi agy thuần.

- [ ] **Step 4.** Ghim policy trước model. Đọc run cũ theo bảng §2.2, override tường minh có lịch sử và chỉ hiệu lực từ chương chưa promote. Không sửa hash gate chờ duyệt. Ghi rõ thời kỳ opt-in trong `.env.example`. Trong các task trung gian không quảng bá balanced cho vận hành thật trước Task 12.

- [ ] **Step 5. Kiểm tra lại.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_orchestrator_models.py tests/test_orchestrator_policy_resume.py tests/test_hybrid_orchestrator.py`. Mong đợi toàn bộ test qua, kể cả hồi quy cũ.

- [ ] **Step 6. Commit.**

```powershell
git add -- src/dich_truyen_agent/cli.py src/dich_truyen_agent/orchestrator/models.py src/dich_truyen_agent/orchestrator/orchestrator.py .env.example tests/test_orchestrator_models.py tests/test_orchestrator_policy_resume.py tests/test_hybrid_orchestrator.py
git commit -m "feat(hybrid): persist quality profile and explicit chunk overrides" -- src/dich_truyen_agent/cli.py src/dich_truyen_agent/orchestrator/models.py src/dich_truyen_agent/orchestrator/orchestrator.py .env.example tests/test_orchestrator_models.py tests/test_orchestrator_policy_resume.py tests/test_hybrid_orchestrator.py
```

### Task 6: Ngân sách token và lý do kết thúc

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/hybrid_budget.py`, `tests/test_hybrid_budget.py`
- Modify: `src/dich_truyen_agent/orchestrator/runners/llama_server.py`
- Test: `tests/test_hybrid_budget.py`, `tests/test_llama_server_runner.py`

**Interfaces:**
- Consumes: `LocalCompletionResult`, `_estimate_prompt_tokens(text: str) -> int`, `httpx.MockTransport`.
- Produces: `Budget(prompt: int, reserve: int, max_tokens: int, fits: bool)`. `budget(ctx: int, prompt: int, cjk: int, chars: int, limit: int = 12288) -> Budget`, `is_cut(result: LocalCompletionResult) -> bool`. Thêm `LlamaContextOverflowError` riêng.

- [ ] **Step 1. Viết test đỏ.** Giả lập stop, length, truncated, thiếu finish_reason khi chạm giới hạn, HTTP 400 vượt context và lỗi mạng. Kiểm tra fake cũ thiếu ba trường vẫn hoạt động.

```python
def test_budget_and_cut():
    b = budget(16384, 12000, 3000, 3600)
    assert (b.max_tokens, b.reserve, b.fits) == (3872, 4928, False)
    assert budget(16384, 14500, 1500, 1800).max_tokens == 1372
    assert is_cut(LocalCompletionResult("ok", 0.1, finish_reason="length"))
    assert is_cut(LocalCompletionResult("ok", 0.1, truncated=True))
    assert not is_cut(LocalCompletionResult("ok", 0.1, finish_reason="stop"))
```

- [ ] **Step 2. Xác nhận lỗi.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_budget.py tests/test_llama_server_runner.py`. Ca mới phải thất bại vì thiếu Budget và telemetry kết thúc.

- [ ] **Step 3.** Thêm `finish_reason`, `truncated`, `requested_max_tokens` tùy chọn, mặc định `None`. Parse choice đầu và tín hiệu server cung cấp. Không cast `"false"` thành true. Chỉ gắn exception overflow cho lỗi rõ ràng, không đồng nhất mọi 400 với context.

- [ ] **Step 4.** Dùng công thức §5.1. `P=ceil(1.10 × _estimate_prompt_tokens(rendered))` đã gồm 128, không cộng lại. `R=ceil(max(512,1.6×CJK+128,0.8×chars+128))`, `M=min(limit,C-P-512)`. Ghi trước khi khóa nếu chọn lại hệ số theo p95 L0. Không gửi nếu M<R. Với patch ước lượng JSON từ chính danh sách dòng thay dự kiến và overhead 128, trần 2.048. Không đổi request legacy.

- [ ] **Step 5. Kiểm tra lại.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_budget.py tests/test_llama_server_runner.py`. Mong đợi toàn bộ test qua, kể cả hồi quy cũ.

- [ ] **Step 6. Commit.**

```powershell
git add -- src/dich_truyen_agent/orchestrator/hybrid_budget.py src/dich_truyen_agent/orchestrator/runners/llama_server.py tests/test_hybrid_budget.py tests/test_llama_server_runner.py
git commit -m "feat(llama): expose truncation evidence and budget generation" -- src/dich_truyen_agent/orchestrator/hybrid_budget.py src/dich_truyen_agent/orchestrator/runners/llama_server.py tests/test_hybrid_budget.py tests/test_llama_server_runner.py
```

### Task 7: Khớp tên theo vùng và phát hiện xung đột

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/hybrid_terms.py`, `tests/test_hybrid_terms.py`
- Modify: `src/dich_truyen_agent/orchestrator/hybrid_quality.py`
- Test: `tests/test_hybrid_terms.py`, `tests/test_hybrid_quality.py`

**Interfaces:**
- Consumes: `GlossaryContext`, `GlossaryContextTerm` từ `src/dich_truyen_agent/models.py`, bộ chuẩn hóa i/y và `find_rejected_alias_usages`.
- Produces: `count_terms(raw: str, vi: str, ctx: GlossaryContext) -> dict[str, TermCount]` với `TermCount(n_src, n_expected, n_rejected, source_spans, target_lines, ambiguous)`. `alias_collisions(chapter_ctx: GlossaryContext, vi: str) -> list[tuple[str, str, str]]` trả khóa A, B và alias.

- [ ] **Step 1. Viết test đỏ.** Tạo fixture `wei_ctx` với nhân vật `魏檗` chưa canonical, tên Việt Ngụy Bách, alias cấm Ngụy Bấn. Thử cả 0, 1 và 17 lần đúng. Thêm hai tên lồng, trùng tên Việt, khác hoa thường, Unicode tổ hợp, địa danh có danh từ loại và tên hai chữ `崔瀺`.

```python
def test_one_match_cannot_mask_sixteen_aliases(wei_ctx):
    row = count_terms("魏檗。" * 17, "Ngụy Bách. " + "Ngụy Bấn. " * 16, wei_ctx)["魏檗"]
    assert (row.n_src, row.n_expected, row.n_rejected) == (17, 1, 16)
    assert len(row.source_spans) == 17
    assert not row.ambiguous
```

- [ ] **Step 2. Xác nhận lỗi.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_terms.py tests/test_hybrid_quality.py`. Ca mới phải thất bại vì bộ kiểm tra hiện tại chỉ xét có mặt.

- [ ] **Step 3.** Ở nguồn ưu tiên khớp dài nhất theo offset, giữ tên ngắn xuất hiện riêng, không lọc POS với nhân vật hoặc canonical. Đích dùng NFC, casefold, biên từ, không đếm hai lần và không suy ra alias mới. Đếm theo vùng mốc, chunk và chương. Ghi mơ hồ nếu hai khóa có chung tên Việt.

- [ ] **Step 4.** Tính va chạm trên context **toàn chương** trước mọi thao tác thay alias. Chuỗi khớp theo cổng cứng → `glossary_alias_collision`. Trùng sau gấp i/y hoặc casefold → cấm tự sửa, chuyển REVIEW nếu cổng cứng không bắt. Giữ helper tương thích cho legacy.

- [ ] **Step 5. Kiểm tra lại.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_terms.py tests/test_hybrid_quality.py`. Mong đợi toàn bộ test qua, kể cả hồi quy cũ.

- [ ] **Step 6. Commit.**

```powershell
git add -- src/dich_truyen_agent/orchestrator/hybrid_terms.py src/dich_truyen_agent/orchestrator/hybrid_quality.py tests/test_hybrid_terms.py tests/test_hybrid_quality.py
git commit -m "feat(hybrid): count glossary occurrences and guard ambiguous aliases" -- src/dich_truyen_agent/orchestrator/hybrid_terms.py src/dich_truyen_agent/orchestrator/hybrid_quality.py tests/test_hybrid_terms.py tests/test_hybrid_quality.py
```

### Task 8: Đánh giá cấu trúc và quyết định thống nhất

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/hybrid_policy.py`, `tests/test_hybrid_policy.py`
- Modify: `src/dich_truyen_agent/orchestrator/hybrid_quality.py`, `src/dich_truyen_agent/text_norm.py`, `src/dich_truyen_agent/orchestrator/runners/gguf_vocab.py`
- Test: `tests/test_hybrid_policy.py`, `tests/test_hybrid_quality.py`, `tests/test_qa.py`

**Interfaces:**
- Consumes: `TermCount` và `alias_collisions` từ Task 7, `is_cut` từ Task 6, `verify_chunk_translation` hiện có.
- Produces: `assess(raw: str, vi: str, ctx: GlossaryContext, *, chapter_ctx: GlossaryContext, tone: str, scope: str, cut: bool = False, repaired: bool = False) -> QualityDecision`. `scope` là `first`, `continuation` hoặc `chapter`. Dùng `Finding`, `QualityDecision.status`, `.codes`, `.findings` và `.action` theo §3.1.

- [ ] **Step 1. Viết test đỏ.** Dùng `empty_ctx = GlossaryContext(chapter_id=1)` và ca có tên chưa khóa. Thêm kiểm thử toàn bộ bảng §5.2, bao gồm ngoặc đơn lệch, apostrophe nội từ, bỏ sót đầu continuation, 1/17 chưa có alias, 2/4, “tôi luyện”, Hangul và profile hiện đại.

```python
def test_missing_both_dividers_fails(empty_ctx):
    q = assess("甲\n————\n————\n乙", "Một.\nHai.", empty_ctx,
               chapter_ctx=empty_ctx, tone="archaic", scope="continuation")
    assert q.status == "FAIL" and "missing_scene_dividers" in q.codes
    assert normalize_cjk_punctuation("【A 12】 và 【B】") == "[A 12] và [B]"
```

- [ ] **Step 2. Xác nhận lỗi.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_policy.py tests/test_hybrid_quality.py tests/test_qa.py`. Ca mới phải thất bại vì chưa có chính sách ba trạng thái.

- [ ] **Step 3.** Đặt tập ký tự nền ở `text_norm.py`, giữ đúng bảng bias GGUF. Tạo bộ kiểm tra mở rộng cho balanced, đếm ngoặc theo thứ tự và kiểm tra lại ở chương, phân biệt dấu câu của nguồn. Tách số liệu quan sát 2,90 và 78% khỏi quyết định cứng cũ. Không làm đổi QA của legacy.

- [ ] **Step 4.** Áp thứ tự collision → cắt/thiếu nặng → lỗi định vị → review → pass. Không cho một cảnh báo xóa FAIL. Chỉ áp modern-pronoun cho archaic, khi đã sửa vẫn còn cụm cấm rõ thì FAIL. Tên vắng hoặc tỷ lệ <0,5 với n≥2 không đủ xác nhận thì REVIEW. Kiểm tra văn bản sau chuẩn hóa chứ không tin `ver.ok` đơn lẻ.

- [ ] **Step 5. Kiểm tra lại.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_policy.py tests/test_hybrid_quality.py tests/test_qa.py`. Mong đợi toàn bộ test qua, kể cả hồi quy cũ.

- [ ] **Step 6. Commit.**

```powershell
git add -- src/dich_truyen_agent/orchestrator/hybrid_policy.py src/dich_truyen_agent/orchestrator/hybrid_quality.py src/dich_truyen_agent/text_norm.py src/dich_truyen_agent/orchestrator/runners/gguf_vocab.py tests/test_hybrid_policy.py tests/test_hybrid_quality.py tests/test_qa.py
git commit -m "feat(hybrid): classify hard failures and evidence-based review" -- src/dich_truyen_agent/orchestrator/hybrid_policy.py src/dich_truyen_agent/orchestrator/hybrid_quality.py src/dich_truyen_agent/text_norm.py src/dich_truyen_agent/orchestrator/runners/gguf_vocab.py tests/test_hybrid_policy.py tests/test_hybrid_quality.py tests/test_qa.py
```

### Task 9: Lập khoảng nguồn và tách lại có giới hạn

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/hybrid_chunks.py`, `tests/test_hybrid_chunks.py`
- Modify: `src/dich_truyen_agent/orchestrator/hybrid_quality.py`
- Test: `tests/test_hybrid_chunks.py`, `tests/test_hybrid_quality.py`

**Interfaces:**
- Consumes: `count_cjk_chars` trong `orchestrator/session_budget.py`, logic ngoặc và dòng phân cảnh của `hybrid_quality.py`.
- Produces: `ChunkPlan` theo §3.1 với `start, end, depth, parent_id, continuation, reason` cùng mốc do bộ ghép sở hữu. `plan_ranges(raw: str, target: int) -> list[ChunkPlan]`, `rebuild_source(raw: str, chunks: list[ChunkPlan]) -> str`, `split_for_retry(raw: str, part: ChunkPlan) -> tuple[ChunkPlan, ChunkPlan] | None`.

- [ ] **Step 1. Viết test đỏ.** Thử CRLF, dấu liên tiếp, thoại lồng xuyên dòng, nguồn một câu quá dài, chỉ có dấu và split một con sau lỗi. Dùng chuỗi nhiều đoạn để mỗi phía có biên hợp lệ.

```python
def test_retry_is_one_level_and_preserves_offsets():
    raw = ("甲。\r\n" * 8) + "————\r\n————\r\n" + ("乙。\r\n" * 8)
    root, = plan_ranges(raw, 4000)
    left, right = split_for_retry(raw, root)
    assert left.start == 0 and right.end == len(raw)
    assert not left.continuation and right.continuation
    assert rebuild_source(raw, [left, right]) == raw
    assert split_for_retry(raw, right) is None
```

- [ ] **Step 2. Xác nhận lỗi.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_chunks.py tests/test_hybrid_quality.py`. Ca mới phải thất bại vì chưa có offset và phép phục hồi nguồn.

- [ ] **Step 3.** Lưu offset nửa mở trên chuỗi gốc, không tìm offset bằng `str.find` trên câu lặp. Tách có giới hạn trước sinh tại biên đoạn/câu đã đóng ngoặc. Mốc bị tách được lưu nguyên nhóm ở biên, không đưa hai lần vào prompt. Dựng lại nguồn từ các lát đã kiểm tra không trống, không chồng, đủ đầu cuối và mốc.

- [ ] **Step 4.** Tách cứu bản cụt chỉ một cấp theo trung điểm CJK, dùng ký tự khi cần, mỗi con ngắn hơn và có văn xuôi. Không có biên thì trả `None`. Cờ continuation kế thừa ở con trái, con phải luôn tiếp nối. Không tạo chunk chỉ chứa dấu.

- [ ] **Step 5. Kiểm tra lại.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_chunks.py tests/test_hybrid_quality.py`. Mong đợi toàn bộ test qua, kể cả hồi quy cũ.

- [ ] **Step 6. Commit.**

```powershell
git add -- src/dich_truyen_agent/orchestrator/hybrid_chunks.py src/dich_truyen_agent/orchestrator/hybrid_quality.py tests/test_hybrid_chunks.py tests/test_hybrid_quality.py
git commit -m "feat(hybrid): preserve source spans and bound retry splits" -- src/dich_truyen_agent/orchestrator/hybrid_chunks.py src/dich_truyen_agent/orchestrator/hybrid_quality.py tests/test_hybrid_chunks.py tests/test_hybrid_quality.py
```

### Task 10: Bản vá giới hạn và thống kê quyết định

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/hybrid_repair.py`, `tests/test_hybrid_repair.py`
- Modify: `src/dich_truyen_agent/orchestrator/runners/llama_server.py`, `src/dich_truyen_agent/orchestrator/tracer.py`
- Test: `tests/test_hybrid_repair.py`, `tests/test_llama_server_runner.py`, `tests/test_orchestrator_tracer.py`

**Interfaces:**
- Consumes: `QualityDecision` Task 8, `LocalCompletionResult` và giới hạn Task 6.
- Produces: `validate_patches(payload: str, allowed: set[int], *, cut: bool) -> dict[int, str] | None`, `accept_edit(before: QualityDecision, after: QualityDecision, targets: set[str]) -> bool`. `ActivityTracer.record_quality(event: dict) -> None` ghi sự kiện §7.

- [ ] **Step 1. Viết test đỏ.** Thêm case JSON rỗng/cụt, index bool, 0, trùng số dòng, newline, patch sinh alias mới hoặc xóa tên, 15/16 dòng, sửa thiếu một phần và log có snippet.

```python
def test_reject_whole_patch_on_duplicate_line():
    payload = '{"patches":[{"line":2,"text":"a"},{"line":2,"text":"b"}]}'
    assert validate_patches(payload, {2}, cut=False) is None
    assert validate_patches('{"patches":[]}', {2}, cut=False) == {}
    assert validate_patches(payload, {1}, cut=True) is None
```

- [ ] **Step 2. Xác nhận lỗi.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_repair.py tests/test_llama_server_runner.py tests/test_orchestrator_tracer.py`. Ca mới phải thất bại vì runner cũ lọc từng phần thay vì từ chối cả bản vá.

- [ ] **Step 3.** Thêm chế độ strict riêng ở runner cho balanced. Kiểm tra toàn bộ JSON trước khi lọc dòng, chỉ nhận kết quả hợp lệ nguyên khối. Chi phí token theo Task 6. Hợp dòng lỗi xác định tối đa 15, ngữ cảnh trước/sau chỉ đọc. Không cho phép suy từ vùng mơ hồ thành quyền sửa cả đoạn.

- [ ] **Step 4.** So sánh finding theo mã và vùng, chỉ giữ nếu giảm lỗi mục tiêu, bảo toàn tên đúng và cấu trúc, không thêm FAIL. Ghi ID mỗi lần gọi, đếm attempted, patch_applied, resolved, accepted_with_warning và escalated. Bản rỗng không tăng succeeded. Chỉ đưa trường cho phép vào `hybrid-quality.jsonl`, không log nội dung, path máy hay key. Tổng hợp theo revision, giữ legacy.

- [ ] **Step 5. Kiểm tra lại.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_repair.py tests/test_llama_server_runner.py tests/test_orchestrator_tracer.py`. Mong đợi toàn bộ test qua, kể cả hồi quy cũ.

- [ ] **Step 6. Commit.**

```powershell
git add -- src/dich_truyen_agent/orchestrator/hybrid_repair.py src/dich_truyen_agent/orchestrator/runners/llama_server.py src/dich_truyen_agent/orchestrator/tracer.py tests/test_hybrid_repair.py tests/test_llama_server_runner.py tests/test_orchestrator_tracer.py
git commit -m "feat(hybrid): validate repair transactions and record decisions" -- src/dich_truyen_agent/orchestrator/hybrid_repair.py src/dich_truyen_agent/orchestrator/runners/llama_server.py src/dich_truyen_agent/orchestrator/tracer.py tests/test_hybrid_repair.py tests/test_llama_server_runner.py tests/test_orchestrator_tracer.py
```

### Task 11: Lưu cảnh báo cùng transaction promote

**Files:**
- Create: `src/dich_truyen_agent/hybrid_warnings.py`
- Modify: `src/dich_truyen_agent/workspace.py`, `src/dich_truyen_agent/qa.py`
- Test: `tests/test_workspace.py`, `tests/test_qa.py`, `tests/test_orchestrator_promotion.py`

**Interfaces:**
- Consumes: `PromotionTargetWrite`, `PromotionJournal`, `promote_chapter_translation` và `run_qa_check`. Payload sạch từ Task 8.
- Produces: `QualityRecord(chapter_id: int, sha256: str, revision: str, findings: list[dict])`, `quality_targets(root: Path, chapter_id: int, dest_after_sha: str, record: QualityRecord | None) -> list[PromotionTargetWrite]`. Thêm keyword `quality_record: QualityRecord | None = None` vào promote.

- [ ] **Step 1. Viết test đỏ.** Tạo fixture `warning_case` ở `tests/test_orchestrator_promotion.py` dựa trên `workspace_with_staged_chapter`, dùng `recover_chapter_promotion(workspace_root, chapter_id)`, staging hợp lệ, không proposal, cho phép trigger `PromotionFailpoint` và gọi recovery thật. `warning_case` cung cấp `interrupted_at(point: str)`, `recover()`, `chapter_hash()`, `saved()`, `qa_codes()`.

```python
def test_quality_record_recovers_without_proposals(warning_case):
    warning_case.interrupted_at("after_canonical")
    warning_case.recover()
    assert warning_case.saved()["sha256"] == warning_case.chapter_hash()
    assert warning_case.qa_codes().count("name_frequency") == 1
```

- [ ] **Step 2. Xác nhận lỗi.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_workspace.py tests/test_qa.py tests/test_orchestrator_promotion.py`. Ca mới phải thất bại vì journal chưa ghi cảnh báo khi không có proposal.

- [ ] **Step 3.** Tạo payload bám `dest_after_sha` ngay sau chuẩn hóa. Nếu digest được đánh giá khác, dừng trước ghi. Bổ sung target mới và cleanup mục adherence cũ vào giữa bản dịch và state. Lặp `targets[1:-1]` cả khi không có proposal, giữ failpoint hiện có và khôi phục theo journal. Không thêm sidecar vào workspace chưa từng dùng balanced.

- [ ] **Step 4.** QA đọc `reports/hybrid-quality-warnings.yaml`, xác minh hash, báo hỏng hoặc lệch, loại trùng theo chapter/code/vị trí và giữ severity cao nhất. Thử danh sách rỗng, stale legacy, thay balanced bằng legacy và failpoint trước state. Kiểm tra `-y` không qua QA còn cảnh báo. Không sửa gate hoặc tự tạo quyết định approve.

- [ ] **Step 5. Kiểm tra lại.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_workspace.py tests/test_qa.py tests/test_orchestrator_promotion.py`. Mong đợi toàn bộ test qua, kể cả hồi quy cũ.

- [ ] **Step 6. Commit.**

```powershell
git add -- src/dich_truyen_agent/hybrid_warnings.py src/dich_truyen_agent/workspace.py src/dich_truyen_agent/qa.py tests/test_workspace.py tests/test_qa.py tests/test_orchestrator_promotion.py
git commit -m "feat(workspace): persist balanced warnings with chapter promotion" -- src/dich_truyen_agent/hybrid_warnings.py src/dich_truyen_agent/workspace.py src/dich_truyen_agent/qa.py tests/test_workspace.py tests/test_qa.py tests/test_orchestrator_promotion.py
```

### Task 12: Tích hợp policy cho tất cả các tuyến, chốt B1

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/hybrid.py`, `src/dich_truyen_agent/orchestrator/runners/llama_server.py`, `src/dich_truyen_agent/orchestrator/hybrid_policy.py`
- Test: `tests/test_hybrid_orchestrator.py`, `tests/test_orchestrator_quota_guard.py`, `tests/test_orchestrator_attempts.py`

**Interfaces:**
- Consumes: Task 5–11, `_make_pipeline(ws, cfg, manager, local, agy_runner=None, quota_guard=None)` và callback đo của Task 3.
- Produces: `HybridTranslationPipeline._run_balanced_chunk(part: ChunkPlan, state: BalancedChapter) -> ChunkOutcome`. `BalancedChapter` giữ snapshot, nguồn, đuôi, các chunk đã nhận, bộ đếm. `ChunkOutcome` gồm `action`, text tạm, finding và stop nếu có. Hai nhánh dùng chung `_prepare_quality_record(chapter_id: int, raw: str, text: str) -> QualityRecord | None` trước promote.

- [ ] **Step 1. Viết test đỏ.** Tạo fixture `balanced_case` ngay trong test pipeline, bọc helpers hiện có và trả `outcome, trace` từ `run(scenario: str)`, trace là dict ghi các call, state và summary. Dùng từng kịch bản có ý nghĩa bằng đúng test đã có như seed, extreme, chunk và whole fallback.

```python
def test_no_escalation_loop_or_alias_corruption(balanced_case):
    result, trace = balanced_case.run("collision_across_chunks")
    assert result["status"] == "blocked"
    assert result["error_code"] == "glossary_alias_collision"
    assert trace["promotes"] == trace["agy_calls"] == 0

def test_cut_then_child_cut(balanced_case):
    result, trace = balanced_case.run("cut_left_cut_right_ok")
    assert result["status"] == "completed"
    assert trace["local_translate"] == 3 and trace["chunk_escalations"] == 1
    assert trace["right_tail_source"] == "accepted_left"
```

- [ ] **Step 2. Xác nhận lỗi.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_orchestrator.py tests/test_orchestrator_quota_guard.py tests/test_orchestrator_attempts.py`. Ca mới phải thất bại vì chưa áp policy chung trước cả hai điểm lưu.

- [ ] **Step 3.** Giữ vòng lấy chương, mining và chọn tuyến. Tách phần xử lý từng khoảng cho balanced, trước mắt dùng cách chia và prompt legacy có dự toán. Dựng snapshot sau mining một lần. Khi lỗi context thì giảm prompt/tách, lỗi transport giữ breaker. Collision dừng trước thay. Không cho text bị loại vào đuôi. Không dịch song song.

- [ ] **Step 4.** Thực thi bảng §5.2–5.4. Mỗi khoảng cuối tối đa một lần sửa trước và một lần sửa sau agy, tổng ≤ max_repair_attempts. Chunk chỉ chuyển agy một lượt. Sau chuẩn hóa và thay alias phải chạy lại assess. FAIL còn lại chuyển toàn chương. Whole đi tiếp theo thang attempt, không quay về local. Bổ sung kiểm tra trước cả hai điểm promote trong `hybrid.py`, cả seed và extreme. Gọi Task 11, bỏ ghi đè cảnh báo balanced sau promote.

- [ ] **Step 5.** Bổ sung fake test khi quota dừng trước/sau chunk và khi fallback cả chương. Xác nhận release reservation đúng một lần, exit 2, resume từ chương chưa promote, không mất dấu vết, sai hash/lỗi IO exit 3 không tốn lượt dịch. Chạy lại toàn bộ legacy gồm trường hợp alias, bỏ note, exemption và phiên warm. Đóng băng mốc B1 để đo riêng.

- [ ] **Step 6. Kiểm tra lại.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_orchestrator.py tests/test_orchestrator_quota_guard.py tests/test_orchestrator_attempts.py`. Mong đợi toàn bộ test qua, kể cả hồi quy cũ.

- [ ] **Step 7. Commit.**

```powershell
git add -- src/dich_truyen_agent/orchestrator/hybrid.py src/dich_truyen_agent/orchestrator/runners/llama_server.py src/dich_truyen_agent/orchestrator/hybrid_policy.py tests/test_hybrid_orchestrator.py tests/test_orchestrator_quota_guard.py tests/test_orchestrator_attempts.py
git commit -m "feat(hybrid): enforce balanced decisions on every translation route" -- src/dich_truyen_agent/orchestrator/hybrid.py src/dich_truyen_agent/orchestrator/runners/llama_server.py src/dich_truyen_agent/orchestrator/hybrid_policy.py tests/test_hybrid_orchestrator.py tests/test_orchestrator_quota_guard.py tests/test_orchestrator_attempts.py
```


### Mốc đo B1 trước khi thay vị trí glossary

- [ ] Chạy `uv run python -m tools.hybrid_benchmark.cli run --group kl_dev --branches B1` ở commit Task 12. So lại các quyết định trên bản local L0, sau đó chạy đủ 17 chương trên clone mới. Mong đợi có số sửa thật, miễn trừ, lần cắt, lượt chuyển và lỗi QA theo từng chương. B1 có thể tốn thêm agy, không làm nhẹ cổng để làm đẹp tỷ lệ.
- [ ] Lưu commit, cấu hình, digest và số liệu L0/B1/A trong thư mục benchmark riêng. Nếu các tỷ lệ lệch do thay đổi đầu vào, sửa tính tái lập trước khi diễn giải. Không dùng tên nhánh thử nghiệm làm lựa chọn CLI sản phẩm.

## Đợt 2 — Prompt, chia đoạn và phát hành opt-in

### Task 13: Chọn glossary theo chunk và cố định vị trí trong prompt

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/hybrid_prompt.py`, `tests/test_hybrid_prompt.py`
- Modify: `tools/hybrid_benchmark/run.py`, `src/dich_truyen_agent/orchestrator/hybrid.py`, `src/dich_truyen_agent/orchestrator/runners/llama_server.py`
- Test: `tests/test_hybrid_prompt.py`, `tests/test_llama_server_runner.py`, `tests/test_hybrid_orchestrator.py`

**Interfaces:**
- Consumes: `Budget` Task 6, `GlossaryContext` sau mining và `count_terms` Task 7. Chỉ áp dụng balanced.
- Produces: `select_glossary(raw: str, ctx: GlossaryContext, *, cap: int = 600) -> PromptGlossary` với `required, optional, overflow`. `render_balanced(*, chapter: int, continuation: bool, style: dict, tail: str, raw: str, terms: PromptGlossary) -> list[dict[str, str]]`.

- [ ] **Step 1. Viết test đỏ.** Fixture `wei_ctx` như Task 7 và `archaic_style` từ dictionary tối thiểu. Thêm tập >600 token bắt buộc, note bị cắt giữa phủ định, từ phổ thông, alias cấm, đuôi chứa chỉ dẫn giả và chunk tiếp nối.

```python
def test_suffix_survives_tiny_soft_cap(wei_ctx, archaic_style):
    raw = "魏檗笑道。"
    terms = select_glossary(raw, wei_ctx, cap=1)
    assert terms.overflow
    msgs = render_balanced(chapter=4, continuation=False, style=archaic_style,
                           tail="Đuôi trước.", raw=raw, terms=terms)
    user = msgs[-1]["content"]
    assert user.index("Đuôi trước.") < user.index(raw) < user.index("Ngụy Bách")
    assert "Ngụy Bấn" in user and "Ngụy Bách" not in msgs[0]["content"]
```

- [ ] **Step 2. Xác nhận lỗi.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_prompt.py tests/test_llama_server_runner.py tests/test_hybrid_orchestrator.py`. Ca mới phải thất bại vì chưa có prompt balanced và xử lý overflow mềm.

- [ ] **Step 3.** Xếp ưu tiên §6.2, bắt buộc giữ khóa, nhân vật, alias và ngôi kể. Lọc POS chỉ cho từ phổ thông chưa khóa. Thứ tự ổn định bằng offset rồi độ dài và khóa. Dùng cùng cách ước lượng token với Task 6, chỉ cộng overhead template một lần cho prompt hoàn chỉnh.

- [ ] **Step 4.** Render system ổn định. Tách chỉ thị, đuôi, nguồn và bảng ở cuối. Gửi đúng messages đã đo, tuyệt đối không gọi hàm khác dựng lại. Giảm mục tùy chọn từ cuối, thử chia nếu nhóm bắt buộc vượt 600, chấp nhận vượt mềm khi không chia được và vẫn vừa context. Test đối chứng B2a trong công cụ đo bằng cùng danh sách trước và sau nguồn, ghi cache theo vùng.

- [ ] **Step 5. Kiểm tra lại.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_prompt.py tests/test_llama_server_runner.py tests/test_hybrid_orchestrator.py`. Mong đợi toàn bộ test qua, kể cả hồi quy cũ.

- [ ] **Step 6. Commit.**

```powershell
git add -- tools/hybrid_benchmark/run.py src/dich_truyen_agent/orchestrator/hybrid_prompt.py src/dich_truyen_agent/orchestrator/hybrid.py src/dich_truyen_agent/orchestrator/runners/llama_server.py tests/test_hybrid_prompt.py tests/test_llama_server_runner.py tests/test_hybrid_orchestrator.py
git commit -m "feat(hybrid): budget a scene-specific glossary after the source" -- tools/hybrid_benchmark/run.py src/dich_truyen_agent/orchestrator/hybrid_prompt.py src/dich_truyen_agent/orchestrator/hybrid.py src/dich_truyen_agent/orchestrator/runners/llama_server.py tests/test_hybrid_prompt.py tests/test_llama_server_runner.py tests/test_hybrid_orchestrator.py
```

### Task 14: Style và đuôi ngữ cảnh cho chương cực ngắn

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/hybrid_prompt.py`, `src/dich_truyen_agent/orchestrator/hybrid.py`, `src/dich_truyen_agent/orchestrator/runners/llama_server.py`, `tools/hybrid_benchmark/run.py`
- Test: `tests/test_hybrid_prompt.py`, `tests/test_hybrid_orchestrator.py`, `tests/test_llama_server_runner.py`

**Interfaces:**
- Consumes: `render_balanced` Task 13, style của workspace, tham khảo `.harness/source/agents/translator.md` và `templates/styles/tien_hiep.yaml`.
- Produces: `balanced_craft(style: dict) -> str`, `note_clause(note: str | None) -> str | None`, `accepted_tail(text: str, *, chapter_boundary: bool) -> str`. Ghi hash style hiệu lực và variant vào manifest.

- [ ] **Step 1. Viết test đỏ.** Kiểm tra rule trẻ em chỉ trong tiên hiệp, khóa riêng được ưu tiên, note không đủ mệnh đề, workspace style tùy chỉnh, ký tự ngoặc và đuôi dài hơn nguồn.

```python
def test_tail_is_context_only():
    assert len(accepted_tail("a" * 3000, chapter_boundary=True)) == 2500
    assert len(accepted_tail("b" * 3000, chapter_boundary=False)) == 1500
    assert note_clause(None) is None
    assert note_clause("Không " + "x" * 90 + ".") is None
    craft = balanced_craft({"name": "tien_hiep", "tone": "archaic"})
    assert "cô bé" in craft and "staged_yaml" not in craft
```

- [ ] **Step 2. Xác nhận lỗi.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_prompt.py tests/test_hybrid_orchestrator.py tests/test_llama_server_runner.py`. Ca mới phải thất bại vì chưa có khối craft riêng và giới hạn đuôi.

- [ ] **Step 3.** Đặt khối quy tắc văn học tiếng Việt có version ở `hybrid_prompt.py`, đối chiếu chỉ dẫn dịch, không chép đường dẫn, persona thao tác tệp hoặc YAML. Tách ví dụ tùy chọn và rút chúng trước khi tách context. Ghi chú tối đa một mệnh đề hoàn chỉnh ≤80 ký tự. Không thay template dùng chung hoặc style của sách.

- [ ] **Step 4.** Giữ đuôi từ bản được nhận cuối cùng, không rút riêng cho chương ngắn. Fake đoạn 201 và 116 ký tự với đuôi dài, assert prompt đánh dấu đuôi chỉ tham khảo và không lưu đuôi lặp. Trong benchmark, ghi nhận nghi vấn nếu bản dịch trùng nguyên đuôi dài, đối chiếu bằng tác vụ cô lập theo §4.3 và không tự xóa câu chỉ vì trùng. Kiểm tra payload trong dấu `【…】` trước/sau chuẩn hóa. B2b tách ba phép thử chọn tên, note, craft.

- [ ] **Step 5. Kiểm tra lại.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_prompt.py tests/test_hybrid_orchestrator.py tests/test_llama_server_runner.py`. Mong đợi toàn bộ test qua, kể cả hồi quy cũ.

- [ ] **Step 6. Commit.**

```powershell
git add -- src/dich_truyen_agent/orchestrator/hybrid_prompt.py src/dich_truyen_agent/orchestrator/hybrid.py src/dich_truyen_agent/orchestrator/runners/llama_server.py tools/hybrid_benchmark/run.py tests/test_hybrid_prompt.py tests/test_hybrid_orchestrator.py tests/test_llama_server_runner.py
git commit -m "feat(hybrid): preserve narration cues and short chapter boundaries" -- src/dich_truyen_agent/orchestrator/hybrid_prompt.py src/dich_truyen_agent/orchestrator/hybrid.py src/dich_truyen_agent/orchestrator/runners/llama_server.py tools/hybrid_benchmark/run.py tests/test_hybrid_prompt.py tests/test_hybrid_orchestrator.py tests/test_llama_server_runner.py
```

### Task 15: Adaptive chunking và override tường minh

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/hybrid_chunks.py`, `src/dich_truyen_agent/orchestrator/hybrid.py`, `tools/hybrid_benchmark/run.py`
- Test: `tests/test_hybrid_chunks.py`, `tests/test_hybrid_orchestrator.py`

**Interfaces:**
- Consumes: `ChunkPlan` Task 9, `OrchestratorConfig` Task 5 và `select_glossary` Task 13.
- Produces: `scene_target(text: str, *, tone: str, characters: int) -> int` và `plan_chapter(raw: str, ctx: GlossaryContext, config: OrchestratorConfig, *, tone: str) -> list[ChunkPlan]`.

- [ ] **Step 1. Viết test đỏ.** Kiểm tra ngưỡng bằng và vượt 30% thoại, 6% hư từ, đủ 200 CJK, 4 dòng thoại thuần, 3 người với 3 lượt. Test dải chứa 2.448, 6.000 CJK, ±25%, đuôi quá ngắn và template override.

```python
def test_scene_priority_and_tone():
    assert scene_target("诗曰" + "甲"*210, tone="archaic", characters=0) == 1400
    assert scene_target("之"*12 + "甲"*188, tone="archaic", characters=0) == 1400
    assert scene_target("之"*12 + "甲"*188, tone="modern", characters=0) == 3200
    assert scene_target("“甲。”\n"*4, tone="archaic", characters=1) == 1800
    assert scene_target("“甲。”\n乙。", tone="archaic", characters=1) == 2200
```

- [ ] **Step 2. Xác nhận lỗi.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_chunks.py tests/test_hybrid_orchestrator.py`. Ca mới phải thất bại vì thiếu phân loại cảnh và ma trận override.

- [ ] **Step 3.** Cửa sổ tối đa 3.500 CJK hoặc mốc kế tiếp. Áp thứ tự lớp và hư từ §6.1. Cắt theo cảnh, biên thoại đóng, ưu tiên sớm khi hòa. Gộp đuôi dưới 25% chỉ khi tổng ≤125%, không vi phạm threshold và còn đủ token. Luôn xác minh phục hồi nguồn sau cắt.

- [ ] **Step 4.** Gắn bốn trường hợp override §2.2 và đường ngân sách kể cả single-shot. Đối chiếu legacy 6.500/4.000, cố định 2.000/2.000 và thích ứng trên cùng vùng nguồn ở B2c. Log lý do biên, số phần và lỗi chuyển vai. Không đưa mật độ cổ văn vào routing agy.

- [ ] **Step 5. Kiểm tra lại.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_chunks.py tests/test_hybrid_orchestrator.py`. Mong đợi toàn bộ test qua, kể cả hồi quy cũ.

- [ ] **Step 6. Commit.**

```powershell
git add -- src/dich_truyen_agent/orchestrator/hybrid_chunks.py src/dich_truyen_agent/orchestrator/hybrid.py tools/hybrid_benchmark/run.py tests/test_hybrid_chunks.py tests/test_hybrid_orchestrator.py
git commit -m "feat(hybrid): choose chunk boundaries by scene and available context" -- src/dich_truyen_agent/orchestrator/hybrid_chunks.py src/dich_truyen_agent/orchestrator/hybrid.py tools/hybrid_benchmark/run.py tests/test_hybrid_chunks.py tests/test_hybrid_orchestrator.py
```

### Task 16: Nhận diện tên mới và bảo vệ stop-list

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/hybrid_glossary.py`, `src/dich_truyen_agent/orchestrator/hybrid.py`, `src/dich_truyen_agent/orchestrator/runners/llama_server.py`, `tools/hybrid_benchmark/run.py`
- Test: `tests/test_hybrid_glossary.py`, `tests/test_hybrid_orchestrator.py`

**Interfaces:**
- Consumes: `GlossaryCandidate`, `extract_window_glossary_candidates`, `PreWindowGlossaryMiner.mine_window`, `_mine_local_chapter_glossary`.
- Produces: `rare_name_candidates(texts: list[str], *, excluded: set[str], limit: int = 20) -> list[GlossaryCandidate]`, `filter_extra_decisions(sent: set[str], accepted: set[str], rejected: set[str], single_snippet: set[str]) -> tuple[set[str], set[str]]`.

- [ ] **Step 1. Viết test đỏ.** Thử họ kép, từ dài nuốt động từ, trùng tên đã biết, POS rời, hơn 20 ứng viên, hai workspace, cả ba chế độ, model trả thiếu hoặc mâu thuẫn.

```python
def test_rare_names_need_only_one_strong_context():
    names = rare_name_candidates(["魏檗笑道。崔瀺看着他。"], excluded=set())
    terms = {candidate.term for candidate in names}
    assert {"魏檗", "崔瀺"} <= terms
    assert not {"魏檗笑", "崔瀺看"} & terms
    assert filter_extra_decisions({"魏檗"}, {"魏檗"}, {"魏檗"}, set()) == (set(), set())
```

- [ ] **Step 2. Xác nhận lỗi.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_glossary.py tests/test_hybrid_orchestrator.py`. Ca mới phải thất bại vì chưa phát hiện họ và chữ hiếm rời.

- [ ] **Step 3.** Dùng tập họ cục bộ tối thiểu `魏`, `崔`, `欧阳`, `司马` và dấu hiệu §6.3. Lọc trước từ đã biết và bị loại. Xếp số tín hiệu, tần suất, offset, khóa. Không thay từ điển jieba toàn cục. Theo dõi provenance ứng viên bổ sung tách khỏi payload hiện hành.

- [ ] **Step 4.** Hợp vào batch mining đã cấu hình, không thêm lượt xác nhận riêng. Tôn trọng batch local, ghi thêm chi phí nếu số batch agy tăng. Chỉ nhận phản hồi trong batch hợp lệ, bỏ trường hợp mâu thuẫn hoặc thiếu. Rejection thiếu bằng chứng không vào stop-list. Test off không call, agy trước cửa sổ, local sau promote, không ghi đè khóa. Đo B2d trên dữ liệu đầu không rò rỉ.

- [ ] **Step 5. Kiểm tra lại.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_glossary.py tests/test_hybrid_orchestrator.py`. Mong đợi toàn bộ test qua, kể cả hồi quy cũ.

- [ ] **Step 6. Commit.**

```powershell
git add -- src/dich_truyen_agent/orchestrator/hybrid_glossary.py src/dich_truyen_agent/orchestrator/hybrid.py src/dich_truyen_agent/orchestrator/runners/llama_server.py tools/hybrid_benchmark/run.py tests/test_hybrid_glossary.py tests/test_hybrid_orchestrator.py
git commit -m "feat(glossary): recover rare character names in balanced mining" -- src/dich_truyen_agent/orchestrator/hybrid_glossary.py src/dich_truyen_agent/orchestrator/hybrid.py src/dich_truyen_agent/orchestrator/runners/llama_server.py tools/hybrid_benchmark/run.py tests/test_hybrid_glossary.py tests/test_hybrid_orchestrator.py
```

### Task 17: Khóa biến thể, kiểm chứng toàn bộ quy trình bằng fake runner

**Files:**
- Modify: `tools/hybrid_benchmark/cli.py`, `tools/hybrid_benchmark/run.py`, `tools/hybrid_benchmark/score.py`
- Test: `tests/test_hybrid_benchmark_run.py`, `tests/test_hybrid_benchmark_score.py`, `tests/test_orchestrator_matrix_resume.py`

**Interfaces:**
- Consumes: CLI Task 4, các biến thể Task 12–16, kết quả tách theo khóa sách và chương, ba nhóm nghiệm thu.
- Produces: `freeze_candidate(root: Path, candidate: dict) -> str`, `release_decision(groups: dict[str, bool], *, coverage: int, note_count: int, invalidated: bool) -> bool`. CLI `prepare/run/freeze/evaluate` theo mốc 0 và mốc 2.

- [ ] **Step 1. Viết test đỏ.** Dùng fixture giả ba nhóm, kiểm tra chặn lộ holdout, sai hash, bỏ tiền nhiệm, dùng label sau khi mở, số lần chấm, token retry và nhóm phát triển bị lỗi. Ghi rõ `coverage` là số khóa chương có đủ ba kết quả hợp lệ.

```python
def test_release_never_uses_a_pooled_average():
    groups = {"kl_dev": True, "kl_eval": True, "gz_eval": True}
    for n in (0, 1, 2):
        assert release_decision(groups, coverage=39, note_count=n, invalidated=False)
    for bad in (dict(groups, gz_eval=False), {"kl_dev": True}):
        assert not release_decision(bad, coverage=39, note_count=0, invalidated=False)
    assert not release_decision(groups, coverage=38, note_count=1, invalidated=False)
    assert not release_decision(groups, coverage=39, note_count=2, invalidated=True)
```

- [ ] **Step 2. Xác nhận lỗi.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_benchmark_run.py tests/test_hybrid_benchmark_score.py tests/test_orchestrator_matrix_resume.py`. Ca mới phải thất bại vì thiếu quyết định phát hành và điều kiện khóa độc lập.

- [ ] **Step 3.** Bảo đảm phép thử biến thể chỉ thay một yếu tố, sử dụng callback/renderer trong harness, không thêm cờ thử vào CLI sản phẩm. Các mốc code L0 và B1 ghi lại bằng commit. Khi chạy lại L0 trên tập khóa, dùng legacy sau khi chứng minh tương thích bằng fixture và đối chiếu cấu hình L0. Định nghĩa digest ứng viên trên cấu hình đã chọn và commit, không chứa ID clone hoặc nhãn nhánh L0/A. Mọi nhánh đánh giá phải ràng buộc với cùng digest và đúng biến thể đã khai báo. Bản selected phải chạy y hệt đường `--engine hybrid --hybrid-quality-profile balanced`, không lệ thuộc monkeypatch.

- [ ] **Step 4.** Chỉ cho freeze khi digest manifest, code, cấu hình, labels và đủ lượt phát triển hợp lệ. Lưu bất biến `candidate.json` và `freeze.json`. Nếu đổi thuật toán sau khi đã mở, đánh dấu invalidated và buộc tạo tập độc lập mới. Ghi trạng thái lần mở, tiếp tục lượt bị gián đoạn với chính digest đó, không tự chọn lần có điểm tốt nhất. Chạy toàn bộ mô phỏng trên tmp_path không gọi server.

- [ ] **Step 5. Kiểm tra lại.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_hybrid_benchmark_run.py tests/test_hybrid_benchmark_score.py tests/test_orchestrator_matrix_resume.py`. Mong đợi toàn bộ test qua, kể cả hồi quy cũ.

- [ ] **Step 6. Commit.**

```powershell
git add -- tools/hybrid_benchmark/cli.py tools/hybrid_benchmark/run.py tools/hybrid_benchmark/score.py tests/test_hybrid_benchmark_run.py tests/test_hybrid_benchmark_score.py tests/test_orchestrator_matrix_resume.py
git commit -m "test(hybrid): enforce frozen cross-book release decisions" -- tools/hybrid_benchmark/cli.py tools/hybrid_benchmark/run.py tools/hybrid_benchmark/score.py tests/test_hybrid_benchmark_run.py tests/test_hybrid_benchmark_score.py tests/test_orchestrator_matrix_resume.py
```

### Task 18: Đóng gói v2.11.3 dưới dạng opt-in

**Files:**
- Modify: `pyproject.toml`, `uv.lock`, `src/dich_truyen_agent/__init__.py`, `.harness/source/guides/shared-main-agent.md`, `AGENTS.md`, `CLAUDE.md`, `ARCHITECTURE.md`
- Test: `tests/test_orchestrator_models.py`, `tests/test_orchestrator_cli.py`

**Interfaces:**
- Consumes: Config Task 5, báo cáo Task 17 và bộ sinh `tools/sync_harness_adapters.py`.
- Produces: Metadata 2.11.3, CLI help, hướng dẫn profile và giới hạn của benchmark. Bản candidate vẫn mặc định `legacy`.

- [ ] **Step 1. Viết test đỏ.** Cập nhật test phiên bản và User-Agent hiện có, thêm test help có cờ mới, engine mới vẫn agy và run cũ thiếu trường luôn là legacy.

```python
def test_v2113_metadata_and_old_policy():
    import dich_truyen_agent
    from dich_truyen_agent.models import CrawlSettings
    from dich_truyen_agent.orchestrator.models import resolve_quality_policy
    assert dich_truyen_agent.__version__ == "2.11.3"
    assert CrawlSettings().user_agent == "dich-truyen-agent/2.11.3"
    assert resolve_quality_policy({}, {})["hybrid_quality_profile"] == "legacy"
```

- [ ] **Step 2. Xác nhận lỗi.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_orchestrator_models.py tests/test_orchestrator_cli.py`. Ca mới phải thất bại vì version đang là 2.11.2.

- [ ] **Step 3.** Đổi phiên bản tại hai nguồn và chạy `uv lock --offline`, kiểm tra diff chỉ thay thông tin phù hợp. Cập nhật kiến trúc, tài liệu nguồn, hai ví dụ opt-in, resume, quota và rollback. Không đổi adapter thủ công.

- [ ] **Step 4.** Chạy `uv run python tools/sync_harness_adapters.py` rồi `uv run python tools/sync_harness_adapters.py --check`. Kỳ vọng các guide được sinh đồng bộ, không có chỉnh sửa không liên quan. Giữ hook privacy. Chạy các lệnh chất lượng bên dưới trước khi khóa candidate.

- [ ] **Step 5. Kiểm tra lại.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_orchestrator_models.py tests/test_orchestrator_cli.py`. Mong đợi toàn bộ test qua, kể cả hồi quy cũ.

- [ ] **Step 6. Commit.**

```powershell
git add -- pyproject.toml uv.lock src/dich_truyen_agent/__init__.py .harness/source/guides/shared-main-agent.md AGENTS.md CLAUDE.md ARCHITECTURE.md tests/test_orchestrator_models.py tests/test_orchestrator_cli.py
git commit -m "docs(hybrid): prepare v2.11.3 opt-in release and synced guides" -- pyproject.toml uv.lock src/dich_truyen_agent/__init__.py .harness/source/guides/shared-main-agent.md AGENTS.md CLAUDE.md ARCHITECTURE.md tests/test_orchestrator_models.py tests/test_orchestrator_cli.py
```


## Nghiệm thu thực tế và quyết định phát hành

### Task 19: Kiểm tra offline, đo trên hai truyện và công bố số liệu

**Files:**
- Create: `docs/benchmarks/2026-12-26-v2113-hybrid-cross-book-acceptance.md` khi có dữ liệu. Ghi ngày chạy thực tế trong báo cáo.
- Test: `tests/test_hybrid_benchmark_score.py` và bộ test toàn repo.

**Interfaces:**
- Consumes: CLI Task 4/17, danh sách đã khóa và số liệu L0, A, B1. Dùng commit opt-in của Task 18 làm ứng viên.
- Produces: `.tmp-bench/v2113/decision.json` và báo cáo tổng hợp đã loại thông tin cá nhân, không đưa artifact chứa văn bản hoặc đường dẫn máy vào Git.

- [ ] **Step 1. Kiểm tra toàn bộ thay đổi.** Chạy ở repo gốc. Từng lệnh phải trả 0. Dừng trước benchmark thật nếu có lỗi. Chạy lại sau mọi sửa đổi và sau đổi mặc định.

```powershell
uv lock --check --offline
uv run python -m pytest -q
uv run ruff check src tests main.py tools/hybrid_benchmark tools/clone_book_benchmark.py tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run ruff format --check src tests main.py tools/hybrid_benchmark tools/clone_book_benchmark.py tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run python tools/sync_harness_adapters.py --check
uv run python tools/check_privacy_hygiene.py
git diff --check
```

- [ ] **Step 2. Lọc biến thể trên tập phát triển.** Chạy lần lượt trước/sau nguồn với cùng bảng, thêm tên/ghi chú/style từng yếu tố, ba cách chia đoạn rồi mining. Ghi kết quả từng cặp. Không thay model hay sampler. Mỗi biến thể dùng clone riêng, phát lại cùng ngữ cảnh khi đo tác động prompt.

```powershell
uv run python -m tools.hybrid_benchmark.cli run --group kl_dev --branches B2a,B2b,B2c,B2d --screen 5,84,1081
```

Kỳ vọng đủ kết quả theo từng biến thể và ba ID. Mỗi ID dùng tiền nhiệm lịch sử đã kiểm tra hoặc chạy nối tiếp từ đầu dải rồi chỉ lấy mẫu đã yêu cầu. Không nhảy qua chương chưa có tiền nhiệm. Ưu tiên ít lỗi nghiêm trọng, sau đó điểm local, điểm hybrid, rồi chi phí và thông lượng. Nếu phải sửa code để chọn tổ hợp, cập nhật từng test tương ứng, kiểm tra lại Step 1 và tạo commit mới trước Step 3. Không giữ một cấu hình chỉ có trong công cụ đo.

- [ ] **Step 3. Chạy lại tổ hợp chọn trên đủ 17 chương.** Kiểm tra số liệu theo dải, lấy mốc lịch sử sáu chương riêng. Chỉ tái sử dụng L0/A/B1 nếu đúng manifest, policy và đầy đủ dữ liệu.

```powershell
uv run python -m tools.hybrid_benchmark.cli run --group kl_dev --branches selected
uv run python -m tools.hybrid_benchmark.cli evaluate --group kl_dev
```

Kỳ vọng báo cáo 17 khóa gồm bản trước sửa, sau xử lý local, hybrid cuối, A và so sánh L0. Nếu `kl_dev` chưa đạt, giữ opt-in, chưa mở 22 chương độc lập. Không thay mẫu số vì một nhánh local thất bại.

- [ ] **Step 4. Khóa và mở tập độc lập đúng một cấu hình.** Xác nhận nhãn 1515/1519 và digest tiền nhiệm trước khi sinh bất kỳ bản ứng viên độc lập nào.

```powershell
uv run python -m tools.hybrid_benchmark.cli freeze --candidate selected
uv run python -m tools.hybrid_benchmark.cli run --group kl_eval --branches L0,selected,A
uv run python -m tools.hybrid_benchmark.cli run --group gz_eval --branches L0,selected,A
```

Kỳ vọng hai nhóm lần lượt 12 và 10 chương. Dải 1500–1504 và 1515–1519 có tiền nhiệm 1499/1514 và snapshot 1470/1485. Dữ liệu crawl hiện tại tổng 11.539 + 24.761 = 36.300 ký tự, tách khỏi CJK thực và output token. Không chia sẻ đuôi hoặc glossary phát sinh giữa hai dải. Tạm dừng theo quota dùng cùng run/policy, không tự tạo run mới để chọn lại kết quả.

- [ ] **Step 5. Chấm độc lập theo cặp và khóa kết luận.** Dùng `evaluate` để lập bundle, thu kết quả native cô lập và tổng hợp. Thiếu lượt chấm thì ghi `incomplete`, không tự phỏng đoán. Kiểm tra ý trong ngoặc và từng trường hợp thông báo tác giả. Tách chi phí chấm và lượt local phụ khỏi chi phí vận hành. Lưu lịch sử điều chỉnh và bất đồng.

```powershell
uv run python -m tools.hybrid_benchmark.cli evaluate --group all
```

Điều kiện bắt buộc cho mỗi nhóm:

| Phép kiểm | `kl_dev` | `kl_eval` | `gz_eval` |
|---|---:|---:|---:|
| Đủ kết quả hợp lệ cho mỗi nhánh bắt buộc | 17 | 12 | 10 |
| Mẫu chấm văn học | 17 | 12 | 8–10 |
| Thông báo đạt kiểm tra riêng | 0 | 0 | 0–2 |
| Điểm local sau sửa / hybrid cuối | ≥7,5 / ≥8,0 | ≥7,5 / ≥8,0 | ≥7,5 / ≥8,0 |
| Điểm A trừ điểm hybrid | ≤1,0 | ≤1,0 | ≤1,0 |
| Token agy hybrid / token A thuần | ≤15% | ≤15% | ≤15% |
| CJK/giây so với L0 | ≥80% | ≥80% | ≥90% |
| Lỗi nghiêm trọng đã xác nhận trên bản cuối | 0 | 0 | 0 |

Báo cả lỗi theo 1.000 CJK, số ca bỏ sót, báo nhầm, lần sửa không có tác dụng, cảnh báo làm `-y` dừng, độ phủ từng giai đoạn, chi phí theo loại, số lần chia và tốc độ riêng từng dải. Kiểm tra không tăng lỗi nghiêm trọng theo từng lát cắt. Tổng phải có 39 chương, 37–39 điểm văn học và 0–2 thông báo đã kiểm đạt cho mỗi nhánh bắt buộc. Nhóm nào trượt hoặc thiếu dữ liệu đều giữ `legacy`. Nếu sử dụng điểm độc lập để chỉnh, thay cả mẫu đã dùng trước lần nghiệm thu mới.

- [ ] **Step 6. Công bố đúng dữ liệu đã có.** Báo cáo nêu commit, digest, mẫu thực, giới hạn và lý do `pass`, `fail` hoặc `incomplete`. Kiểm tra hygiene trước khi commit. Không tạo báo cáo giả khi chưa chạy.

```powershell
git add -- docs/benchmarks/2026-12-26-v2113-hybrid-cross-book-acceptance.md
uv run python tools/check_privacy_hygiene.py --staged
git commit -m "docs(benchmark): record v2.11.3 cross-book acceptance evidence" -- docs/benchmarks/2026-12-26-v2113-hybrid-cross-book-acceptance.md
```

### Task 20: Chỉ đổi mặc định lượt mới khi cả ba nhóm đều đạt

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/models.py`, `.env.example`, `ARCHITECTURE.md`, `.harness/source/guides/shared-main-agent.md`. Sinh lại `AGENTS.md` và `CLAUDE.md`.
- Test: `tests/test_orchestrator_models.py`, `tests/test_orchestrator_policy_resume.py`, `tests/test_hybrid_orchestrator.py`.

**Interfaces:**
- Consumes: `release_decision` ở Task 17 và bằng chứng Task 19. Nếu chưa đạt, kết thúc ở bản opt-in, ghi rõ lý do và bỏ qua nguyên Task 20.
- Produces: Mặc định mới của resolver và `OrchestratorConfig` khi khởi tạo run mới. Không đọc tệp benchmark trong sản phẩm.

- [ ] **Step 1. Thêm test phân biệt tạo mới và resume.** Trong test, loại biến môi trường profile và dùng tệp env rỗng.

```python
def test_new_run_default_does_not_reinterpret_old_run(tmp_path, monkeypatch):
    monkeypatch.delenv("DICH_TRUYEN_HYBRID_QUALITY_PROFILE", raising=False)
    env = tmp_path / ".env"
    env.write_text("", encoding="utf-8")
    new = OrchestratorConfig.resolve_hybrid_settings(explicit_engine="hybrid", env_file=env)
    assert new["hybrid_quality_profile"] == "balanced"
    assert resolve_quality_policy({}, {})["hybrid_quality_profile"] == "legacy"
    assert resolve_quality_policy({"hybrid_quality_profile": "legacy"}, {})["hybrid_quality_profile"] == "legacy"
```

- [ ] **Step 2.** Chạy `uv run python -m pytest -q tests/test_orchestrator_models.py -k new_run_default`. Trước thay đổi, kỳ vọng assertion nhận legacy thay vì balanced.
- [ ] **Step 3.** Đổi duy nhất mặc định tạo mới. Giữ `RunPolicy` thiếu trường là legacy, cờ tường minh vẫn thắng. Cập nhật test cũ muốn kiểm tra hành vi cũ để truyền legacy rõ ràng, giữ test resume không truyền cờ.
- [ ] **Step 4.** Cập nhật nguồn guide, hướng dẫn quay lại `--hybrid-quality-profile legacy` cho lượt mới hoặc resume hợp lệ. Chạy `uv run python tools/sync_harness_adapters.py` và toàn bộ Task 19 Step 1. Xác nhận trường hợp cũ, override và mặc định mới đều qua.
- [ ] **Step 5.** Commit thay đổi mặc định riêng để hoàn tác mà không mất công cụ đo hay profile.

```powershell
git add -- src/dich_truyen_agent/orchestrator/models.py .env.example ARCHITECTURE.md .harness/source/guides/shared-main-agent.md AGENTS.md CLAUDE.md tests/test_orchestrator_models.py tests/test_orchestrator_policy_resume.py tests/test_hybrid_orchestrator.py
git commit -m "feat(hybrid): default new hybrid runs to accepted balanced profile" -- src/dich_truyen_agent/orchestrator/models.py .env.example ARCHITECTURE.md .harness/source/guides/shared-main-agent.md AGENTS.md CLAUDE.md tests/test_orchestrator_models.py tests/test_orchestrator_policy_resume.py tests/test_hybrid_orchestrator.py
```
