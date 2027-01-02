# Reader-First v2.13.3 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Giảm chi phí Reader-First trên Long Tàng còn tối đa 1,45 triệu token/60 chương, chứng minh chất lượng theo cặp và giữ nguyên mặc định hiện tại.

**Architecture:** A là Reader-First tại `f415b4d`. B dùng cấu hình nội bộ chỉ do benchmark truyền, không có cờ CLI dịch sách hay biến môi trường kích hoạt. Mỗi nhánh có workspace, checkpoint, session và sổ đo riêng. Chỉ luồng chính được commit kết quả.

**Tech Stack:** Python 3.13, uv, pytest, Pydantic 2, LangGraph, SQLite, native AgyStreamSession, llama-server hiện có, PowerShell.

---

Nguồn quyết định là [đặc tả đã duyệt tại e87dcbb](../specs/2027-01-01-v2133-reader-first-cost-and-quality-design.md). Đọc thêm [báo cáo Reader-First](../../benchmarks/2027-01-01-v2132-long-tang-reader-first-evaluation.md). Đây là kế hoạch thi công, các đoạn Python bên dưới là thay đổi dự kiến. Chưa tạo module hay chạy thử nghiệm nào bằng tài liệu này.

**Quy tắc dừng.** Phê duyệt thiết kế không cho phép đổi mặc định. Không chạy live trong các task offline. Mọi đợt GPU phải thông báo mục đích, số cặp, chi phí dự kiến và chờ xác nhận riêng. Không mở bộ 40 chương, không sửa hoặc xóa `books/*`, không gọi API model ngoài, không đưa văn bản vào Main Agent. Dừng khi thiếu quyền đọc, lệch hash, mất quota hoặc phát hiện lỗi nghiêm trọng mới. Quy trình tối đa trả `READY_FOR_REVIEW`.

## Bản đồ triển khai

| Chặng | Phạm vi và thứ tự | Kết quả độc lập |
|---|---|---|
| I · 1–4 | Khóa đối chứng, manifest, vùng đọc, telemetry | Đo được A mà không thay đổi sản phẩm |
| II · 5–8 | B0 kiểm QA, kiểm commit và staging | Tách lỗi vận hành khỏi lỗi dịch |
| III · 9–11 | B1 phiên độc lập, B2 phiên ngắn, G1/G2 glossary | Chỉ mở nhánh cần thiết theo kết quả dev |
| IV · 12–15 | Replay, chấm mù, thống kê và quyết định | Đánh giá được bằng fixture trước mọi phép đo thật |
| V · 16–19 | Đối chứng dev, freeze, độc lập, end-to-end, rollback | Báo cáo để duyệt riêng |

Thứ tự bắt buộc là task 1–9, 12–15, checkpoint offline rồi 16. Task 10 và 11 là nhánh tùy chọn trong task 16 khi chi phí chưa đạt. Nếu mở nhánh, chạy lại checkpoint offline trước khi đo. Hoàn tất dev mới chuyển 17–19. Không cộng cơ học mức giảm của từng nhánh. Không thay reasoning, model, trần ghép 3.600 CJK hoặc calibration. Loại adaptive batching khỏi vòng này theo §6 của đặc tả.

**Phân quyền file.** `tools/hybrid_benchmark/v2133/` sở hữu manifest, clone, phép đo, driver và đánh giá. `src/dich_truyen_agent/orchestrator/` chỉ nhận dependency tùy chọn, không import từ `tools`. Dùng `BookOrchestrator(runner=..., hybrid_factory=...)` sẵn có. Mọi phần mở rộng phải có đường mặc định cũ khi không có dependency. Không chỉnh manifest, kết quả hay hành vi mặc định của suite v2120–v2131, hy30, adapter sinh tự động, package version hay sách cũ. Ví dụ code ở mỗi task ghi theo từng file, khi thêm vào file đã có, hợp nhất import và giữ API cũ.

### Chuẩn bị trong worktree triển khai

- [ ] Ghi nhận HEAD, thay đổi có sẵn và hooks. Tạo worktree triển khai riêng theo quy trình repo khi được phép bắt đầu. Giữ checkout A riêng ở đúng commit, không đặt artifact benchmark trong Git.

```powershell
$env:PYTHONUTF8=1
$env:UV_CACHE_DIR="$PWD\.uv-cache"
git status --short
git config core.hooksPath
git rev-parse f415b4d
git diff --name-only f415b4d e87dcbb -- src tests tools templates pyproject.toml uv.lock
uv lock --check --offline
```

Mong đợi `.githooks`, SHA bắt đầu bằng `f415b4d`, diff rỗng và lock hợp lệ. Nếu runtime đã đổi sau mốc này, ghi chênh lệch và chạy parity trước khi so sánh. Mọi lệnh ở dưới dùng hai biến PowerShell trên, kể cả phiên shell mới.

## I. Khóa đối chứng và chi phí

### Task 1 — Khóa hành vi A bằng fixture tạo từ mã cũ

**File**
- Tạo hoặc bổ sung `tools/hybrid_benchmark/v2133/golden.py`
- Tạo hoặc bổ sung `tools/hybrid_benchmark/v2133/__init__.py`
- Test `tests/test_v2133_golden.py`

- [ ] **1. Viết ca đỏ** trong file test trên.

```python
from tools.hybrid_benchmark.v2133.golden import fingerprint

def test_default_contract():
    from dich_truyen_agent.orchestrator.final_qa import batch_easy_chapters_for_qa
    rows = [{"chapter_id": i, "cjk": n} for i, n in [(24,1705),(27,1895),(28,1801)]]
    batches = batch_easy_chapters_for_qa(rows)
    assert [[x["chapter_id"] for x in b] for b in batches] == [[24,27],[28]]
    assert fingerprint({"text":"a","clock":3}) != fingerprint({"text":"b","clock":3})
```

- [ ] **2. Chạy** `uv run python -m pytest -q tests/test_v2133_golden.py`. Mong đợi FAIL tại import hoặc assertion mới, không chấp nhận lỗi môi trường.

- [ ] **3. Viết phần tối thiểu** trong `tools/hybrid_benchmark/v2133/golden.py`.

```python
import hashlib
import json

def fingerprint(payload):
    data = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()
```

- [ ] Tạo `__init__.py` chỉ với docstring `"""Isolated Reader-First experiments."""`. Dùng fixture tổng hợp của `tests/test_v2131_streaming_and_outlier_qa.py:559` và `tests/test_hybrid_orchestrator.py:47–257`. Gắn recorder tại fake runner, thu hash prompt, argv đã lọc, settings, thứ tự model, route, batch, retry, glossary, nội dung cuối, QA và ebook giải nén. Chỉ thay giá trị run ID, timestamp, root tạm, ZIP timestamp bằng giá trị cố định. Hash byte gốc trước mọi thay thế và so thêm bản đã chuẩn hóa.
- [ ] Chạy cùng fixture ở checkout A bằng test harness chỉ đọc source của checkout đó và ở HEAD tắt thử nghiệm. Lưu kết quả A bất biến dưới `.tmp-bench/v2133/parity/`. So từng trường, không sinh lại golden từ HEAD khi fail. Thử làm lệch một byte prompt, một ký tự bản dịch và thứ tự chương để chứng minh phép so bắt được cả ba.

- [ ] **4. Kiểm tra** `uv run python -m pytest -q tests/test_v2133_golden.py tests/test_v2131_streaming_and_outlier_qa.py tests/test_hybrid_orchestrator.py`. Mong đợi PASS toàn bộ, không skip ca mới.

- [ ] **5. Commit riêng khi xanh.**

```powershell
git add -- tests/test_v2133_golden.py tools/hybrid_benchmark/v2133/golden.py tools/hybrid_benchmark/v2133/__init__.py
git commit -m "v2133: golden freeze the Reader-First reference" -- tests/test_v2133_golden.py tools/hybrid_benchmark/v2133/golden.py tools/hybrid_benchmark/v2133/__init__.py
```

### Task 2 — Khóa cấu hình ứng viên và resume

**File**
- Tạo hoặc bổ sung `tools/hybrid_benchmark/v2133/policy.py`
- Test `tests/test_v2133_policy.py`

- [ ] **1. Viết ca đỏ** trong file test trên.

```python
import pytest
from tools.hybrid_benchmark.v2133.policy import Arm, bind

def test_resume_pinned(tmp_path):
    path = tmp_path / "experiment.sha256"
    a = Arm()
    bind(path, a, "scope-1", False)
    bind(path, a, "scope-1", True)
    with pytest.raises(ValueError):
        bind(path, Arm(qa_transport="warm", qa_max_turns=3), "scope-1", True)
    with pytest.raises(ValueError):
        Arm(qa_transport="warm", qa_max_turns=2)
```

- [ ] **2. Chạy** `uv run python -m pytest -q tests/test_v2133_policy.py`. Mong đợi FAIL tại import hoặc assertion mới, không chấp nhận lỗi môi trường.

- [ ] **3. Viết phần tối thiểu** trong `tools/hybrid_benchmark/v2133/policy.py`.

```python
from pydantic import BaseModel, ConfigDict, model_validator
from typing import Literal
from .golden import fingerprint

class Arm(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    schema_version: Literal[1] = 1
    strict_qa: Literal[True] = True
    staging_recovery: bool = False
    qa_transport: Literal["isolated","minimal","warm"] = "isolated"
    qa_max_turns: int = 1
    glossary_strategy: Literal["cloud","compact","selective"] = "cloud"
    pair_max_cjk: Literal[3600] = 3600

    @model_validator(mode="after")
    def bounded(self):
        allowed = (3,5) if self.qa_transport == "warm" else (1,)
        if self.qa_max_turns not in allowed:
            raise ValueError("invalid turn limit")
        return self

def bind(path, arm, scope, resume):
    value = fingerprint([arm.model_dump(), scope])
    if resume:
        if not path.is_file() or path.read_text(encoding="ascii") != value:
            raise ValueError("experiment mismatch")
    else:
        with path.open("x", encoding="ascii") as f:
            f.write(value)
    return value
```

- [ ] Đặt file digest dạng text tên `experiment.sha256` ở thư mục run riêng của benchmark. Trong caller, `scope` là digest của manifest gồm run, scope nguồn, epoch, revision, arm ID, SHA A/B đầy đủ, suite, policy, model, settings đã lọc, prompt, runtime, grader và seed. Khóa tổ hợp được chọn trong manifest trước khi gọi bind. Trước resume đối soát với manifest gốc, không cho phép tự khai digest mới.
- [ ] Phân biệt A không có manifest thử nghiệm với B mất file. Dùng thư mục cha đã đăng ký arm để nhận diện B. Chặn trường lạ, scope sai và digest thiếu trước khi tạo runner. Kiểm tra `auto`, pure agy, OOD, easy-v1 và checkpoint cũ vẫn không truyền Arm.

- [ ] **4. Kiểm tra** `uv run python -m pytest -q tests/test_v2133_policy.py`. Mong đợi PASS toàn bộ, không skip ca mới.

- [ ] **5. Commit riêng khi xanh.**

```powershell
git add -- tests/test_v2133_policy.py tools/hybrid_benchmark/v2133/policy.py
git commit -m "v2133: policy pin experiment identity without changing defaults" -- tests/test_v2133_policy.py tools/hybrid_benchmark/v2133/policy.py
```

### Task 3 — Giới hạn đọc và tạo clone vật lý

**File**
- Tạo hoặc bổ sung `tools/hybrid_benchmark/v2133/access.py`
- Test `tests/test_v2133_access.py`

- [ ] **1. Viết ca đỏ** trong file test trên.

```python
import pytest
from tools.hybrid_benchmark.v2133.access import allowed

def test_closed_even_when_manifest_claims_open():
    book = "gou-zai-chu-sheng-mo-men-dang-ren-cai"
    with pytest.raises(PermissionError):
        allowed(book, 1100, "raw", "eval", {"eval_open":True,"freeze_digest":"x"},
                {(book,1100,"raw")}, set())
```

- [ ] **2. Chạy** `uv run python -m pytest -q tests/test_v2133_access.py`. Mong đợi FAIL tại import hoặc assertion mới, không chấp nhận lỗi môi trường.

- [ ] **3. Viết phần tối thiểu** trong `tools/hybrid_benchmark/v2133/access.py`.

```python
from tools.hybrid_benchmark.v2120.manifest import (
    SEALED_CONTINUOUS_RANGE, authorize_read, excluded_chapters_for_book,
)
from pathlib import Path

def allowed(book, cid, kind, phase, locks, entries, exposed):
    name, lo, hi = SEALED_CONTINUOUS_RANGE
    if (book, cid, kind) not in entries or kind not in {"raw","translation","snapshot"}:
        raise PermissionError("outside manifest")
    if (book == name and lo <= cid <= hi) or cid in excluded_chapters_for_book(book):
        raise PermissionError("reserved")
    if phase in {"eval","cross"} and (book,cid) in exposed:
        raise PermissionError("exposed")
    if phase not in {"dev","eval","cross"} or not authorize_read(book,cid,kind,phase,locks):
        raise PermissionError("phase denied")

def physical(root: Path, path: Path):
    root = root.absolute()
    path = path.absolute()
    if ".." in path.parts or not path.is_relative_to(root):
        raise PermissionError("outside root")
    for p in (path, *path.parents):
        if (p.is_symlink() or p.is_junction() or
                getattr(p.stat(), "st_file_attributes", 0) & 0x400):
            raise PermissionError("link")
    if path.is_file() and path.stat().st_nlink != 1:
        raise PermissionError("hardlink")
    return path.resolve(strict=True)
```

- [ ] Kiểm `excluded_chapters_for_book` bao phủ holdout hiện hành. Áp dụng allowed cho từng ID, cả predecessor, snapshot và lookahead trước cả thao tác hash. Từ chối root vượt ngoài `.tmp-bench/v2133` cho đích. Áp dụng physical cho từng nguồn và cha đích đã tạo, cấm Windows reparse point khác bằng `getattr(p.stat(), "st_file_attributes", 0) & 0x400`. Dùng tạo mới độc quyền, đối chiếu lại hash nguồn và bản sao. Không đọc đệ quy cây sách.
- [ ] Lát cắt có tiền nhiệm dùng `v2120.workspace.prepare_slice` sau khi kiểm tra bổ sung. Long Tàng 1–60 đi qua init/crawl trên workspace trống với cùng catalog và HTTP fixture đã khóa của worker, không ép predecessor 0. Không sao chép state hoàn thành, approval, glossary cuối, checkpoint hoặc nội dung dịch vào đầu vào của A/B. Nếu không có fixture crawl tin cậy thì chạy crawl thật riêng từng nhánh và loại cặp khác scope/hash.

- [ ] **4. Kiểm tra** `uv run python -m pytest -q tests/test_v2133_access.py tests/test_hybrid_benchmark_workspace.py tests/test_hybrid_benchmark_manifest.py`. Mong đợi PASS toàn bộ, không skip ca mới.

- [ ] **5. Commit riêng khi xanh.**

```powershell
git add -- tests/test_v2133_access.py tools/hybrid_benchmark/v2133/access.py
git commit -m "v2133: access isolate clones and enforce sealed ranges" -- tests/test_v2133_access.py tools/hybrid_benchmark/v2133/access.py
```

### Task 4 — Đối soát usage theo lượt native

**File**
- Tạo hoặc bổ sung `tools/hybrid_benchmark/v2133/usage.py`
- Sửa `src/dich_truyen_agent/orchestrator/runners/agy_stream.py`
- Sửa `src/dich_truyen_agent/orchestrator/tracer.py`
- Test `tests/test_v2133_usage.py`

- [ ] **1. Viết ca đỏ** trong file test trên.

```python
import pytest
from tools.hybrid_benchmark.v2133.usage import reconcile

def test_thinking_not_counted_twice():
    u = dict(input_tokens=80, output_tokens=20, thinking_tokens=17,
             cache_read_tokens=30000,total_tokens=100)
    assert reconcile([("r",1,1,u)],100) == 100
    for rows in [[("r",1,1,None)], [("r",1,1,u)] * 2]:
        with pytest.raises(ValueError):
            reconcile(rows,100)
```

- [ ] **2. Chạy** `uv run python -m pytest -q tests/test_v2133_usage.py`. Mong đợi FAIL tại import hoặc assertion mới, không chấp nhận lỗi môi trường.

- [ ] **3. Viết phần tối thiểu** trong `tools/hybrid_benchmark/v2133/usage.py`.

```python
def reconcile(rows, expected):
    seen, total = set(), 0
    for run, sid, turn, usage in rows:
        key = run, sid, turn
        if key in seen or not isinstance(usage,dict):
            raise ValueError("usage_unknown")
        seen.add(key)
        for k in ("input_tokens","output_tokens","cache_read_tokens","total_tokens"):
            if type(usage.get(k)) is not int or usage[k] < 0:
                raise ValueError("usage_unknown")
        n = usage["input_tokens"] + usage["output_tokens"]
        if n != usage["total_tokens"]:
            raise ValueError("usage_unknown")
        total += n
    if total != expected:
        raise ValueError("usage_unknown")
    return total
```

- [ ] Tạo subclass `AgyRunner` ở `tools/hybrid_benchmark/v2133/usage.py` để giữ điều kiện `isinstance` của guard. Bọc `open_translation_session` bằng runner benchmark truyền `on_event`, nối callback đã có. Ghi reservation trước send, một result hoặc unknown sau send kể cả timeout. Hứng bước agent_response DONE duy nhất theo step_index trong turn. Đối chiếu raw cumulative với delta trả từ `agy_stream.py:209` trước khi clamp âm, gắn unknown khi lùi hoặc mất trường. Không thay số liệu tổng runner trả cho A.
- [ ] Chuyển metadata trong hàng đợi về main thread, ghi `turns.jsonl` với allowlist ở §3.2. Luồng ghi dưới lock của tracer. `ActivityTracer.record_invocation` vẫn chỉ cộng một lần. So cả lượt thất bại chưa có trong summary, nếu không khớp phải chặn báo cáo. Tách probe quota, grader, shadow, local khỏi tally sản xuất. Thử 3 turn, cache bước đầu bằng 0 nhưng tool step có cache, reset hợp lệ trên session mới, DONE trùng và mất result.
- [ ] Bổ sung recorder lý do qua factory ở task 8 tại điểm quyết định trong `_easy_ranges`, verify, monitor và retry. Không suy từ số local repair. Trước task 8 thống kê thiếu nguyên nhân ghi unknown.

- [ ] **4. Kiểm tra** `uv run python -m pytest -q tests/test_v2133_usage.py tests/test_orchestrator_agy_stream.py tests/test_orchestrator_tracer.py`. Mong đợi PASS toàn bộ, không skip ca mới.

- [ ] **5. Commit riêng khi xanh.**

```powershell
git add -- tests/test_v2133_usage.py tools/hybrid_benchmark/v2133/usage.py src/dich_truyen_agent/orchestrator/runners/agy_stream.py src/dich_truyen_agent/orchestrator/tracer.py
git commit -m "v2133: usage reconcile native turns and preserve unknowns" -- tests/test_v2133_usage.py tools/hybrid_benchmark/v2133/usage.py src/dich_truyen_agent/orchestrator/runners/agy_stream.py src/dich_truyen_agent/orchestrator/tracer.py
```

## II. Kiểm định B0 và phục hồi staging

### Task 5 — Dùng cùng bộ kiểm tra ở cả ba lượt QA

**File**
- Tạo `src/dich_truyen_agent/orchestrator/reader_checks.py`
- Sửa `src/dich_truyen_agent/orchestrator/final_qa.py`
- Sửa `src/dich_truyen_agent/orchestrator/graph.py`
- Test `tests/test_v2133_coverage.py`

- [ ] **1. Viết ca đỏ** trong file test trên.

```python
import pytest
from dich_truyen_agent.orchestrator.reader_checks import parse, valid

def test_retry_and_rescue_cannot_fake_coverage():
    with pytest.raises(ValueError):
        parse('{"chapters":{},"chapters":{}}')
    x = {"checked_last_region":"r2","patches":[],"defects":[]}
    assert valid(x, "r2", 3, {"s1"})
    assert not valid(x, "r3", 3, {"s1"})
    assert not valid({"checked_last_region":"r2"}, "r2", 3, {"s1"})
```

- [ ] **2. Chạy** `uv run python -m pytest -q tests/test_v2133_coverage.py`. Mong đợi FAIL tại import hoặc assertion mới, không chấp nhận lỗi môi trường.

- [ ] **3. Viết phần tối thiểu** trong `src/dich_truyen_agent/orchestrator/reader_checks.py`.

```python
import json

def parse(raw):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate key")
        return obj
    data = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(data,dict) or not isinstance(data.get("chapters"),dict):
        raise ValueError("bad envelope")
    return data

def valid(entry, last, line_count, source_ids):
    from .final_qa import SEVERE_DEFECT_CODES
    if not isinstance(entry,dict) or not last or entry.get("checked_last_region") != last:
        return False
    if not all(isinstance(entry.get(k),list) for k in ("defects","patches")):
        return False
    for d in entry["defects"]:
        if not isinstance(d,dict) or d.get("code") not in SEVERE_DEFECT_CODES:
            return False
        line, ids = d.get("line"), d.get("source_ids")
        if type(line) is not int or not 1 <= line <= line_count:
            return False
        if not isinstance(ids,list) or not ids or not all(
            isinstance(i,str) and i in source_ids for i in ids
        ):
            return False
    return True
```

- [ ] Trong `make_agy_qa_batch_callable` chỉ với B, gọi parse trên raw response **trước** bộ trích JSON dễ dãi. Lỗi decode hoặc sai envelope trả body rỗng có usage và mã nguyên nhân. Hủy toàn bộ body nếu có khóa ngoài ID dự kiến. Tính source_ids bằng union `source_ids` từ `align` của chính cặp raw/vi trong prompt. Với Pass-2 tính lại vùng cuối trên bản sau salvage, không dùng last_r cũ.
- [ ] Ở `audit_easy_batch_in_memory` dùng valid trước khi thêm kết quả Pass-1, retry và Pass-2. Chương thiếu chỉ retry đơn một lần, retry cũng hỏng thì chưa đạt. Tách patch trùng số dòng thành dropped, giữ salvage từng dòng của `validate_bilingual_patch_with_meta`. Khi còn missing bracket, dropped, patch từ chối hay defect chưa có dòng sửa hợp lệ, chặn stamp. Không ghi patch Pass-1 dở dang khi rescue hỏng. Không dùng số dòng đã vá chứng minh đúng nghĩa.
- [ ] Thêm ca dùng fake_agy của `tests/test_v2131_streaming_and_outlier_qa.py:203` trả cùng vùng sai cả hai lượt, xác nhận `audited_cids == []`, không patch và không có lượt ba. Thử response bị cắt ở 16.384 ký tự, dòng bool, ID chương khác và đảo số trong ngoặc. Nếu số liệu payload sai mà chỉ kiểm đếm cặp không bắt được, chặn ở gate chấm nội dung.

- [ ] **4. Kiểm tra** `uv run python -m pytest -q tests/test_v2133_coverage.py tests/test_final_qa.py tests/test_v2131_streaming_and_outlier_qa.py`. Mong đợi PASS toàn bộ, không skip ca mới.

- [ ] **5. Commit riêng khi xanh.**

```powershell
git add -- tests/test_v2133_coverage.py src/dich_truyen_agent/orchestrator/reader_checks.py src/dich_truyen_agent/orchestrator/final_qa.py src/dich_truyen_agent/orchestrator/graph.py
git commit -m "v2133: coverage validate retry and rescue before accepting patches" -- tests/test_v2133_coverage.py src/dich_truyen_agent/orchestrator/reader_checks.py src/dich_truyen_agent/orchestrator/final_qa.py src/dich_truyen_agent/orchestrator/graph.py
```

### Task 6 — Chặn kết quả thiếu và bảo toàn single-writer

**File**
- Sửa `src/dich_truyen_agent/orchestrator/reader_checks.py`
- Sửa `src/dich_truyen_agent/orchestrator/streaming_qa.py`
- Sửa `src/dich_truyen_agent/orchestrator/final_qa.py`
- Sửa `src/dich_truyen_agent/orchestrator/graph.py`
- Test `tests/test_v2133_writer.py`

- [ ] **1. Viết ca đỏ** trong file test trên.

```python
from dich_truyen_agent.orchestrator.reader_checks import unresolved

def test_missing_stamp_blocks_export():
    assert unresolved({4:"a",5:"b"}, {4:"a",5:"old"}) == {5}
    assert unresolved({4:"a"}, {}) == {4}
    assert not unresolved({4:"a"}, {4:"a"})
```

- [ ] **2. Chạy** `uv run python -m pytest -q tests/test_v2133_writer.py`. Mong đợi FAIL tại import hoặc assertion mới, không chấp nhận lỗi môi trường.

- [ ] **3. Viết phần tối thiểu** trong `src/dich_truyen_agent/orchestrator/reader_checks.py`.

```python
def unresolved(expected, audited):
    return {cid for cid, digest in expected.items()
            if not digest or audited.get(cid) != digest}
```

- [ ] Luồn dấu hiệu B từ runner benchmark tường minh, `getattr(runner, "reader_experiment", None)` chỉ nhận object thật được factory kiểm ở task 2. Không dùng giá trị mock truthy. Truyền cùng callable strict vào cả hai điểm graph.py:1666 và 2779. Kiểm độc lập trong mỗi worker bằng metadata trên callable, không dùng global hoặc biến môi trường.
- [ ] Tách `audited_cids` khỏi "đã gọi QA". Chỉ append ID đã qua kiểm tra cuối. Ghi ngân sách retry/rescue theo scope, epoch, cid, revision và hash bản nháp trong journal trước submit. Nếu crash sau reservation chưa biết kết quả, dừng để đối soát. Không reset ngân sách ở QA cuối. Giữ pause quota và commit batch hợp lệ đã xong như cũ, không để callback muộn ghi đè epoch mới.
- [ ] Trong `commit_ready_batches` kiểm hash ngay trước revision, gọi `begin_revision`, `commit_revision`, stamp hash sau commit. Thử restart ở từng ranh giới bằng `recover_revision` của `src/dich_truyen_agent/qa_transaction.py`. Sau khi ghi provenance, đọc lại toàn bộ mục tiêu local prose chưa loại note theo chính bộ lọc graph. Kiểm ngay trước gate QA kể cả khi `easy_cids` rỗng. Đầu vào expected lấy từ route và file đang tồn tại, không lấy từ danh sách đã stamp. Nếu chương dự kiến thiếu file hoặc provenance, để digest rỗng.

```python
def coverage_stop(expected, audited):
    if unresolved(expected, audited):
        return {"status":"blocked", "phase":"qa", "error_code":"reader_coverage_missing"}
    return None
```

- [ ] Tái hiện hai worker đảo thứ tự, hash thay đổi sau enqueue, dừng quota với batch chờ, crash giữa commit và stamp, drain hai lần. Khẳng định mỗi revision chỉ áp một lần và không export khi thiếu ID.

- [ ] **4. Kiểm tra** `uv run python -m pytest -q tests/test_v2133_writer.py tests/test_qa_transaction.py tests/test_v2131_streaming_and_outlier_qa.py`. Mong đợi PASS toàn bộ, không skip ca mới.

- [ ] **5. Commit riêng khi xanh.**

```powershell
git add -- tests/test_v2133_writer.py src/dich_truyen_agent/orchestrator/reader_checks.py src/dich_truyen_agent/orchestrator/streaming_qa.py src/dich_truyen_agent/orchestrator/final_qa.py src/dich_truyen_agent/orchestrator/graph.py
git commit -m "v2133: writer block incomplete QA at the final gate" -- tests/test_v2133_writer.py src/dich_truyen_agent/orchestrator/reader_checks.py src/dich_truyen_agent/orchestrator/streaming_qa.py src/dich_truyen_agent/orchestrator/final_qa.py src/dich_truyen_agent/orchestrator/graph.py
```

### Task 7 — Nhận diện sai zero-padding trong đúng attempt

**File**
- Tạo hoặc bổ sung `tools/hybrid_benchmark/v2133/stage.py`
- Test `tests/test_v2133_padding.py`

- [ ] **1. Viết ca đỏ** trong file test trên.

```python
import pytest
from tools.hybrid_benchmark.v2133.stage import match

@pytest.mark.parametrize("digits,ok",[("026",True),("26",True),("0026",False),
    ("00026",False),("025",False),("２６",False),("../26",False)])
def test_filename(digits,ok):
    assert match(f"chuong-{digits}-attempt-02-staged.txt",26,2,"staged.txt") is ok
```

- [ ] **2. Chạy** `uv run python -m pytest -q tests/test_v2133_padding.py`. Mong đợi FAIL tại import hoặc assertion mới, không chấp nhận lỗi môi trường.

- [ ] **3. Viết phần tối thiểu** trong `tools/hybrid_benchmark/v2133/stage.py`.

```python
import re

def match(name, cid, attempt, suffix):
    if suffix not in {"staged.txt","proposals.yaml"} or cid < 1 or attempt < 1:
        return False
    m = re.fullmatch(r"chuong-([0-9]+)-attempt-([0-9]{2})-" + re.escape(suffix),name)
    return bool(m and len(m[1]) < len(f"{cid:04d}") and int(m[1]) == cid
                and m[2] == f"{attempt:02d}")
```

- [ ] Gọi `get_staging_paths` để lấy đích. Chụp set basename và file ID trước lượt gọi. Dùng callback `step_update` từ đúng session/turn, trạng thái DONE và tool_name write_file, đọc duy nhất `tool_info.parameters.Path`. Đường tương đối resolve theo cwd worker. Chỉ xét tên mới tồn tại trực tiếp trong cha chuẩn. Xác nhận SUCCESS, không timeout/quota/cancel, khóa workspace còn hiệu lực. Từ chối mơ hồ, link, file cũ, ADS, file đã thay ID/hash và xung đột TXT/YAML trước copy.
- [ ] Kiểm thử đối kháng với TXT chuẩn và YAML sai tên, thiếu YAML đã khai ghi, nhiều TXT, cùng tên trong run khác, đích đã có và session không phát sự kiện. Thiếu chứng cứ thì trả lại flow cũ trước khi thay đổi đĩa.

- [ ] **4. Kiểm tra** `uv run python -m pytest -q tests/test_v2133_padding.py`. Mong đợi PASS toàn bộ, không skip ca mới.

- [ ] **5. Commit riêng khi xanh.**

```powershell
git add -- tests/test_v2133_padding.py tools/hybrid_benchmark/v2133/stage.py
git commit -m "v2133: padding restrict recovery to an observed filename mismatch" -- tests/test_v2133_padding.py tools/hybrid_benchmark/v2133/stage.py
```

### Task 8 — Phục hồi có journal và đánh giá shadow

**File**
- Tạo hoặc bổ sung `tools/hybrid_benchmark/v2133/stage.py`
- Sửa `src/dich_truyen_agent/orchestrator/hybrid.py`
- Test `tests/test_v2133_staging.py`

- [ ] **1. Viết ca đỏ** trong file test trên.

```python
import pytest
from hashlib import sha256
from tools.hybrid_benchmark.v2133.stage import create_verified

def test_recover_never_overwrites(tmp_path):
    dest = tmp_path / "out"
    blob = b"valid"
    h = sha256(blob).hexdigest()
    create_verified(dest, blob, h)
    with pytest.raises(FileExistsError):
        create_verified(dest, blob, h)
    assert dest.read_bytes() == blob
```

- [ ] **2. Chạy** `uv run python -m pytest -q tests/test_v2133_staging.py`. Mong đợi FAIL tại import hoặc assertion mới, không chấp nhận lỗi môi trường.

- [ ] **3. Viết phần tối thiểu** trong `tools/hybrid_benchmark/v2133/stage.py`.

```python
import os
from hashlib import sha256

def create_verified(dest, blob, digest):
    if sha256(blob).hexdigest() != digest:
        raise ValueError("source changed")
    with dest.open("xb") as out:
        out.write(blob)
        out.flush()
        os.fsync(out.fileno())
    if sha256(dest.read_bytes()).hexdigest() != digest:
        raise ValueError("incomplete staging")
```

- [ ] Dùng hook do `hybrid_factory` truyền ở `_translate_full_chapter_via_agy` ngay trước khi mở session và sau close trước `if turn_ok and staged_txt.is_file()`. Mặc định hook là None. Với B, ghi nguyên nhân gốc tại `_easy_ranges`, local verify, monitor 20/40 và ladder. Lượt thành công mới được phục hồi, không đụng vào `_reserve_attempt`. Shadow ban đầu chỉ ghi metadata, không điền file đích.
- [ ] Sau khi đối sánh task 7, lưu journal create-only tại run riêng với run, cid, attempt, file ID, SHA, nguồn và đích tương đối, trạng thái intent. Kiểm lại cả cặp, tạo từng file, sync rồi ghi receipt complete. Dừng khi thiếu receipt và trạng thái không thể đối soát. Resume kiểm journal **trước** dọn staging hay reserve lượt mới. Chỉ công nhận file đích khớp receipt. Giữ nguyên nguồn sai tên. Thử crash giữa hai file, không gọi lại khi có thể hoàn tất an toàn.
- [ ] Kiểm fixture native SUCCESS nhưng thiếu file rồi verify fail, fallback vẫn đúng model và giới hạn. Clone riêng cho ca 26, đối chiếu eligibility trên metadata. Nếu không còn chứng cứ file mới từ trước attempt, dùng bản lưu để chấm nghiên cứu riêng và tái tạo lỗi trên clone. Không dùng đường hồi phục nới lỏng. Chỉ đưa recovery vào ứng viên sau so mù chương, proposal và ảnh hưởng chương sau.

- [ ] **4. Kiểm tra** `uv run python -m pytest -q tests/test_v2133_staging.py tests/test_hybrid_orchestrator.py`. Mong đợi PASS toàn bộ, không skip ca mới.

- [ ] **5. Commit riêng khi xanh.**

```powershell
git add -- tests/test_v2133_staging.py tools/hybrid_benchmark/v2133/stage.py src/dich_truyen_agent/orchestrator/hybrid.py
git commit -m "v2133: staging recover verified writes without bypassing promotion" -- tests/test_v2133_staging.py tools/hybrid_benchmark/v2133/stage.py src/dich_truyen_agent/orchestrator/hybrid.py
```

## III. Nhánh tối ưu độc lập

### Task 9 — B1 kiểm prefix với phiên độc lập

**File**
- Tạo hoặc bổ sung `tools/hybrid_benchmark/v2133/transport.py`
- Sửa `src/dich_truyen_agent/orchestrator/graph.py`
- Test `tests/test_v2133_transport.py`

- [ ] **1. Viết ca đỏ** trong file test trên.

```python
from tools.hybrid_benchmark.v2133.transport import eligible

def test_b1_requires_evidence():
    assert not eligible(False, True, True, 0)
    assert not eligible(True, True, True, 1)
    assert eligible(True, True, True, 0)
```

- [ ] **2. Chạy** `uv run python -m pytest -q tests/test_v2133_transport.py`. Mong đợi FAIL tại import hoặc assertion mới, không chấp nhận lỗi môi trường.

- [ ] **3. Viết phần tối thiểu** trong `tools/hybrid_benchmark/v2133/transport.py`.

```python
def eligible(supported, permissions_unchanged, same_prompt, unexpected_tools):
    return supported and permissions_unchanged and same_prompt and unexpected_tools == 0
```

- [ ] Dùng lại subclass `AgyRunner` của task 4 để giữ `isinstance` và UltraQuotaGuard tự động. Xác thực bind trước constructor. So argv, settings, init.tools, hash prompt, token bước đầu và số tool thật. Không suy kích thước prefix từ số tool. Dùng `agy --help` ở thời điểm thi công để xác định khả năng native, không tự tạo cờ CLI. Không hỗ trợ thì ghi unsupported, tiếp tục B0.
- [ ] Thay đúng một tham số được hỗ trợ trong factory QA. Giữ callback quota trước mỗi send, tool deny và `useG1Credits=false`. Chạy lại test với quyền bị nới, prompt lệch byte và trường hợp gọi tool ngoài hợp đồng. Đo riêng từng phase. Không giảm tool dịch ghi staging.

- [ ] **4. Kiểm tra** `uv run python -m pytest -q tests/test_v2133_transport.py tests/test_orchestrator_agy_stream.py`. Mong đợi PASS toàn bộ, không skip ca mới.

- [ ] **5. Commit riêng khi xanh.**

```powershell
git add -- tests/test_v2133_transport.py tools/hybrid_benchmark/v2133/transport.py src/dich_truyen_agent/orchestrator/graph.py
git commit -m "v2133: transport qualify isolated native settings" -- tests/test_v2133_transport.py tools/hybrid_benchmark/v2133/transport.py src/dich_truyen_agent/orchestrator/graph.py
```

### Task 10 — B2 chỉ thử khi B1 chưa đủ

**File**
- Tạo hoặc bổ sung `tools/hybrid_benchmark/v2133/transport.py`
- Sửa `src/dich_truyen_agent/orchestrator/streaming_qa.py`
- Sửa `src/dich_truyen_agent/orchestrator/graph.py`
- Test `tests/test_v2133_rotation.py`

- [ ] **1. Viết ca đỏ** trong file test trên.

```python
from tools.hybrid_benchmark.v2133.transport import reuse

def test_rotate():
    assert reuse(2,3,50000,11000,128000,True)
    assert not reuse(3,3,50000,11000,128000,True)
    assert not reuse(1,3,100000,11000,128000,True)
    assert not reuse(1,5,0,10000,128000,True)
    assert not reuse(1,5,30000,10000,128000,False)
```

- [ ] **2. Chạy** `uv run python -m pytest -q tests/test_v2133_rotation.py`. Mong đợi FAIL tại import hoặc assertion mới, không chấp nhận lỗi môi trường.

- [ ] **3. Viết phần tối thiểu** trong `tools/hybrid_benchmark/v2133/transport.py`.

```python
def reuse(turns, cap, context, incoming, runtime_limit, same_key, reserve=16384):
    return bool(same_key and cap in (3,5) and 0 < turns < cap
                and all(type(x) is int and x > 0 for x in (context,incoming,runtime_limit))
                and context + incoming + max(reserve,16384) <= min(120000,runtime_limit))
```

- [ ] B2 tạo hai executor mỗi cái một thread, gửi batch vào `(batch_id - 1) % 2` để thứ tự ổn định. Giữ worker không ghi đĩa. Khóa phiên theo run, scope, epoch, book, role, model, style, policy, revision, glossary cửa sổ và generation tăng khi note/monitor/đổi route. Không dùng lại session nếu không biết trần hoặc context. Chỉ áp dụng Pass-1 streaming. Retry, rescue và QA cuối chạy phiên mới.
- [ ] Dùng try/finally đóng session trên thread sở hữu trước shutdown. Đóng ngay khi timeout, quota, JSON lỗi, ID cũ, tool lạ, cancel hoặc đổi khóa. Không giữ phiên qua resume. Giả lập hai chương cùng line ID và vùng cuối, tên/vai/số trái ngược. Một ca nhiễm đã xác nhận loại nhánh. Đo riêng turn 1, 2–3, 4–5 và lịch sử cache-read.

- [ ] **4. Kiểm tra** `uv run python -m pytest -q tests/test_v2133_rotation.py tests/test_v2131_streaming_and_outlier_qa.py`. Mong đợi PASS toàn bộ, không skip ca mới.

- [ ] **5. Commit riêng khi xanh.**

```powershell
git add -- tests/test_v2133_rotation.py tools/hybrid_benchmark/v2133/transport.py src/dich_truyen_agent/orchestrator/streaming_qa.py src/dich_truyen_agent/orchestrator/graph.py
git commit -m "v2133: rotation bound warm sessions by worker and context" -- tests/test_v2133_rotation.py tools/hybrid_benchmark/v2133/transport.py src/dich_truyen_agent/orchestrator/streaming_qa.py src/dich_truyen_agent/orchestrator/graph.py
```

### Task 11 — G1 rút gọn, G2 phân luồng glossary có kiểm soát

**File**
- Tạo hoặc bổ sung `tools/hybrid_benchmark/v2133/terms.py`
- Sửa `src/dich_truyen_agent/orchestrator/hybrid.py`
- Test `tests/test_v2133_terms.py`

- [ ] **1. Viết ca đỏ** trong file test trên.

```python
import pytest
from tools.hybrid_benchmark.v2133.terms import partition, local_action

def test_no_lost_candidates():
    partition({"0","1"},["0"],["1"])
    for a,r in [(["0"],[]),(["0"],["0","1"]),(["0","0"],["1"])]:
        with pytest.raises(ValueError):
            partition({"0","1"},a,r)
    assert local_action("x", "X", {"x":"X"}, set(), True) == "cloud"
```

- [ ] **2. Chạy** `uv run python -m pytest -q tests/test_v2133_terms.py`. Mong đợi FAIL tại import hoặc assertion mới, không chấp nhận lỗi môi trường.

- [ ] **3. Viết phần tối thiểu** trong `tools/hybrid_benchmark/v2133/terms.py`.

```python
def partition(expected, accepted, rejected):
    ids = [*accepted, *rejected]
    if len(ids) != len(expected) or set(ids) != expected:
        raise ValueError("incomplete or duplicate glossary")

def local_action(term, proposed, known, ordinary, risky):
    if risky or term in known and term in ordinary:
        return "cloud"
    if term in ordinary and proposed is None:
        return "reject"
    if term in known and known[term] and known[term] == proposed:
        return "propose"
    return "cloud"

def compact(batch):
    return [[str(i),c.term,c.frequency,c.matched_suffix,list(dict.fromkeys(c.snippets))]
            for i,c in enumerate(batch)]
```

- [ ] G1 chỉ đổi phần payload và schema ánh xạ ID ở `_maybe_mine_easy_cloud_window`. Kiểm trùng key trước parse, round-trip đủ ID trong digest cửa sổ. Không bỏ tone, glossary hiện hành hay snippet khác nghĩa. Chỉ ghi sau validate toàn bộ. Chạy fixture 150 term và cửa sổ cuối ngắn.
- [ ] G2 áp dụng local_action ở chế độ shadow trước. Rủi ro mặc định true khi thiếu đặc trưng, tên riêng, đa âm, nhiều cách đọc, alias, đại từ, tông môn, công pháp và thực thể mới. Allowlist ordinary và known trống cho đến khi được duyệt và khóa trên dev. Rà mù các ca reject sai. Không dùng confidence model để tự nhận tên mới.
- [ ] Kiểm `sanitize_archaic_pronoun_fields`, canonical, category và glossary merge trước ghi. Lưu journal hash trước/sau và delta riêng. Một writer ghi glossary, rejected, clear cache, rồi mới đánh dấu mined. Thử gián đoạn ở từng bước, không cho retry cloud sau khi đã ghi một phần. Nếu lỗi trước ghi dùng G0 có giới hạn, khi quota/offline theo fallback local của A. Đo cả thời gian GPU và sai lệch ở chương sau.

- [ ] **4. Kiểm tra** `uv run python -m pytest -q tests/test_v2133_terms.py tests/test_hybrid_orchestrator.py`. Mong đợi PASS toàn bộ, không skip ca mới.

- [ ] **5. Commit riêng khi xanh.**

```powershell
git add -- tests/test_v2133_terms.py tools/hybrid_benchmark/v2133/terms.py src/dich_truyen_agent/orchestrator/hybrid.py
git commit -m "v2133: terms compact glossary without losing candidates" -- tests/test_v2133_terms.py tools/hybrid_benchmark/v2133/terms.py src/dich_truyen_agent/orchestrator/hybrid.py
```

## IV. Đánh giá độc lập trước live

### Task 12 — Khóa đầu vào replay và bằng chứng chấm mù

**File**
- Tạo hoặc bổ sung `tools/hybrid_benchmark/v2133/replay.py`
- Sửa `tools/hybrid_benchmark/v2120/live_runner.py`
- Test `tests/test_v2133_replay.py`

- [ ] **1. Viết ca đỏ** trong file test trên.

```python
import pytest
from tools.hybrid_benchmark.v2133.replay import replay_key, REQUIRED

def test_no_future_glossary():
    row = dict.fromkeys(REQUIRED,"digest")
    key = replay_key(row)
    assert key != replay_key(dict(row,glossary="other"))
    del row["glossary"]
    with pytest.raises(ValueError):
        replay_key(row)
```

- [ ] **2. Chạy** `uv run python -m pytest -q tests/test_v2133_replay.py`. Mong đợi FAIL tại import hoặc assertion mới, không chấp nhận lỗi môi trường.

- [ ] **3. Viết phần tối thiểu** trong `tools/hybrid_benchmark/v2133/replay.py`.

```python
from .golden import fingerprint

REQUIRED = ("scope","raw","draft","glossary","aliases","revision","style",
            "tone","note","regions","order","batch","window","source_id")

def replay_key(row):
    if any(k not in row or row[k] is None for k in REQUIRED):
        raise ValueError("screening only")
    return fingerprint({k:row[k] for k in REQUIRED})
```

- [ ] Thu digest tại enqueue và submit, trước khi worker xử lý. Dữ liệu raw/draft/alias lưu riêng tư trong clone được cấp quyền, chỉ khóa bằng hash trong báo cáo. Nếu snapshot lịch sử không chứa glossary tại thời điểm dịch, chỉ sàng lọc hoặc tạo lại bằng run đã instrument. Không điền glossary cuối. Chạy `audit_easy_batch_in_memory` trên đúng batch gốc và ghi output riêng, không sửa provenance gốc.
- [ ] Bổ sung tham số keyword-only `evidence_sink: Callable[..., None] | None = None` cho `_grade_single_blind` để giữ vector, reviewer và kết quả phân xử cùng bản đã tính từ `rate`. Không đổi rubric, mặc định hoặc output cũ. Khóa lịch vị trí cân bằng trước. Vì grader shuffle danh sách hash đã sort, với mỗi cặp khác hash hãy mô phỏng đúng `random.Random(seed).shuffle` trên hai hash, chọn seed nhỏ nhất từ `20270101 + cid` cho đúng vị trí đã khóa, ghi mapping riêng trước khi gọi reviewer. Hai output cùng hash chấm một lần. Gọi qua native có quota guard và tally riêng.

```python
# Trong vòng lặp sau khi đã xác định resolved và trước khi bung hash_to_names
if evidence_sink is not None:
    evidence_sink(h, r1.get(ok_id), r2.get(ok_id),
                  (judge_cache or {}).get(ok_id) if resolved.get("adjudicated") else None,
                  dict(resolved))
```

- [ ] Thử đồng điểm, lệch ≥1, lệch số lỗi, mất judge, note, hash giống nhau, ID đảo và lỗi mới bị bù bởi lỗi khác. Thiếu kết quả không được bỏ chương khỏi mẫu.

- [ ] **4. Kiểm tra** `uv run python -m pytest -q tests/test_v2133_replay.py tests/test_hybrid_benchmark_grading.py`. Mong đợi PASS toàn bộ, không skip ca mới.

- [ ] **5. Commit riêng khi xanh.**

```powershell
git add -- tests/test_v2133_replay.py tools/hybrid_benchmark/v2133/replay.py tools/hybrid_benchmark/v2120/live_runner.py
git commit -m "v2133: replay preserve paired QA inputs and blind evidence" -- tests/test_v2133_replay.py tools/hybrid_benchmark/v2133/replay.py tools/hybrid_benchmark/v2120/live_runner.py
```

### Task 13 — Cận dưới một phía theo đoạn truyện

**File**
- Tạo hoặc bổ sung `tools/hybrid_benchmark/v2133/paired.py`
- Test `tests/test_v2133_paired.py`

- [ ] **1. Viết ca đỏ** trong file test trên.

```python
import pytest
from decimal import Decimal
from tools.hybrid_benchmark.v2133.paired import interval

def test_blocks_are_the_sampling_unit():
    blocks = {b:[[0,0,0] for _ in range(5)] for b in ("a","b")}
    assert interval(blocks) == (Decimal(0), Decimal(0))
    with pytest.raises(ValueError):
        interval({"a":blocks["a"]})
```

- [ ] **2. Chạy** `uv run python -m pytest -q tests/test_v2133_paired.py`. Mong đợi FAIL tại import hoặc assertion mới, không chấp nhận lỗi môi trường.

- [ ] **3. Viết phần tối thiểu** trong `tools/hybrid_benchmark/v2133/paired.py`.

```python
from decimal import Decimal
from random import Random

def interval(by_book):
    groups = [by_book[b] for b in sorted(by_book)]
    if len(groups) < 2 or any(len(g)<4 for g in groups) or sum(map(len,groups))<10:
        raise ValueError("insufficient independent blocks")
    if any(len(block)!=3 for g in groups for block in g):
        raise ValueError("incomplete block")
    strata = [[sum(Decimal(str(v)) for v in block) for block in g] for g in groups]
    if not all(v.is_finite() for g in strata for v in g):
        raise ValueError("invalid delta")
    rng = Random(20270101)
    n = 3 * sum(map(len,strata))
    samples = sorted(sum(sum(rng.choices(g,k=len(g))) for g in strata) / n
                     for _ in range(10000))
    return sum(map(sum,strata)) / n, samples[499]
```

- [ ] Ghép theo freeze, book, segment, cid, source hash, replicate và arm. Đối chiếu tập khóa với manifest, từ chối mất/nhân đôi, đoạn chồng lấn, thiếu cặp hoặc khác nguồn. Dùng B trừ A trên điểm gốc Decimal từ chuỗi. Không gộp note hoặc lặp model thành chương mới. Kiểm thêm vector lệch cố định −0,10, lệch một đoạn, đảo thứ tự và NaN. Không tái dùng hy30.intervals vì hàm đó khóa 9 block và cận hai phía.
- [ ] In riêng W/T/L với biên ±0,05, min, độ mượt và ngữ nghĩa, từng truyện, regular/outlier, vị trí phiên và route. Lập hàng đợi rà mù cho mọi nghi vấn, chương giảm ≥0,50, nhóm dưới 5 và ít nhất 10% phần còn lại trong mỗi nhóm.

- [ ] **4. Kiểm tra** `uv run python -m pytest -q tests/test_v2133_paired.py`. Mong đợi PASS toàn bộ, không skip ca mới.

- [ ] **5. Commit riêng khi xanh.**

```powershell
git add -- tests/test_v2133_paired.py tools/hybrid_benchmark/v2133/paired.py
git commit -m "v2133: paired stratify paired bootstrap by book" -- tests/test_v2133_paired.py tools/hybrid_benchmark/v2133/paired.py
```

### Task 14 — Tách quyết định chất lượng, chi phí và phê duyệt

**File**
- Tạo hoặc bổ sung `tools/hybrid_benchmark/v2133/decision.py`
- Test `tests/test_v2133_decision.py`

- [ ] **1. Viết ca đỏ** trong file test trên.

```python
from tools.hybrid_benchmark.v2133.decision import decide

def test_cost_cannot_override_quality():
    pairs = [(2000000,1400000,3200)] * 3
    assert decide(True,True,True,pairs) == "REGRESSION"
    assert decide(False,False,True,pairs) == "INCONCLUSIVE"
    assert decide(False,True,True,pairs[:2]) == "INCONCLUSIVE"
    assert decide(False,True,True,pairs) == "READY_FOR_REVIEW"
    assert decide(False,True,True,[(1450000,1400000,3200)]*3) == "QUALITY_ONLY"
```

- [ ] **2. Chạy** `uv run python -m pytest -q tests/test_v2133_decision.py`. Mong đợi FAIL tại import hoặc assertion mới, không chấp nhận lỗi môi trường.

- [ ] **3. Viết phần tối thiểu** trong `tools/hybrid_benchmark/v2133/decision.py`.

```python
from statistics import median
from fractions import Fraction
from decimal import Decimal
from math import isfinite

def decide(regression, complete, quality, pairs):
    if regression:
        return "REGRESSION"
    if not complete or not quality or len(pairs)!=3:
        return "INCONCLUSIVE"
    if any(type(a) is not int or type(b) is not int or min(a,b)<=0 or
           not isfinite(s) or s<=0 for a,b,s in pairs):
        return "INCONCLUSIVE"
    gains = [Fraction(a-b,a) for a,b,_ in pairs]
    cost = (median(b for _,b,_ in pairs)<=1450000 and
            median(s for _,_,s in pairs)<=3300 and
            sum(x>0 for x in gains)>=2 and median(gains)>=Fraction(15,100))
    return "READY_FOR_REVIEW" if cost else "QUALITY_ONLY"

def meets_scores(scores15, independent, e2e, strata):
    # B, A lưu đã chấm lại, A cùng đợt. Đầu vào đã kiểm đủ mẫu.
    b, archived, current = (Decimal(str(x)) for x in scores15)
    delta, lower = independent
    floor = Decimal("-0.10")
    return (b >= Decimal("8.70") and min(b-archived,b-current) >= floor
            and delta >= 0 and lower >= floor and Decimal(str(e2e)) >= floor
            and bool(strata) and all(Decimal(str(x)) >= floor for x in strata))
```

- [ ] Chỉ gọi decide từ bộ tổng hợp evidence, không đọc cờ pass do CLI hoặc người chạy khai. pairs là 3 replicate duy nhất đã xác minh, mỗi hàng gồm T_A, T_B và giây end-to-end B. Từ chối duplicate replicate trước khi chuyển sang tuple. Dùng tổng cả retry. Tách thời gian quota và trường hợp outage trong báo cáo.
- [ ] Gọi `meets_scores` với strata gồm mọi nhóm có dữ liệu và từng trục ngữ nghĩa, độ mượt. Trước khi gọi `decide`, kết hợp kết quả điểm với điều kiện note, ngoặc, warning, export, coverage, consistency và kết luận thủ công. Bắt buộc đồng thời các hàng §7.3. Hồi quy xác nhận gồm lỗi nghiêm trọng mới, sai ngoặc, leak, hash, bypass, hoặc điểm nhóm giảm vượt biên trên dữ liệu hợp lệ. Chưa đủ bằng chứng gồm thiếu cỡ mẫu, reviewer, usage, A drift, nhóm cần đo không phát sinh, hoặc trung bình độc lập âm trong biên. Thử ranh giới 8,70, −0,10, p05, 55 phút và 15%. Không có trạng thái tự promote.

- [ ] **4. Kiểm tra** `uv run python -m pytest -q tests/test_v2133_decision.py`. Mong đợi PASS toàn bộ, không skip ca mới.

- [ ] **5. Commit riêng khi xanh.**

```powershell
git add -- tests/test_v2133_decision.py tools/hybrid_benchmark/v2133/decision.py
git commit -m "v2133: decision enforce quality before savings" -- tests/test_v2133_decision.py tools/hybrid_benchmark/v2133/decision.py
```

### Task 15 — Driver tách biệt, receipt bất biến và kiểm tra offline

**File**
- Tạo hoặc bổ sung `tools/hybrid_benchmark/v2133/driver.py`
- Test `tests/test_v2133_driver.py`

- [ ] **1. Viết ca đỏ** trong file test trên.

```python
import pytest
from tools.hybrid_benchmark.v2133.driver import seal, verify

def test_freeze_is_immutable(tmp_path):
    path = tmp_path / "freeze.json"
    key = seal(path, {"candidate":"abc"})
    assert verify(path,key)["candidate"] == "abc"
    with pytest.raises(FileExistsError):
        seal(path,{"candidate":"x"})
    with pytest.raises(ValueError):
        verify(path,"wrong")
```

- [ ] **2. Chạy** `uv run python -m pytest -q tests/test_v2133_driver.py`. Mong đợi FAIL tại import hoặc assertion mới, không chấp nhận lỗi môi trường.

- [ ] **3. Viết phần tối thiểu** trong `tools/hybrid_benchmark/v2133/driver.py`.

```python
import json
from .golden import fingerprint

def seal(path, data):
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False)
    with path.open("x", encoding="utf-8") as f:
        f.write(encoded)
    return fingerprint(data)

def verify(path, expected):
    data = json.loads(path.read_text(encoding="utf-8"))
    if fingerprint(data)!=expected:
        raise ValueError("receipt mismatch")
    return data
```

- [ ] Tạo driver nội bộ nhận workspace đã qua task 3, config native, runner subclass đã bind, hybrid_factory và guard. A dùng checkout cũ với runner native và policy gốc. B inject factory có hook từ task 8 và transport tương ứng. Dùng `BookOrchestrator.start` như live_runner.py:1401 nhưng không sao chép cấu hình seed=0 của slice sang Long Tàng 1–60. Không monkeypatch toàn tiến trình. Từ chối runner wrapper làm mất quota guard. Chỉ kích hoạt khi workspace, manifest và config cùng root đã đăng ký. Dùng đường dẫn tuyệt đối đã kiểm tra với physical.

```python
from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator

def run_bound(config, runner, factory, root, guard):
    if root is None or config.workspace_root.resolve(strict=True) != root or guard is None:
        raise ValueError("invalid workspace or guard")
    return BookOrchestrator(runner=runner, hybrid_factory=factory,
                            quota_guard=guard).start(config)
```

- [ ] Khóa thứ tự phase qua receipt cha, digest bản freeze nằm ngoài thư mục có thể sửa và được ghi vào báo cáo dev. Dùng unique run ID, không thừa kế state A. Test crash khi ghi receipt, candidate khác, digest sai và trộn workspace. Driver không nhận lệnh đổi default. Gắn kết quả S1 tới S4 ở bước 16–19 bằng hash cha.

- [ ] **4. Kiểm tra** `uv run python -m pytest -q tests/test_v2133_driver.py tests/test_orchestrator_tracer.py`. Mong đợi PASS toàn bộ, không skip ca mới.

- [ ] **5. Commit riêng khi xanh.**

```powershell
git add -- tests/test_v2133_driver.py tools/hybrid_benchmark/v2133/driver.py
git commit -m "v2133: driver seal experiment receipts before live runs" -- tests/test_v2133_driver.py tools/hybrid_benchmark/v2133/driver.py
```

### Checkpoint offline bắt buộc

- [ ] Kiểm tra không có sửa đổi ngoài danh sách. Dùng fake runner, đồng hồ giả, thư mục tạm và chặn network/GPU trong bộ test mới. Không dùng sách thật. Chạy các lệnh sau, yêu cầu exit 0 từng lệnh.

```powershell
uv lock --check --offline
uv run python -m pytest -q
uv run ruff check src tests main.py tools/hybrid_benchmark/v2133 tools/hybrid_benchmark/v2120/live_runner.py tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run ruff format --check src tests main.py tools/hybrid_benchmark/v2133 tools/hybrid_benchmark/v2120/live_runner.py tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run python tools/sync_harness_adapters.py --check
uv run python tools/check_privacy_hygiene.py
git diff --check
git status --short
```

- [ ] Lưu SHA, phiên bản runtime, parity A, kết quả lệnh, ca fail/skip và mã lỗi vào receipt offline. Dừng nếu baseline lỗi, không cập nhật golden để xóa lỗi. Các bước live bên dưới là bài đo có giám sát, không đưa vào pytest hay hook tự chạy.

## V. Chạy thử nghiệm và bàn giao

### Task 16 — S1 sàng lọc và đối chứng A/A

**File** dùng `tools/hybrid_benchmark/v2133/{driver,replay,usage}.py`. Lưu output riêng theo arm trong `.tmp-bench/v2133/dev/`.

- [ ] Khóa manifest pilot gồm regular 10, 15, 20, 29, 41, 50. Phần mở rộng gồm 22, 32, 37, 44, 48, 52, 55, 56, 57. Nếu cùng chương dùng lại output thì kiểm hash input và rubric. Không tính lại token hoặc cỡ mẫu. Báo giá trước bằng số lượt QA, số lượt chấm (2 reviewer và tối đa 1 judge mỗi bundle), retry dự phòng và token theo từng model.
- [ ] Sau khi được phép chạy live, replay A/A và chấm lại bản lưu trong cùng rubric. Điểm A mới giảm quá 0,10 trên tập 15 so với A lưu hoặc xuất hiện lỗi nghiêm trọng mới thì dừng điều tra drift. Trên pilot 6 chỉ dùng để loại sớm, không kết luận đạt.
- [ ] So A với B0, B0 với B1, B0 với B2 nếu cần. Dùng cùng draft, glossary đúng cửa sổ, batch và hash. Chấm trực tiếp A/B, báo chênh từng chương. Phản hồi sai schema/nhiễm lịch sử được lưu dù retry thành công. Nếu không bảo đảm đầu vào thì giới hạn kết luận ở sàng lọc.
- [ ] Thử staging shadow trên clone, theo dõi 26 và các đề xuất ảnh hưởng cửa sổ sau. Khi cần G1/G2, chạy thử riêng trên dev có đủ lookahead sau khi xác nhận GPU. Giữ G0 cho đối chứng, G2 shadow không ghi. Loại tính năng chưa chứng minh được. Chọn tổ hợp đơn giản nhất. Ghi `dev-receipt.json`, không sửa cấu hình thử nghiệm sau khi freeze.

### Task 17 — S2 freeze và kiểm định độc lập

**File** `.tmp-bench/v2133/independent/freeze.json`, `pairs.jsonl`, `blind-review.json`, `independent-receipt.json`. Không commit các file này.

- [ ] Dựa trên metadata tạo danh sách ít nhất 10 đoạn rời nhau trên ≥2 truyện, mỗi truyện ≥4 đoạn, mỗi đoạn 3 chương prose kề nhau. Thêm note và chương đặc biệt riêng. Loại tập đã mở, holdout, chương tiền nhiệm/lookahead xung đột và mọi nguồn có thể làm lộ bộ niêm phong. Kiểm đủ phiên, vị trí batch và cửa sổ thật khi cần. Thiếu dữ liệu thì dừng trước khi đọc nội dung.
- [ ] Khóa một B, A SHA đầy đủ, seed 20270101, order, grader, hashes và các ngưỡng theo task 2. Bắt buộc có dev receipt đã đối soát, xác nhận GPU trước đợt đo. Chỉ sau đó mở đúng lát cắt được phép. Không chạy `continuous`. Chạy tuần tự từ snapshot hợp lệ, không gián đoạn phiên để cô lập chương được chấm.
- [ ] Chấm mù bằng Neon Medium và High, phân xử theo `needs_judge`. Kiểm glossary độc lập đã khóa và tên mới ở các lần sau. Người đọc song ngữ rà ca giảm ≥0,50, lỗi mới/tranh chấp, nghi nhiễm, phục hồi và mẫu ngẫu nhiên 10% mỗi nhóm còn lại, ít nhất 1. Rà toàn nhóm nhỏ hơn 5. Gắn kết luận vào cùng hash. Không xem văn bản trong phiên Main Agent.
- [ ] Bắt buộc trung bình B−A ≥0 và cận dưới một phía 95% ≥−0,10. Chênh ở mỗi nhóm, mỗi truyện, ngữ nghĩa và độ mượt ≥−0,10. Không lỗi nghiêm trọng mới, 100% đúng ngoặc. Ghi cả nhóm thiếu và bootstrap seed. Nếu xem kết quả rồi chỉnh B, dùng tập mới. Không mở bộ 45+40 bằng receipt này.

### Task 18 — S3 chạy ba cặp Long Tàng 1–60

**File** `.tmp-bench/v2133/e2e/` chứa thư mục riêng cho từng replicate và arm, gồm `turns.jsonl`, `run_summary.json` của run, các hash scope/đầu ra, `paired-cost.json` và `e2e-receipt.json`.

- [ ] Chỉ chạy khi S2 đạt và đã có xác nhận GPU cho đợt này. Giữ cùng máy, model, runtime, MTP, worker, engine auto, 3 seed, style tien_hiep, scope 60, export EPUB và AZW3 theo bản đối chứng. Đo từ bắt đầu crawl đến hoàn tất export, không dùng thời gian QA cộng dồn. Không chạy A/B đồng thời, không mồi cache hoặc xóa cache dịch vụ.
- [ ] Thứ tự AB, BA, rồi thứ tự đã khóa bằng seed. Cặp đầu hợp lệ làm cặp chính, chấm toàn bộ 60. Hai cặp còn lại chấm lại 15 regression, 11/21/25/26/42/47, mọi ca route đổi, phục hồi, rescue và vấn đề đã thấy. Rà ảnh hưởng qua chương kế tiếp. Thay cả cặp do outage/đổi model/đợi quota sau khi ghi nguyên nhân và chi phí. Không bỏ cặp do cache miss hay fallback đắt.
- [ ] Cả 3 lần B phải đủ chương, không warning/error, đúng hash, không commit trùng patch. Đối chiếu mục lục và thứ tự ebook bằng công cụ đọc hiện có trên clone, kiểm note riêng. So 15 chương với cả A lưu và A mới, B ≥8,70 và giảm không quá 0,10 với từng đối chứng. Prose 60 chương giảm không quá 0,10. Kiểm tất cả điều kiện §7.3 trước khi xét chi phí.
- [ ] Ghi từng cặp, min/max, trung vị và chi phí theo phase/model, input, output, thinking, cache-read, token/1.000 CJK, thời gian GPU và tổng nghiên cứu riêng. Tối thiểu 2/3 cặp giảm T, trung vị mức giảm ≥15%, trung vị T_B ≤1.450.000 và thời gian B ≤3.300 giây. Kiểm độ nhạy khi bỏ chi phí fallback bất thường ở hai phía. Dùng tổng thật cho kết luận.

### Task 19 — S4 diễn tập dừng và báo cáo

**File** tạo `docs/benchmarks/2027-01-01-v2133-reader-first-cost-and-quality.md` với ngày đo thật trong nội dung. Không dùng tên hoặc kết quả giả cho thử nghiệm chưa chạy.

- [ ] Trên clone, tiêm lỗi sau ghi glossary, giữa QA, sau commit trước stamp. Ngừng submit, xử lý lượt đang chạy, đóng toàn bộ phiên và chặn commit muộn. Đối soát journal, chi phí, lock, hash nguồn. Giữ clone B để điều tra.
- [ ] Dựng A sạch từ snapshot trước thay đổi sớm nhất hoặc từ đầu nếu không có snapshot đáng tin. Xác minh predecessor, glossary, audit, approval và export. Không resume B với cấu hình A. Kiểm tra lại trạng thái Git và hash của sách gốc.
- [ ] Báo cáo theo thứ tự `REGRESSION`, `INCONCLUSIVE`, `QUALITY_ONLY`, `READY_FOR_REVIEW`. Ghi SHA, freeze digest, từng điều kiện đạt/trượt, nguồn sai số, chi phí cả đợt, số lần chờ, thành phần đã loại và kết quả rollback. Không ghi dữ liệu riêng tư. Nếu dừng sớm, ghi rõ cổng chưa mở. Không đổi default, không push, dừng để chủ dự án xem kết quả.

```powershell
uv run python tools/check_privacy_hygiene.py
git diff --check
git add -- docs/benchmarks/2027-01-01-v2133-reader-first-cost-and-quality.md
git commit -m "docs: record Reader-First experiment evidence and decision" -- docs/benchmarks/2027-01-01-v2133-reader-first-cost-and-quality.md
```

## Đối chiếu đặc tả

| Đặc tả | Task kiểm chứng |
|---|---|
| §1–2 Mốc A, ranh giới, resume | 1–3, 15–16 |
| §3 Tính chi phí, thiếu dữ liệu | 4, 8, 14, 18 |
| §4 Staging | 7–8, 16, 18–19 |
| §5 QA từng pass, single-writer, session | 5–6, 9–10, 12 |
| §6 Glossary | 11, 16–17. Adaptive batching cần thiết kế thử nghiệm sau |
| §7 Kiểm định, cỡ mẫu, chống overfit | 12–18 |
| §8 Offline | 1–15 và checkpoint offline |
| §9 Quyết định, phục hồi, duyệt riêng | 14, 18–19 |
