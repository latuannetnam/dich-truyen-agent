import pytest


def test_default_contract():
    from tools.hybrid_benchmark.v2133.golden import fingerprint

    from dich_truyen_agent.orchestrator.final_qa import batch_easy_chapters_for_qa

    rows = [
        {"chapter_id": chapter, "cjk": cjk}
        for chapter, cjk in [(24, 1705), (27, 1895), (28, 1801)]
    ]
    batches = batch_easy_chapters_for_qa(rows)
    assert [[row["chapter_id"] for row in batch] for batch in batches] == [
        [24, 27],
        [28],
    ]
    assert fingerprint({"text": "a", "clock": 3}) != fingerprint(
        {"text": "b", "clock": 3}
    )


# Produced by the f415b4d checkout. The full capture, including raw hashes, is
# archived in .tmp-bench/v2133/parity/a.json.
A_FIELD_HASHES = {
    "batches": "e47b3902d4dc1eb81d97d9f268e7143a361cfaf79b0bb6535af149b973ed05bc",
    "chapter_order": "a615eeaee21de5179de080de8c3052c8da901138406ba71c38c032845f7d54f4",
    "cloud": "57272ef0365e0c28cd5b982f4de8562cb13eff184fb201e104418a3582de83c1",
    "ebook": "d66f72ae063c6fb8694da110f2dabe5287ca28bae787c8de888ad0fc0224a423",
    "glossary": "4ce256a7519daac082172c7784497576f93c31af68cb75790fcb38793502d78d",
    "local": "0e35adb7d1fc808d53b64b98409fb151fa7f42eaf6d147e891e2cfa32654e071",
    "model_order": "d91aacc27928cccf104f0124b6c48b3993d8647afac37594f2f56c75a17e4b2e",
    "qa": "894180dab524badf50377a77d33a982afc1b00eddae0d84e8d4b8cab47fee40b",
    "retry": "b216b2015cc86e7d61b33abf2686cf95e9a90c36c35e561b40fb9cad23809d7a",
    "route": "726d9992caa65270192155ea5617215de397bd9f0c2586a84fbf009747539665",
    "translations": "ee7fe3deedde50dc8776635bbb966ee1ac278d17c5581d7e5e198599fe3e9cde",
}


def test_timestamp_content_is_not_normalized():
    from tools.hybrid_benchmark.v2133.golden import (
        capture_bytes,
        capture_epub_member,
        normalize_qa_report,
    )

    earlier = b"2027-01-01T10:20:30Z"
    later = b"2027-01-01T10:20:31Z"
    chapter = b"<p>" + earlier + b"</p>"
    changed_chapter = chapter.replace(earlier, later)
    assert capture_bytes(earlier)["sha256"] != capture_bytes(later)["sha256"]
    assert (
        capture_epub_member("EPUB/chapter-1.xhtml", chapter)["sha256"]
        != (capture_epub_member("EPUB/chapter-1.xhtml", changed_chapter)["sha256"])
    )

    package = (
        b'<meta property="dcterms:modified">' + earlier + b"</meta>"
        b"<dc:title>" + earlier + b"</dc:title>"
    )
    original = capture_epub_member("EPUB/package.opf", package)
    generated_changed = capture_epub_member(
        "EPUB/package.opf", package.replace(earlier, later, 1)
    )
    title_changed = capture_epub_member(
        "EPUB/package.opf", package.replace(earlier, later)
    )
    assert original["raw_sha256"] != generated_changed["raw_sha256"]
    assert original["sha256"] == generated_changed["sha256"]
    assert original["sha256"] != title_changed["sha256"]

    report = b"generated_at: '" + earlier + b"'\nmessage: '" + earlier + b"'\n"
    assert normalize_qa_report(report) == (
        b"generated_at: '<timestamp>'\nmessage: '" + earlier + b"'\n"
    )


def _run_fixture(tmp_root, mutation):
    from datetime import UTC, datetime
    from io import BytesIO
    import json
    from pathlib import Path
    import re
    from threading import Event
    from types import SimpleNamespace
    from uuid import UUID
    from zipfile import ZipFile

    from dich_truyen_agent import export, qa_transaction
    from dich_truyen_agent.models import BookMetadata, OperationResult, OperationStatus
    from dich_truyen_agent.storage import atomic_write_yaml, load_yaml_model
    from dich_truyen_agent.orchestrator import BookOrchestrator
    from dich_truyen_agent.orchestrator.final_qa import batch_easy_chapters_for_qa
    from dich_truyen_agent.orchestrator.hybrid import HybridTranslationPipeline
    from dich_truyen_agent.orchestrator.models import OrchestratorConfig
    from dich_truyen_agent.orchestrator.runners import agy
    from dich_truyen_agent.orchestrator.runners.llama_server import (
        LocalCompletionResult,
    )
    from test_hybrid_orchestrator import (
        _EasyFakeLocalRunner,
        _FakeManager,
        _make_turn_result,
        _setup_workspace,
    )
    from tools.hybrid_benchmark.v2133.golden import (
        canonical_bytes,
        capture_bytes,
        capture_epub_member,
        normalize_qa_report,
    )

    fixed_run = "00000000-0000-4000-8000-000000000001"
    (tmp_root / "pyproject.toml").touch()
    prose = {
        1: ("林青摇头。", "Lâm Thanh lắc đầu."),
        2: ("林青走进玄月宫。", "Lâm Thanh bước vào Huyền Nguyệt Cung."),
    }
    source = {
        chapter: f"第{chapter}章 測試\n" + chinese * 45
        for chapter, (chinese, _) in prose.items()
    }
    source[3] = "更新通知\n明天加更，感谢第90位盟主。"
    ws = _setup_workspace(tmp_root, source)
    metadata = load_yaml_model(ws / "book.yaml", BookMetadata)
    metadata.translated_title = "Trăng"
    metadata.translated_author = "Tác giả thử"
    atomic_write_yaml(ws / "book.yaml", metadata)
    run_dir = ws / "reports" / "runs" / fixed_run

    def digest(raw):
        return capture_bytes(raw, normalize_root)

    def normalize_root(raw):
        for root in (str(tmp_root), tmp_root.as_posix()):
            for value in (root, json.dumps(root)[1:-1]):
                raw = raw.replace(value.encode("utf-8"), b"<fixture-root>")
        return raw

    local_calls = []
    cloud_calls = []
    qa_batches = []
    local_order = []
    qa_started = Event()

    class FakeAgySession:
        def __init__(self, *, argv, cwd, model, default_timeout_seconds, **kwargs):
            index = argv.index("--settings")
            self.record = {
                "model": model,
                "argv": argv[: index + 1] + ["<settings>"] + argv[index + 2 :],
                "settings": digest(argv[index + 1].encode()),
                "cwd": digest(str(cwd).encode()),
                "timeout": default_timeout_seconds,
                "turns": [],
            }
            cloud_calls.append(self.record)

        def send_turn(self, prompt, *, timeout_seconds):
            prompt_bytes = prompt.encode("utf-8")
            if mutation == "cloud" and "<candidates>" in prompt:
                prompt_bytes = prompt_bytes.replace(b"candidates", b"Candidates", 1)
            self.record["turns"].append(
                {"prompt": digest(prompt_bytes), "timeout": timeout_seconds}
            )
            result = _make_turn_result()
            result.ended_at = result.started_at
            if "<candidates>" in prompt:
                candidates = json.loads(
                    prompt.split("<candidates>\n")[1].split("\n</candidates>")[0]
                )
                accepted = {}
                if any(item["term"] == "玄月宫" for item in candidates):
                    accepted["玄月宫"] = {
                        "translation": "Huyền Nguyệt Cung",
                        "category": "sect",
                        "narrator_pronoun": None,
                    }
                result.data["response"] = json.dumps(
                    {"accepted": accepted, "rejected": []}
                )
                return result
            chapter_blocks = re.findall(
                r"=== CHAPTER (\d+) ===\n(.*?)(?:</aligned_bilingual>)", prompt, re.S
            )
            if chapter_blocks:
                qa_batches.append([int(cid) for cid, _ in chapter_blocks])
                qa_started.set()
                chapters = {}
                for cid, block in chapter_blocks:
                    chapter = {
                        "checked_last_region": re.findall(r"\[(r\d+) \|", block)[-1],
                        "defects": [],
                        "patches": [],
                    }
                    if cid == "1":
                        chapter["patches"] = [
                            {
                                "line": 3,
                                "text": "Lâm Thanh khẽ lắc đầu."
                                + " Lâm Thanh lắc đầu." * 44,
                            }
                        ]
                    chapters[cid] = chapter
                result.data["response"] = json.dumps({"chapters": chapters})
                return result
            match = re.search(
                r"(?m)^(?:output_txt|staged_txt):[ \t]*([^\r\n]+)", prompt
            )
            assert match is not None, prompt[:100]
            Path(match.group(1).rstrip()).write_text(
                "# Chương 3: Thông báo\n\nNgày mai đăng thêm, cảm ơn minh chủ thứ 90.",
                encoding="utf-8",
            )
            return result

        def close(self):
            pass

    def local_chat(messages, **settings):
        local_calls.append(
            {"prompt": digest(canonical_bytes(messages)), "settings": settings}
        )
        payload = canonical_bytes(messages).decode()
        if source[3].splitlines()[1] in payload:
            assert qa_started.wait(timeout=10), (
                "Expected streaming QA after two prose chapters"
            )
            chapter = 3
            content = "# Chương 3: Thông báo\n\nNgày mai đăng thêm, cảm ơn minh chủ."
        else:
            chapter = next(
                cid for cid, (chinese, _) in prose.items() if chinese * 3 in payload
            )
            content = f"# Chương {chapter}: Thử\n\n" + " ".join(
                [prose[chapter][1]] * 45
            )
        local_order.append(chapter)
        return LocalCompletionResult(
            content=content, wall_seconds=0.1, finish_reason="stop"
        )

    def local_retry(**kwargs):
        local_calls.append({"retry": digest(canonical_bytes(kwargs))})
        return LocalCompletionResult(
            content="# Chương 3: Thông báo\n\nNgày mai đăng thêm, cảm ơn các bạn.",
            wall_seconds=0.1,
            finish_reason="stop",
        )

    local = _EasyFakeLocalRunner(local_chat, translate_fn=local_retry)
    manager = _FakeManager()
    runner = agy.AgyRunner(executable="agy-fixture", available_models=[])
    fake_runner = SimpleNamespace(
        open_translation_session=runner.open_translation_session,
        validate_model=runner.validate_model,
    )
    pipelines = []

    def make_pipeline(**kwargs):
        pipeline = HybridTranslationPipeline(
            **kwargs, llama_manager=manager, llama_runner=local
        )
        pipelines.append(pipeline)
        return pipeline

    class RevisionClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2027, 1, 1, tzinfo=UTC).astimezone(tz) if tz else cls(2027, 1, 1)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(agy, "AgyStreamSession", FakeAgySession)
        patch.setattr(qa_transaction, "datetime", RevisionClock)
        patch.setattr(
            qa_transaction,
            "uuid4",
            lambda: UUID("01020304-0000-4000-8000-000000000001"),
        )
        patch.setattr(
            export,
            "run_epubcheck",
            lambda _path: OperationResult(status=OperationStatus.OK, reason="fixture"),
        )
        config = OrchestratorConfig(
            workspace_root=ws,
            run_id=fixed_run,
            engine="hybrid",
            start_at="translate",
            stop_after="export",
            seed_chapters=0,
            auto_approve=True,
        )
        run = BookOrchestrator(runner=fake_runner, hybrid_factory=make_pipeline).start(
            config
        )
    assert run.status == "completed", run.model_dump()
    assert local_order == [1, 2, 3], local_order
    assert qa_batches == [[1, 2]], qa_batches
    translations = sorted((ws / "translations").glob("*.txt"))
    assert "khẽ lắc đầu" in translations[0].read_text(encoding="utf-8")
    assert "thứ 90" in translations[2].read_text(encoding="utf-8")
    assert any("retry" in call for call in local_calls)

    chapter_rows = [
        {"chapter_id": chapter, "cjk": cjk}
        for chapter, cjk in [(24, 1705), (27, 1895), (28, 1801)]
    ]
    ebook = (ws / "exports" / "book.epub").read_bytes()
    with ZipFile(BytesIO(ebook)) as archive:
        epub = [
            {
                "name": member.filename,
                "bytes": capture_epub_member(member.filename, archive.read(member)),
                "method": member.compress_type,
            }
            for member in archive.infolist()
        ]
    translation_capture = []
    for path in translations:
        raw = path.read_bytes()
        if mutation == "translations" and path == translations[0]:
            raw = raw.replace(b"L", b"N", 1)
        translation_capture.append({"name": path.name, "bytes": capture_bytes(raw)})
    # Store the raw ZIP hash separately from the ordered, uncompressed member
    # comparison. ZIP entry timestamps and compressed bytes are container details.
    return {
        "local": local_calls,
        "cloud": cloud_calls,
        "model_order": [call["model"] for call in cloud_calls],
        "chapter_order": [2, 1, 3] if mutation == "chapter_order" else local_order,
        "batches": {
            "streaming": qa_batches,
            "default": [
                [row["chapter_id"] for row in batch]
                for batch in batch_easy_chapters_for_qa(chapter_rows)
            ],
        },
        "route": {
            "engine": pipelines[0].config.effective_engine,
            "revision": pipelines[0].config.hybrid_quality_revision,
            "provenance": capture_bytes(
                (ws / "reports" / "easy-provenance.json").read_bytes()
            ),
        },
        "retry": {
            "attempts": capture_bytes((run_dir / "attempts.json").read_bytes()),
            "surgical": pipelines[0].hs["local_surgical_repairs"],
        },
        "glossary": capture_bytes((ws / "glossary.yaml").read_bytes()),
        "translations": translation_capture,
        "qa": capture_bytes(
            (ws / "reports" / "qa-report.yaml").read_bytes(), normalize_qa_report
        ),
        "ebook": {"raw_sha256": capture_bytes(ebook)["raw_sha256"], "members": epub},
    }


def _capture_checkout(checkout, output, mutation):
    import os
    from pathlib import Path
    import subprocess
    import sys

    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env["PYTHONHASHSEED"] = "0"
    tmp_root = output.parent / "temp with spaces"
    tmp_root.mkdir()
    for variable in ("TEMP", "TMP", "TMPDIR"):
        env[variable] = str(tmp_root)
    # Safe-path mode prevents the script's repository from becoming an implicit
    # import root. The child explicitly puts the requested checkout first.
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-P",
            str(Path(__file__).resolve()),
            str(checkout),
            str(output),
            mutation,
        ],
        cwd=checkout,
        env=env,
        check=True,
        timeout=90,
    )


@pytest.mark.parametrize("mutation", ["", "cloud", "translations", "chapter_order"])
def test_a_default_parity(tmp_path, mutation):
    import json
    from pathlib import Path

    from tools.hybrid_benchmark.v2133.golden import comparison_hashes

    checkout = Path(__file__).resolve().parents[1]
    output = tmp_path / "capture.json"
    _capture_checkout(checkout, output, mutation)
    capture = json.loads(output.read_bytes())
    actual = comparison_hashes(capture)
    if mutation:
        differences = {
            key
            for key in actual.keys() | A_FIELD_HASHES.keys()
            if actual.get(key) != A_FIELD_HASHES.get(key)
        }
        assert differences == {mutation}
    else:
        assert actual == A_FIELD_HASHES


if __name__ == "__main__":
    import gc
    import json
    from pathlib import Path
    import sys
    from tempfile import TemporaryDirectory

    checkout, output = (Path(arg).resolve() for arg in sys.argv[1:3])
    mutation = sys.argv[3] if len(sys.argv) > 3 else ""
    source_path = checkout / "src"
    fixture_checkout = Path(__file__).resolve().parents[1]
    sys.path[:] = [
        str(source_path),
        str(checkout / "tests"),
        str(fixture_checkout),
        *(
            path
            for path in sys.path
            if Path(path).resolve() != fixture_checkout / "src"
        ),
    ]
    sys.dont_write_bytecode = True
    assert not any(name.startswith("dich_truyen_agent") for name in sys.modules)
    with TemporaryDirectory(prefix="reader-first-") as tmp:
        try:
            capture = _run_fixture(Path(tmp), mutation)
        finally:
            gc.collect()
    for name, module in sys.modules.copy().items():
        if name == "dich_truyen_agent" or name.startswith("dich_truyen_agent."):
            assert Path(module.__file__).resolve().is_relative_to(source_path), (
                name,
                module.__file__,
            )
    # Exclusive creation keeps the A recording immutable.
    with output.open("x", encoding="utf-8") as handle:
        json.dump(capture, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
