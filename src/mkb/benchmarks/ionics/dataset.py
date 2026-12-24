"""Build a private, versioned manifest from an audited measurement release."""
import csv
import hashlib
import json
from collections import defaultdict
from pathlib import Path

from ..models import Manifest
from . import METHOD


def load_release(lockfile):
    """Verify relative paths and hashes before reading any labels."""
    lockfile = Path(lockfile).resolve()
    root = lockfile.parent
    lock = json.loads(lockfile.read_text(encoding="utf8"))

    def checked(name, expected):
        path = (root / name).resolve()
        if not path.is_relative_to(root) or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Invalid frozen file: {name}")
        return path

    if not lock["frozen"] or not lock["gt_frozen"]:
        raise ValueError("Unfrozen release")
    meta = json.loads(checked(lock["gt_manifest"], lock["gt_manifest_sha256"]).read_text(encoding="utf8"))
    if not meta["labels_frozen"] or meta["version"] != lock["version"]:
        raise ValueError("Inconsistent release")
    for name, expected in lock["sha256"].items():
        checked(name, expected)
    hashes = meta["sha256"]
    folder = Path(meta["gt_folder"])

    def path(name):
        key = str(folder / name)
        return checked(key, hashes[key])

    with path("辅助与待核.csv").open(encoding="utf-8-sig") as f:
        noncore = defaultdict(list)
        for row in csv.DictReader(f):
            noncore[row["paper"]].append(row)
    with path("核心GT.csv").open(encoding="utf-8-sig") as f:
        index = {row["id"]: row for row in csv.DictReader(f)}
    release = json.loads(path("核心GT.json").read_text(encoding="utf8"))
    if release["rule_version"] != lock["version"]:
        raise ValueError("GT rule version mismatch")
    cases = []
    for paper in release["papers"]:
        pid = paper["paper"]
        targets = []
        for rid, row, bounds in zip(paper["record_ids"], paper["measurements"], paper["bounds"], strict=True):
            source = index.pop(rid)
            if source["paper"] != pid or bounds["temperature"] != [row["temperature"]]*2:
                raise ValueError(f"Unexpected paper or non-exact temperature: {rid}")
            lo, hi = bounds["conductivity"]
            targets.append(dict(target_id=rid, measurement=row, source_type=source["source_type"],
                                lower=lo, upper=hi))
        cases.append(dict(case_id=pid, title=paper["title"], doi=paper["doi"], method=METHOD,
                          targets=targets, noncore=noncore.pop(pid, []),
                          empty_reason=meta["zero_core"].get(pid, "")))
    if (index or noncore or len(cases) != meta["papers"]
            or sum(len(c["targets"]) for c in cases) != meta["core_rows"]):
        raise ValueError("Incomplete GT")
    return Manifest(cases=cases, description=f"{lock['version']} · {lock['gt_manifest_sha256']}",
                    evaluation_only=True).model_dump()


def attach_documents(service, manifest, prepared):
    """Explicit per-paper prepared text + linked visual resources only."""
    expected = {c["case_id"] for c in manifest["cases"]}
    if set(prepared) != expected:
        raise ValueError("The document map must cover exactly this dataset")
    for case in manifest["cases"]:
        docs = prepared[case["case_id"]]
        if not any(d["kind"] == "maintext" for d in docs):
            raise ValueError("Each paper requires its main document")
        if not any(d["kind"] == "resource" and d["media_type"].startswith("image/") for d in docs):
            raise ValueError("Prepared figures are required for the ionic dataset")
        case["documents"] = docs
    manifest["evaluation_only"] = False
    return Manifest.model_validate(manifest).model_dump()
