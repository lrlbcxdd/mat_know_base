"""Build a private, versioned manifest from an audited measurement release."""
import csv
import hashlib
import json
from collections import defaultdict
from pathlib import Path

from ..models import Manifest
from . import METHOD


def load_release(lockfile, service=None):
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
    manifest = Manifest(cases=cases, description=f"{lock['version']} · {lock['gt_manifest_sha256']}",
                        evaluation_only=True).model_dump()

    if service is None:
        return manifest
    # Only PDFs declared in the release can become inference inputs.
    evidence = json.loads(path("裁决与坐标.json").read_text(encoding="utf8"))["sources"]
    inputs = defaultdict(list)
    for case in cases:
        pid = case["case_id"]
        for source in evidence[pid]:
            if source["role"] not in ("article", "SI"):
                continue
            key = str(Path("pilot30") / source["path"])
            if meta["sources_sha256"][key] != source["sha256"] or Path(key).suffix.lower() != ".pdf":
                raise ValueError(f"Source mismatch: {pid}")
            inputs[pid].append((checked(key, source["sha256"]), source))
    prepared = {}
    for pid, documents in inputs.items():
        prepared[pid] = []
        for index, (pdf, source) in enumerate(documents):
            kind = "maintext" if source["role"] == "article" else "supplement"
            prepared[pid].extend(_pages(service, pdf, kind, index, source["pages"]))
    manifest["description"] += " · PDFium page text + page images"
    return attach_documents(manifest, prepared)


def attach_documents(manifest, prepared):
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


def _pages(service, path, kind, index, count):
    """Text and full-page visuals preserve tables, vector plots and scanned pages."""
    import io
    import pypdfium2 as pdfium

    name = f"{kind}-{index}.md"
    blocks, docs = [], []
    with pdfium.PdfDocument(path) as document:
        if len(document) != count:
            raise ValueError(f"Page count differs for {path.name}")
        for n in range(count):
            page = document[n]
            try:
                textpage = page.get_textpage()
                text = textpage.get_text_bounded().replace("\x00", "").strip()
                textpage.close()
                # Include the document index in the basename used by vision tools.
                image = f"pages/{name}/{kind}-{index}-p{n+1:03}.jpg"
                buffer = io.BytesIO()
                bitmap = page.render(scale=min(3, 2400/max(page.get_size())))
                bitmap.to_pil().convert("RGB").save(buffer, "JPEG", quality=93, subsampling=0)
                bitmap.close()
                docs.append(dict(kind="resource", name=image, media_type="image/jpeg",
                                 object=service.add_document(buffer.getvalue())))
                blocks.append(f"## {kind} · page {n+1}\n\n{text}\n\n![Page {n+1}]({image})")
            finally:
                page.close()
    return [dict(kind=kind, name=name, media_type="text/markdown",
                 object=service.add_document("\n\n".join(blocks).encode("utf8"))), *docs]
