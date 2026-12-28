# v2.12.0 Book Routing, Hybrid QA and Auto Repair Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Chọn đúng engine cho từng sách, kiểm chứng chất lượng dịch easy và sửa lỗi có thể phục hồi trước lẫn sau khi lưu.

**Architecture:** Giữ bốn pha LangGraph và tách quyết định thuần khỏi runner, SQLite và giao dịch file. Phiên agy độc lập xử lý nghi vấn và kiểm tra định kỳ, Gemma dịch và kiểm tra chọn lọc hoặc toàn chương. Bộ đo riêng khóa cấu hình trên dev trước khi mở các nhóm độc lập.

**Tech Stack:** Python >=3.13, uv, Pydantic 2, PyYAML, jieba, LangGraph, SQLite, pytest, Ruff, agy native, llama-server loopback.

**Spec:** [Thiết kế v2.12.0, gồm §5.4–5.6 về QA và Auto Repair](../specs/2026-12-28-v2120-book-difficulty-and-easy-hybrid-design.md) · commit `f861d03`. Đọc cả hai tài liệu trước khi làm. Mọi tên file mới và chữ ký dưới đây là mục tiêu triển khai.

## Global Constraints

- Phát triển và test chỉ ghi vào fixture tạm hoặc clone đã xác minh dưới `.tmp-bench/v2120/`. Không sửa `books/*`, không theo link hay junction sang nguồn. Không commit bản dịch, prompt chứa dữ liệu thật, log, định danh cá nhân, đường dẫn máy, khóa, quota hoặc dữ liệu riêng tư.
- Chỉ tác vụ cô lập đọc nội dung chương. Chỉ agy native và llama-server loopback theo harness. Không API dịch bên ngoài. `useG1Credits=false`, floor 5h/tuần mặc định 0,10. Giữ semantics chờ, nhả lock, `--no-quota-wait`, pause và resume.
- Một luồng dịch tuần tự theo tiền nhiệm đã xác minh. Không tái sử dụng output tương lai. Không thay engine mặc định agy, profile legacy, behavior balanced-v1 hay sửa trực tiếp adapter sinh tự động.
- Giữ bốn pha, gate crawl và QA, exit 0/2/3/1. `-y` chỉ duyệt khi không có findings. Không nới gate cho cảnh báo để đạt benchmark.
- Seed mặc định 3. Probe 3–5 chương. Slot cấu hình 16.384, đuôi 2.500/1.500 ký tự. Mỗi 20 chương kiểm tra một lần, hai trượt liên tiếp cần xác nhận ≥2/3 đoạn, tối đa 400 CJK nguồn mỗi đoạn. Chỉ chuyển tự động một chiều.
- QA sau lưu tối đa hai vòng, không reset qua retry/resume. Không đổi dữ liệu nguồn hoặc khóa canonical. Không ghi lại bằng chứng cũ để hợp thức hóa bản khác.
- Loại Kiếm Lai 1–20, 74–95, 1065–1095 và Cẩu Tại 1494–1543, kể cả tail. Loại 85 vị trí mới và cả ba sách cross khỏi fit. Không dùng đầu ra nghiệm thu để tinh chỉnh.
- Không chạy GPU trong phần offline. Trước mỗi đợt GPU báo phạm vi và đợi người dùng xác nhận riêng. Chỉ dừng server do run sở hữu và báo khi server đó đã dừng. Không biến kết quả mock thành số nghiệm thu.
- Cổng bắt buộc theo từng nhóm đủ điều kiện là local ≥7,5, H ≥8,0, A−H ≤1,0, token ≤15%, tốc độ ≥90% L0, không lỗi nghiêm trọng cuối, mất payload, thông báo trượt hay QA error. Ngoại lệ nhóm cross theo §9.

## Review Focus

1. Chết tiến trình sau khi thay bản dịch trước state hoặc sau commit trước cập nhật con trỏ. Resume đúng một lần, không xuất bản nửa chừng (T04, T13, T15).
2. Bản vá dời lỗi sang dòng khác hoặc làm mất phủ định ở câu kề. Từ chối ngay cả khi tổng lỗi giảm (T09–T11).
3. Sửa đuôi chương easy làm thay đổi ngữ cảnh chương agy hoặc gặp file người dùng đã sửa. Giữ nguyên cả nhóm và ghi nguyên nhân (T14, T15, T17).
4. Quota cạn khi đang xác nhận lần trượt thứ hai và người dùng đổi engine. Giữ phán quyết, không gọi trùng, chỉ áp dụng override đúng biên (T04, T12, T18).
5. Clone cuối truyện vô tình đọc dải 40 qua xác minh toàn prefix hoặc snapshot mang thông tin tương lai. Chặn trước lần đọc trái phép (T02, T20).

---

## Cách thực hiện

Một kế hoạch với bốn phần có thể nghiệm thu riêng. I tạo hợp đồng và bộ phân loại CPU. II tạo tuyến easy trên fixture. III khóa an toàn cho QA hồi tố và tích hợp CLI. IV đo và quyết định phát hành. Không công khai đường ghi mới trước khi hoàn tất III. Thực hiện theo thứ tự, các commit trung gian có thể chưa nối vào CLI. Nếu dùng worktree riêng, tạo ở thời điểm triển khai, đặt hooks theo repo. Kiểm tra `git status --short` và không đưa thay đổi ngoài nhiệm vụ vào commit.

Thiết lập một lần cho mỗi phiên PowerShell, bao gồm phiên chạy test. Không tải model từ môi trường trong test, dùng monkeypatch cho runner và thời gian.

```powershell
$env:PYTHONUTF8=1
$env:UV_CACHE_DIR="$PWD\.uv-cache"
git config core.hooksPath
uv lock --check --offline
```

Kỳ vọng `.githooks` và exit 0. Chạy từ gốc repo. Trong các task, tên file dưới Files là đường dẫn đầy đủ. Tên hàm không kèm lớp thuộc file tạo đầu tiên trừ khi ghi khác. Các kiểu `dict` là DTO đã kiểm schema ở biên, dùng trường bắt buộc nêu tại task và đặc tả. `Path` là pathlib.Path. Test mẫu viết phần thân với import từ module sở hữu và fixture nêu trong task. Khi test yêu cầu fixture mới, tạo fixture tối thiểu cùng file test trước khi chạy RED. RED phải trượt vì thiếu hành vi hoặc module mới, không vì lỗi fixture. Commit từng task chỉ sau khi xanh.

### Quy ước nối các thành phần

T01 lưu nguyên yêu cầu ở `requested_engine`. `effective_engine` chỉ nhận `None` khi chờ, `hybrid` hoặc `agy`. T06 trả `source_review`, `probe`, `hybrid` hoặc `agy`. T18 tiêu thụ hai giá trị chờ, không chuyển chúng vào runner. Trong T18–T20, nếu chưa có loader đã xác minh từ T21, auto phải báo thiếu calibration thay vì dùng hệ số giả. Chỉ test được tiêm anchors giả.

T04 sở hữu định danh thao tác, T05 sở hữu ghi usage cloud. T10–T13 và T17 truyền `ctx` gồm workspace, run_dir, scope_digest, policy, epoch, store, guard, local, review, tracer, glossary và previous_hash. `candidate` gồm chapter_id, text, candidate_hash, source_hash, regions và lineage. Text chỉ tồn tại trong bộ nhớ của worker hoặc staging riêng. Không tuần tự hóa ctx vào graph. Trả trạng thái `blocked` với `error_code=needs_repair` cho lỗi nội dung chưa giải quyết. Không tính pause, crash hay lỗi schema thành đánh giá văn học.

T13 tạo D trước sửa nội dung, L trước cứu cloud, H0 trước QA cuối. T17 tạo H sau khi đóng giao dịch và quét lại. T22 dùng khóa `(book, chapter_id, branch, stage, content_hash)` để ánh xạ chấm mù. Không lấy kết quả đã sửa làm D. T23 phải tính thời gian và usage của T17 ngay cả khi bản sửa bị bác bỏ.

## Bản đồ file trước khi triển khai

Các file trong bảng thuộc `src/dich_truyen_agent/` trừ khi có tiền tố công cụ, tài liệu hoặc harness. Mỗi dòng tương ứng với task cùng số. File test và đường dẫn chi tiết ở từng task.

| Task | Thành phần | Trách nhiệm |
|---|---|---|
| 1 | `orchestrator/models.py` | Hợp đồng policy và tương thích run cũ |
| 2 | `orchestrator/difficulty_features.py` | Đặc trưng nguyên tác và giới hạn dữ liệu |
| 3 | `orchestrator/difficulty.py` | Hiệu chuẩn và quyết định CPU |
| 4 | `orchestrator/routing_store.py` | Sổ quyết định và trạng thái có thể phục hồi |
| 5 | `orchestrator/quality_agent.py` | Cổng gọi agy cô lập và quota |
| 6 | `orchestrator/book_router.py` | Điều phối phân loại và dịch thử |
| 7 | `orchestrator/easy_terms.py` | Mining trước prompt và overlay |
| 8 | `orchestrator/easy_prompt.py` | Prompt nguyên chương và ngân sách thực |
| 9 | `orchestrator/qa_alignment.py` | Gióng đoạn và sổ độ phủ QA |
| 10 | `orchestrator/semantic_qa.py` | Gemma đối chiếu song ngữ và bằng chứng |
| 11 | `orchestrator/easy_repair.py` | Sửa trước promote và chống hồi quy |
| 12 | `orchestrator/easy_monitor.py` | Giám sát và chuyển một chiều |
| 13 | `orchestrator/easy_pipeline.py` | Kết nối pipeline easy với promotion |
| 14 | `qa_queue.py` | Hàng đợi QA và nhóm phụ thuộc |
| 15 | `qa_transaction.py` | Giao dịch sửa đa chương và khôi phục |
| 16 | `checkpoints.py`, `export.py`, `workspace.py`, `orchestrator/graph.py` | Chặn mọi đường vượt QA |
| 17 | `orchestrator/final_qa.py` | Hai vòng sửa sau lưu và đường nhập thủ công |
| 18 | `orchestrator/graph.py`, `orchestrator/orchestrator.py`, `orchestrator/workspace_ops.py`, `orchestrator/book_router.py` | Graph auto, seed và resume theo epoch |
| 19 | `cli.py`, `orchestrator/models.py`, `.harness/source/guides/shared-main-agent.md`, `.harness/source/skills/orchestrate-book.md` | Công khai CLI và hướng dẫn đồng bộ |
| 20 | `tools/hybrid_benchmark/v2120/manifest.py`, `tools/hybrid_benchmark/v2120/workspace.py`, `tools/hybrid_benchmark/v2120/__init__.py` | Manifest 85 chương và clone không đọc xuyên dải khóa |
| 21 | `tools/hybrid_benchmark/v2120/calibrate.py`, `orchestrator/calibration.py` | Hiệu chuẩn CPU có thể tái lập |
| 22 | `tools/hybrid_benchmark/v2120/grading.py`, `tools/hybrid_benchmark/v2120/detection.py` | Chấm mù và so sánh hai mode trên cùng bản D |
| 23 | `tools/hybrid_benchmark/v2120/run.py`, `tools/hybrid_benchmark/v2120/evidence.py`, `tools/hybrid_benchmark/v2120/score.py`, `tools/hybrid_benchmark/v2120/lifecycle.py` | Runner, receipt, khóa mở và quyết định |
| 24 | `tools/hybrid_benchmark/v2120/cli.py` | CLI benchmark và chốt kiểm thử offline |

## I. Chính sách, phân loại và trạng thái

### Task 1: Hợp đồng policy và tương thích run cũ

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/models.py`
- Test: `tests/test_orchestrator_policy_resume.py` (bổ sung)

**Interfaces:**
- Consumes: resolve_quality_policy(saved: dict, overrides: dict) -> dict hiện có.
- Produces: resolve_easy_policy(saved: dict, overrides: dict, *, resume: bool) -> dict trong orchestrator/models.py. Trả requested_engine, effective_engine, hybrid_quality_profile, hybrid_quality_revision, qa_mode, qa_repair, các cờ explicit và policy_digest.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_orchestrator_policy_resume.py`.

```python
def test_auto_pins_easy():
    p = resolve_easy_policy({}, {"engine":"auto"}, resume=False)
    assert (p["hybrid_quality_revision"], p["qa_mode"]) == ("easy-v1", "selective")
    assert resolve_easy_policy(p, {}, resume=True)["policy_digest"] == p["policy_digest"]
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_orchestrator_policy_resume.py::test_auto_pins_easy`. Kỳ vọng RED do chưa có hợp đồng T01.
- [ ] **Step 3.** Thêm auto, easy, selective/full và report/auto vào OrchestratorConfig và RunPolicy. Đường cũ giữ nguyên dictionary lịch sử khi thiếu trường. Mặc định selective trước nghiệm thu, chỉ đổi bằng revision rõ ràng. Phiên QA-only mới chọn report. Từ chối xung đột profile env, mode glossary truyền rõ và auto. Tách engine yêu cầu khỏi engine chưa quyết định, giữ provenance MTP/LoRA và chunk.
- [ ] **Step 4.** Bảng case CLI chưa nối dùng dict đầu vào. Kiểm agy, hybrid legacy/ balanced và resume cũ, env đổi giữa run không thay policy, revision lạ bị chặn.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python -m pytest -q tests/test_orchestrator_policy_resume.py tests/test_orchestrator_models.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'src/dich_truyen_agent/orchestrator/models.py tests/test_orchestrator_policy_resume.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "feat(policy): pin auto routing and easy QA policy" -- $paths
```

### Task 2: Đặc trưng nguyên tác và giới hạn dữ liệu

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/difficulty_features.py`
- Test: `tests/test_difficulty_features.py` (mới)

**Interfaces:**
- Consumes: Dãy (chapter_id, text) đã lọc trong tác vụ cô lập và tập loại trừ của tools/phase3_sft/holdout.py.
- Produces: allowed_ids(ids: list[int], excluded: set[int]) -> list[list[int]] và extract_windows(rows: list[tuple[int,str]]) -> list[dict]. Mỗi row kết quả có first, last, prose_count, features, missing, feature_version. Các nhóm dùng thứ tự §4.2.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_difficulty_features.py`.

```python
def test_no_window_crosses_a_gap():
    assert allowed_ids([1,2,3,4,5], {3}) == [[1,2],[4,5]]
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_difficulty_features.py::test_no_window_crosses_a_gap`. Kỳ vọng RED do chưa có hợp đồng T02.
- [ ] **Step 3.** Chia chuỗi liên tục trước khi mở file, bước 20, giữ dư. NFC và ánh xạ offset, đếm CJK theo session_budget.count_cjk_chars. Dùng jieba.posseg, quy tắc câu và bảy nhóm ở §4.2. Lưu bảng cue tiếng Hán có nguồn hợp lệ và digest trong module. Tên mới chỉ so với lịch sử đã xem. Thông báo không chắc vẫn là prose.
- [ ] **Step 4.** Test callback đọc ném lỗi ở ID cấm, trùng hash, ranh prefix, dấu đóng thoại, mẫu rỗng, không đồng nhất thiếu chủ ngữ với thiếu đại từ đầu dòng. Kiểm không trả nội dung thô.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python -m pytest -q tests/test_difficulty_features.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'src/dich_truyen_agent/orchestrator/difficulty_features.py tests/test_difficulty_features.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "feat(difficulty): extract bounded source features" -- $paths
```

### Task 3: Hiệu chuẩn và quyết định CPU

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/difficulty.py`
- Test: `tests/test_difficulty.py` (mới)

**Interfaces:**
- Consumes: T02 extract_windows(rows: list[tuple[int,str]]) -> list[dict].
- Produces: fit_anchors(easy: list[dict], hard: list[dict]) -> dict, classify(windows: list[dict], anchors: dict) -> dict và route_score(median: float, p90: float, peak: float, count: int, coverage: float, core: bool) -> str. Kết quả classify có score, label, reasons, digest và thống kê theo phần tư.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_difficulty.py`.

```python
def test_ambiguity_guards():
    assert route_score(30,30,30,20,0.70,True) == "easy"
    assert route_score(70,70,70,20,1,True) == "hard"
    assert route_score(10,20,70,20,1,True) == "uncertain"
    assert route_score(10,20,30,19,1,True) == "uncertain"
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_difficulty.py::test_ambiguity_guards`. Kỳ vọng RED do chưa có hợp đồng T03.
- [ ] **Step 3.** Khớp theo quý vị trí, H>E cùng chiều ≥3/4, báo nhóm bị loại. Trọng số 25/20/15/15/10/10/5, chuẩn hóa lại trên nhóm đủ dữ liệu. Phân vị có trọng số, 0,7×median + 0,3×P90. Chốt guard thiếu core và coverage <0,70 trước khi xét ngưỡng không làm tròn. So lại bỏ lần lượt mỗi phần tư, chỉ fit trên phần còn lại khi chấm phần bỏ ra.
- [ ] **Step 4.** Test E=H, thiếu nhóm, ít chương, peak 70, đổi slug không đổi điểm, digest cũ thất bại. Không khóa agy vì exception kỹ thuật.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python -m pytest -q tests/test_difficulty.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'src/dich_truyen_agent/orchestrator/difficulty.py tests/test_difficulty.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "feat(difficulty): calibrate anchors and score books" -- $paths
```

### Task 4: Sổ quyết định và trạng thái có thể phục hồi

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/routing_store.py`
- Modify: `src/dich_truyen_agent/orchestrator/state.py`, `src/dich_truyen_agent/orchestrator/tracer.py`
- Test: `tests/test_routing_store.py` (mới)

**Interfaces:**
- Consumes: T01 resolve_easy_policy(saved: dict, overrides: dict, *, resume: bool) -> dict và run_dir/checkpoint.sqlite của run.
- Produces: RoutingStore(run_dir: Path) với reserve(key: str, inputs: dict) -> dict, finish(key: str, result: dict) -> None, commit_chapter(key: str, evidence: dict) -> bool, load(scope: str) -> dict. Khóa byte ổn định từ scope, epoch, chapter, phase, attempt, hash đầu vào.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_routing_store.py`.

```python
def test_commit_is_idempotent(store, evidence):
    store.reserve("c20", evidence)
    store.finish("c20", {"decision":"pass"})
    assert store.commit_chapter("c20", evidence)
    assert not store.commit_chapter("c20", evidence)
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_routing_store.py::test_commit_is_idempotent`. Kỳ vọng RED do chưa có hợp đồng T04.
- [ ] **Step 3.** Thêm bảng SQLite có namespace v2120, transaction riêng và unique key. Lưu pending/result/committed, epoch, scope, audit, khóa, overrides, usage và hash. Không lưu chương trong state, log hoặc report. Xuất routing.jsonl, difficulty.yaml và con trỏ workspace nguyên tử dưới lock, tái dựng nếu crash. Tách đối soát usage chưa rõ khỏi số 0.
- [ ] **Step 4.** Fixture store dùng tmp_path, evidence gồm hash đã xác minh và scope. Test crash sau commit trước ghi projection, digest khác cùng key, thiếu ledger, mở run khác vẫn thấy khóa.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python -m pytest -q tests/test_routing_store.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'src/dich_truyen_agent/orchestrator/routing_store.py src/dich_truyen_agent/orchestrator/state.py src/dich_truyen_agent/orchestrator/tracer.py tests/test_routing_store.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "feat(routing): persist decisions and idempotent commits" -- $paths
```

### Task 5: Cổng gọi agy cô lập và quota

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/quality_agent.py`
- Modify: `src/dich_truyen_agent/orchestrator/tracer.py`
- Test: `tests/test_quality_agent.py` (mới)

**Interfaces:**
- Consumes: T04 RoutingStore.reserve/finish, UltraQuotaGuard, AgyStreamSession.send_turn và runner native hiện có.
- Produces: request_review(store: RoutingStore, key: str, role: str, payload: dict, *, runner: object, guard: object) -> dict. Trả status ok, paused, quota_wait_5h, blocked hoặc error, result theo role, usage và invocation_id.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_quality_agent.py`.

```python
def test_quota_cannot_be_a_grade(review_case):
    r = review_case("weekly_floor")
    assert r["status"] == "paused" and "result" not in r
    assert review_case("cached")["calls"] == 0
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_quality_agent.py::test_quota_cannot_be_a_grade`. Kỳ vọng RED do chưa có hợp đồng T05.
- [ ] **Step 3.** Fixture review_case bọc request_review với runner giả đếm lần gọi và guard cố định. Phân vai source, probe, glossary, adjudicate, verify, monitor, confirm, dependency. Pin model escalation cho đánh giá, JSON nghiêm, ID và hash khớp. Phiên tách dịch/sửa/chấm, không truyền log chéo. Preflight agy kể cả mining local, giữ useG1Credits=false. Ghi input chưa cache, cache, output, thời gian và ID đúng một lần.
- [ ] **Step 4.** Test 5h wait/no-wait và tuần, malformed hai lần, phán quyết đã ghi không gọi lại, unknown usage không được coi 0. Không lưu nội dung vào tracer.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python -m pytest -q tests/test_quality_agent.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'src/dich_truyen_agent/orchestrator/quality_agent.py src/dich_truyen_agent/orchestrator/tracer.py tests/test_quality_agent.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "feat(qa): isolate native reviewers behind quota guard" -- $paths
```

### Task 6: Điều phối phân loại và dịch thử

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/book_router.py`
- Test: `tests/test_book_router.py` (mới)

**Interfaces:**
- Consumes: T03 classify(windows, anchors), T04 RoutingStore, T05 request_review. Callback run_probe(ids: list[int]) -> list[dict] được tích hợp ở T18.
- Produces: select_route(summary: dict, source_review: dict | None, probe: list[dict]) -> str và probe_ids(next_id: int, last_id: int, seed: int) -> list[int]. Trạng thái chờ source_review hoặc probe luôn tách khỏi quyết định agy/hybrid.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_book_router.py`.

```python
def test_seed_boundary():
    assert probe_ids(1,80,3) == [4,5,6,7,8]
    assert probe_ids(41,43,3) == [41,42,43]
    assert select_route({"label":"hard"},None,[]) == "agy"
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_book_router.py::test_seed_boundary`. Kỳ vọng RED do chưa có hợp đồng T06.
- [ ] **Step 3.** Chọn tối đa ba vùng nguồn đầu, giữa, khó nhất, mỗi vùng ≤800 CJK. Chỉ hard với confidence high mới bỏ thử sau review. Dưới ba chương văn xuôi chọn agy. Probe nghiêm §4.3, L≥7,5 H≥8,0, không lỗi cuối và note đạt. Không biến pause thành quyết định. Lưu seed đã chạy và quyết định trước dịch chính thức.
- [ ] **Step 4.** Test sách ngắn, thiếu predecessor, 2 note trong 5 chương, lỗi model, probe lỗi và điểm sát ngưỡng. Đảm bảo clone không nhập term hay bản thử vào run.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python -m pytest -q tests/test_book_router.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'src/dich_truyen_agent/orchestrator/book_router.py tests/test_book_router.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "feat(routing): resolve uncertain books with sequential probes" -- $paths
```

## II. Dịch và hậu kiểm trong easy

### Task 7: Mining trước prompt và overlay

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/easy_terms.py`
- Modify: `src/dich_truyen_agent/orchestrator/hybrid_glossary.py`
- Test: `tests/test_easy_terms.py` (mới)

**Interfaces:**
- Consumes: T05 request_review, extract_window_glossary_candidates và LlamaServerRunner.extract_glossary_local.
- Produces: prepare_terms(chapter: int, raw: str, ahead: list[str], locked: dict, *, local: object, review: object) -> dict và verified_delta(overlay: dict, final: str, locked: dict) -> dict. Overlay có proposed, unresolved, rejected và base_hash.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_easy_terms.py`.

```python
def test_no_future_term(terms_case):
    result = terms_case(current="甲城", future="乙城乙城")
    assert "乙城" not in result["proposed"]
    assert result["future_text_sent"] is False
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_easy_terms.py::test_no_future_term`. Kỳ vọng RED do chưa có hợp đồng T07.
- [ ] **Step 3.** Fixture dùng spy ghi tham số local và review. CPU chỉ đếm tần suất cửa sổ tối đa 10 chương, chặn ở cuối scope. Chỉ gửi khóa xuất hiện hiện tại, không vượt cap batch, loại alias mâu thuẫn, nhóm nghi vấn quan trọng vào một lượt agy. Không có ứng viên thì không gọi. Không chạy lại mining sau promote.
- [ ] **Step 4.** Test JSON ngoài batch, lần từ chối local không vĩnh viễn, overlay thất bại bị hủy, không merge khi final thiếu term, không đổi canonical.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python -m pytest -q tests/test_easy_terms.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'src/dich_truyen_agent/orchestrator/easy_terms.py src/dich_truyen_agent/orchestrator/hybrid_glossary.py tests/test_easy_terms.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "feat(hybrid): mine provisional terms before generation" -- $paths
```

### Task 8: Prompt nguyên chương và ngân sách thực

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/easy_prompt.py`
- Modify: `src/dich_truyen_agent/orchestrator/hybrid_prompt.py`, `src/dich_truyen_agent/orchestrator/runners/llama_server.py`
- Test: `tests/test_easy_prompt.py` (mới)

**Interfaces:**
- Consumes: T07 prepare_terms, hybrid_budget.budget và prompt_tokens, hybrid_chunks, LlamaServerRunner.translation_messages.
- Produces: plan_easy(raw: str, chapter: int, context: dict, slot: int) -> list[dict]. Mỗi mục gồm span, messages, max_tokens, route, reason, dropped_counts. context có style, tail, glossary, note, observed_slot, overrides.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_easy_prompt.py`.

```python
def test_short_chapter_stays_whole(easy_context):
    plan = plan_easy("山门。" * 700,4,easy_context,16384)
    assert len(plan) == 1 and plan[0]["route"] == "local"
    assert plan[0]["max_tokens"] > 0
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_easy_prompt.py::test_short_chapter_stays_whole`. Kỳ vọng RED do chưa có hợp đồng T08.
- [ ] **Step 3.** Giữ prompt craft Legacy, sampling 0,2/0,95/64/0,05, thứ tự và nội dung ngoặc. Tính message thật ở min(slot, observed_slot) và thử cap mềm 2.000–3.000. Prune tùy chọn trước chia. Khóa bắt buộc, xử lý chỉ thị giả trong dữ liệu, đủ tail 2.500/1.500, note không lấy tail, không dùng note làm ngữ cảnh văn xuôi.
- [ ] **Step 4.** Fixture style tiên hiệp không term. Bổ sung case >600 vẫn vừa, split ở cảnh hợp lệ, ghép lại nguyên nguồn, cặp ngoặc qua biên, slot nhỏ, explicit target/max CJK và 2 chương kề note.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python -m pytest -q tests/test_easy_prompt.py tests/test_hybrid_prompt.py tests/test_hybrid_budget.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'src/dich_truyen_agent/orchestrator/easy_prompt.py src/dich_truyen_agent/orchestrator/hybrid_prompt.py src/dich_truyen_agent/orchestrator/runners/llama_server.py tests/test_easy_prompt.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "feat(hybrid): plan whole chapter prompts with real slot limits" -- $paths
```

### Task 9: Gióng đoạn và sổ độ phủ QA

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/qa_alignment.py`
- Test: `tests/test_qa_alignment.py` (mới)

**Interfaces:**
- Consumes: T08 plan_easy; phần nguồn, đích và header tách theo phạm vi. Dùng hybrid_budget.prompt_tokens.
- Produces: align(raw: str, vi: str) -> list[dict], audit_batches(regions: list[dict], mode: str, slot: int) -> list[dict], validate_coverage(required: set[str], owners: list[str]) -> bool. Region có id, source_ids, target_ids, offsets, risk, input_hash.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_qa_alignment.py`.

```python
def test_full_coverage_requires_exact_ownership():
    assert validate_coverage({"a","b"},["a","b"])
    assert not validate_coverage({"a","b"},["a","a","b"])
    assert not validate_coverage({"a","b"},["a"])
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_qa_alignment.py::test_full_coverage_requires_exact_ownership`. Kỳ vọng RED do chưa có hợp đồng T09.
- [ ] **Step 3.** Gióng đơn điệu theo phân cảnh, neo số, tên, ngoặc và chi phí độ dài. Cho 1:n, n:1, đánh dấu unmatched cả hai phía. Tính token hai ngôn ngữ + schema + output. Một hàng liền kề mỗi phía chỉ đọc. Nếu gióng không chắc, không tự cho qua. Full kiểm tất cả ID, selective chọn rủi ro.
- [ ] **Step 4.** Kiểm nguồn gộp 2→1, 1→2, target thừa, đoạn dài, thiếu payload dù ngoặc cân, header và cảnh. Khi câu bên cạnh đổi phải vô hiệu hóa input_hash.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python -m pytest -q tests/test_qa_alignment.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'src/dich_truyen_agent/orchestrator/qa_alignment.py tests/test_qa_alignment.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "feat(qa): align bilingual regions and enforce audit coverage" -- $paths
```

### Task 10: Gemma đối chiếu song ngữ và bằng chứng

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/semantic_qa.py`
- Modify: `src/dich_truyen_agent/orchestrator/runners/llama_server.py`, `src/dich_truyen_agent/orchestrator/hybrid_policy.py`
- Test: `tests/test_semantic_qa.py` (mới)

**Interfaces:**
- Consumes: T05 request_review, T09 audit_batches và validate_coverage, hybrid_policy.assess.
- Produces: LlamaServerRunner.audit_bilingual(payload: dict, *, max_tokens: int) -> LocalCompletionResult, audit_candidate(raw: str, vi: str, ctx: dict, *, local: object, review: object) -> dict và parse_audit(text: str, expected: dict) -> dict. Trả coverage, findings, unresolved, status, usage.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_semantic_qa.py`.

```python
def test_reject_missing_ids():
    expect = {"chapter_id":4,"candidate_hash":"a"*64,"checked_ids":["r1"]}
    with pytest.raises(ValueError):
        parse_audit(json.dumps({**expect,"checked_ids":[],"findings":[]}),expect)
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_semantic_qa.py::test_reject_missing_ids`. Kỳ vọng RED do chưa có hợp đồng T10.
- [ ] **Step 3.** Prompt riêng hỏi chủ thể, đối tượng, phủ định, điều kiện, quan hệ nhân quả, số/đơn vị, tên, mất/thêm ý. Dùng strict JSON với đủ ID theo §5.4. Không bật bias dịch cấm ký tự cần cho dữ liệu QA. Khi cut chia nhỏ, sau đó agy hoặc chặn. Đối chiếu nghi vấn thuần nghĩa bằng agy trước sửa. Ánh xạ info/warning/error/critical sang QAFinding theo đặc tả.
- [ ] **Step 4.** Test JSON bọc markdown, khóa trùng, hash cũ, đoạn phủ định không có tín hiệu kỹ thuật vẫn được kiểm ở full, xác minh độc lập, thiếu bằng chứng giữ warning.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python -m pytest -q tests/test_semantic_qa.py tests/test_llama_server_runner.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'src/dich_truyen_agent/orchestrator/semantic_qa.py src/dich_truyen_agent/orchestrator/runners/llama_server.py src/dich_truyen_agent/orchestrator/hybrid_policy.py tests/test_semantic_qa.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "feat(qa): verify bilingual findings before authorizing repair" -- $paths
```

### Task 11: Sửa trước promote và chống hồi quy

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/easy_repair.py`
- Modify: `src/dich_truyen_agent/orchestrator/hybrid_repair.py`
- Test: `tests/test_easy_repair.py` (mới)

**Interfaces:**
- Consumes: T10 audit_candidate, hybrid_repair.validate_patches/accept_edit, quota từ T05.
- Produces: accept_revision(before: set[str], after: set[str], targets: set[str], intact: bool) -> bool và repair_candidate(candidate: dict, findings: list[dict], ctx: dict) -> dict. ID lỗi ổn định gồm loại và vùng nguồn. Kết quả có text, applied_ids, resolved_ids, status, lineage.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_easy_repair.py`.

```python
def test_new_failure_vetoes_patch():
    assert not accept_revision({"a","b"},{"c"},{"a","b"},True)
    assert accept_revision({"a","b"},{"b"},{"a"},True)
    assert not accept_revision({"a"},set(),{"a"},False)
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_easy_repair.py::test_new_failure_vetoes_patch`. Kỳ vọng RED do chưa có hợp đồng T11.
- [ ] **Step 3.** Triển khai bốn mức §5.5 với counter theo lỗi, bản sao và hash cơ sở. Bỏ qua local cho critical. Bản vá hợp lệ cần loại hết ID mục tiêu của chính vá đó, không sinh lỗi mới, giữ nguyên ngoài phạm vi. Ghép các vá độc lập rồi re-audit vùng và hàng kề. Agy xác minh độc lập sau sửa nghiêm trọng. Chuỗi không tiến triển dừng needs_repair.
- [ ] **Step 4.** Test patch di chuyển lỗi, lệch phủ định liền kề, partial gain, bỏ bản ghép tệ, retry không nhân đôi hạn mức, sửa đúng không phát sinh lượt cứu thừa.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python -m pytest -q tests/test_easy_repair.py tests/test_hybrid_repair.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'src/dich_truyen_agent/orchestrator/easy_repair.py src/dich_truyen_agent/orchestrator/hybrid_repair.py tests/test_easy_repair.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "feat(repair): stage bounded edits and reject regressions" -- $paths
```

### Task 12: Giám sát và chuyển một chiều

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/easy_monitor.py`
- Test: `tests/test_easy_monitor.py` (mới)

**Interfaces:**
- Consumes: T04 RoutingStore, T05 request_review, T11 repair_candidate, rubric §6–7.
- Produces: sample_indexes(n: int) -> tuple[int,int,int], advance(streak: int, passed: bool, failures: int | None) -> tuple[int,bool] và monitor(candidate: dict, state: dict, ctx: dict) -> dict. failures=None chỉ dùng cho thiếu mẫu thật, không dùng với lỗi kỹ thuật.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_easy_monitor.py`.

```python
def test_confirmation_threshold():
    assert sample_indexes(19) == (3,9,15)
    assert advance(1,False,1) == (0,False)
    assert advance(1,False,2) == (2,True)
    assert advance(1,False,None) == (1,False)
    assert advance(1,True,None) == (0,False)
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_easy_monitor.py::test_confirmation_threshold`. Kỳ vọng RED do chưa có hợp đồng T12.
- [ ] **Step 3.** Chỉ audit trước promote ở 20,40,…, bỏ seed/probe/retry. Giữ nguyên phán quyết gốc qua sửa. Hai trượt, chọn ba đoạn §6, bổ sung từ cửa sổ trước nếu thiếu. Lưu confirmation_pending và offset/hash. Không áp override hay khóa trước khi promote thành công. Lưu lỗi đã xác nhận vào ledger kể cả 1/3.
- [ ] **Step 4.** Test mốc 19–21 và 39–41, note, 0–3 phiếu, thiếu ngữ cảnh, quota tuần khi đang chấm rồi đổi engine, failpoint sau response, đã cứu không cứu trùng. Không đếm sai mẫu thiếu do lỗi kỹ thuật.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python -m pytest -q tests/test_easy_monitor.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'src/dich_truyen_agent/orchestrator/easy_monitor.py tests/test_easy_monitor.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "feat(monitor): confirm degradation before a one-way switch" -- $paths
```

### Task 13: Kết nối pipeline easy với promotion

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/easy_pipeline.py`
- Modify: `src/dich_truyen_agent/orchestrator/hybrid.py`, `src/dich_truyen_agent/orchestrator/workspace_ops.py`
- Test: `tests/test_easy_pipeline.py` (mới)

**Interfaces:**
- Consumes: T07–T12 prepare_terms, plan_easy, audit_candidate, repair_candidate, monitor và T04 commit_chapter. Phụ thuộc được tiêm qua ctx theo vai trò.
- Produces: run_easy_chapter(chapter: int, ctx: dict) -> dict và recover_easy_boundary(workspace: Path, store: RoutingStore) -> None. Kết quả có status, effective_engine, next_chapter, promotion_hash và artifacts.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_easy_pipeline.py`.

```python
def test_recover_after_state(easy_case):
    r = easy_case(crash="after_state", resume=True)
    assert r["promotions"] == 1 and r["audit_count"] == 1
    assert r["next_chapter"] == 21
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_easy_pipeline.py::test_recover_after_state`. Kỳ vọng RED do chưa có hợp đồng T13.
- [ ] **Step 3.** Fixture chương thứ 20 trong epoch không seed. Dùng vòng tuần tự hiện có, nhánh easy riêng. Chốt D, L, H0 tại đúng thời điểm, bảo vệ overlay, ghi ý định rồi promote_chapter_translation và ghi counter transactionally. Thực hiện đối soát promotion journal trước khi lấy chương tiếp. Dừng vòng hybrid khi cần trả quyền cho agy. Không thêm lock lồng nhau.
- [ ] **Step 4.** Test after_canonical, after_glossary, after_state, sau cleanup, hết attempt, thiếu tiền nhiệm, thay cả chương agy, không nhầm H0 là L, trace có digest không có văn bản.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python -m pytest -q tests/test_easy_pipeline.py tests/test_orchestrator_promotion.py tests/test_hybrid_orchestrator.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'src/dich_truyen_agent/orchestrator/easy_pipeline.py src/dich_truyen_agent/orchestrator/hybrid.py src/dich_truyen_agent/orchestrator/workspace_ops.py tests/test_easy_pipeline.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "feat(hybrid): connect easy QA and recoverable promotion" -- $paths
```

## III. Giao dịch sửa, phê duyệt và tích hợp

### Task 14: Hàng đợi QA và nhóm phụ thuộc

**Files:**
- Create: `src/dich_truyen_agent/qa_queue.py`
- Modify: `src/dich_truyen_agent/qa.py`, `src/dich_truyen_agent/models.py`
- Test: `tests/test_qa_queue.py` (mới)

**Interfaces:**
- Consumes: T10 kết quả audit_candidate, T12 ledger phát hiện, run_qa_check(workspace_root: Path) -> QAReport.
- Produces: build_queue(findings: list[dict], provenance: dict, round_no: int) -> list[dict] và affected_ids(changed: int, tail_changed: bool, term_hits: set[int], scope: set[int]) -> set[int]. Job có group_id, source_hash, base_hash, finding_ids, chapter_id, strategy, dependencies.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_qa_queue.py`.

```python
def test_tail_and_terms():
    assert affected_ids(10,True,{4,13},{4,10,11,13}) == {4,10,11,13}
    assert affected_ids(10,False,set(),{10,11}) == {10}
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_qa_queue.py::test_tail_and_terms`. Kỳ vọng RED do chưa có hợp đồng T14.
- [ ] **Step 3.** Nhập phát hiện đúng hash vào QAReport, giữ warning và error, reason_code và severity nội bộ trong details. Không xử lý tự động lỗi hạ tầng, thiếu artifact hay warning. Chỉ chọn chapter easy đã xác minh. Tìm theo index term và quan hệ đuôi, nhóm các tập giao nhau, xử lý tăng dần. Nếu ID phụ thuộc yêu cầu nằm ngoài scope thì chặn trước đọc. Không kéo chương sau ngoài cuối scope chỉ vì thay tail cuối.
- [ ] **Step 4.** Test không trùng finding khi reset streak, nhiều cảnh báo không tạo job, từ đa nghĩa không thay đồng loạt, phát hiện stale bị chặn thay vì bỏ im lặng.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python -m pytest -q tests/test_qa_queue.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'src/dich_truyen_agent/qa_queue.py src/dich_truyen_agent/qa.py src/dich_truyen_agent/models.py tests/test_qa_queue.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "feat(qa): group confirmed content defects and dependencies" -- $paths
```

### Task 15: Giao dịch sửa đa chương và khôi phục

**Files:**
- Create: `src/dich_truyen_agent/qa_transaction.py`
- Modify: `src/dich_truyen_agent/workspace.py`, `src/dich_truyen_agent/storage.py`
- Test: `tests/test_qa_transaction.py` (mới)

**Interfaces:**
- Consumes: T14 danh sách job. Dùng atomic_write_text, atomic_write_yaml, sha256_file và quy tắc đường dẫn của workspace.
- Produces: begin_revision(root: Path, group: dict, replacements: dict[int,str]) -> str, commit_revision(root: Path, revision: str) -> None, recover_revision(root: Path) -> str, repair_pending(root: Path) -> bool. Trạng thái clean/pending/committed/rolled_back/blocked.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_qa_transaction.py`.

```python
def test_crash_cannot_publish_partial(revision_case):
    r = revision_case(crash="after_first_text", external_edit=True)
    assert r["status"] == "blocked"
    assert r["external_preserved"] and not r["exportable"]
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_qa_transaction.py::test_crash_cannot_publish_partial`. Kỳ vọng RED do chưa có hợp đồng T15.
- [ ] **Step 3.** Fixture trong tmp_path có hai chương cùng nhóm, dùng failpoint giống promotion. Riêng journal sửa theo scope/epoch dưới reports và backup nội bộ content-addressed, loại symlink/junction. Ghi trước/sau từng đích cùng hash, khóa phê duyệt trước ghi, ghi state cuối. Đối chiếu tập đích khi crash, chỉ roll-forward hoặc rollback cả nhóm nếu tất cả hash thuộc giao dịch. Không dùng rename từng file để suy ra nguyên tử cả nhóm.
- [ ] **Step 4.** Test crash mọi biên ghi, thiếu backup, symlink, hash thứ ba, sau commit trước pointer, run mới nhận pending. Rollback phải còn đòi QA mới.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python -m pytest -q tests/test_qa_transaction.py tests/test_workspace.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'src/dich_truyen_agent/qa_transaction.py src/dich_truyen_agent/workspace.py src/dich_truyen_agent/storage.py tests/test_qa_transaction.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "feat(repair): journal versioned multi-chapter changes" -- $paths
```

### Task 16: Chặn mọi đường vượt QA

**Files:**
- Modify: `src/dich_truyen_agent/checkpoints.py`, `src/dich_truyen_agent/export.py`, `src/dich_truyen_agent/workspace.py`, `src/dich_truyen_agent/orchestrator/graph.py`, `src/dich_truyen_agent/orchestrator/workspace_ops.py`
- Test: `tests/test_qa_revision_gate.py` (mới)

**Interfaces:**
- Consumes: T15 repair_pending(root: Path) -> bool. check_gate thường và strict, approve_current_qa, _compute_qa_evidence_hashes.
- Produces: qa_revision_evidence(root: Path) -> dict[str,str] trong checkpoints.py. Trả rỗng khi thật sự legacy, ném ValueError nếu marker bắt buộc bị thiếu hoặc pending. Người gọi chuyển thành OperationStatus.BLOCKED.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_qa_revision_gate.py`.

```python
def test_pending_blocks_all_paths(gate_case):
    blocked = gate_case(pending=True, old_approval=True)
    assert set(blocked) == {"translate","promote","approve","export","orchestrate"}
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_qa_revision_gate.py::test_pending_blocks_all_paths`. Kỳ vọng RED do chưa có hợp đồng T16.
- [ ] **Step 3.** Fixture clone có approval hợp lệ trước sửa, gọi cả đường check_gate và check_orchestrator_gate. Thêm dấu phiên bản bắt buộc vào state đã có easy, digest ledger, policy, glossary và qa-repair.yaml vào evidence cùng state/catalog/report/scope/translations. Kiểm lại trước nhánh qa_node dùng gate sẵn có. Chặn direct promote-chapter thay thế chương bị chặn, không cản khôi phục dưới lock.
- [ ] **Step 4.** Test state mới thiếu ledger, cờ đã xóa, approval stale sau sửa, export gọi trực tiếp, -y không qua warning, workspace cũ còn hợp lệ. Kiểm hồi quy tests/test_checkpoints.py và tests/test_orchestrator_qa_export.py.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python -m pytest -q tests/test_qa_revision_gate.py tests/test_checkpoints.py tests/test_orchestrator_qa_export.py tests/test_export.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'src/dich_truyen_agent/checkpoints.py src/dich_truyen_agent/export.py src/dich_truyen_agent/workspace.py src/dich_truyen_agent/orchestrator/graph.py src/dich_truyen_agent/orchestrator/workspace_ops.py tests/test_qa_revision_gate.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "fix(gates): bind repair evidence to approval and export" -- $paths
```

### Task 17: Hai vòng sửa sau lưu và đường nhập thủ công

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/final_qa.py`
- Modify: `src/dich_truyen_agent/orchestrator/graph.py`, `src/dich_truyen_agent/orchestrator/orchestrator.py`, `src/dich_truyen_agent/qa.py`
- Test: `tests/test_final_qa.py` (mới)

**Interfaces:**
- Consumes: T04 lưu epoch, T11 repair_candidate, T14 build_queue, T15 giao dịch, T16 qa_revision_evidence.
- Produces: run_final_qa(root: Path, ctx: dict, *, mode: str, manifest: Path | None = None) -> dict, validate_manual_manifest(root: Path, manifest: Path, group: dict) -> dict[int,str]. Trả status, report_path, rounds, error_code và repair_digest.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_final_qa.py`.

```python
def test_two_rounds_survive_resume(final_case):
    r = final_case(new_dependent_error=True, pause_after=1, resume=True)
    assert r["rounds"] == 2 and r["status"] == "blocked"
    assert r["error_code"] == "needs_repair"
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_final_qa.py::test_two_rounds_survive_resume`. Kỳ vọng RED do chưa có hợp đồng T17.
- [ ] **Step 3.** Fixture có lỗi mới sau mỗi vòng. Tại qa_node sau gate check, quét ban đầu, chạy queue nếu được phép. Tối đa hai vòng §5.6, không lặp lỗi không tiến triển. Cập nhật trên overlay, xác minh cả nhóm rồi commit, quét lại toàn phạm vi. Agy kiểm phần phụ thuộc thuần agy, tuyệt đối không gửi sang Gemma. Thiếu ngữ cảnh thì giữ bản gốc. Với manifest do người dùng cung cấp chỉ nhận khi blocked nội dung, kiểm hash/ID/path/quyền và chạy xác minh không cấp thêm lượt tự sửa.
- [ ] **Step 4.** Test report-only và warning-only zero calls, nhóm easy/agy bị giữ toàn bộ nếu chương agy lỗi, chỉnh tay ngoài staging hoặc stale hash bị chặn, manual hợp lệ không reset budget, quota giữa hai vòng, không nối chế độ sửa vào export.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python -m pytest -q tests/test_final_qa.py tests/test_qa.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'src/dich_truyen_agent/orchestrator/final_qa.py src/dich_truyen_agent/orchestrator/graph.py src/dich_truyen_agent/orchestrator/orchestrator.py src/dich_truyen_agent/qa.py tests/test_final_qa.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "feat(qa): run bounded final repair and verified manual recovery" -- $paths
```

### Task 18: Graph auto, seed và resume theo epoch

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/graph.py`, `src/dich_truyen_agent/orchestrator/orchestrator.py`, `src/dich_truyen_agent/orchestrator/workspace_ops.py`, `src/dich_truyen_agent/orchestrator/book_router.py`, `src/dich_truyen_agent/orchestrator/hybrid.py`
- Test: `tests/test_auto_orchestration.py` (mới)

**Interfaces:**
- Consumes: T01–T06 chọn tuyến, T13 run_easy_chapter/recover_easy_boundary và T17 run_final_qa. Dùng orchestrator_support.build_crawl_approved_workspace và MockRunner làm fixture.
- Produces: resolve_translation_route(state: BookOrchestratorState, config: OrchestratorConfig, ctx: dict) -> dict trong book_router.py. Ghi effective_engine và trạng thái pha vào checkpoint. Trả quyền cho vòng agy sẵn có sau khi easy khóa.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_auto_orchestration.py`.

```python
def test_resume_after_confirmation(graph_case):
    r = graph_case(stop="confirmation_pending", override="agy")
    assert r["confirmed_calls"] == 1 and r["promoted_at_boundary"] == 1
    assert r["next_engine"] == "agy"
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_auto_orchestration.py::test_resume_after_confirmation`. Kỳ vọng RED do chưa có hợp đồng T18.
- [ ] **Step 3.** Nối tại translate_node sau crawl/metadata. Tách việc chạy 3 seed thành đoạn tuần tự dùng native runner và promotion hiện có. Probe clone cô lập từ đúng vị trí, cùng seed một lần, không merge ngược, dịch lại chính thức, không đếm probe. Dùng trạng thái requested/effective/locked. Resume áp dụng override sau khôi phục biên, giữ counters nếu không đổi epoch, giữ agy trên run sau cùng scope. Không khởi động llama cho hard hoặc QA report. Cấm clone vượt scope và đóng server thuộc run. Trong T18 dùng artifact fixture và loader được tiêm. T21 thay loader bằng load_calibration đã kiểm fingerprint ở runtime. Không gọi ngược từ src sang tools.
- [ ] **Step 4.** Test chờ quota ở probe, start-at translate và QA, seed=0, run cũ, hot switch ở chương 41, resume tự động không mở khóa, --engine hybrid chủ động sau khóa dùng đúng profile, preflight model thiếu và không ép cloud nếu GPU hỏng.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python -m pytest -q tests/test_auto_orchestration.py tests/test_orchestrator_matrix_resume.py tests/test_orchestrator_translation_graph.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'src/dich_truyen_agent/orchestrator/graph.py src/dich_truyen_agent/orchestrator/orchestrator.py src/dich_truyen_agent/orchestrator/workspace_ops.py src/dich_truyen_agent/orchestrator/book_router.py src/dich_truyen_agent/orchestrator/hybrid.py tests/test_auto_orchestration.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "feat(orchestrator): route books through seed probe and atomic handoff" -- $paths
```

### Task 19: Công khai CLI và hướng dẫn đồng bộ

**Files:**
- Modify: `src/dich_truyen_agent/cli.py`, `src/dich_truyen_agent/orchestrator/models.py`, `.harness/source/guides/shared-main-agent.md`, `.harness/source/skills/orchestrate-book.md`, `.harness/source/skills/check-translation.md`, `README.md`, `ARCHITECTURE.md`, `AGENTS.md`, `CLAUDE.md`, `.agents/skills/ag-orchestrate-book/SKILL.md`, `.agents/skills/ag-check-translation/SKILL.md`, `.claude/skills/cc-orchestrate-book/SKILL.md`, `.claude/skills/cc-check-translation/SKILL.md`, `.codex/skills/codex-orchestrate-book/SKILL.md`, `.codex/skills/codex-check-translation/SKILL.md`, `.opencode/skill/oc-orchestrate-book/SKILL.md`, `.opencode/skill/oc-check-translation/SKILL.md`
- Test: `tests/test_orchestrator_cli.py` (bổ sung)

**Interfaces:**
- Consumes: T01 policy, T17 manifest, T18 graph và resume, tools/sync_harness_adapters.py.
- Produces: Mở rộng parser orchestrate và mapping start/resume. Bổ sung các cờ §3 và §5.4–5.6. Cung cấp argv_policy(args: list[str]) -> dict là helper trong test dùng parser thật và spy cấu hình.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_orchestrator_cli.py`.

```python
def test_auto_cli(argv_policy):
    p = argv_policy(["--engine","auto","--hybrid-qa-mode","full"])
    assert p["requested_engine"] == "auto" and p["qa_mode"] == "full"
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_orchestrator_cli.py::test_auto_cli`. Kỳ vọng RED do chưa có hợp đồng T19.
- [ ] **Step 3.** Giữ None cho đầu vào không truyền, áp dụng default theo phase. Cho phép --qa-repair-manifest chỉ với --start-at qa --stop-after qa trên nhóm bị chặn. Cấm ép sửa ở engine/profile cũ. Cập nhật hướng dẫn ví dụ, exit codes, rollback, scope và thông báo thiếu hiệu chuẩn. Sinh adapter bằng tool, không sửa output bằng tay.
- [ ] **Step 4.** Kiểm --help, invalid combinations, -y, JSON không rò dữ liệu, resume không lấy lại env. Chạy đồng bộ và thêm các output của tool thuộc task vào cùng commit.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python tools/sync_harness_adapters.py
uv run --offline --frozen python tools/sync_harness_adapters.py --check
uv run --offline --frozen python -m pytest -q tests/test_orchestrator_cli.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'src/dich_truyen_agent/cli.py src/dich_truyen_agent/orchestrator/models.py .harness/source/guides/shared-main-agent.md .harness/source/skills/orchestrate-book.md .harness/source/skills/check-translation.md README.md ARCHITECTURE.md AGENTS.md CLAUDE.md .agents/skills/ag-orchestrate-book/SKILL.md .agents/skills/ag-check-translation/SKILL.md .claude/skills/cc-orchestrate-book/SKILL.md .claude/skills/cc-check-translation/SKILL.md .codex/skills/codex-orchestrate-book/SKILL.md .codex/skills/codex-check-translation/SKILL.md .opencode/skill/oc-orchestrate-book/SKILL.md .opencode/skill/oc-check-translation/SKILL.md tests/test_orchestrator_cli.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "feat(cli): expose opt-in auto and easy policies with repair controls" -- $paths
```

## IV. Benchmark và nghiệm thu

### Task 20: Manifest 85 chương và clone không đọc xuyên dải khóa

**Files:**
- Create: `tools/hybrid_benchmark/v2120/manifest.py`, `tools/hybrid_benchmark/v2120/workspace.py`, `tools/hybrid_benchmark/v2120/__init__.py`
- Test: `tests/test_v2120_manifest.py` (mới)

**Interfaces:**
- Consumes: T02 allowed_ids, quy tắc và đường dẫn tools/hybrid_benchmark/workspace.py. Không gọi _prefix hoặc _gate toàn sách trên corpus bị che.
- Produces: suite() -> tuple[dict,...], authorize_read(book: str, chapter: int, kind: str, phase: str, locks: dict) -> bool, prepare_slice(source: Path, root: Path, spec: dict, locks: dict) -> Path. Mỗi spec có book, group, start, end, predecessor, snapshot theo §8.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_v2120_manifest.py`.

```python
def test_manifest_and_sealed_source():
    sizes = Counter()
    for s in suite():
        sizes[s["group"]] += s["end"]-s["start"]+1
    assert sizes == {"dev":15,"eval":15,"cross":15,"continuous":40}
    assert not authorize_read("gou-zai-chu-sheng-mo-men-dang-ren-cai",1100,"raw","dev",{})
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_v2120_manifest.py::test_manifest_and_sealed_source`. Kỳ vọng RED do chưa có hợp đồng T20.
- [ ] **Step 3.** Tạo suite v2120 riêng. So hash ghi sẵn giữa state và approval với vùng đóng, chỉ xác minh byte của file được phép. Dựng clone benchmark giới hạn truy cập có tiền nhiệm và đánh số gốc, chứng cứ phê duyệt riêng theo phạm vi, không giả lập checkpoint production. Lọc term và dữ liệu sau snapshot, không dùng full prefix, không ghi nguồn, kiểm tra root/overlap/junction và ID trùng. Không sửa manifest v2113.
- [ ] **Step 4.** Test read spy chặn đọc kể cả hash file thô 1100–1139, dải cũ, snapshot tương lai, sai predecessor, đổi lock, thiếu nhãn và mở lẻ. Đo 10/20 lookahead trên chuỗi CPU liên tục ngoài mẫu khóa, không qua biên.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python -m pytest -q tests/test_v2120_manifest.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'tools/hybrid_benchmark/v2120/manifest.py tools/hybrid_benchmark/v2120/workspace.py tools/hybrid_benchmark/v2120/__init__.py tests/test_v2120_manifest.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "feat(benchmark): isolate v2120 slices and sealed continuous set" -- $paths
```

### Task 21: Hiệu chuẩn CPU có thể tái lập

**Files:**
- Create: `tools/hybrid_benchmark/v2120/calibrate.py`, `src/dich_truyen_agent/orchestrator/calibration.py`
- Modify: `src/dich_truyen_agent/orchestrator/book_router.py`
- Test: `tests/test_v2120_calibration.py` (mới)

**Interfaces:**
- Consumes: T02 extract_windows, T03 fit_anchors và classify, T20 suite/authorize_read.
- Produces: calibrate(books: Path, root: Path) -> dict, load_calibration(path: Path, expected_digest: str) -> dict trong orchestrator/calibration.py. Trả anchors, weights, feature_version, folds, exclusions_digest, model_fingerprint, digest.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_v2120_calibration.py`.

```python
def test_calibration_is_stable(calibration_case):
    a = calibration_case(order="normal")
    b = calibration_case(order="reverse")
    assert a["digest"] == b["digest"] and len(a["folds"]) == 4
    assert a["cross_reads"] == 0
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_v2120_calibration.py::test_calibration_is_stable`. Kỳ vọng RED do chưa có hợp đồng T21.
- [ ] **Step 3.** Fixture hai mốc giả tên khác nhau và 3 sách cross. Phân tách trước khi đọc, đếm theo tiến độ toàn scope. Đánh giá từng phần tư bị loại, từng nhóm đặc trưng, drift và tỉ lệ uncertain. Ghi JSON chuẩn hóa, khóa E/H và profile tokenizer. Dùng artifact riêng có digest được pin cho auto, kiểm model/quant/LoRA và từ điển. Thiếu hoặc đổi fingerprint chặn auto. Không yêu cầu calibration cho agy tường minh. Cho phép --engine auto tìm file qua DICH_TRUYEN_DIFFICULTY_CALIBRATION, so sánh digest DICH_TRUYEN_DIFFICULTY_DIGEST ở run mới và pin digest vào policy của run. Không tự tìm file khác khi resume.
- [ ] **Step 4.** Test đổi slug giữ điểm, hoán đổi thứ tự không ảnh hưởng, khóa sai, không thể lách bằng copy workspace, dữ liệu ít, điểm mốc không đạt không cho phép phát hành auto.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python -m pytest -q tests/test_v2120_calibration.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'tools/hybrid_benchmark/v2120/calibrate.py src/dich_truyen_agent/orchestrator/calibration.py src/dich_truyen_agent/orchestrator/book_router.py tests/test_v2120_calibration.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "feat(benchmark): calibrate CPU features without touching held-out books" -- $paths
```

### Task 22: Chấm mù và so sánh hai mode trên cùng bản D

**Files:**
- Create: `tools/hybrid_benchmark/v2120/grading.py`, `tools/hybrid_benchmark/v2120/detection.py`
- Test: `tests/test_v2120_grading.py` (mới)

**Interfaces:**
- Consumes: T09 ID vùng, T10 findings, T13 D/L/H0, T17 H, T20 manifest. Tham chiếu tools/hybrid_benchmark/grading.py, score.chapter_score.
- Produces: needs_judge(a: dict, b: dict) -> bool, rate(product: dict, label: str) -> dict và detection_metrics(gold: list[dict], found: list[dict]) -> dict. Trả tp, fp, fn, precision, recall và tập ID ghép.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_v2120_grading.py`.

```python
def test_empty_recall_is_unknown():
    assert detection_metrics([],[])["recall"] is None
    rating = {"errors":0,"findings":[],"brackets_ok":True,"values":[8]*5}
    assert needs_judge(rating,{**rating,"brackets_ok":False})
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_v2120_grading.py::test_empty_recall_is_unknown`. Kỳ vọng RED do chưa có hợp đồng T22.
- [ ] **Step 3.** Niêm phong D trước sửa. Hai mode chỉ phát hiện trên cùng D, khóa cả hai rồi so với gold do hai phiên chấm toàn văn độc lập và judge khi cần. Ghép 1:1 tối đa theo overlap, hòa theo ID, giữ vùng thiếu điểm. Báo raw Gemma và pipeline riêng. Blind ID mới, tách vai trò, gộp hash giống nhau. Chấm L0,L,H0,H,A, dùng 25/25/20/15/15. Chấp nhận false là kết quả, phân xử khác lỗi/ngoặc/note hoặc lệch ≥1. Nhãn note theo manifest. Cấm đưa chấm mù vào điều khiển.
- [ ] **Step 4.** Test findings trùng, lỗi vừa sửa mất khỏi H vẫn tồn tại trong D, phiếu cùng reviewer, baseline mất ngoặc vẫn có điểm, H mất ngoặc trượt, 1453 hợp lệ, judge có phán quyết riêng cho thông báo.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python -m pytest -q tests/test_v2120_grading.py tests/test_hybrid_benchmark_grading.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'tools/hybrid_benchmark/v2120/grading.py tools/hybrid_benchmark/v2120/detection.py tests/test_v2120_grading.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "feat(benchmark): measure detector recall and blind repair quality" -- $paths
```

### Task 23: Runner, receipt, khóa mở và quyết định

**Files:**
- Create: `tools/hybrid_benchmark/v2120/run.py`, `tools/hybrid_benchmark/v2120/evidence.py`, `tools/hybrid_benchmark/v2120/score.py`, `tools/hybrid_benchmark/v2120/lifecycle.py`
- Test: `tests/test_v2120_evidence.py` (mới)

**Interfaces:**
- Consumes: T18 đường thật, T20 clone, T21 calibration, T22 rate/detection_metrics. Dùng input_digest, invocation_id và record lifecycle từ tools/hybrid_benchmark/evidence.py làm mẫu.
- Produces: run_slice(spec: dict, branch: str, policy: dict, root: Path) -> dict, validate_receipt(receipt: dict, locks: dict) -> None, passes(metrics: dict) -> bool, freeze(root: Path) -> str và release(root: Path) -> dict. lifecycle.py giữ require_open(group: str, locks: dict) -> None.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_v2120_evidence.py`.

```python
def test_thresholds(metric_case):
    m = metric_case(local=7.5, hybrid=8, agy=9, cost_ratio=.15, throughput_ratio=.90)
    assert passes(m)
    for key,value in [("cost_ratio",.15001),("hybrid",7.99),("errors",1),("complete",False)]:
        assert not passes({**m,key:value})
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_v2120_evidence.py::test_thresholds`. Kỳ vọng RED do chưa có hợp đồng T23.
- [ ] **Step 3.** Fixture metric_case mặc định đầy đủ dữ liệu hợp lệ. Chạy đường thật từ cùng input, so L0/easy/A theo nguồn và hashes, tính H sau toàn bộ QA. Thu late repair kể cả token lỗi và chờ riêng. Lưu riêng quyết định router trước khi thấy điểm. Tổng token inclusive và CJK/s theo §9. Chọn mode theo §8, freeze một ứng viên, khóa mở eval/cross và phụ lục continuous. Không cho chạy lại sau khi lộ nhãn, trừ resume phần thiếu đúng fingerprint. Không ghi đè vote cũ.
- [ ] **Step 4.** Test ratio of sums, unknown usage, cache double count, quá ngưỡng dù làm tròn, thiếu L, local_failed và not_measured đều không mở continuous theo §9, cross chọn agy được miễn đúng cổng, cost-only opt-in, khóa bị sửa, không gộp điểm các sách.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python -m pytest -q tests/test_v2120_evidence.py tests/test_hybrid_benchmark_score.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'tools/hybrid_benchmark/v2120/run.py tools/hybrid_benchmark/v2120/evidence.py tools/hybrid_benchmark/v2120/score.py tools/hybrid_benchmark/v2120/lifecycle.py tests/test_v2120_evidence.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "feat(benchmark): gate v2120 with verified operational evidence" -- $paths
```

### Task 24: CLI benchmark và chốt kiểm thử offline

**Files:**
- Create: `tools/hybrid_benchmark/v2120/cli.py`
- Test: `tests/test_v2120_cli.py` (mới)

**Interfaces:**
- Consumes: T20–T23 suite(), calibrate(), run_slice(), freeze(), release().
- Produces: main(argv: list[str] | None = None) -> int cho python -m tools.hybrid_benchmark.v2120.cli. Các stage và output cố định trong phần vận hành cuối kế hoạch.

- [ ] **Step 1.** Thêm test RED sau vào `tests/test_v2120_cli.py`.

```python
def test_no_premature_open(cli_case):
    assert cli_case("continuous", locked=True) == 3
    assert cli_case("offline-check", locked=True) == 0
    assert cli_case("eval", locked=True) == 3
```

- [ ] **Step 2.** Chạy `uv run --offline --frozen python -m pytest -q tests/test_v2120_cli.py::test_no_premature_open`. Kỳ vọng RED do chưa có hợp đồng T24.
- [ ] **Step 3.** Fixture inject runner giả, root tạm, mock chuỗi nhận receipt và vai trò chấm qua agy native. Cấm mode real trong offline-check, chỉ cho phép root dưới .tmp-bench/v2120 với sách thật chỉ đọc. Kiểm tra calibration trước auto, ghi sự kiện trước mở, digest từng stage. Ghi báo cáo JSON không nội dung chương. Đóng tiến trình theo ownership, pause khi thiếu quota và không gọi lại lượt đã có bằng chứng.
- [ ] **Step 4.** Test toàn ma trận synthetic, phase exit 2/3, giả mạo config, đường dẫn lồng nhau. Chạy bộ offline đầy đủ ở phần cuối trước commit. Không commit artifact từ fixture.
- [ ] **Step 5.** Chạy kiểm tra dưới đây, yêu cầu exit 0 và không có test trượt.

```powershell
uv run --offline --frozen python -m pytest -q tests/test_v2120_cli.py
```

- [ ] **Step 6.** Kiểm diff và commit riêng phần đã đạt.

```powershell
$paths = 'tools/hybrid_benchmark/v2120/cli.py tests/test_v2120_cli.py'.Split(' ')
git add -- $paths
git diff --cached --check -- $paths
git commit -m "feat(benchmark): orchestrate isolated v2120 acceptance stages" -- $paths
```

## Thẩm định offline bắt buộc tại T24

Trước commit T24, kiểm tra thêm toàn tuyến bằng runner giả. Tạo fixture 41 chương easy liên tiếp (seed=0) bằng `tests/orchestrator_support.py` và thêm test sau trong `tests/test_v2120_cli.py`. Fixture `run_flow` đi qua graph thật, giả hai mốc trượt có cứu thành công và hai đoạn xác nhận trượt. Cấy lỗi có thể sửa đã xác minh vào sổ QA ở chương 12 tại pha kiểm tra cuối, độc lập với ba đoạn xác nhận, tạm dừng sau ghi bản sửa đầu tiên rồi resume. Audit phải không bị chạy lại. Không thay đổi bất kỳ file nào của sách thật.

```python
def test_repair_after_handoff_does_not_reset_route(run_flow):
    result = run_flow(chapters=41, audit_failures=[20,40],
                      confirmation_failures=2, late_error=12,
                      crash="after_first_text", resume=True)
    assert result["engine_by_chapter"][41] == "agy"
    assert result["audit_ids"] == [20,40]
    assert result["committed_repairs"] == [12]
    assert result["old_approval_valid"] is False
    assert result["pending"] is False
    assert result["qa_errors"] == 0
```

- [ ] Từ working tree triển khai, chạy bộ lệnh sau. Dừng khi có mã thoát khác 0. Phân biệt skip cần GPU với lỗi, ghi số thật. Không chạy trên sách thật trong pytest.

```powershell
uv lock --check --offline
uv run --offline --frozen python -m pytest -q
uv run --offline --frozen ruff check src tests main.py tools/hybrid_benchmark/v2120 tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run --offline --frozen ruff format --check src tests main.py tools/hybrid_benchmark/v2120 tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run --offline --frozen python tools/sync_harness_adapters.py --check
uv run --offline --frozen python tools/check_privacy_hygiene.py
git diff --check
```

- [ ] Đảm bảo T01–T24 có commit theo đường dẫn, không thay đổi ngoài phạm vi và không có artifact riêng tư trong index. Ghi commit của ứng viên và môi trường khi đo. Không bump phiên bản phát hành hoặc đổi mặc định tự động. Nếu offline chưa đạt, không chạy acceptance.

## Vận hành nghiệm thu sau khi có CLI T24

Các lệnh sau là giao diện cần xây, chưa tồn tại tại commit thiết kế. Một root duy nhất cho cả chuỗi. Chỉ thực thi sau khi hoàn thành phần code và được phép chạy từng đợt tương ứng. Lệnh ghi trạng thái bền vững, chỉ chạy tiếp khi exit 0 và kết quả ngữ nghĩa của bước cho phép. Exit 2 chờ duyệt/quota, 3 bị chặn, 1 lỗi. Chạy lại cùng lệnh sau khi khôi phục chỉ tiếp tục phần còn thiếu đã xác minh, không mở lại tập đã tiêu thụ.

```powershell
$bench = 'tools.hybrid_benchmark.v2120.cli'
$root = '.tmp-bench/v2120'
```

### Task 25: Khóa đầu vào và đo CPU

**Files:** T20–T24, ghi riêng `.tmp-bench/v2120/manifest.json`, `calibration.json` và `offline.json` dưới cùng root. Không thêm artifact vào Git.

**Interfaces:** CLI `prepare` chỉ đọc metadata và đầu vào được phép, `calibrate` tạo artifact T21, `offline-check` xác minh cô lập và fixture.

- [ ] Chạy `uv run --offline --frozen python -m $bench --root $root prepare --books books`. Xác nhận 15 dev + 15 eval + 15 cross + 40 continuous theo đúng bảng §8. Băm metadata từ state cho nhóm chưa mở. Không lấy nhãn bằng model trong bước này.
- [ ] Chạy `uv run --offline --frozen python -m $bench --root $root calibrate --books books`. Tác vụ cô lập trả số tổng hợp, số loại trừ, độ ổn định bốn fold và digest. Không lộ nội dung vào hội thoại. Dừng nếu không có hai mốc phân biệt được. Đặt đường dẫn và digest từ artifact đã xác minh cho auto theo T21.
- [ ] Chạy `uv run --offline --frozen python -m $bench --root $root offline-check`. Kỳ vọng `offline_ok=true`, `gpu_measured=false`, không đọc vùng khóa. Báo kết quả và chi phí dự kiến theo số lượt, chưa ước tính quota bằng token. Chờ xác nhận đợt dev trước GPU.

### Task 26: Đo dev và khóa ứng viên

**Files:** T22–T24, thư mục riêng `.tmp-bench/v2120/dev/` và `.tmp-bench/v2120/freeze.json`.

**Interfaces:** `dev` gọi run_slice và grading theo từng dải, `freeze` kiểm digest và lựa chọn mode. CLI tự gửi bundle mù bằng phiên agy native cô lập, không đưa chương cho main agent.

- [ ] Sau xác nhận GPU, chạy `uv run --offline --frozen python -m $bench --root $root dev`. Khóa nhãn từ nguồn bằng tác vụ riêng trước khi sinh. Dùng Cẩu Tại 4–8, 670–674, 1450–1454. Đo lần lượt các biến thể §8, giữ glossary, prompt ngoài biến, tail và sampler cố định khi cô lập. So QA trên D rồi chạy hai mode độc lập có Auto Repair. Kỳ vọng receipt và vote đúng digest cho từng sản phẩm, không dùng lại probe cũ.
- [ ] Kiểm tra các ca bracket 1450, lời tác giả 1453, độ phủ full, token và CJK/s hai mode, lỗi phát hiện thô và lỗi đã xác nhận, H0 so với H. Chọn theo §8. Không đạt chất lượng thì dừng ở dev. Khi kết thúc đợt, báo trạng thái server đã sở hữu.
- [ ] Chạy `uv run --offline --frozen python -m $bench --root $root freeze`. Chỉ niêm phong nếu đúng đắn và chất lượng đạt. Ghi mã nguồn, fingerprint model/quant/LoRA/MTP, artifact, tokenizer, policy, QA mode, hạn mức, digest D và chấm, nhãn 45 đã khóa bởi tác vụ chỉ đọc nguồn. Khóa eval/cross trước khi xem kết quả. Không đọc hoặc gán nhãn bằng nội dung dải 40.
- [ ] Báo quyết định và xin xác nhận riêng cho đợt đo độc lập. Không sửa cấu hình giữa các lượt đã khóa.

### Task 27: Nghiệm thu 45 chương và 40 chương liên tục

**Files:** T22–T24, báo cáo riêng dưới `.tmp-bench/v2120/`. Báo cáo công khai duy nhất `docs/benchmarks/2026-12-28-v2120-easy-hybrid-acceptance.md` ghi ngày đo thật và commit trong nội dung, kể cả khi phải dừng sớm.

**Interfaces:** `eval` đo cả eval và cross, `continuous` xác minh receipt vòng chính, `report` chỉ đọc bằng chứng, không tự mở thêm nhóm.

- [ ] Sau xác nhận, chạy `uv run --offline --frozen python -m $bench --root $root eval`. Cẩu Tại 100–104, 800–804, 1400–1404. Khai Cục 4–8, Mạt Nhật 300–304, Thuật Sư 600–604. Lưu lựa chọn auto trước điểm, dùng probe clone riêng khi cần. Đo cả easy cưỡng bức trên từng sách và A/L0 mới, không lấy A làm local. Dừng runner thuộc đợt và báo trạng thái.
- [ ] Chạy `uv run --offline --frozen python -m $bench --root $root report`. Nếu `main_45_pass=false` hoặc incomplete, không mở 40, chuyển thẳng sang ghi báo cáo. Không bù chéo. Nếu chỉ trượt token thì chỉ được đề xuất opt-in theo §9. Nếu đạt, báo kết quả và chờ xác nhận riêng cho GPU đợt continuous.
- [ ] Khi đủ cả hai điều kiện, chạy `uv run --offline --frozen python -m $bench --root $root continuous`. Ghi mở, xác minh hash mới và niêm phong nhãn trước sinh. Cẩu Tại 1100–1139, tiền nhiệm và snapshot 1099. Một run cho mỗi nhánh. Xác minh mốc 1119, 1139 và xác nhận bổ sung nếu có. Không ngụy tạo hai lần trượt. Kiểm chương 41 bằng fixture ngoài số đo. Báo khi server do run sở hữu đã dừng.
- [ ] Chạy lại `uv run --offline --frozen python -m $bench --root $root report` nếu đã đo continuous. Ghi trạng thái quan sát được, nhóm trượt, thiếu số liệu, W/T/L, điểm và lỗi/1.000 CJK, precision/recall, tác động H0→H, token từng phần và toàn hành trình, thời gian hoạt động/chờ, cảnh báo làm dừng, transfer thực tế hay chỉ fixture. Không đưa nội dung sách vào báo cáo. Nếu chưa đủ bằng chứng ghi rõ chưa nghiệm thu.
- [ ] Kiểm hygiene và commit riêng báo cáo khi đã có kết quả thật.

```powershell
uv run --offline --frozen python tools/check_privacy_hygiene.py
git add -- docs/benchmarks/2026-12-28-v2120-easy-hybrid-acceptance.md
git diff --cached --check
git commit -m "docs(benchmark): record v2.12 measured scope and release decision" -- docs/benchmarks/2026-12-28-v2120-easy-hybrid-acceptance.md
```

## Đối chiếu hoàn tất

| Thiết kế | Task chịu trách nhiệm | Bằng chứng |
|---|---|---|
| §1–3 tương thích và quyền chọn | 01, 04, 05, 18, 19 | Ma trận CLI, run cũ, model và quota |
| §4 phân loại, probe | 02, 03, 06, 18, 20, 21, 25 | Mốc, fold, giới hạn đọc và quyết định trước điểm |
| §5.1–5.3 dịch | 07–08, 11, 13 | Prompt, tên, payload, slot, thứ tự và overlay |
| §5.4–5.5 hậu kiểm trước lưu | 09–13, 22, 26 | Độ phủ, chống hồi quy, D/L/H0 |
| §5.6 sửa hồi tố | 14–19, 23 | Giao dịch, QA mới, đường thủ công và H |
| §6 giám sát và phục hồi | 04–05, 12–13, 18, 27 | Hai lần trượt, xác nhận, override đúng biên |
| §7–9 đánh giá và phát hành | 20–27 | Receipt, nhãn, vote mù, 45 trước 40 |
| §10 kiểm chứng | 01–27 | Kiểm thử theo task, bộ offline và báo cáo thật |
