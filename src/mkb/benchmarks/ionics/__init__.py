"""Ionic conductivity assessment. Extraction never receives this module's answers."""
from hashlib import sha256
from pathlib import Path

METHOD = "ionic_conductivity_v1"


def table(manifest):
    return "measurements" if manifest["cases"][0]["method"] == METHOD else "templates"


def scorer_hash():
    root = Path(__file__).parent
    files = [root / f for f in ("__init__.py", "scoring.py", "values.py")] + [root.parent / "scoring.py"]
    return sha256(b"\0".join(f.read_bytes() for f in files)).hexdigest()
