"""Offline release guard for source checkouts and clean Git archives."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
REQUIRED = (
    "scripts/backfill_llm_costs.py",
    "scripts/mineral_v27.py",
    "examples/spaces/biomineralization_v27.json",
    "examples/skills/sequence_normalizer/sequence_normalizer.py",
    "examples/spaces/liverpool_ionics_core_v4_3.json",
    "src/mkb/benchmarks/scoring.py",
    "src/mkb/benchmarks/ionics/scoring.py",
    "frontend/src/pages/BenchPage.tsx",
    "frontend/src/components/BenchIonics.tsx",
    "docs/benchmarks.md",
    "docs/model_costs.md",
)


def test_release_files_present():
    assert not [p for p in REQUIRED if not (ROOT / p).is_file()]


def test_source_checkout_tracks_release_files_without_runtime_artifacts():
    if not (ROOT / ".git").exists() or not shutil.which("git"):
        pytest.skip("Git index check requires a source checkout")
    paths = set(subprocess.check_output(
        ["git", "ls-files", "-z"], cwd=ROOT, text=True
    ).strip("\0").split("\0"))
    assert not set(REQUIRED) - paths
    bad = []
    for path in sorted(paths):
        name = Path(path).name.lower()
        parts = Path(path).parts
        if ((path.startswith("data/") and name != ".gitkeep")
                or (name.startswith(".env") and not name.endswith(".example"))
                or set(parts) & {".internal", ".codex", "node_modules", ".vite", "__pycache__", "agent_traces"}
                or name.endswith((".sqlite3", ".db", ".dump", ".log", ".pyc"))
                or name == "runtime_settings.json"):
            bad.append(path)
    assert not bad, bad
