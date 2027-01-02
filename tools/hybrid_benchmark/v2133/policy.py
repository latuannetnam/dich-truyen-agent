"""Immutable policy and identity for isolated Reader-First benchmark runs."""

import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .golden import fingerprint

_SHA256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_GitSHA = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
_Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")]


class Arm(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, revalidate_instances="always"
    )

    schema_version: Literal[1] = 1
    strict_qa: Literal[True] = True
    staging_recovery: bool = False
    qa_transport: Literal["isolated", "minimal", "warm"] = "isolated"
    qa_max_turns: int = 1
    glossary_strategy: Literal["cloud", "compact", "selective"] = "cloud"
    pair_max_cjk: Literal[3600] = 3600

    @field_validator("schema_version", "pair_max_cjk", mode="before")
    @classmethod
    def strict_integer_literal(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("expected an integer")
        return value

    @field_validator("strict_qa", mode="before")
    @classmethod
    def strict_boolean_literal(cls, value: object) -> object:
        if value is not True:
            raise ValueError("strict QA must be true")
        return value

    @model_validator(mode="after")
    def bounded(self) -> "Arm":
        allowed = (3, 5) if self.qa_transport == "warm" else (1,)
        if self.qa_max_turns not in allowed:
            raise ValueError("invalid turn limit")
        return self


class Manifest(BaseModel):
    """Frozen identity per candidate run. Artifact fields contain digests.

    In particular, settings contains the hash of the caller's filtered settings.
    The manifest never receives the native settings payload or its path.
    """

    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, revalidate_instances="always"
    )

    run: _Identifier
    source_scope: _SHA256
    epoch: Annotated[int, Field(ge=0)]
    revision: Annotated[int, Field(ge=0)]
    arm_id: _Identifier
    base_sha: _GitSHA
    candidate_sha: _GitSHA
    suite: _SHA256
    policy: _SHA256
    model: _Identifier
    settings: _SHA256
    prompt: _SHA256
    runtime: _SHA256
    grader: _SHA256
    seed: int
    arm: Arm


def bind(path: Path, arm: Arm, scope: str, resume: bool) -> str:
    """Pin the identity to a new marker or verify the existing marker."""
    value = fingerprint([arm.model_dump(mode="json"), scope])
    expected = value.encode("ascii")
    if resume:
        try:
            info = path.lstat()
            is_reparse = (
                getattr(info, "st_file_attributes", 0)
                & stat.FILE_ATTRIBUTE_REPARSE_POINT
            )
            if (
                stat.S_ISREG(info.st_mode)
                and not is_reparse
                and path.read_bytes() == expected
            ):
                return value
        except FileNotFoundError:
            pass
        raise ValueError("experiment mismatch")

    with path.open("xb") as marker:
        marker.write(expected)
    return value


def bind_registered(
    workspace: Path,
    benchmark_root: Path,
    registrations: Mapping[Path, Manifest | None],
    *,
    resume: bool,
    claimed: Manifest | None = None,
) -> Arm | None:
    """Bind from the driver's original registry, keyed by exact relative workspace path.

    Each registered candidate has its frozen manifest. An explicit A registration
    has a None value. A current request may repeat the original manifest as a claim.
    """
    root = benchmark_root.absolute()
    workspace = workspace.absolute()
    if root != root.resolve() or workspace != workspace.resolve():
        raise ValueError("unregistered benchmark workspace")
    if not workspace.is_relative_to(root) or not workspace.is_dir():
        raise ValueError("unregistered benchmark workspace")
    relative = workspace.relative_to(root)
    if len(relative.parts) < 3 or relative not in registrations:
        raise ValueError("unregistered benchmark workspace")
    arm_path = Path(*relative.parts[:3])
    if sum(Path(*path.parts[:3]) == arm_path for path in registrations) != 1:
        raise ValueError("unregistered benchmark workspace")

    frozen = registrations[relative]
    if arm_path.name == "A":
        if frozen is not None:
            raise ValueError("unregistered benchmark workspace")
        if claimed is not None:
            raise ValueError("manifest mismatch")
        return None
    if frozen is None or frozen.arm_id != arm_path.name:
        raise ValueError("unregistered benchmark workspace")

    frozen = Manifest.model_validate(frozen)
    if claimed is not None and Manifest.model_validate(claimed) != frozen:
        raise ValueError("manifest mismatch")

    scope = fingerprint(frozen.model_dump(mode="json"))
    bind(root / arm_path / "experiment.sha256", frozen.arm, scope, resume)
    return frozen.arm
