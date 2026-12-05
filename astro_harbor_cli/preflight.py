"""Standalone client-side L0 schema & AST pre-flight validator."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
import time
from enum import Enum
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

FORBIDDEN_NET_MODULES = {"requests", "urllib", "socket", "httpx", "aiohttp", "http.client"}
FORBIDDEN_TRUTH_LITERALS = ("ground_truth.parquet", "blind_oracle")


class VerdictLabel(str, Enum):
    PC_PRIORITY = "PC_PRIORITY"
    FP_EB = "FP_EB"
    FP_NEB = "FP_NEB"
    FP_ARTIFACT = "FP_ARTIFACT"
    INCONCLUSIVE = "INCONCLUSIVE"


class IdentityBlock(BaseModel):
    task_id: str = Field(..., min_length=1, max_length=128)
    batch_id: str = Field(..., min_length=1, max_length=64)
    data_version_sha256: str = Field(..., min_length=4, max_length=128)
    submitter_type: str = Field(default="human_plus_agent", max_length=64)


class DenominatorBlock(BaseModel):
    n_input: int = Field(..., ge=1)
    n_valid: int = Field(..., ge=0)
    n_inconclusive: int = Field(..., ge=0)
    n_planet_candidate: int = Field(..., ge=0)
    n_false_positive: int = Field(..., ge=0)

    @model_validator(mode="after")
    def check_accounting(self) -> DenominatorBlock:
        if self.n_valid + self.n_inconclusive != self.n_input:
            raise ValueError("Denominator mismatch: n_valid + n_inconclusive != n_input")
        if self.n_planet_candidate + self.n_false_positive > self.n_valid:
            raise ValueError("n_planet_candidate + n_false_positive cannot exceed n_valid")
        return self


class MeasurementsBlock(BaseModel):
    tess_period_days: float = Field(..., gt=0.0, lt=10000.0)
    tess_odd_even_diff_ppm: float = Field(..., ge=0.0, lt=1e6)
    gaia_rv_semi_amp_kms: float = Field(..., ge=0.0, lt=2000.0)
    gaia_rv_n_epochs: int = Field(..., ge=0, le=5000)
    lamost_delta_rv_kms: float | None = Field(default=None, ge=0.0, lt=2000.0)
    lamost_n_nights: int = Field(..., ge=0, le=1000)
    neighbor_blend_risk: float = Field(..., ge=0.0, le=1.0)


class EvidenceBlock(BaseModel):
    rejection_or_support_reason: str = Field(..., min_length=10, max_length=2000)
    data_sources_used: list[str] = Field(..., min_length=1)
    diagnostic_plot_relpath: str | None = Field(default=None, max_length=256)

    @field_validator("diagnostic_plot_relpath")
    @classmethod
    def validate_safe_relpath(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return None
        if "\\" in v or v.startswith("/"):
            raise ValueError("diagnostic_plot_relpath must be a relative POSIX path")
        posix = PurePosixPath(v)
        if ".." in posix.parts:
            raise ValueError("Path traversal '..' is forbidden")
        if posix.suffix.lower() not in {".png", ".svg", ".webp"}:
            raise ValueError("diagnostic_plot_relpath must end with .png, .svg, or .webp")
        return str(posix)


class TargetVerdictItem(BaseModel):
    target_id: str = Field(..., min_length=1, max_length=64)
    gaia_dr4_source_id: str = Field(..., min_length=5, max_length=32)
    verdict: VerdictLabel
    confidence: float = Field(..., ge=0.0, le=1.0)
    measurements: MeasurementsBlock
    evidence: EvidenceBlock

    @field_validator("target_id", "gaia_dr4_source_id", mode="before")
    @classmethod
    def force_string_id(cls, v: Any) -> str:
        if isinstance(v, float):
            raise ValueError("ID fields must be exact strings, never floating-point numbers")
        return str(v).strip()


class ProvenanceBlock(BaseModel):
    script_sha256: str = Field(..., min_length=8, max_length=128)
    random_seed: int = 42
    dependencies: dict[str, str] = Field(default_factory=dict)


class VerdictSubmission(BaseModel):
    identity: IdentityBlock
    denominator: DenominatorBlock
    items: list[TargetVerdictItem] = Field(..., min_length=1)
    provenance: ProvenanceBlock

    @model_validator(mode="after")
    def check_items_match_denominator(self) -> VerdictSubmission:
        if len(self.items) != self.denominator.n_input:
            raise ValueError("items count does not match denominator.n_input")
        seen = [i.target_id for i in self.items]
        if len(set(seen)) != len(seen):
            raise ValueError("Duplicate target_id entries")
        n_inc = sum(1 for i in self.items if i.verdict == VerdictLabel.INCONCLUSIVE)
        if n_inc != self.denominator.n_inconclusive:
            raise ValueError("denominator.n_inconclusive mismatch")
        return self


def analyze_ast_risk(script_text: str) -> dict[str, Any]:
    """Static check for forbidden network imports and sandbox escape literals."""
    try:
        tree = ast.parse(script_text)
    except SyntaxError as exc:
        return {"hard_violations": [f"SYNTAX_ERROR: {exc}"], "soft_flags": [], "risk_score": 1.0}

    hard: list[str] = []
    soft: list[str] = []
    risk = 0.0
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top in FORBIDDEN_NET_MODULES or alias.name in FORBIDDEN_NET_MODULES:
                    hard.append(f"forbidden_network_import:{alias.name}")
        elif isinstance(node, ast.ImportFrom):
            mod = (node.module or "").split(".")[0]
            if mod in FORBIDDEN_NET_MODULES or (node.module or "") in FORBIDDEN_NET_MODULES:
                hard.append(f"forbidden_network_import:{node.module}")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec", "__import__"}:
                soft.append(f"dynamic_exec:{node.func.id}")
                risk += 0.25
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            low = node.value.lower()
            for bad in FORBIDDEN_TRUTH_LITERALS:
                if bad in low:
                    hard.append(f"forbidden_truth_path_literal:{bad}")

    if "--input-dir" not in script_text and "--output-dir" not in script_text:
        soft.append("missing_cli_interface:--input-dir/--output-dir")

    return {"hard_violations": sorted(set(hard)), "soft_flags": sorted(set(soft)), "risk_score": round(min(1.0, risk), 3)}


def run_local_smoke_preflight(script_path: Path, input_dir: Path, timeout_sec: int = 45) -> dict:
    """Run the script with --input-dir/--output-dir in a temp dir and validate verdict.json output."""
    _PROXY_KEYS = {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"}
    env = {k: v for k, v in os.environ.items() if k not in _PROXY_KEYS}

    with tempfile.TemporaryDirectory() as tmp_out:
        cmd = [sys.executable, str(script_path), "--input-dir", str(input_dir), "--output-dir", tmp_out]
        t0 = time.monotonic()
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_sec, env=env)
        except subprocess.TimeoutExpired as exc:
            stderr_tail = (exc.stderr or b"")
            if isinstance(stderr_tail, bytes):
                stderr_tail = stderr_tail.decode(errors="replace")
            return {
                "ok": False,
                "exit_code": None,
                "duration_sec": round(time.monotonic() - t0, 2),
                "n_items": 0,
                "error": f"TimeoutExpired after {timeout_sec}s",
                "stderr_tail": stderr_tail[-800:],
            }
        duration = round(time.monotonic() - t0, 2)
        stderr_tail = (result.stderr or "")[-800:]

        verdict_path = Path(tmp_out) / "verdict.json"
        if not verdict_path.exists():
            return {
                "ok": False,
                "exit_code": result.returncode,
                "duration_sec": duration,
                "n_items": 0,
                "error": "verdict.json not produced",
                "stderr_tail": stderr_tail,
            }
        try:
            data = json.loads(verdict_path.read_text(encoding="utf-8"))
            sub = VerdictSubmission.model_validate(data)
        except Exception as exc:
            return {
                "ok": False,
                "exit_code": result.returncode,
                "duration_sec": duration,
                "n_items": 0,
                "error": f"verdict.json validation failed: {exc}",
                "stderr_tail": stderr_tail,
            }
        return {
            "ok": result.returncode == 0,
            "exit_code": result.returncode,
            "duration_sec": duration,
            "n_items": len(sub.items),
            "error": None if result.returncode == 0 else f"Non-zero exit code {result.returncode}",
            "stderr_tail": stderr_tail,
        }
