# Hy-MT3-30B-A3B vs Gemma 4 26B-A4B QAT Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Đo xem Hy-MT3-30B-A3B nguyên bản có tương đương Gemma 4 26B QAT khi dịch truyện trước và sau QA, trên cùng tập chương với chi phí có thể kiểm chứng.

**Architecture:** Thêm suite độc lập `tools.hybrid_benchmark.hy30`, dùng lại hợp đồng clone, dịch, chấm và quota hiện hành. Truyền cấu hình benchmark tường minh vào pipeline qua factory tùy chọn, giữ đường chạy sản xuất mặc định. Tách so sánh local có kiểm soát khỏi ba lượt vận hành G, T và A để đánh giá mức phụ thuộc cloud.

**Tech Stack:** Python 3.13, uv, pytest, Pydantic, SQLite, LangGraph, llama-server loopback, agy native, PowerShell và macOS Metal.

---

## Hợp đồng và thứ tự thực hiện

- Cơ sở thiết kế là [đặc tả ngày 31/12](../specs/2026-12-31-hy-mt3-30b-a3b-vs-gemma4-benchmark-design.md) và [báo cáo nghiên cứu](../../research/2026-12-31-translation-models-and-local-finetuning.md), commit `45c0982`. Tên baseline đúng là **26B-A4B QAT**. Tất cả CLI `hy30`, module và test bên dưới là đầu ra cần xây dựng. Đây là kế hoạch, chưa có kết quả chạy.
- **Mốc bàn giao đầu tiên là T18.** T01–T18 chỉ làm CPU offline trên fixture tổng hợp. Cấm tải model, mở server, gọi agy thật, dùng GPU, đọc dữ liệu niêm phong hay ghi vào `books/*` trong mốc này. Phần vận hành T19–T24 chỉ thực hiện sau khi được giao chạy. Trước mỗi đợt GPU phải báo máy, phạm vi, dung lượng tải, dự toán và đợi xác nhận. Báo lại khi server thuộc run đã dừng.
- Giữ nguyên `.env`, calibration Gemma, CLI sản xuất, bộ `v2120/v2130/v2131`, trạng thái các sách và mặc định `auto`. Không fine-tune. Không chạy lại bằng model khác nếu lỗi. Giữ `.githooks`. Không thêm đường gọi API dịch ngoài. Chỉ tác vụ native cô lập đọc nội dung, điều phối viên nhận JSON tổng hợp.
- Thực hiện tuần tự theo T01–T18. Mỗi ô là một bước có kết quả kiểm được. Các đoạn Python trong task mô tả lõi xử lý và test đầu tiên. Các ca tích hợp đi kèm vẫn bắt buộc trước khi đánh dấu hoàn tất. Với mỗi ca lỗi bổ sung, chạy đỏ → sửa tối thiểu → chạy xanh trước khi sang ca tiếp. Mọi lệnh dưới đây chạy từ gốc repo trong worktree triển khai, không commit dữ liệu riêng. Dùng commit riêng theo task, chỉ stage đúng thay đổi của task.

```powershell
$env:PYTHONUTF8=1
$env:UV_CACHE_DIR="$PWD\.uv-cache"
git status --short --branch
git config --get core.hooksPath
uv lock --check --offline
uv run --offline python -m pytest -q tests/test_v2120_manifest.py tests/test_v2120_grading.py tests/test_v2131_streaming_and_outlier_qa.py tests/test_llama_server_runner.py
```

Ghi HEAD triển khai, phiên bản Python, kết quả gốc và lỗi có sẵn. Nếu thiếu cache, chuẩn bị dependency riêng trước khi chứng nhận offline. Dùng `git diff --cached --name-only` trước mỗi commit. Không đưa thay đổi ngoài phạm vi vào commit.

## Bản đồ file và phụ thuộc

Các đường dẫn đầy đủ ghi tại từng task. Mọi module benchmark dưới `tools/hybrid_benchmark/hy30/`, test dưới `tests/hy30/`. Các dòng tích hợp tham chiếu commit nền, tìm bằng tên hàm khi số dòng dịch chuyển.

| Task | Đơn vị | Đầu ra có thể kiểm độc lập |
|---|---|---|
| T01–T03 | `suite.py`, `access.py`, `workspace.py` | Manifest 5 + 17 + 45 + 40, quyền đọc và clone sạch |
| T04–T05 | `ledger.py`, `freeze.py` | Journal có thể resume, biên nhận và khóa từng vòng |
| T06–T08 | `runtime.py`, `prompt.py`, `spans.py` | Runtime G/T, H1–H3 và chia đoạn theo tokenizer |
| T09–T11 | `orchestrator.py`, `graph.py`, `hybrid.py`, `runners/llama_server.py`, `pipeline.py`, `evidence.py` | Factory start/resume, đối chứng local D/L và đường sản xuất H0/H/A |
| T12–T15 | `grading.py`, `paired.py`, `metrics.py`, `decision.py` | Chấm mù, khoảng tin cậy, chi phí và quyết định |
| T16–T18 | `driver.py`, `__main__.py`, `report.py`, runbook | Điều phối, CLI, replay không cần GPU, bàn giao CPU |
| T19–T24 | Thực nghiệm có điều kiện, báo cáo riêng | Gate 0, dev, pilot, local 45, hybrid 45, Mac và 40 liên tục |

**Quy ước chung.** G là Gemma, T là Tencent, A là agy thuần. D là nháp sau chuẩn hóa, L là bản chỉ sửa local, H0 là bản thực tế trước final QA và có thể đã được agy cứu, H là bản cuối. Định danh nguồn gồm slug và số chương. Định danh sản phẩm có thêm máy, vòng, block, nhánh, stage và hash. Chỉ ghép điểm cùng phạm vi. Phân biệt `not_measured`, `incomplete`, `blocked`, `paused`, `fail` và `pass`. Mọi file runtime dưới `.tmp-bench/hy-mt3-30b/<run-id>/`, không ghi vào checkout sản xuất ngoài vùng này.

## Phần I · Khóa dữ liệu và bằng chứng

### T01 · Khóa chín block chính và hai tập 40 độc lập

**Tệp** `tools/hybrid_benchmark/hy30/suite.py`, `tests/hy30/test_suite.py`, `tools/hybrid_benchmark/hy30/__init__.py`, `tests/hy30/__init__.py`.

- [ ] Tạo test đầu tiên trong `tests/hy30/test_suite.py`.

```python
import pytest
from tools.hybrid_benchmark.hy30.suite import BLOCKS, PILOT, validate


def test_manifest():
    validate(BLOCKS)
    assert sum(b.size for b in BLOCKS if b.phase == "main") == 45
    assert PILOT == (4, 6, 10, 15, 18)
    with pytest.raises(ValueError):
        validate((*BLOCKS, BLOCKS[0]))
```

- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_suite.py`. Kỳ vọng đỏ vì chưa có `BLOCKS`. Nếu lỗi đến từ môi trường, sửa môi trường trước.
- [ ] Đặt phần xử lý sau vào `tools/hybrid_benchmark/hy30/suite.py`.

```python
from dataclasses import dataclass
from tools.hybrid_benchmark.v2120.manifest import (
    GOU_ZAI as GZ, KIEM_DAO as KD, KIEM_LAI as KL, MO_RI as MR, SHU_SHI as SS,
    excluded_chapters_for_book,
)

LT = "long-tang-clean-60"
PILOT = (4, 6, 10, 15, 18)


@dataclass(frozen=True)
class Block:
    phase: str
    book: str
    start: int
    snapshot: int
    size: int = 5

    @property
    def ids(self):
        return range(self.start, self.start + self.size)


BLOCKS = (
    Block("dev", GZ, 670, 640), Block("pilot", LT, 4, 1, 17),
    Block("main", GZ, 165, 135), Block("main", GZ, 745, 715),
    Block("main", GZ, 1360, 1330), Block("main", LT, 33, 1),
    Block("main", KD, 12, 1), Block("main", MR, 720, 689),
    Block("main", SS, 760, 730), Block("main", KL, 131, 100),
    Block("main", KL, 881, 850), Block("continuous", GZ, 1000, 999, 40),
)


def validate(blocks):
    blocks = tuple(blocks)
    if blocks != BLOCKS:
        raise ValueError("manifest drift")
    seen = set()
    for b in blocks:
        scope = {*b.ids, b.start - 1, b.snapshot}
        denied = excluded_chapters_for_book(b.book)
        if b.phase == "dev":
            denied = denied.difference(range(670, 675))
        keys = {(b.book, i) for i in b.ids}
        if not 0 < b.snapshot < b.start or scope & denied or seen & keys:
            raise ValueError("invalid slice")
        seen.update(keys)
```

- [ ] Thêm `tools/hybrid_benchmark/hy30/__init__.py` và `tests/hy30/__init__.py` chỉ có docstring `"""Hy-MT3 paired benchmark."""`. Không đăng ký tên suite mới vào manifest cũ.
- [ ] Hai block Long Tạng được dùng chung snapshot 1, chỉ cấm giao chương đích. Kiểm tra 12 block, thứ tự, 107 chương nguồn, snapshot 1 của Long Tạng, 1000–1039 riêng và không trùng ID/URL nguồn. Chỉ cho dev dùng lại đúng 670–674. Đối chiếu cả trường hợp holdout cũ mở trong run khác, 1100–1139 vẫn bị cấm.
- [ ] Đưa manifest đã chuyển bằng `dataclasses.asdict` vào freeze. Pilot kế thừa đuôi seed 3. Nếu không truy được 23 term sau chương 3, dùng snapshot 1 cho cả hai, ghi khác biệt lịch sử.
- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_suite.py tests/test_v2120_manifest.py`. Kỳ vọng tất cả xanh, không có kết nối thật.
- [ ] Kiểm diff rồi lưu commit riêng.

```powershell
git add -- tools/hybrid_benchmark/hy30/suite.py tests/hy30/test_suite.py tools/hybrid_benchmark/hy30/__init__.py tests/hy30/__init__.py
git commit -m "bench(hy30): suite (T01)"
```

### T02 · Một cửa kiểm quyền cho mọi lần đọc

**Tệp** `tools/hybrid_benchmark/hy30/access.py`, `tests/hy30/test_access.py`.

- [ ] Tạo test đầu tiên trong `tests/hy30/test_access.py`.

```python
import pytest
from tools.hybrid_benchmark.hy30.access import check_read, safe_file


from tools.hybrid_benchmark.hy30.suite import BLOCKS


def test_closed_and_wrong_kind(tmp_path):
    b = BLOCKS[-1]
    check_read(b, 1000, "metadata", None)
    for i, kind, opened in [(1000, "raw", None), (1000, "translation", b),
                            (1100, "raw", b), (1040, "raw", b)]:
        with pytest.raises(PermissionError):
            check_read(b, i, kind, opened)
    with pytest.raises(PermissionError):
        safe_file(tmp_path, "../outside")
```

- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_access.py`. Kỳ vọng đỏ vì chưa có `check_read`. Nếu lỗi đến từ môi trường, sửa môi trường trước.
- [ ] Đặt phần xử lý sau vào `tools/hybrid_benchmark/hy30/access.py`.

```python
from pathlib import Path
from .suite import BLOCKS


def check_read(block, cid, kind, opened):
    if block not in BLOCKS:
        raise PermissionError("unknown block")
    allowed = {"raw": block.ids, "translation": (block.start - 1,),
               "snapshot": (block.snapshot,),
               "metadata": (*block.ids, block.start - 1, block.snapshot)}
    if cid not in allowed.get(kind, ()) or (kind != "metadata" and opened != block):
        raise PermissionError("read denied")


def safe_file(root: Path, relative: str) -> Path:
    part = Path(relative)
    if part.anchor or ".." in part.parts or ":" in relative:
        raise PermissionError("invalid relative path")
    current = root
    for item in (root, *(root.joinpath(*part.parts[:n]) for n in range(1, len(part.parts)+1))):
        if item.is_symlink() or item.is_junction():
            raise PermissionError("linked path")
        current = item
    if not current.resolve().is_relative_to(root.resolve()) or (
        current.is_file() and current.stat().st_nlink != 1
    ):
        raise PermissionError("unsafe path")
    return current
```

- [ ] Chỉ bộ điều phối T16 được cấp `opened` sau khi T05 xác minh receipt. Không nhận cờ mở tùy ý từ CLI. Gọi `check_read` trước `safe_file`, trước cả hàm hash, nhãn, lookahead, replay, grading, resume. `metadata` chỉ được stat, đọc mục catalog/state đã giới hạn, tuyệt đối không gọi `read_bytes` vào chương.
- [ ] Bắt đầu từ root repo tin cậy đã resolve, kiểm cả đường tới `books/<slug>` và root mới. Test symlink, junction trên Windows, hardlink bằng `os.link`, đường tuyệt đối, `..`, alternate stream, đường ghi trỏ ngược. Dùng spy đếm số lần đọc byte, yêu cầu 0 trước mở.
- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_access.py`. Kỳ vọng tất cả xanh, không có kết nối thật.
- [ ] Kiểm diff rồi lưu commit riêng.

```powershell
git add -- tools/hybrid_benchmark/hy30/access.py tests/hy30/test_access.py
git commit -m "bench(hy30): access (T02)"
```

### T03 · Dựng clone từ dữ liệu có bằng chứng

**Tệp** `tools/hybrid_benchmark/hy30/workspace.py`, `tests/hy30/test_workspace.py`.

- [ ] Tạo test đầu tiên trong `tests/hy30/test_workspace.py`.

```python
import pytest
from tools.hybrid_benchmark.hy30.workspace import check_hash, verify_source


from hashlib import sha256


def test_strict_hash(tmp_path):
    f = tmp_path / "chapter"
    f.write_bytes(b"source")
    check_hash(f, sha256(b"source").hexdigest())
    for expected in (None, "", "f"*64):
        with pytest.raises(ValueError):
            check_hash(f, expected)
```

- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_workspace.py`. Kỳ vọng đỏ vì chưa có `check_hash`. Nếu lỗi đến từ môi trường, sửa môi trường trước.
- [ ] Đặt phần xử lý sau vào `tools/hybrid_benchmark/hy30/workspace.py`.

```python
from hashlib import sha256
from .access import check_read, safe_file


def check_hash(path, expected):
    if not expected or sha256(path.read_bytes()).hexdigest() != expected:
        raise ValueError("missing or mismatched source digest")


def verify_source(root, block, opened, cid, kind, filename, expected):
    check_read(block, cid, kind, opened)
    if kind not in {"raw", "translation", "snapshot"}:
        raise PermissionError("metadata only")
    directory = {"raw": "raw", "translation": "translations",
                 "snapshot": "checkpoints/glossary-snapshots"}[kind]
    if not filename or any(c in filename for c in "/\\:") or filename in {".", ".."}:
        raise PermissionError("catalog filename")
    path = safe_file(root, f"{directory}/{filename}")
    check_hash(path, expected)
    return path
```

- [ ] Trong `clone_block(source, run_root, block, opened, hashes)` tạo staging chỉ gồm book/style, catalog và state của predecessor + block, đúng một bản dịch tiền nhiệm, raw của block và snapshot chỉ định. Dùng `verify_source` cho từng file, buộc trạng thái predecessor đã promote và raw có SHA khớp state. Đối chiếu `source_url` và chapter ID, chặn trùng. Snapshot chưa có digest thì sau khi được phép mở, kiểm nguồn term và ghi hash vào phụ lục bất biến trước khi dùng. Không rơi về glossary trống nếu thiếu file.
- [ ] Tái dùng `prepare_slice` của `tools/hybrid_benchmark/v2120/workspace.py:72` trên staging riêng với nhóm dev, eval hoặc continuous tương ứng và khóa xác minh từ T05. Chỉ truyền staging đã lọc, không trao quyền đọc workspace gốc cho helper cũ. Dùng `_prepare_orchestrator_branch_clone` tại `tools/hybrid_benchmark/v2120/live_runner.py:582` cho từng nhánh mới. Dùng `check_target` và `safe_file` trước mọi ghi, không tái dùng thư mục đích đã tồn tại khi khởi tạo.
- [ ] Kiểm thử clone tổng hợp thiếu snapshot, term sau mốc, prefix trống, thiếu hash, trùng catalog, tên file thoát root. So digest cây nguồn trước/sau và xác nhận clone không chứa bản đích, cache QA, trạng thái hoàn tất hay chương ngoài dải.
- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_workspace.py tests/test_hybrid_benchmark_workspace.py`. Kỳ vọng tất cả xanh, không có kết nối thật.
- [ ] Kiểm diff rồi lưu commit riêng.

```powershell
git add -- tools/hybrid_benchmark/hy30/workspace.py tests/hy30/test_workspace.py
git commit -m "bench(hy30): workspace (T03)"
```

### T04 · Nhật ký và phục hồi sau lỗi

**Tệp** `tools/hybrid_benchmark/hy30/ledger.py`, `tests/hy30/test_ledger.py`.

- [ ] Tạo test đầu tiên trong `tests/hy30/test_ledger.py`.

```python
import pytest
from tools.hybrid_benchmark.hy30.ledger import record


import sqlite3


def test_once():
    db = sqlite3.connect(":memory:")
    assert record(db, "run/1", "intent", {"attempt": 1})
    assert not record(db, "run/1", "intent", {"attempt": 1})
    with pytest.raises(ValueError):
        record(db, "run/1", "intent", {"attempt": 2})
    assert record(db, "run/1", "result", {"tokens": 7})
```

- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_ledger.py`. Kỳ vọng đỏ vì chưa có `record`. Nếu lỗi đến từ môi trường, sửa môi trường trước.
- [ ] Đặt phần xử lý sau vào `tools/hybrid_benchmark/hy30/ledger.py`.

```python
import json


def record(db, key, state, payload):
    raw = json.dumps(payload, sort_keys=True, allow_nan=False, separators=(",", ":"))
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS log (k TEXT, s TEXT, v TEXT, PRIMARY KEY(k,s))")
        row = db.execute("SELECT v FROM log WHERE k=? AND s=?", (key, state)).fetchone()
        if row is not None:
            if row[0] != raw:
                raise ValueError("conflicting retry")
            return False
        db.execute("INSERT INTO log VALUES (?,?,?)", (key, state, raw))
    return True
```

- [ ] Đặt SQLite ở `ledger.sqlite` riêng dưới run. Khóa ghi một tiến trình, chủ sở hữu duy nhất nhận sự kiện qua queue. Khóa chuẩn là JSON array `[run, machine, phase, block, branch, chapter, span, operation, attempt]`. Trạng thái hợp lệ lần lượt `intent`, `result`, `promote_intent`, `committed`. Mỗi bước có digest input/output. Dùng chuỗi riêng cho lời gọi không promote.
- [ ] Chặn state nhảy cóc hoặc không thuộc tập hợp ngay trong transaction. Ghi trước mọi lần gọi kể cả grader và retry. Khi resume chỉ có intent mà chưa rõ usage, đánh dấu `unknown_usage`, không gọi lại mù. Đối chiếu hash sau rename, hoàn tất commit đúng một lần nếu trùng, chặn nếu khác. Xuất `events.jsonl` nguyên tử từ ledger theo rowid, không nối lại khi replay.
- [ ] Thêm test lỗi sau intent, sau promote trước commit, crash lúc QA đang drain, cùng chương khác nhánh và pause quota. Tổng usage và tổng thời gian không đổi sau hai lần resume.
- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_ledger.py`. Kỳ vọng tất cả xanh, không có kết nối thật.
- [ ] Kiểm diff rồi lưu commit riêng.

```powershell
git add -- tools/hybrid_benchmark/hy30/ledger.py tests/hy30/test_ledger.py
git commit -m "bench(hy30): ledger (T04)"
```

### T05 · Đóng băng theo vòng và kiểm receipt

**Tệp** `tools/hybrid_benchmark/hy30/freeze.py`, `tests/hy30/test_freeze.py`.

- [ ] Tạo test đầu tiên trong `tests/hy30/test_freeze.py`.

```python
import pytest
from tools.hybrid_benchmark.hy30.freeze import digest, require_receipt


def test_continuous_needs_main_pass():
    fp = digest({"slot": 8192})
    ok = {"gate": "hybrid45", "freeze": fp, "status": "pass"}
    require_receipt(ok, "hybrid45", fp)
    for bad in ({**ok, "status": "uncertain"}, {**ok, "freeze": digest({"slot": 16384})}):
        with pytest.raises(PermissionError):
            require_receipt(bad, "hybrid45", fp)
```

- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_freeze.py`. Kỳ vọng đỏ vì chưa có `digest`. Nếu lỗi đến từ môi trường, sửa môi trường trước.
- [ ] Đặt phần xử lý sau vào `tools/hybrid_benchmark/hy30/freeze.py`.

```python
import json
from hashlib import sha256


def digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(raw.encode()).hexdigest()


def require_receipt(receipt, previous, fingerprint):
    if (receipt.get("gate"), receipt.get("freeze"), receipt.get("status")) != (
        previous, fingerprint, "pass"
    ):
        raise PermissionError("gate closed")
```

- [ ] Khóa metadata trước dev. Sau dev ghi candidate profile, receipt pilot tham chiếu digest candidate, trước main ghi `freeze.json` gồm HEAD, manifest, model/draft, template, tokenizer, sampler, slot, runtime, máy, seed, grader, policy, ngân sách và rubric. Gắn digest candidate và receipt pilot trong freeze chính để kiểm quan hệ cha–con, không bắt receipt pilot chứa digest chưa được tạo. Dùng `atomic_write_text` của `src/dich_truyen_agent/storage.py` với khóa run. Nội dung đã tồn tại chỉ được chấp nhận nếu digest khớp.
- [ ] Đọc receipt chỉ từ `receipts/<gate>.json` của chính run. Tính lại digest từ bằng chứng, kiểm máy, ID run và receipt trước đó. Không tin riêng `status` trong file. Mỗi đợt mở đúng block rồi niêm phong phụ lục hash nguồn và nhãn trước sinh. Không đọc nội dung tập 40 để tạo freeze ban đầu.
- [ ] Kiểm `pilot → local45 → hybrid45 → continuous`, Trước Gate 3, ghi `status=pass` cho Gate 2 khi điểm và lỗi đạt kèm `interval=pending`, chưa cho mở 40. Chỉ xét khoảng sau khi có đủ L và H. Mac có fingerprint con khóa cùng file và prompt, receipt riêng, không được mở 40 Windows. Thử tráo máy, sửa nhãn, thay model, đổi HEAD, thiếu log hoặc khóa cũ.
- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_freeze.py`. Kỳ vọng tất cả xanh, không có kết nối thật.
- [ ] Kiểm diff rồi lưu commit riêng.

```powershell
git add -- tools/hybrid_benchmark/hy30/freeze.py tests/hy30/test_freeze.py
git commit -m "bench(hy30): freeze (T05)"
```

## Phần II · Runtime và sản phẩm cần chấm

### T06 · Chọn model tường minh và xác minh runtime

**Tệp** `tools/hybrid_benchmark/hy30/runtime.py`, `tests/hy30/test_runtime.py`, `src/dich_truyen_agent/orchestrator/runners/llama_server.py#850–890`.

- [ ] Tạo test đầu tiên trong `tests/hy30/test_runtime.py`.

```python
import pytest
from tools.hybrid_benchmark.hy30.runtime import options, sampler


def test_no_gemma_draft_in_t():
    t = options("T", "t.gguf", None)
    assert t["llama_mtp_model"] is None and t["llama_mtp_disabled"]
    assert t["llama_lora_disabled"] and sampler("T")["min_p"] == 0
    with pytest.raises(ValueError):
        options("G", "g.gguf", None)
```

- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_runtime.py`. Kỳ vọng đỏ vì chưa có `options`. Nếu lỗi đến từ môi trường, sửa môi trường trước.
- [ ] Đặt phần xử lý sau vào `tools/hybrid_benchmark/hy30/runtime.py`.

```python
from dich_truyen_agent.orchestrator.easy_prompt import EASY_SAMPLING


def options(branch, model, draft):
    if not model or branch not in {"G", "T"} or (branch == "G") != bool(draft):
        raise ValueError("invalid model or draft")
    return dict(llama_model=str(model), llama_mtp_model=str(draft) if draft else None,
                llama_mtp_disabled=branch == "T", llama_mtp_model_explicit=True,
                llama_lora=None, llama_lora_disabled=True)


def sampler(branch):
    if branch == "G":
        return dict(EASY_SAMPLING)
    if branch != "T":
        raise ValueError("unknown model")
    return dict(temperature=0.7, top_p=1.0, top_k=0, min_p=0.0, repeat_penalty=1.0)
```

- [ ] Đọc `OrchestratorConfig.resolve_hybrid_settings` với `explicit_engine="hybrid"`, `explicit_quality_profile="easy"`, áp `options` sau cùng. Cấm kế thừa MTP/LoRA từ `.env` khi T. Kiểm `hy_v3`, size, SHA-256 theo §2.1, checksum G và draft theo manifest máy. Dùng hash theo luồng, không nạp cả GGUF vào RAM.
- [ ] Ở `LlamaServerRunner._chat_complete` thêm keyword `repeat_penalty: float | None = None`, đặt `if repeat_penalty is not None: payload["repeat_penalty"] = repeat_penalty`. Thêm seed tùy chọn tương tự. Không gửi key mới khi None. T dùng top_k=0 khi xác minh backend hiểu là tắt, nếu không phải ánh xạ theo build đã khóa và kiểm lại. Test capture payload thật bằng HTTP mock cho cả T và G.
- [ ] Trong runtime tạo manager và runner cùng `ctx_size`, cùng loopback đã kiểm. Dùng `LlamaServerManager.build_command`, đảm bảo `-np 1`, T không có `-md`, `--spec-type` hay `--lora`. Nếu URL đã có server lạ thì dừng, không attach/kill. Chỉ đóng PID do run khởi động trong `finally`. Test Mac n_cpu_moe=0, Windows để None hoặc số tường minh, không sinh đồng thời hai cờ offload.
- [ ] Thêm `count_prompt(messages)` ở runner thử nghiệm qua cùng client loopback. Render `/apply-template`, đếm `/tokenize` theo template thật, đối chiếu prompt_tokens và BOS trên fixture. Không có khả năng đếm chính xác hoặc sai khác thì chặn Gate 0. Lưu ID tokenizer và số token CJK bị chặn, thử ký tự Hán, tiếng Việt, số, Latin.
- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_runtime.py tests/test_llama_server_runner.py`. Kỳ vọng tất cả xanh, không có kết nối thật.
- [ ] Kiểm diff rồi lưu commit riêng.

```powershell
git add -- tools/hybrid_benchmark/hy30/runtime.py tests/hy30/test_runtime.py src/dich_truyen_agent/orchestrator/runners/llama_server.py
git commit -m "bench(hy30): runtime (T06)"
```

### T07 · H1–H3, glossary và ranh giới tail

**Tệp** `tools/hybrid_benchmark/hy30/prompt.py`, `tests/hy30/test_prompt.py`.

- [ ] Tạo test đầu tiên trong `tests/hy30/test_prompt.py`.

```python
from tools.hybrid_benchmark.hy30.prompt import render


def test_tail_only_in_h3():
    def content(mode):
        return render(mode, "SRC", ("TERM",), "STYLE", "PREVIOUS")[0]["content"]
    assert "TERM" not in content("H1")
    assert "TERM" in content("H2") and "PREVIOUS" not in content("H2")
    assert "PREVIOUS" in content("H3")
    assert "PREVIOUS" not in render("H3", "SRC", (), "STYLE", "PREVIOUS", note=True)[0]["content"]
```

- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_prompt.py`. Kỳ vọng đỏ vì chưa có `render`. Nếu lỗi đến từ môi trường, sửa môi trường trước.
- [ ] Đặt phần xử lý sau vào `tools/hybrid_benchmark/hy30/prompt.py`.

```python
def render(mode, source, terms, style, tail, *, note=False, previous_note=False):
    if mode not in {"H1", "H2", "H3"}:
        raise ValueError("unknown prompt")
    parts = ["请将待翻译文本翻译为越南语，只输出译文，不要额外解释。"]
    if mode != "H1":
        parts += ["参考下面的翻译：", *terms, "风格和称谓要求：" + style,
                  "保留标题、段落、数字、对话和括号内的内容。"]
    if mode == "H3" and tail and not (note or previous_note):
        parts += ["【背景信息，仅供参考，禁止复述】", tail]
    parts += ["【待翻译文本】", source]
    return [{"role": "user", "content": "\n".join(parts)}]
```

- [ ] Bảo đảm có đúng một user message với T. Dùng `easy_prompt._format_glossary_line` và `_select_easy_glossary` theo đúng kiểu term của `GlossaryContext`. Kiểm khóa bắt buộc và loại term không có trong đoạn. Dữ liệu chứa chính delimiter phải được phân ranh giới không nhập nhằng hoặc chặn. Không sửa ký tự nguồn để vừa prompt.
- [ ] Thêm test spy cho lời tác giả sau truyện, truyện sau lời tác giả, continuation lấy `prev_chunk_vi`, tail chứa chỉ thị và nguồn có delimiter. Tách lời yêu cầu sửa note khỏi dữ liệu dịch, giữ kiểm tra echo của `describe_author_note_fidelity_issues`. JSON repair dùng prompt sửa cũ riêng.
- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_prompt.py tests/test_easy_prompt.py`. Kỳ vọng tất cả xanh, không có kết nối thật.
- [ ] Kiểm diff rồi lưu commit riêng.

```powershell
git add -- tools/hybrid_benchmark/hy30/prompt.py tests/hy30/test_prompt.py
git commit -m "bench(hy30): prompt (T07)"
```

### T08 · Khớp slot, trần sinh và chia lại khi cắt cụt

**Tệp** `tools/hybrid_benchmark/hy30/spans.py`, `tests/hy30/test_spans.py`.

- [ ] Tạo test đầu tiên trong `tests/hy30/test_spans.py`.

```python
import pytest
from tools.hybrid_benchmark.hy30.spans import limit, fits, check_cover


def test_span_boundaries():
    assert fits(3840, 8192) and not fits(3841, 8192)
    assert limit([2.0] * 20) == 1780
    check_cover([(0, 3), (3, 7)], 7)
    with pytest.raises(ValueError):
        check_cover([(0, 3), (4, 7)], 7)
```

- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_spans.py`. Kỳ vọng đỏ vì chưa có `limit`. Nếu lỗi đến từ môi trường, sửa môi trường trước.
- [ ] Đặt phần xử lý sau vào `tools/hybrid_benchmark/hy30/spans.py`.

```python
from math import ceil, isfinite


def limit(ratios):
    v = sorted(ratios)
    if not v or any(not isfinite(x) or x <= 0 for x in v):
        raise ValueError("no valid length estimate")
    cap = int(4096 / (1.15 * v[ceil(0.95 * len(v)) - 1]))
    if cap < 1:
        raise ValueError("invalid cap")
    return cap


def fits(prompt_tokens, slot):
    return slot in (8192, 16384) and 0 < prompt_tokens <= slot - 4096 - 256


def check_cover(spans, length):
    cursor = 0
    for lo, hi in spans:
        if lo != cursor or not lo < hi <= length:
            raise ValueError("gap or overlap")
        cursor = hi
    if cursor != length or not length:
        raise ValueError("incomplete chapter")
```

- [ ] Dùng `_split_safe_spans` trong `src/dich_truyen_agent/orchestrator/easy_prompt.py:447` và offset theo ký tự của cùng chuỗi nguồn. Chọn biên cảnh, đoạn rồi câu đã đóng thoại và ngoặc. Kiểm các khoảng trắng giữa span để `check_cover` không bỏ qua lỗ. Lượt H3 đầu cap 1.000 CJK. Gộp tỷ lệ hợp lệ của cả hai slot, gọi `limit` rồi chạy lại hai slot trên cùng cap.
- [ ] Đếm lại từng render bằng T06 sau chọn term và tail. Bỏ ví dụ, term tùy chọn rồi rút tail theo câu. Nếu mất term khóa hoặc toàn bộ tail, giảm span, không cắt câu trả lời. Trường hợp không có biên hợp lệ trả `incomplete` cho local, chuyển đường rescue bình thường khi vận hành.
- [ ] Kiểm `finish_reason == "length"`, `truncated`, dòng cuối và số token sinh. Loại hẳn bản cụt, tách đôi đúng một lần, sinh trái trước phải, ghép offset và kiểm lại. Test phần con tiếp tục chạm trần, biên nằm trong ngoặc, trùng offset và tail chưa có. Lưu chi phí mọi lần thử kể cả phần bị loại.
- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_spans.py`. Kỳ vọng tất cả xanh, không có kết nối thật.
- [ ] Kiểm diff rồi lưu commit riêng.

```powershell
git add -- tools/hybrid_benchmark/hy30/spans.py tests/hy30/test_spans.py
git commit -m "bench(hy30): spans (T08)"
```

### T09 · Factory dùng chung cho start và resume

**Tệp** `tools/hybrid_benchmark/hy30/pipeline.py`, `tests/hy30/test_pipeline.py`, `src/dich_truyen_agent/orchestrator/orchestrator.py#150,575,1126`, `src/dich_truyen_agent/orchestrator/graph.py#874,1680,3240,3289`.

- [ ] Tạo test đầu tiên trong `tests/hy30/test_pipeline.py`.

```python
from tools.hybrid_benchmark.hy30.pipeline import make_factory


def test_factory_forwards_runtime():
    def collect(**kw):
        return kw
    factory = make_factory(collect, "manager", "runner")
    got = factory(config="cfg", observer="obs")
    assert got["llama_runner"] == "runner"
    assert got["llama_manager"] == "manager" and got["observer"] == "obs"
```

- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_pipeline.py`. Kỳ vọng đỏ vì chưa có `make_factory`. Nếu lỗi đến từ môi trường, sửa môi trường trước.
- [ ] Đặt phần xử lý sau vào `tools/hybrid_benchmark/hy30/pipeline.py`.

```python
from functools import partial


def make_factory(pipeline_type, manager, runner, **profile):
    return partial(pipeline_type, llama_manager=manager, llama_runner=runner, **profile)
```

- [ ] Trong `BookOrchestrator.__init__`, `GraphRunner.__init__` và `build_orchestrator_graph` thêm keyword cuối `hybrid_factory: Callable[..., Any] | None = None`. Lưu `self.hybrid_factory = hybrid_factory` ở BookOrchestrator, truyền `hybrid_factory=self.hybrid_factory` tại cả hai vị trí cạnh `hybrid_observer` ở start/resume. GraphRunner chuyển nguyên `hybrid_factory=hybrid_factory` khi build.
- [ ] Trong graph tại điểm tạo hybrid_pipe thay lời gọi bằng `hybrid_pipe = (hybrid_factory or HybridTranslationPipeline)(` với các keyword hiện có. Không thêm trường vào CLI, RunPolicy hay lưu callable trong checkpoint. Cấm import `tools` từ `src`. Dựng lại factory sau khi kiểm freeze lúc resume.
- [ ] Chạy hai phiên fixture qua `BookOrchestrator` thực với factory spy, xác minh nhận cùng marker profile ở start và resume, observer cũ và streaming coordinator vẫn đi qua. Một test không truyền factory phải giữ nguyên G. Một test A không bao giờ khởi tạo factory.
- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_pipeline.py tests/test_v2131_streaming_and_outlier_qa.py`. Kỳ vọng tất cả xanh, không có kết nối thật.
- [ ] Kiểm diff rồi lưu commit riêng.

```powershell
git add -- tools/hybrid_benchmark/hy30/pipeline.py tests/hy30/test_pipeline.py src/dich_truyen_agent/orchestrator/orchestrator.py src/dich_truyen_agent/orchestrator/graph.py
git commit -m "bench(hy30): pipeline (T09)"
```

### T10 · Điểm móc sinh đoạn và chặn cứu dịch cho local

**Tệp** `tools/hybrid_benchmark/hy30/local.py`, `tests/hy30/test_local.py`, `src/dich_truyen_agent/orchestrator/hybrid.py#1453–1737,2475–2520,2613,2799–3052`.

- [ ] Tạo test đầu tiên trong `tests/hy30/test_local.py`.

```python
from tools.hybrid_benchmark.hy30.local import BenchPipeline


def test_forbid_cloud_rescue():
    pipe = object.__new__(BenchPipeline)
    pipe.local_only = True
    ok, stop = pipe._translate_full_chapter_via_agy(chapter_id=4)
    assert not ok and stop["error_code"] == "missing_local"
    assert pipe._maybe_mine_window(None, None, 4) is None
```

- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_local.py`. Kỳ vọng đỏ vì chưa có `BenchPipeline`. Nếu lỗi đến từ môi trường, sửa môi trường trước.
- [ ] Đặt phần xử lý sau vào `tools/hybrid_benchmark/hy30/local.py`.

```python
from dich_truyen_agent.orchestrator.hybrid import HybridTranslationPipeline


class BenchPipeline(HybridTranslationPipeline):
    def __init__(self, *, local_only, profile=None, capture=None, **kwargs):
        self.profile = profile
        self.capture = capture
        if local_only:
            kwargs["agy_runner"] = None
            kwargs["streaming_qa_coordinator"] = None
        super().__init__(**kwargs)
        self.local_only = local_only

    def _translate_full_chapter_via_agy(self, **kwargs):
        if self.local_only:
            return False, {"status": "blocked", "phase": "translate",
                           "error_code": "missing_local"}
        return super()._translate_full_chapter_via_agy(**kwargs)

    def _maybe_mine_window(self, *args, **kwargs):
        if self.local_only:
            return None
        return super()._maybe_mine_window(*args, **kwargs)
```

- [ ] Trong `hybrid.py:1453–1737` tách nguyên các đoạn lập kế hoạch, render continuation, sinh và xác minh/sửa ra phương thức riêng. Giữ chữ ký `_easy_ranges`, tuple trả về, crash breaker, telemetry, xử lý header/alias/note và validation cũ. Dùng `git diff --color-moved` so phần đã di chuyển. G gọi đường mặc định. T ghi đè ba phương thức lập kế hoạch/render/sinh trong `BenchPipeline`, dùng T06–T08, không copy đoạn logic sửa.
- [ ] Truyền profile bằng `make_factory(BenchPipeline, manager, runner, local_only=True)` và hai keyword `profile` (dict có `branch`, `mode`, `slot`, `cap`, `sampler`, `count_prompt`) và `capture` (callback nhận sự kiện D/L/H0, span và hash). Không truyền hai keyword này lên constructor gốc. T phải dùng sampler đã khóa cả lần retry note, vẫn có request riêng cho patch. Test spy payload đầu, continuation, patch và note. Khi patch không hợp lệ, giữ bản trước sửa nếu qua kiểm tra, không áp JSON lỗi.
- [ ] Ghi D sau `_postprocess_chunk_text` trước `verify_chunk_translation`, ghi đầu ra sửa cùng ID span. Nếu phần tiếp theo đã dùng tail từ phần được sửa, gắn `mixed_tail`, chấm riêng chẩn đoán và không tính như D thuần. L lấy sau promote hợp lệ. Kiểm hash tail N bằng sản phẩm N−1 của đúng nhánh. Không tăng gấp đôi lượt dịch chỉ để lấy D.
- [ ] Ở local tạo `hybrid_glossary_mode="off"`, `seed_chapters=0`, `hybrid_max_local_cjk=0`, `stop_after="translate"`, glossary snapshot chung đóng băng, không cập nhật glossary từ đầu ra. Chặn thêm `_escalate_chunk_to_agy` và mọi lối `open_translation_session` trong test. Không cho kiểm tra monitor hoặc final QA bằng cloud ở lượt local. Giữ xác minh model/quota hợp lệ của orchestrator, tách chuẩn bị và chấm khỏi thời gian sinh.
- [ ] Kiểm đường lỗi `_translation_loop` khi một chương thiếu L. Dừng toàn block tại chương đó, báo thiếu các cặp sau, tiếp tục block độc lập. Test `G/T local → không sinh prose qua agy`, `G/T hybrid → cho phép rescue có truy vết`, `A → chỉ agy`.
- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_local.py tests/test_easy_prompt.py tests/test_v2131_streaming_and_outlier_qa.py`. Kỳ vọng tất cả xanh, không có kết nối thật.
- [ ] Kiểm diff rồi lưu commit riêng.

```powershell
git add -- tools/hybrid_benchmark/hy30/local.py tests/hy30/test_local.py src/dich_truyen_agent/orchestrator/hybrid.py
git commit -m "bench(hy30): local (T10)"
```

### T11 · Bảo toàn H0 trước khi chấm H

**Tệp** `tools/hybrid_benchmark/hy30/evidence.py`, `tests/hy30/test_evidence.py`.

- [ ] Tạo test đầu tiên trong `tests/hy30/test_evidence.py`.

```python
import pytest
from tools.hybrid_benchmark.hy30.evidence import read_pair


from hashlib import sha256


def test_never_substitute_h(tmp_path):
    final = tmp_path / "final"
    final.write_bytes(b"final")
    h = sha256(b"final").hexdigest()
    with pytest.raises(ValueError):
        read_pair(tmp_path / "missing", final, h, h)
    snap = tmp_path / "before"
    snap.write_bytes(b"draft")
    assert read_pair(snap, final, sha256(b"draft").hexdigest(), h) == (b"draft", b"final")
```

- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_evidence.py`. Kỳ vọng đỏ vì chưa có `read_pair`. Nếu lỗi đến từ môi trường, sửa môi trường trước.
- [ ] Đặt phần xử lý sau vào `tools/hybrid_benchmark/hy30/evidence.py`.

```python
from hashlib import sha256


def read_pair(snapshot, final, promoted, audited):
    if not snapshot.is_file() or not final.is_file():
        raise ValueError("missing evidence")
    before, after = snapshot.read_bytes(), final.read_bytes()
    if (sha256(before).hexdigest(), sha256(after).hexdigest()) != (promoted, audited):
        raise ValueError("QA evidence mismatch")
    return before, after
```

- [ ] Đọc `reports/runs/<run-id>/pre_qa_snapshots/ch-NNNN.txt` và `reports/easy-provenance.json` sau `finish_and_drain`. Kiểm `promoted_sha256`, `qa_audited_sha256`, file đích và trạng thái giao dịch. Xác minh cách chuẩn hóa LF dùng cùng hàm lưu snapshot. Không dùng fallback `_load_single_pass_easy_texts` ở `tools/hybrid_benchmark/v2120/live_runner.py:775` vì nó có thể lấy H thay H0.
- [ ] Đối với note hoặc trường hợp không được enqueue, ghi snapshot riêng lúc promote trước QA qua observer benchmark. Chỉ chấp nhận H0=H khi có bằng chứng hash trước/sau và QA thuộc diện miễn. Nếu không, báo thiếu. Đo thử nhánh cứu toàn chương, cứu một phần và monitor khóa sang agy. Ghi union các offset nguồn để không cộng lặp CJK dịch thay.
- [ ] Ghi `lineage.jsonl` và lưu nội dung riêng dưới `artifacts/`. Dòng bắt buộc có máy, vòng, block, slug, chương, nhánh, stage, hash nội dung, source, seed, glossary, tail, nguồn sinh, ID sự kiện và trạng thái kiểm. Bắt lỗi H bị rollback, H0 khác H, H0 trùng H, snapshot bị ghi đè khi resume.
- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_evidence.py tests/test_v2131_streaming_and_outlier_qa.py`. Kỳ vọng tất cả xanh, không có kết nối thật.
- [ ] Kiểm diff rồi lưu commit riêng.

```powershell
git add -- tools/hybrid_benchmark/hy30/evidence.py tests/hy30/test_evidence.py
git commit -m "bench(hy30): evidence (T11)"
```

## Phần III · Chấm mù, thống kê và quyết định

### T12 · Chặn phiếu thiếu dữ liệu trước phân xử

**Tệp** `tools/hybrid_benchmark/hy30/grading.py`, `tests/hy30/test_grading.py`.

- [ ] Tạo test đầu tiên trong `tests/hy30/test_grading.py`.

```python
import pytest
from tools.hybrid_benchmark.hy30.grading import check_rating


def test_no_fabricated_scores():
    sample = dict(reviewer="r1", values=[8]*5, errors=0, findings=[], brackets_ok=False)
    check_rating(sample)
    for bad in (dict(values=[8]), dict(values=[float("nan")]*5),
                dict(errors=1), dict(brackets_ok="false"), dict(reviewer="")):
        with pytest.raises(ValueError):
            check_rating({**sample, **bad})
```

- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_grading.py`. Kỳ vọng đỏ vì chưa có `check_rating`. Nếu lỗi đến từ môi trường, sửa môi trường trước.
- [ ] Đặt phần xử lý sau vào `tools/hybrid_benchmark/hy30/grading.py`.

```python
from tools.hybrid_benchmark.score import NOTE_CHECKS, chapter_score


def check_rating(r, note=False):
    if not isinstance(r.get("reviewer"), str) or not r["reviewer"].strip():
        raise ValueError("reviewer")
    if note:
        if not all(type(r.get("note_checks", {}).get(k)) is bool for k in NOTE_CHECKS):
            raise ValueError("note schema")
        return
    values = r.get("values")
    if not isinstance(values, list) or len(values) != 5:
        raise ValueError("missing dimensions")
    chapter_score(tuple(values))
    if type(r.get("brackets_ok")) is not bool:
        raise ValueError("brackets")
    if type(r.get("errors")) is not int or not isinstance(r.get("findings"), list):
        raise ValueError("findings schema")
    if r["errors"] != len(r["findings"]):
        raise ValueError("finding count")
```

- [ ] Thêm kiểm tra mã lỗi đóng và vị trí nguồn theo rubric ở `tools/hybrid_benchmark/v2120/live_runner.py:377–455`. Không cho phép phiếu thiếu được thay bằng `[7]*5`, cắt bớt findings hay ép chuỗi `"false"` thành True. Thiếu phiếu sau retry được phép của quota guard thì `incomplete`.
- [ ] Khóa nhãn nguồn trước sinh. Dùng `tools.hybrid_benchmark.score.blind` với seed riêng theo chương và phiên. Khóa mapping riêng ở `blind/`. Phiên cô lập nhận nguồn, thể loại, glossary, sản phẩm ẩn danh qua `_default_agy_call` của live_runner đã bọc `_enforce_benchmark_quota`. Tách lịch sử và ID hai reviewer khỏi nhau và khỏi phiên dịch. Chỉ gộp phiếu cùng source, rubric, glossary, label, context và hash sản phẩm.
- [ ] Dùng `needs_judge` và `rate` của `tools/hybrid_benchmark/v2120/grading.py`. Phân xử khi khác số lỗi, mã, ngoặc, note hoặc lệch ít nhất 1,0. Trọng số 25/25/20/15/15 cho nghĩa, mượt, giọng, xưng hô, ngữ pháp và ngoặc. Lưu cả vector năm chiều trung bình hai người khi không phân xử, nếu có phân xử dùng vector phán quyết. Note không có điểm văn xuôi.
- [ ] Test hai reviewer trùng, thiếu trọng tài, alias cùng text khác glossary, false của ngoặc, note thuần và chương hỗn hợp. Chỉ ghi mã và chỉ số vào kết quả tổng hợp.
- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_grading.py tests/test_v2120_grading.py`. Kỳ vọng tất cả xanh, không có kết nối thật.
- [ ] Kiểm diff rồi lưu commit riêng.

```powershell
git add -- tools/hybrid_benchmark/hy30/grading.py tests/hy30/test_grading.py
git commit -m "bench(hy30): grading (T12)"
```

### T13 · Ghép cặp và bootstrap nguyên block

**Tệp** `tools/hybrid_benchmark/hy30/paired.py`, `tests/hy30/test_paired.py`.

- [ ] Tạo test đầu tiên trong `tests/hy30/test_paired.py`.

```python
import pytest
from tools.hybrid_benchmark.hy30.paired import intervals


def test_cluster_pairs():
    x = [[(-0.1, 0.1)] * 5 for _ in range(9)]
    for lo, hi in intervals(x):
        assert lo == pytest.approx(hi)
    with pytest.raises(ValueError):
        intervals(x[:-1])
    with pytest.raises(ValueError):
        intervals(x[:-1] + [[]])
```

- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_paired.py`. Kỳ vọng đỏ vì chưa có `intervals`. Nếu lỗi đến từ môi trường, sửa môi trường trước.
- [ ] Đặt phần xử lý sau vào `tools/hybrid_benchmark/hy30/paired.py`.

```python
from math import isfinite
from random import Random
from statistics import fmean


def intervals(blocks):
    if len(blocks) != 9 or not all(blocks):
        raise ValueError("missing prose block")
    if any(len(row) != 2 or not all(map(isfinite, row)) for b in blocks for row in b):
        raise ValueError("invalid delta")
    rng = Random(20261231)
    samples = ([], [])
    for _ in range(10_000):
        draw = rng.choices(blocks, k=9)
        for i in (0, 1):
            samples[i].append(fmean(row[i] for block in draw for row in block))
    return [(v[249], v[9749]) for v in map(sorted, samples)]
```

- [ ] Trước bootstrap khóa thứ tự theo T01. Lập từ điển `(machine, freeze, block, book, chapter, stage, branch) → rating`. Bắt trùng ngay khi nạp, so tập khóa với manifest và digest nguồn. Mọi vị trí cần nhãn và cặp, kể cả note. Chỉ sau kiểm coverage mới bỏ note khỏi mẫu số văn xuôi. Tuyệt đối không ghép bằng `zip` trên hai danh sách thiếu chương.
- [ ] Tạo mỗi hàng `(T_L − G_L, T_H − G_H)`. Tại Gate 2 chỉ xét trung bình L và lỗi, không điền H giả để chạy bootstrap. Tại Gate 3 tính percentile bằng nearest rank, rút chung chỉ số cho L và H. Báo điểm theo chương, block, trung bình chia đều đầu sách, số thắng/hòa/thua, từng trục, lỗi/1.000 CJK và 6 lần bỏ riêng từng sách.
- [ ] Thêm test block khác số chương văn xuôi, đảo thứ tự, thiếu một stage, một block toàn note, bỏ một sách đảo chiều, ngưỡng chính xác. Chuỗi 40 chỉ tính diễn biến theo block 5, 10 đầu/cuối và mốc 20/40, không đưa vào bootstrap 45.
- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_paired.py`. Kỳ vọng tất cả xanh, không có kết nối thật.
- [ ] Kiểm diff rồi lưu commit riêng.

```powershell
git add -- tools/hybrid_benchmark/hy30/paired.py tests/hy30/test_paired.py
git commit -m "bench(hy30): paired (T13)"
```

### T14 · Tách token, wall-clock và mức cứu dịch

**Tệp** `tools/hybrid_benchmark/hy30/metrics.py`, `tests/hy30/test_metrics.py`.

- [ ] Tạo test đầu tiên trong `tests/hy30/test_metrics.py`.

```python
import pytest
from tools.hybrid_benchmark.hy30.metrics import speed, operational


def test_cost_cannot_hide_rescue():
    assert speed(3600, 1800) == 7200
    assert operational(92, 100, 16, 17, 100, .01, .01)
    assert not operational(92, 100, 16, 17, 100, .04, .01)
    assert not operational(89, 100, 12, 17, 100, 0, 0)
    with pytest.raises(ValueError):
        operational(92, 100, 16, 17, 0, 0, 0)
```

- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_metrics.py`. Kỳ vọng đỏ vì chưa có `speed`. Nếu lỗi đến từ môi trường, sửa môi trường trước.
- [ ] Đặt phần xử lý sau vào `tools/hybrid_benchmark/hy30/metrics.py`.

```python
from math import isfinite


def speed(cjk, seconds):
    if not all(isfinite(x) and x > 0 for x in (cjk, seconds)):
        raise ValueError("incomplete duration")
    return 3600 * cjk / seconds


def operational(t, g, tokens_t, tokens_g, tokens_a, rescue_t, rescue_g):
    data = (t, g, tokens_t, tokens_g, tokens_a, rescue_t, rescue_g)
    if not all(isfinite(x) and x >= 0 for x in data) or min(t, g, tokens_a) == 0:
        raise ValueError("invalid denominator")
    if max(rescue_t, rescue_g) > 1:
        raise ValueError("invalid rescue share")
    return (t / g >= .90 and (tokens_t / tokens_a <= .15 or tokens_t <= tokens_g)
            and rescue_t <= rescue_g)
```

- [ ] Ghi thời gian monotonic từ sau warm-up đến sau drain/commit cuối. Tính hợp các khoảng hoạt động trên cùng máy, trừ chờ quota và duyệt. Tách cold load, warm-up, chấm và chuẩn bị glossary chung. Tránh cộng thời gian worker cloud vào GPU đang chạy. Tính tốc độ từ tổng CJK hoàn tất duy nhất chia tổng giây, không trung bình tốc độ block.
- [ ] Đối chiếu telemetry orchestrator với ledger theo invocation ID. Phân loại model, mining, retry, QA, Pass 2, cứu, monitor, chấm. Không cộng cache vào total lần hai. Báo `unknown_usage`, OOM, lỗi chưa giải quyết và thiếu coverage như cổng riêng trước khi gọi `operational`. Không thay mẫu số 0 bằng 1.
- [ ] Đo p50/p95 giây/chương, tok/s phụ, peak RAM, VRAM riêng, shared memory hoặc memory pressure/swap theo máy. Ghi nguồn đo hoặc `not_measured` nếu không lấy được. Fixture hai tác vụ chạy giây 0–10 và 5–12 phải cho 12 giây, hai span cứu giao nhau chỉ đếm hợp CJK.
- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_metrics.py`. Kỳ vọng tất cả xanh, không có kết nối thật.
- [ ] Kiểm diff rồi lưu commit riêng.

```powershell
git add -- tools/hybrid_benchmark/hy30/metrics.py tests/hy30/test_metrics.py
git commit -m "bench(hy30): metrics (T14)"
```

### T15 · Tách không kém, tương đương và quyền mở vòng 40

**Tệp** `tools/hybrid_benchmark/hy30/decision.py`, `tests/hy30/test_decision.py`.

- [ ] Tạo test đầu tiên trong `tests/hy30/test_decision.py`.

```python
from tools.hybrid_benchmark.hy30.decision import pilot, verdict


def test_boundaries():
    assert pilot(-.30, False, False) == "pass"
    assert pilot(-.70, False, False) == "dev_once"
    assert pilot(-.71, False, False) == "stop"
    assert verdict((-.20, .20), (-.15, .15)) == "equivalent"
    assert verdict((-.21, .1), (0, .1)) == "uncertain"
    assert verdict((.01, .3), (0, .1)) == "noninferior"
```

- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_decision.py`. Kỳ vọng đỏ vì chưa có `pilot`. Nếu lỗi đến từ môi trường, sửa môi trường trước.
- [ ] Đặt phần xử lý sau vào `tools/hybrid_benchmark/hy30/decision.py`.

```python
from math import isfinite


def pilot(delta, repeated, used_retry):
    if not isfinite(delta) or repeated or delta < -.70:
        return "stop"
    if delta < -.30:
        return "stop" if used_retry else "dev_once"
    return "pass"


def verdict(local, final):
    pairs = ((local, .20), (final, .15))
    if any(not (isfinite(lo) and isfinite(hi) and lo <= hi) for (lo, hi), _ in pairs):
        raise ValueError("invalid interval")
    if any(lo < -margin for (lo, hi), margin in pairs):
        return "uncertain"
    if all(hi <= margin for (lo, hi), margin in pairs):
        return "equivalent"
    return "noninferior"
```

- [ ] Trước `pilot`, bắt đủ 17 bản địa phương mỗi nhánh, chấm đúng 5 cặp và không tăng lỗi nặng. Bỏ ý/đảo vai lặp ở ít nhất hai chương thì dừng. `dev_once` tiêu hao đúng một quyền chỉnh có giả thuyết. Buộc phiên bản manifest mới và pilot khác, không chấm lại để hợp thức hóa lượt cũ.
- [ ] Kiểm ΔL ≥ −0,20, ΔH ≥ −0,15, nghĩa ≥ −0,20 và mượt ≥ −0,30 cho mỗi stage, T không tăng lỗi nặng, H của T không lỗi note/QA/payload. Tính hiệu trước làm tròn, dùng `Decimal` từ chuỗi điểm nguồn hoặc tổng số nguyên theo thang đã khóa cho biên. Thiếu cặp → `incomplete`. Trượt điểm → `fail`. Chỉ sau đó mới gọi `verdict`.
- [ ] Gate 2 đủ điểm và lỗi được sang Gate 3. Gate 3 chỉ cấp receipt pass khi trạng thái equivalent/noninferior, không đảo chiều khi bỏ sách, qua T14, đủ bằng chứng và không đổi tuyến làm mất khả năng đối chứng. Khoảng rộng → `uncertain`, không mở 40. Chỉ gọi tốt hơn tại stage có cận dưới > 0.
- [ ] Ghi đối chiếu lịch sử 7,5/8,0, gap ≤ 1 và lỗi H ≤ A riêng. Không dùng verdict này để thay `passes()` của v2120 hoặc so T/G với mẫu số L0. Gate 4 yêu cầu điểm, lỗi và vận hành trên 40, báo điều kiện từng sách, không ghép CI.
- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_decision.py`. Kỳ vọng tất cả xanh, không có kết nối thật.
- [ ] Kiểm diff rồi lưu commit riêng.

```powershell
git add -- tools/hybrid_benchmark/hy30/decision.py tests/hy30/test_decision.py
git commit -m "bench(hy30): decision (T15)"
```

## Phần IV · Chạy toàn tuyến và bàn giao CPU

### T16 · Điều phối từng lượt chạy qua BookOrchestrator

**Tệp** `tools/hybrid_benchmark/hy30/driver.py`, `tests/hy30/test_driver.py`.

- [ ] Tạo test đầu tiên trong `tests/hy30/test_driver.py`.

```python
import pytest
from tools.hybrid_benchmark.hy30.driver import arm, execute


def test_arms(tmp_path):
    from dich_truyen_agent.orchestrator.models import OrchestratorConfig

    for branch, local in [("A", False), ("G", True), ("T", False)]:
        cfg = OrchestratorConfig(workspace_root=tmp_path, **arm(branch, local))
        assert cfg.seed_chapters == 0
    assert arm("A", False)["engine"] == "agy"
    assert arm("G", True)["stop_after"] == "translate"
    assert arm("T", True)["hybrid_glossary_mode"] == "off"
    assert arm("T", False)["qa_mode"] == "selective"
    with pytest.raises(ValueError):
        arm("A", True)
```

- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_driver.py`. Kỳ vọng đỏ vì chưa có `arm`. Nếu lỗi đến từ môi trường, sửa môi trường trước.
- [ ] Đặt phần xử lý sau vào `tools/hybrid_benchmark/hy30/driver.py`.

```python
from dich_truyen_agent.orchestrator.models import OrchestratorConfig
from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator


def arm(branch, local):
    if branch not in ("G", "T", "A") or (branch == "A" and local):
        raise ValueError("invalid arm")
    common = dict(start_at="translate", seed_chapters=0, quota_auto_wait_5h=False,
                  llama_autostart=False, auto_approve=True)
    if branch == "A":
        return dict(common, engine="agy", requested_engine="agy", effective_engine="agy",
                    hybrid_quality_profile="legacy", hybrid_quality_revision="legacy-v2112",
                    qa_mode=None, qa_repair="report", stop_after="translate")
    return dict(common, engine="hybrid", requested_engine="hybrid", effective_engine="hybrid",
                hybrid_quality_profile="easy", hybrid_quality_revision="easy-v2",
                hybrid_glossary_mode="off" if local else "local", hybrid_max_local_cjk=0,
                qa_mode="selective", qa_repair="auto", stop_after="translate" if local else "qa")


def execute(branch, local, *, factory, observer, settings):
    if (factory is None) != (branch == "A"):
        raise ValueError("unexpected factory")
    config = OrchestratorConfig(**arm(branch, local), **settings)
    runner = BookOrchestrator(hybrid_factory=factory, hybrid_observer=observer)
    return runner.start(config)
```

- [ ] Đọc vị trí GGUF của T từ `os.environ["HY30_GGUF"]` chỉ khi cần model thật, không ghi path vào Git. Trong `driver.py` dựng `settings` gồm `run_id` riêng mỗi clone, `workspace_root`, `global_model`, `translation_model`, `escalation_model`, `fallback_model`, `llama_url`, tùy chọn model T06 cho G/T. Giữ `useG1Credits=false`, quota floor và cơ chế native. Chạy A mới đúng một lần mỗi block hybrid. Chọn mining local giống đối chứng `tools/hybrid_benchmark/v2120/live_runner.py:2738` cho cả G/T. Báo rõ đây là so với baseline cấu hình v2131 và kiểm tương thích mining khi T nhận tác vụ có cấu trúc.
- [ ] Định nghĩa `run_stage(args)` xử lý mỗi stage theo bảng T19–T24. Xác minh T05 → mở phạm vi T02 → dựng clone T03 → niêm phong nhãn và glossary → thực thi theo nhánh → drain → T11–T15 → receipt. Chỉ metadata cho bước `prepare`, cấm chạy thử bước kế để quyết định mở khóa. Với chương quá dài, chấm nhãn bằng đầy đủ các phần nguồn trong tác vụ native, chỉ `author_note` khi toàn bộ là note. Nhãn sai schema phải dừng. Không dùng fallback đoán prose của `_label_source_chapter` cũ.
- [ ] Chọn thứ tự G/T bằng seed theo block, đảo ở block kế, seed token cố định cho lượt chính và seed riêng khóa trước cho hai lượt lặp dev. A không dùng local manager. Start manager mới khi đã kiểm quyền, đóng trong finally, không để dùng lại session giữa hai model. Khi khóa Windows xong, xuất `mac-transfer/parent.json` dưới root riêng, chỉ gồm digest cấu hình cha, hai block T23, hash các tệp cần thiết và sampler. Lượt kiểm chứng Mac dùng fingerprint con. Mỗi nhánh của 40 chạy trọn block, theo dõi monitor mà không reset.
- [ ] Khi `--resume`, xác minh ledger, gọi `runner.resume(config.workspace_root)` trên đúng instance có factory và xác nhận đúng run lưu thay vì start lại. Với QA đang chờ duyệt, chỉ chấp nhận đủ hiện vật sau drain và báo riêng trạng thái chưa duyệt, không tự duyệt warning. `needs_repair`, quota pause, unknown usage, switch qua agy đều phải xử lý theo lý do, không tự nâng thành pass.
- [ ] Bổ sung integration test với factory và runner giả thực thi cả ba nhánh, chủ động cho T lỗi sau chương 2. Chứng minh chỉ block đó dừng, khóa H không bị điền nhầm, resume không gọi lại A. Lặp lại bằng fixture 40 chương, đo mốc 20/40.
- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_driver.py tests/test_v2120_live_runner.py tests/test_v2130_acceptance_harness.py`. Kỳ vọng tất cả xanh, không có kết nối thật.
- [ ] Kiểm diff rồi lưu commit riêng.

```powershell
git add -- tools/hybrid_benchmark/hy30/driver.py tests/hy30/test_driver.py
git commit -m "bench(hy30): driver (T16)"
```

### T17 · CLI biệt lập và replay chỉ đọc

**Tệp** `tools/hybrid_benchmark/hy30/__main__.py`, `tests/hy30/test_cli.py`, `tools/hybrid_benchmark/hy30/driver.py#dispatch`.

- [ ] Tạo test đầu tiên trong `tests/hy30/test_cli.py`.

```python
import pytest
from tools.hybrid_benchmark.hy30.__main__ import parse


def test_offline_has_no_live_switch():
    args = parse(["offline-check", "--run", "demo"])
    assert args.command == "offline-check"
    with pytest.raises(SystemExit):
        parse(["run", "--run", "demo", "--stage", "continuous", "--open-anyway"])
```

- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_cli.py`. Kỳ vọng đỏ vì chưa có `parse`. Nếu lỗi đến từ môi trường, sửa môi trường trước.
- [ ] Đặt phần xử lý sau vào `tools/hybrid_benchmark/hy30/__main__.py`.

```python
import argparse
import re


def parse(argv=None):
    p = argparse.ArgumentParser(allow_abbrev=False)
    actions = p.add_subparsers(dest="command", required=True)
    for name in ("offline-check", "prepare", "status", "run", "replay", "report"):
        sub = actions.add_parser(name, allow_abbrev=False)
        sub.add_argument("--run", required=True)
        sub.add_argument("--machine", choices=("windows", "mac"), default="windows")
        if name == "run":
            sub.add_argument("--stage", required=True, choices=(
                "smoke", "dev", "pilot", "local45", "hybrid45", "mac10", "continuous"))
            sub.add_argument("--resume", action="store_true")
    args = p.parse_args(argv)
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", args.run):
        p.error("invalid run ID")
    return args
```

- [ ] Nối CLI bằng đoạn dưới. Trong `dispatch`, import `report` trễ trong nhánh report/replay. T17 trả 3 cho hai nhánh này khi mô-đun chưa có, T18 thay bằng đường replay thật. `run` đòi manifest cùng máy và stage trước hợp lệ. Mặc định không tải weights. Chặn đường tắt bằng `--resume`, `--machine`, run ID, `--stage` hay alias đường dẫn.
- [ ] Trong `driver.py` thêm `dispatch(args)` trả `(int, dict)`. `offline-check` chỉ dùng fixture trong thư mục tạm, không đọc `.env` thật. `prepare` khóa metadata T01–T05, không khởi tạo model. `status` trả cổng hiện tại, chi phí và lý do dừng. `run` gọi `run_stage`. `replay` và `report` gọi `report.replay` với root nội bộ sau kiểm digest. Trả 0 khi bước hoàn tất, 2 khi pause, 3 khi không được mở hoặc lỗi prerequisite, 1 cho lỗi hệ thống. Chỉ in JSON tổng hợp, không đưa prompt hoặc text vào exception trả về.
- [ ] Kiểm thử path traversal, stage chưa mở, Mac dùng run Windows không có fingerprint con, report thiếu bằng chứng, gọi lặp stage đã hoàn tất. Chạy `uv run --offline python -m tools.hybrid_benchmark.hy30 --help`, kỳ vọng danh sách sáu lệnh.
Phần cuối của `tools/hybrid_benchmark/hy30/__main__.py` thuộc T17, đặt trước khi kiểm tra CLI và commit.

```python
def main(argv=None):
    import json
    from .driver import dispatch

    code, summary = dispatch(parse(argv))
    print(json.dumps(summary, ensure_ascii=False, allow_nan=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_cli.py`. Kỳ vọng tất cả xanh, không có kết nối thật.
- [ ] Kiểm diff rồi lưu commit riêng.

```powershell
git add -- tools/hybrid_benchmark/hy30/__main__.py tests/hy30/test_cli.py tools/hybrid_benchmark/hy30/driver.py
git commit -m "bench(hy30):   main   (T17)"
```

### T18 · Báo cáo, kiểm thử ngoại tuyến và điểm dừng

**Tệp** `tools/hybrid_benchmark/hy30/report.py`, `tests/hy30/test_report.py`, `tools/hybrid_benchmark/hy30/driver.py#offline-check`, `docs/runbooks/hy-mt3-30b-benchmark.md`.

- [ ] Tạo test đầu tiên trong `tests/hy30/test_report.py`.

```python
import pytest
from tools.hybrid_benchmark.hy30.report import public_summary


def test_only_aggregate_fields():
    row = public_summary({"gate":"local45", "status":"incomplete",
                          "eligible":45, "paired":44, "raw":"PRIVATE"})
    assert "raw" not in row
    with pytest.raises(ValueError):
        public_summary(dict(row, status="pass"))
```

- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30/test_report.py`. Kỳ vọng đỏ vì chưa có `public_summary`. Nếu lỗi đến từ môi trường, sửa môi trường trước.
- [ ] Đặt phần xử lý sau vào `tools/hybrid_benchmark/hy30/report.py`.

```python
def public_summary(data):
    result = {k: data[k] for k in ("gate", "status", "eligible", "paired")}
    if not 0 <= result["paired"] <= result["eligible"]:
        raise ValueError("bad coverage")
    if result["status"] == "pass" and (
        result["paired"] != result["eligible"] or not result["eligible"]
    ):
        raise ValueError("missing pairs")
    return result
```

- [ ] Thêm `replay(root)` chỉ đọc ledger, freeze, phụ lục đã mở, lineage, phiếu và quyết định. Không đọc từ `books`, không gọi model, không tự gán status. Tính lại T12–T15 và so digest từng quyết định. Trả 3 nếu ledger thiếu, phiếu đổi, mốc mở sai hoặc bằng chứng thiếu. Kiểm lại hai lần replay giống hệt. JSON riêng gồm `metrics.json` và `decision.json`, bảng công khai chỉ nhận trường cho phép, enum hợp lệ, số hữu hạn, không đưa path hoặc free text từ log vào báo cáo.
- [ ] Soạn `docs/runbooks/hy-mt3-30b-benchmark.md` từ lệnh T19–T24, ghi ý nghĩa G/T/A, D/L/H0/H, resume và cách đọc verdict. Không chép đường dẫn máy, số dư hoặc payload. Trong `driver.py` buộc `offline-check` gọi toàn tuyến qua fake runner và fake clock với fixture lệch hash, context, receipt và quota, trả `offline_ok`, `gpu_started`, `agy_calls`, `sealed_reads`, `source_writes`.
- [ ] Chạy lệnh kiểm tra bên dưới trước commit. Nếu pytest thật có test đòi GPU hoặc agy, dùng chế độ offline hiện có hay dừng đúng test đó và báo, không được tự chạy live. Đối chiếu `git status --short`, tuyệt đối không commit `.tmp-bench`, `.worktrees`, `.superpowers`, dữ liệu, model hoặc cấu hình cá nhân.
- [ ] Chạy `uv run --offline python -m pytest -q tests/hy30`. Kỳ vọng tất cả xanh, không có kết nối thật.

### Kiểm tra toàn cục thuộc T18

```powershell
uv lock --check --offline
uv run --offline python -m pytest -q tests/hy30
uv run --offline python -m pytest -q
uv run --offline ruff check src tests main.py tools/hybrid_benchmark/hy30 tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run --offline ruff format --check src tests main.py tools/hybrid_benchmark/hy30 tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run --offline python tools/sync_harness_adapters.py --check
uv run --offline python tools/check_privacy_hygiene.py
uv run --offline python -m tools.hybrid_benchmark.hy30 offline-check --run cpu-check
git diff --check
git status --short
```

- [ ] Xác nhận tất cả lệnh trả 0, ghi số test thật, các test skip và lý do. Đầu ra offline cần có `offline_ok=true`, `gpu_started=false`, `agy_calls=0`, `sealed_reads=0`, `source_writes=0`. Kiểm diff trước khi lưu commit T18.
- [ ] Kiểm diff rồi lưu commit riêng.

```powershell
git add -- tools/hybrid_benchmark/hy30/report.py tests/hy30/test_report.py tools/hybrid_benchmark/hy30/driver.py docs/runbooks/hy-mt3-30b-benchmark.md
git commit -m "bench(hy30): report (T18)"
```

- [ ] **Dừng tại đây nếu chưa có lệnh chạy thử.** Bàn giao HEAD, kết quả kiểm tra, phần chưa đo, dung lượng cần tải và đề nghị phạm vi đợt kế tiếp. Không biến phê duyệt kế hoạch thành quyền dùng GPU.

## Phần V · Vận hành có điều kiện sau T18

Mỗi task dưới đây có một lần kiểm điều kiện trước khi mở. Nếu chưa có xác nhận cho đợt GPU tương ứng, dừng trước khi khởi động server. Không tự chạy tiếp qua ranh giới quota hoặc cấp quyền bằng biến môi trường. Khi đã được giao thử nghiệm, dùng lệnh riêng từng dòng trong runbook. Không ghép thành script tự chạy toàn bộ.

### T19 · Chuẩn bị model và Gate 0 trên Windows

**Đầu vào** [GGUF Tencent tại revision đã khóa](https://huggingface.co/tencent/Hy-MT3-30B-A3B-GGUF/blob/f42e8581c94e4d1b2259d6171fa199a7fae56edd/Hy-MT3-30B-A3B-Q4_K_M.gguf), hai tệp G trong cấu hình hiện có, manifest của T01. Đầu ra riêng `manifest.json` và `receipts/smoke.json`.

- [ ] Chọn mã lượt mới `win-hy30-01`. Lấy metadata trước, xác nhận đủ dung lượng cho file tải, file hoàn chỉnh và hiện vật. Tải sau khi có yêu cầu thực nghiệm. Không tự tải lại hoặc ghi đè file đã có nếu checksum sai. `HY30_GGUF` là biến riêng T06 phải đọc, không sửa `.env`.

```powershell
$env:HY30_GGUF = Join-Path $PWD '.tmp-bench/hy-mt3-30b/models/Hy-MT3-30B-A3B-Q4_K_M.gguf'
$weights = Split-Path -Parent $env:HY30_GGUF
New-Item -ItemType Directory -Force -Path $weights | Out-Null
$uri = 'https://huggingface.co/tencent/Hy-MT3-30B-A3B-GGUF/resolve/f42e8581c94e4d1b2259d6171fa199a7fae56edd/Hy-MT3-30B-A3B-Q4_K_M.gguf'
if (-not (Test-Path -LiteralPath $env:HY30_GGUF)) {
    curl.exe --fail --location --continue-at - --output "$env:HY30_GGUF.part" $uri
    if ($LASTEXITCODE -ne 0) { throw 'Download incomplete' }
    if ((Get-FileHash -LiteralPath "$env:HY30_GGUF.part" -Algorithm SHA256).Hash -ne '6e301af0e6d374ff16953dd61665c53e2993ef0b439e2d5ee28f1b6f6570bfea') { throw 'Digest mismatch' }
    Move-Item -LiteralPath "$env:HY30_GGUF.part" -Destination $env:HY30_GGUF
}
if ((Get-Item -LiteralPath $env:HY30_GGUF).Length -ne 19502694048) { throw 'Size mismatch' }
if ((Get-FileHash -LiteralPath $env:HY30_GGUF -Algorithm SHA256).Hash -ne '6e301af0e6d374ff16953dd61665c53e2993ef0b439e2d5ee28f1b6f6570bfea') { throw 'Digest mismatch' }
uv run --offline python -m tools.hybrid_benchmark.hy30 prepare --run win-hy30-01
```

- [ ] Kỳ vọng manifest khóa metadata, không có nội dung trước quyền mở. Xác nhận lại quyền GPU rồi chạy Gate 0.

```powershell
uv run --offline python -m tools.hybrid_benchmark.hy30 run --run win-hy30-01 --stage smoke
```

- [ ] Đo cold start riêng, warm-up rồi ba lần lặp trên fixture cùng nội dung. G dùng MTP hiện hành, T không có MTP. Test 8K, 16K, CJK bias, JSON repair, EOS, note và glossary. Windows thử tự cân MoE trước, nếu thất bại thử số lớp CPU tường minh trong giới hạn phần cứng. Ghi cờ hiệu dụng, RAM, VRAM riêng/chia sẻ, tốc độ và tình trạng PID sau dừng. Không qua Gate 0 nếu mất dữ liệu âm thầm, tokenizer sai, crash hoặc slot không khớp mà chưa giải quyết. Ghi giới hạn JSON nếu có.

### T20 · Chọn prompt và sàng lọc Long Tạng

- [ ] Kiểm receipt Gate 0. Dịch Cẩu Tại 670–674 qua G và T H1/H2 8K, H3 8K và 16K. H1/H2 chỉ phục vụ chẩn đoán. Sau khi tính cap chung, đo lại H3 hai slot. Chạy hai lần lặp thêm chương đầu cho G và H3 được chọn.

```powershell
uv run --offline python -m tools.hybrid_benchmark.hy30 run --run win-hy30-01 --stage dev
```

- [ ] Chỉ H3 đủ bản mới được chọn. Ưu tiên ít lỗi nghĩa nặng. Với số lỗi bằng nhau, chênh ≥ 0,10 thì lấy điểm cao, nếu không chọn nhanh hơn rồi ít chia lại hơn, hòa chọn 8K. Echo chỉ được sửa delimiter một lần trên dev và chạy lại cả hai. Khóa `candidate.json`. Không có cấu hình đạt thì dừng.
- [ ] Sau xác nhận đợt pilot, chạy liên tục Long Tạng 4–20 từ seed chung, chấm mù 4, 6, 10, 15, 18.

```powershell
uv run --offline python -m tools.hybrid_benchmark.hy30 run --run win-hy30-01 --stage pilot
```

- [ ] Dùng quyết định T15. Báo ΔL, lỗi lặp, số lượt chia lại, tỉ lệ phiếu cần phân xử và dự phóng chi phí cho 45 chương. Chỉ khi pass mới ghi `freeze.json` chính, đối chiếu HEAD và receipt pilot trước khi mở main. Không dùng điểm 8,11 lịch sử thay lượt G.

### T21 · Local 45 trên Windows

- [ ] Xác minh quyền, digest, 9 block và hai nhánh mỗi block. Khóa phụ lục nhãn, thuật ngữ và hash trước khi sinh. Chạy 90 lượt chương.

```powershell
uv run --offline python -m tools.hybrid_benchmark.hy30 run --run win-hy30-01 --stage local45
uv run --offline python -m tools.hybrid_benchmark.hy30 status --run win-hy30-01
```

- [ ] Xác nhận 45 cặp L, số bản D thuần và bản có tail đã sửa, mọi note, mọi trường hợp thiếu bản. Kiểm không có agy cứu dịch trong L. Nếu ΔL hoặc điều kiện lỗi trượt, xuất báo cáo dừng. Khi đủ điểm và lỗi nhưng thiếu bằng chứng thống kê chỉ cho phép đo tiếp H, chưa mở 40.
- [ ] Cập nhật dự toán theo usage thực của người chấm. Vòng chính tối đa 405 sản phẩm khác nhau và 810 phiếu trước phân xử cho cả hai giai đoạn. Không chia quota thành số dư cá nhân trong báo cáo Git.

### T22 · Hybrid 45 và quyết định

- [ ] Kiểm receipt local45, quota và xác nhận đợt. Tạo clone mới, 135 lượt chương G/T/A. Dùng cùng cloud policy, glossary ban đầu, tiền nhiệm, selective, auto repair, Pass 2 và Streaming QA. Không dùng lại kết quả local để lấp chỗ trống.

```powershell
uv run --offline python -m tools.hybrid_benchmark.hy30 run --run win-hy30-01 --stage hybrid45
uv run --offline python -m tools.hybrid_benchmark.hy30 replay --run win-hy30-01
```

- [ ] Báo ΔL và ΔH cùng CI, mức sửa H−H0, lỗi bị bỏ lọt, lỗi mới, số token T/A và G/A, tỷ lệ T/G theo CJK/giờ và tỷ lệ nguồn được cloud cứu. Kiểm quyết định tính lại trùng receipt. Chặn 40 khi chưa đủ bằng chứng, trượt vận hành hoặc chỉ có H tốt.
- [ ] Nếu bị ngắt, xác nhận nguyên nhân và trạng thái server. Nếu chờ phê duyệt QA thì không dùng cờ resume như quyết định approve. Chỉ với lượt hybrid45 đang dở và đã được phép tiếp tục trên cùng máy, dùng `uv run --offline python -m tools.hybrid_benchmark.hy30 run --run win-hy30-01 --stage hybrid45 --resume`. Cấm dùng resume để mở tập kế, sửa policy hay duyệt thay người dùng.

### T23 · Xác minh trên Mac mini 32 GB

- [ ] Sau khi khóa Windows và có quyền dùng Mac, chuẩn bị checkout cùng HEAD và môi trường native của Mac. Dùng cùng GGUF G/T, draft G, nguồn và snapshot của đúng hai block 745–749 và 881–885. Bàn giao nội bộ manifest đã giới hạn, receipt và digest thay vì sao chép toàn bộ thư mục riêng. Nếu chưa có máy hoặc quyền truy cập, ghi `mac=not_measured`. Không suy số đo từ Windows.
- [ ] Trong root repo Mac dùng biến `HY30_GGUF` trỏ file đã xác minh và cấu hình máy riêng cho G, binary và draft. `prepare --machine mac` kiểm parent freeze từ `.tmp-bench/hy-mt3-30b/mac-hy30-01/mac-transfer/parent.json` do T16 xuất từ lượt Windows bằng danh sách cho phép gồm digest cấu hình, hai block, hash tệp và sampler. Không chứa đường dẫn Windows hoặc nội dung chương.

```bash
export PYTHONUTF8=1
export UV_CACHE_DIR="$PWD/.uv-cache"
export HY30_GGUF="$PWD/.tmp-bench/hy-mt3-30b/models/Hy-MT3-30B-A3B-Q4_K_M.gguf"
uv run --offline python -m tools.hybrid_benchmark.hy30 prepare --machine mac --run mac-hy30-01
uv run --offline python -m tools.hybrid_benchmark.hy30 run --machine mac --run mac-hy30-01 --stage mac10
uv run --offline python -m tools.hybrid_benchmark.hy30 report --machine mac --run mac-hy30-01
```

- [ ] `mac10` chạy smoke Metal trước, `--n-cpu-moe 0` làm mốc, theo dõi swap và memory pressure, sau đó đo local G/T, 20 lượt chương. Chấm lại nội dung khác hash. Nếu thay slot hay offload, lưu cấu hình con. Ghi riêng 10 chương và giới hạn, không gộp vào 45. Nếu cần hiệu năng hybrid Mac, lập đợt riêng cùng cả G/T trước khi kết luận.

### T24 · 40 liên tục có điều kiện và báo cáo

- [ ] Chỉ chạy dòng `continuous` nếu T22 đã cấp receipt pass đủ cả chất lượng, độ phủ và vận hành, cùng freeze, người dùng đã xác nhận đợt. Cấm mở tập cũ 1100–1139. T23 không phải điều kiện bắt buộc cho lượt Windows. Nếu không đủ điều kiện, bỏ qua lệnh này và xuất báo cáo từ các cổng đã đo.

```powershell
uv run --offline python -m tools.hybrid_benchmark.hy30 run --run win-hy30-01 --stage continuous
```

- [ ] Chạy 1000–1039, cùng predecessor và snapshot 999, 200 lượt chương gồm hai local và ba vận hành. Mỗi nhánh một run, không reset bộ đếm. Đọc monitor 1019 và 1039 khi mọi chương đều đủ điều kiện tính mốc, nếu khác báo ID thực và nguyên nhân. Đo drift mỗi 5 chương, 10 đầu/cuối, vai thoại và tên lặp. Không ép sự cố vào run thật.
- [ ] Dùng lệnh đọc lại và xuất báo cáo cho cả trường hợp dừng sớm. Kiểm `decision.json`, kết quả thiếu dữ liệu, nguồn gốc và mọi receipt đã có.

```powershell
uv run --offline python -m tools.hybrid_benchmark.hy30 replay --run win-hy30-01
uv run --offline python -m tools.hybrid_benchmark.hy30 report --run win-hy30-01
```

- [ ] Xuất bản tổng hợp vào `docs/benchmarks/` với tên theo ngày chạy và hậu tố `-hy-mt3-30b-vs-gemma4.md`. Nêu model, cấu hình, dữ liệu đã mở, điểm và CI, lỗi, chi phí, throughput, bộ nhớ, kết quả Mac riêng, nguyên nhân dừng, PID đã đóng và hạn chế. Chỉ commit báo cáo đã kiểm privacy. Không tự đổi model mặc định, chuyển router hoặc bắt đầu fine-tune.

## Ma trận nghiệm thu kế hoạch

| Đặc tả | Task chịu trách nhiệm | Bằng chứng để review |
|---|---|---|
| §1–2 · câu hỏi, cấu hình hai máy | T06, T09, T19, T23 | Command thực, hash, slot, sampler, PID |
| §3 · dải và quyền đọc | T01–T05, T19, T24 | Manifest, spy không đọc tập đóng, clone sạch |
| §4 · prompt và ngân sách | T07–T10, T20 | So sánh H1/H2/H3, cap và retry |
| §5–6 · các cổng và sản phẩm | T10–T11, T15–T17, T20–T24 | D/L tách H0/H/A, số cặp và receipt |
| §7 · chấm và độ bất định | T12–T13, T15 | Phiếu, trọng tài, bootstrap tái lập, nhạy theo sách |
| §8 · hiệu năng và quyết định | T14–T15, T21–T24 | Tỷ lệ, mẫu số, thống kê cứu dịch và quyết định |
| §9 · tích hợp, recovery, offline | T02–T06, T09–T11, T16–T18 | Replay, kiểm tra CPU, báo cáo riêng và công khai |
