# Design: Cấu Hình & Phân Giải Model Theo Pha Cho Orchestrator

- **Ngày tạo:** 2026-09-27
- **Tác giả:** Antigravity / Pair Programming
- **Trạng thái:** Chờ phê duyệt (Pending Implementation Plan)
- **Mục tiêu:** Cho phép chỉ định model khác nhau cho các phase trong orchestrator, lưu trong `.env`, mặc định `gemini-3.8-flash-high` cho `init-book`/`crawl` và `gemini-3.8-flash-medium` cho `translate`.

---

## 1. Bối cảnh & Mục tiêu

### 1.1. Bối cảnh
Kết quả benchmark thực nghiệm ngày 2026-09-27 trên 3 chương tiểu thuyết *Tiên Phủ Trường Sinh* chứng minh:
- `gemini-3.8-flash-medium` đạt điểm thẩm định chuyên gia **9.39/10** (so với **9.36/10** của `gemini-3.8-flash-high`), câu cú gãy gọn, tốc độ cao và tiết kiệm chi phí token đáng kể.
- Ngược lại, các pha khởi tạo siêu dữ liệu (`init-book`, dịch tên sách/tên tác giả, tìm kiếm tác giả trong trích đoạn giới thiệu) và khắc phục profile cào (`profile_repair` trong `crawl`) đòi hỏi năng lực suy luận phức tạp hơn để không bị sai lệch cấu trúc dữ liệu cốt lõi.

### 1.2. Mục tiêu
1. Hỗ trợ cấu hình model theo vai trò trong `.env`:
   - `DICH_TRUYEN_GLOBAL_MODEL`: Model mặc định cho các pha khởi tạo, dịch metadata và khắc phục crawler (mặc định: `gemini-3.8-flash-high`).
   - `DICH_TRUYEN_TRANSLATION_MODEL`: Model cho pha dịch chương tiểu thuyết (mặc định: `gemini-3.8-flash-medium`).
2. Thiết lập thứ tự ưu tiên phân giải (Cascading Precedence):
   - **Mức 1 (Cao nhất):** Cờ dòng lệnh tường minh CLI (`--agy-model`, `--agy-translation-model`).
   - **Mức 2:** Biến môi trường hệ thống (`DICH_TRUYEN_GLOBAL_MODEL`, `DICH_TRUYEN_TRANSLATION_MODEL`).
   - **Mức 3:** Khai báo trong tệp `.env` tại thư mục gốc dự án.
   - **Mức 4 (Fallback):** Mặc định nội tại (`gemini-3.8-flash-high` cho global, `gemini-3.8-flash-medium` cho translation).
3. Chuẩn hóa ánh xạ phase trong `resolve_model_for_phase` để các node trong đồ thị LangGraph (`init_book_node`, `profile_repair_node`, `chapter_translation_node`) luôn nhận đúng model mong muốn.

---

## 2. Thiết kế Cấu hình Biến Môi Trường

### 2.1. Cập nhật `.env` và `.env.example`
Bổ sung các biến sau vào `.env` và `.env.example`:

```bash
# Model selection for orchestration phases
# Default global model for init-book metadata translation and crawler profile repair
DICH_TRUYEN_GLOBAL_MODEL=gemini-3.8-flash-high

# Default model for chapter translation
DICH_TRUYEN_TRANSLATION_MODEL=gemini-3.8-flash-medium
```

---

## 3. Kiến Trúc Phân Giải & Định Tuyến Model

### 3.1. Phương thức Phân giải Tập trung: `OrchestratorConfig.resolve_models`
Được đặt tại `src/dich_truyen_agent/orchestrator/models.py`:

```python
@classmethod
def resolve_models(
    cls,
    explicit_global: str | None = None,
    explicit_translation: str | None = None,
    env_file: Path | None = None,
) -> tuple[str, str]:
    """Resolve (global_model, translation_model) with cascade precedence:
    CLI explicit -> OS environment variable -> .env file -> fallback defaults.
    """
```

**Chi tiết thuật toán:**
1. Khởi tạo giá trị mặc định:
   - `default_global = "gemini-3.8-flash-high"`
   - `default_translation = "gemini-3.8-flash-medium"`
2. Đọc file `.env` nếu tồn tại:
   - Trích xuất `DICH_TRUYEN_GLOBAL_MODEL`
   - Trích xuất `DICH_TRUYEN_TRANSLATION_MODEL`
3. Đọc biến môi trường hệ thống (`os.environ.get(...)`) để ghi đè giá trị từ file `.env`.
4. Áp dụng cờ CLI tường minh (nếu khác `None`) để ghi đè cấp cao nhất.
5. Trả về cặp `(resolved_global, resolved_translation)`.

### 3.2. Cập nhật CLI: `src/dich_truyen_agent/cli.py`
Trong hàm xử lý lệnh `orchestrate`:
```python
resolved_global, resolved_translation = OrchestratorConfig.resolve_models(
    explicit_global=args.agy_model,
    explicit_translation=args.agy_translation_model,
    env_file=PROJECT_ROOT / ".env",
)

config = OrchestratorConfig(
    ...
    global_model=resolved_global,
    translation_model=resolved_translation,
)
```

### 3.3. Hoàn thiện Ánh xạ Phase: `src/dich_truyen_agent/orchestrator/runners/base.py`
Hàm `resolve_model_for_phase` chịu trách nhiệm cung cấp model chính xác cho từng pha cụ thể:
```python
def resolve_model_for_phase(
    phase: str,
    *,
    global_model: str | None,
    translation_model: str | None,
) -> str | None:
    """Resolve the effective model slug for a given orchestrator phase."""
    if phase in ("translate", "chapter_translation"):
        return translation_model if translation_model is not None else global_model
    # For init-book, metadata translation, crawler profile repair, qa, export:
    return global_model
```

Trong `src/dich_truyen_agent/orchestrator/graph.py`:
Đảm bảo tại `profile_repair_node`, model được resolve bằng `resolve_model_for_phase("profile_repair", ...)`.

---

## 4. Kiểm Thử Tự Động (Testing Strategy)

Tạo test suite toàn diện tại `tests/test_model_resolution.py`:
1. **Test Default Fallbacks:** Khi không có CLI, không có env var, không có `.env` $\rightarrow$ Trả về đúng `("gemini-3.8-flash-high", "gemini-3.8-flash-medium")`.
2. **Test .env File Parsing:** Tạo file `.env` tạm thời chứa giá trị tùy chỉnh $\rightarrow$ Phân giải đúng từ file.
3. **Test Environment Variable Override:** Set `os.environ` $\rightarrow$ Ghi đè thành công giá trị trong `.env`.
4. **Test CLI Flag Highest Precedence:** Truyền cờ CLI tường minh $\rightarrow$ Ghi đè cả biến môi trường lẫn `.env`.
5. **Test Phase Routing:** `resolve_model_for_phase` trả về đúng model cho `chapter_translation` (dùng translation model), `metadata_translation` và `profile_repair` (dùng global model).
