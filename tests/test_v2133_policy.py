from pathlib import Path

import pytest

from tools.hybrid_benchmark.v2133.policy import Arm, Manifest, bind, bind_registered


def manifest(**changes):
    values = {
        "run": "run-1",
        "source_scope": "0" * 64,
        "epoch": 0,
        "revision": 1,
        "arm_id": "B0",
        "base_sha": "a" * 40,
        "candidate_sha": "b" * 40,
        "suite": "1" * 64,
        "policy": "2" * 64,
        "model": "gemini-helium-medium",
        "settings": "3" * 64,
        "prompt": "4" * 64,
        "runtime": "5" * 64,
        "grader": "6" * 64,
        "seed": 7,
        "arm": Arm(),
    }
    return Manifest(**(values | changes))


def test_resume_pinned(tmp_path):
    path = tmp_path / "experiment.sha256"
    a = Arm()
    value = bind(path, a, "scope-1", False)
    assert bind(path, a, "scope-1", True) == value
    with pytest.raises(FileExistsError):
        bind(path, a, "scope-1", False)
    with pytest.raises(ValueError):
        bind(path, a, "scope-2", True)
    with pytest.raises(ValueError):
        bind(path, Arm(qa_transport="warm", qa_max_turns=3), "scope-1", True)
    assert path.read_bytes() == value.encode("ascii")


@pytest.mark.parametrize(
    "changes",
    [
        {"qa_transport": "warm", "qa_max_turns": 2},
        {"qa_transport": "isolated", "qa_max_turns": True},
        {"qa_transport": "minimal", "qa_max_turns": 3},
        {"strict_qa": 1},
        {"schema_version": True},
        {"pair_max_cjk": 3600.0},
        {"pair_max_cjk": 4200},
        {"unknown": False},
    ],
)
def test_arm_is_strict(changes):
    with pytest.raises(ValueError):
        Arm(**changes)


def test_arm_is_immutable():
    arm = Arm(qa_transport="warm", qa_max_turns=5)
    with pytest.raises(ValueError):
        arm.qa_max_turns = 3


@pytest.mark.parametrize(
    "changes",
    [
        {"scope_digest": "9" * 64},
        {"base_sha": "f415b4d"},
        {"settings": {"api_key": "synthetic-secret"}},
        {"settings": "/private/settings.json"},
        {"revision": -1},
        {"epoch": True},
    ],
)
def test_manifest_rejects_invalid_or_unsafe_values(changes):
    with pytest.raises(ValueError):
        manifest(**changes)


def test_candidate_registration_pins_identity_before_binding(tmp_path):
    path = Path("experiment/replicate/B0")
    workspace = tmp_path / path / "workspace"
    workspace.mkdir(parents=True)
    marker = workspace.parent / "experiment.sha256"
    frozen = manifest()
    registrations = {path / "workspace": frozen}

    with pytest.raises(ValueError, match="experiment mismatch"):
        bind_registered(workspace, tmp_path, registrations, resume=True)
    with pytest.raises(ValueError, match="manifest mismatch"):
        bind_registered(
            workspace,
            tmp_path,
            registrations,
            claimed=manifest(revision=2),
            resume=False,
        )
    assert not marker.exists()

    assert (
        bind_registered(workspace, tmp_path, registrations, resume=False) == frozen.arm
    )
    before = marker.read_bytes()
    assert (
        bind_registered(
            workspace, tmp_path, registrations, claimed=manifest(), resume=True
        )
        == frozen.arm
    )

    for changed in (
        manifest(source_scope="7" * 64),
        manifest(settings="8" * 64),
        manifest(arm=Arm(qa_transport="warm", qa_max_turns=5)),
    ):
        with pytest.raises(ValueError, match="manifest mismatch"):
            bind_registered(
                workspace, tmp_path, registrations, claimed=changed, resume=True
            )

    with pytest.raises(ValueError, match="experiment mismatch"):
        bind_registered(
            workspace, tmp_path, {path / "workspace": manifest(seed=8)}, resume=True
        )
    assert marker.read_bytes() == before


def test_a_is_explicit_and_unknown_workspaces_are_rejected(tmp_path):
    path = Path("experiment/replicate/A")
    workspace = tmp_path / path / "workspace"
    workspace.mkdir(parents=True)
    assert (
        bind_registered(workspace, tmp_path, {path / "workspace": None}, resume=True)
        is None
    )
    assert not (workspace.parent / "experiment.sha256").exists()
    with pytest.raises(ValueError, match="unregistered"):
        bind_registered(workspace, tmp_path, {}, resume=True)
    with pytest.raises(ValueError, match="unregistered"):
        bind_registered(
            tmp_path.parent, tmp_path, {path / "workspace": None}, resume=True
        )
    with pytest.raises(ValueError, match="manifest mismatch"):
        bind_registered(
            workspace,
            tmp_path,
            {path / "workspace": None},
            claimed=manifest(),
            resume=True,
        )
    with pytest.raises(ValueError, match="unregistered"):
        bind_registered(
            workspace, tmp_path, {path / "workspace": manifest()}, resume=True
        )
    with pytest.raises(ValueError, match="unregistered"):
        bind_registered(
            workspace.with_name("B0"), tmp_path, {path / "workspace": None}, resume=True
        )


def test_settings_digest_is_independent_of_key_order():
    from tools.hybrid_benchmark.v2133.golden import fingerprint

    first = {"useG1Credits": False, "tools": ["read_file"]}
    reordered = {"tools": ["read_file"], "useG1Credits": False}
    assert manifest(settings=fingerprint(first)) == manifest(
        settings=fingerprint(reordered)
    )
    assert "useG1Credits" not in manifest(settings=fingerprint(first)).model_dump_json()


@pytest.mark.parametrize("contents", [b"", b"\xff", b"0" * 64 + b"\n"])
def test_resume_keeps_a_damaged_marker(tmp_path, contents):
    path = tmp_path / "experiment.sha256"
    path.write_bytes(contents)
    with pytest.raises(ValueError, match="experiment mismatch"):
        bind(path, Arm(), "scope-1", True)
    assert path.read_bytes() == contents


def test_candidate_cannot_register_as_control(tmp_path):
    path = Path("experiment/replicate/B0")
    workspace = tmp_path / path
    workspace.mkdir(parents=True)
    with pytest.raises(ValueError, match="unregistered"):
        bind_registered(workspace, tmp_path, {path: None}, resume=True)


@pytest.mark.parametrize("arm_id", ["A", "B0"])
def test_registration_only_allows_the_exact_workspace(tmp_path, arm_id):
    path = Path("experiment/replicate") / arm_id
    registered = path / "workspace"
    workspace = tmp_path / registered
    sibling = workspace.with_name("sibling")
    descendant = workspace / "descendant"
    for candidate in (sibling, descendant):
        candidate.mkdir(parents=True)
    frozen = None if arm_id == "A" else manifest()
    registrations = {registered: frozen}

    bind_registered(workspace, tmp_path, registrations, resume=False)
    assert bind_registered(workspace, tmp_path, registrations, resume=True) == (
        frozen.arm if frozen else None
    )
    for candidate in (workspace.parent, sibling, descendant):
        with pytest.raises(ValueError, match="unregistered"):
            bind_registered(candidate, tmp_path, registrations, resume=True)

    competing = registrations | {sibling.relative_to(tmp_path): frozen}
    for candidate in (workspace, sibling):
        with pytest.raises(ValueError, match="unregistered"):
            bind_registered(candidate, tmp_path, competing, resume=True)


@pytest.mark.skipif(
    Path("A") != Path("a"), reason="requires case-insensitive path equality"
)
def test_competing_registration_with_different_case(tmp_path):
    registered = Path("experiment/replicate/B0/workspace")
    workspace = tmp_path / registered
    workspace.mkdir(parents=True)
    frozen = manifest()
    registrations = {
        registered: frozen,
        Path("Experiment/REPLICATE/b0/sibling"): frozen,
    }
    with pytest.raises(ValueError, match="unregistered"):
        bind_registered(workspace, tmp_path, registrations, resume=False)
