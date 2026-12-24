"""Check the portable v27 recipe or install it into a provisioned MKB database."""
import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import uuid

ROOT = Path(__file__).resolve().parents[1]
RECIPE = ROOT / "examples/spaces/biomineralization_v27.json"
SCRIPT = ROOT / "examples/skills/sequence_normalizer/sequence_normalizer.py"


def portable_space(snapshot, code):
    """Drop local row identity, retaining prompts, policies, ordering and timeout."""
    result = deepcopy(snapshot)
    for key in ("created_at", "updated_at", "space_id", "version"):
        result.pop(key, None)
    binding = result["post_processors"][2]["script"]
    binding.pop("script_id")
    binding["sha256"] = hashlib.sha256(code).hexdigest()
    return result


def load_release():
    release = json.loads(RECIPE.read_text(encoding="utf-8"))
    data = release["space"]
    processors = data["post_processors"]
    if release["release"] != 27 or [p["id"] for p in processors] != ["default", "external_finder", "seq_norm"]:
        raise ValueError("Unexpected v27 release or processor order")
    code = SCRIPT.read_bytes()
    if hashlib.sha256(code).hexdigest() != processors[2]["script"]["sha256"]:
        raise ValueError("Sequence normalizer checksum mismatch")
    return data, code


def verify(session, space, expected):
    from mkb.db.models import PostProcessorScript
    from mkb.spaces.registry import _space_to_dict

    stored = _space_to_dict(space)
    binding = next((p.get("script") for p in stored["post_processors"] if p["id"] == "seq_norm"), None)
    if not binding or [p["id"] for p in stored["post_processors"]] != [p["id"] for p in expected["post_processors"]]:
        raise ValueError("Missing seq_norm binding")
    script = session.get(PostProcessorScript, uuid.UUID(binding["script_id"]))
    if not script:
        raise ValueError("Missing registered script")
    from mkb.runtime_sql import script_bytes
    actual = portable_space(stored, script_bytes(session, script))
    changed = sorted(k for k in actual.keys() | expected.keys() if actual.get(k) != expected.get(k))
    if changed:
        raise ValueError("v27 differs in: " + ", ".join(changed))


def install_or_check(session, *, install=False):
    from mkb.db.models import PostProcessorScript, Space
    from mkb.post_processors import registry

    expected, code = load_release()
    existing = session.query(Space).filter_by(name=expected["name"]).one_or_none()
    if existing is not None:
        verify(session, existing, expected)
        return "Existing v27 configuration verified; no changes"
    if not install:
        raise ValueError("Space not installed")
    registry._require_uploaded_python_opt_in()
    sid = uuid.uuid4()
    config = deepcopy(expected)
    binding = config["post_processors"][2]["script"]
    binding.pop("sha256")
    binding["script_id"] = str(sid)
    folder = registry.SCRIPTS_ROOT.resolve()
    target = folder / f"{sid.hex}_{SCRIPT.name}"
    space = Space(**config, space_id=uuid.uuid4(), version=1)
    script = PostProcessorScript(script_id=sid, name="sequence normalizer",
                                 filename=SCRIPT.name, storage_path=str(target))
    from mkb.runtime_sql import portable, store_script
    if portable(session):
        session.add_all([space, script])
        store_script(session, script, code)
        session.refresh(space)
        verify(session, space, expected)
        session.commit()
        return "Installed v27 with PostgreSQL script binding (local revision 1)"
    folder.mkdir(parents=True, exist_ok=True)
    output = target.open("xb")
    try:
        with output:
            output.write(code)
        session.add_all([space, script])
        session.flush()
        session.refresh(space)
        verify(session, space, expected)
        session.commit()
    except Exception:
        session.rollback()
        target.unlink(missing_ok=True)
        raise
    return "Installed v27 as a new Space (local revision 1)"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--install", action="store_true", help="Create only if absent, never overwrite")
    mode.add_argument("--check-installed", action="store_true", help="Compare with the local database")
    args = parser.parse_args()
    if not (args.install or args.check_installed):
        load_release()
        print("Portable v27 recipe and script verified offline")
        return
    from mkb.db.engine import SyncSessionLocal
    with SyncSessionLocal() as session:
        print(install_or_check(session, install=args.install))


if __name__ == "__main__":
    main()
