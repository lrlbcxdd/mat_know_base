"""Import provider counters from existing traces; never infer absent token counts.

Idempotent IDs and native provider IDs prevent re-billing duplicate archives or
cached Judge responses. --judge-audit accepts an explicit private audit folder.
"""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from mkb import costs
from mkb.agent_traces import trace_root


def import_traces(root):
    imported = skipped = unknown = 0
    for path in root.glob("*/metadata.json"):
        try:
            metadata = json.loads(path.read_text())
            if metadata.get("cost_recording") == "requests_v1":
                skipped += 1
                continue
            events = path.parent / "events.jsonl"
            rows = []
            if events.exists():
                with events.open(encoding="utf-8") as stream:
                    for line in stream:
                        try:
                            entry = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(entry, dict):
                            rows.append(entry)
            context = {**metadata, "trace_id": metadata.get("trace_id", path.parent.name)}
            source = metadata.get("source", "agent")
            if source == "judge":
                native = [r for r in rows if r.get("stage") == "judge_response" and r.get("cached") is False]
                cached = any(r.get("stage") == "judge_response" and r.get("cached") is True for r in rows)
                if cached:
                    skipped += 1
                    continue
                raw = native[-1].get("payload", {}) if native else {}
                identifier = costs.begin(raw.get("model", "unknown"), "judge", metadata=context,
                    identifier="legacy-judge:" + path.parent.name, started_at=metadata.get("started_at"),
                    basis="historical_usage_at_current_rates")
                costs.usage(identifier, raw.get("usage"), provider_id=raw.get("id"))
                costs.finish(identifier, metadata.get("status", "UNKNOWN"))
                imported += 1
                unknown += not bool(raw.get("usage"))
                continue
            if metadata.get("event_format") != "adk":
                skipped += 1
                continue
            model_events = 0
            for row in rows:
                event = row.get("event") or {}
                if event.get("partial"):
                    continue
                usage = event.get("usage_metadata")
                parts = (event.get("content") or {}).get("parts") or []
                is_model = (event.get("content") or {}).get("role") == "model"
                if usage or is_model:
                    event_id = event.get("id") or str(row.get("index"))
                    identifier = costs.begin(event.get("model_version", "unknown"), "agent", metadata=context,
                        identifier="legacy-adk:" + path.parent.name + ":" + str(event_id),
                        started_at=metadata.get("started_at"), basis="historical_usage_at_current_rates")
                    costs.usage(identifier, usage, format="adk_litellm")
                    costs.finish(identifier, metadata.get("status", "UNKNOWN"))
                    model_events += 1
                    imported += 1
                    unknown += not bool(usage)
                for part in parts:
                    call = part.get("function_call") or {}
                    if call.get("name") == "read_image_with_vision":
                        identifier = costs.begin("unknown", "vision", metadata=context,
                            identifier="legacy-vision:" + path.parent.name + ":" + str(call.get("id") or event.get("id")),
                            started_at=metadata.get("started_at"), basis="historical_vision_usage_not_recorded")
                        costs.finish(identifier, "UNKNOWN")
                        unknown += 1
                        imported += 1
            if not model_events:
                identifier = costs.begin("unknown", "agent", metadata=context,
                    identifier="legacy-unknown-trace:" + path.parent.name, started_at=metadata.get("started_at"),
                    basis="historical_trace_without_usage_not_a_proven_request_count")
                costs.finish(identifier, "UNKNOWN")
                unknown += 1
                imported += 1
        except (OSError, ValueError, TypeError, AttributeError, OverflowError):
            skipped += 1
    return {"imported_events": imported, "unknown_events": unknown, "skipped_traces": skipped}


def import_audit(root):
    count = 0
    for path in root.rglob("*_raw.json"):
        try:
            raw = json.loads(path.read_text())
            if not raw.get("id") or not raw.get("usage") or not raw.get("choices"):
                continue
            identifier = costs.begin(raw.get("model", "unknown"), "judge",
                metadata={"stage": "bench_judge_audit"}, identifier="audit:" + raw["id"],
                started_at=datetime.fromtimestamp(raw["created"], timezone.utc).isoformat() if raw.get("created") else None,
                basis="historical_usage_at_current_rates")
            costs.usage(identifier, raw["usage"], provider_id=raw["id"])
            costs.finish(identifier)
            count += 1
        except (OSError, ValueError, TypeError, AttributeError, OverflowError):
            continue
    return count


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--judge-audit", action="append", type=Path, default=[])
    args = parser.parse_args()
    result = import_traces(trace_root())
    result["audit_files_seen"] = sum(import_audit(p) for p in args.judge_audit)
    result["summary"] = costs.report(limit=1)["summary"]
    print(json.dumps(result, ensure_ascii=False))
