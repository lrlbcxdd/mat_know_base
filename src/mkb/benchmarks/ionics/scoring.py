"""One vote per paper-local triple. Preserve every source row and prediction."""
from collections import Counter, defaultdict
import re

from ..scoring import rates
from .values import FIELDS, conductivity, diagnostics, triple, temperature


def units(case):
    grouped = {}
    for target in case["targets"]:
        key = triple(target["measurement"])
        grouped.setdefault(key, []).append(target)
    return grouped


def _counts(tp, predicted, expected):
    fp, fn = predicted - tp, expected - tp
    return dict(tp=tp, fp=fp, fn=fn, **rates(tp, fp, fn))


def _flags(key, pred, group):
    value = pred[2]
    return (key[0] == pred[0], key[1] == pred[1],
            value is not None and any(conductivity(t["lower"]) <= value <= conductivity(t["upper"])
                                      for t in group))


def _assign(edges):
    # Augmenting paths, including when two digitization intervals overlap.
    owner = {}
    def visit(i, seen):
        for j in edges[i]:
            if j in seen:
                continue
            seen.add(j)
            if j not in owner or visit(owner[j], seen):
                owner[j] = i
                return True
        return False
    for i in sorted(edges, key=lambda n: (len(edges[n]), n)):
        visit(i, set())
    return {i: j for j, i in owner.items()}


def _condition(row):
    return "".join(str(row.get("sample_condition") or "").casefold().split()).replace("°c", "℃")


def _condition_aliases(bindings):
    """Recognize an explicit preparation temperature only when unique in this series."""
    aliases = defaultdict(set)
    for prefix, condition in bindings:
        for token in re.findall(r"(?<![\d.])\d+(?:\.\d+)?(?:℃|k\b)", condition):
            value = temperature(token)
            if value is not None and value != prefix[1]:
                aliases[prefix, value].add(condition)
    return aliases


def _sample(prefix, row, bindings, aliases):
    text = _condition(row)
    if not text or (prefix, text) in bindings:
        return text
    tokens = re.findall(r"(?<![\d.])\d+(?:\.\d+)?(?:℃|k\b)", text)
    if len(tokens) == 1:
        options = aliases.get((prefix, temperature(tokens[0])), set())
        if len(options) == 1:
            return next(iter(options))
    return text


def score(case, prediction):
    grouped = units(case)
    keys = list(grouped)
    gold = [grouped[k] for k in keys]
    status = prediction["status"]
    failed = status not in ("COMPLETED", "NOT_RELEVANT")
    rows = prediction["measurements"] if status == "COMPLETED" else []
    values = [triple(r) for r in rows]
    conditions = [{_condition(t["measurement"]) for t in group} - {""} for group in gold]
    # Explicitly identified samples cannot be reassigned to a different sample
    # at the same composition and temperature to rescue a swapped value.
    bindings = defaultdict(set)
    for i, key in enumerate(keys):
        for condition in conditions[i]:
            bindings[key[:2], condition].add(i)
    aliases = _condition_aliases(bindings)
    samples = [_sample(v[:2], row, bindings, aliases) for v, row in zip(values, rows)]
    allowed = [bindings.get((v[:2], sample)) for v, sample in zip(values, samples)]
    edges = defaultdict(list)
    for i, k in enumerate(keys):
        for j, v in enumerate(values):
            if v[:2] == k[:2] and (not allowed[j] or i in allowed[j]) and _flags(k, v, gold[i])[2]:
                edges[i].append(j)
        edges[i].sort(key=lambda j: (not allowed[j], values[j] != k, abs(values[j][2]-k[2]), j))
    hits = _assign(edges)
    used = set(hits.values())
    known = {triple(r): r["status"] for r in case["noncore"] if None not in triple(r)}
    ignored, extra, issues, missing, details, matched = [], [], [], [], [], []
    duplicate = set()
    for i, j in hits.items():
        # Only explicitly distinct evidence from a collapsed group can be neutral.
        seen = {samples[j]}
        for other in edges[i]:
            if other in used:
                continue
            sample = samples[other]
            if (len(gold[i]) > 1 and samples[j] in conditions[i]
                    and sample in conditions[i] and sample not in seen):
                ignored.append({"index": other, "reason": "same unit, distinct documented sample"})
                seen.add(sample)
                used.add(other)
            else:
                duplicate.add(other)
    remaining = set(range(len(rows))) - used
    for j in sorted(remaining):
        if known.get(values[j]) == "辅助" and j not in duplicate:
            ignored.append({"index": j, "reason": "auxiliary"})
            remaining.remove(j)
    # Align errors once, never choose a different pairing per diagnostic field.
    partial = defaultdict(list)
    for i, k in enumerate(keys):
        if i in hits:
            continue
        for j in sorted(remaining - duplicate):
            if allowed[j] and i not in allowed[j]:
                continue
            flags = _flags(k, values[j], gold[i])
            if sum(flags) >= 2:
                partial[i].append(j)
        partial[i].sort(key=lambda j: (not allowed[j], values[j][:2] != k[:2], j))
    errors = _assign(partial)
    field_hits = Counter()
    sources, bases = defaultdict(Counter), defaultdict(Counter)
    for i, group in enumerate(gold):
        ids = [t["target_id"] for t in group]
        j = hits.get(i, errors.get(i))
        flags = _flags(keys[i], values[j], group) if j is not None else (False,)*3
        for name, ok in zip(FIELDS, flags):
            field_hits[name] += int(ok)
        if i in hits:
            matched.append({"unit": ids[0], "prediction_index": j})
            reason = "TP"
        else:
            missing.append(ids[0])
            reason = "FN" if j is None else "FP+FN"
        for container, category in [(sources, group[0]["source_type"]),
                                    (bases, group[0]["measurement"].get("value_basis") or "unknown")]:
            container[category]["total"] += 1
            container[category]["hit"] += int(i in hits)
        details.append({"ids": ids, "index": j, "result": reason,
                        "wrong": [name for name, ok in zip(FIELDS, flags) if not ok]})
    aligned = set(errors.values())
    for j in sorted(remaining):
        v = values[j]
        reason = "incorrect" if j in aligned else "additional"
        if j in duplicate:
            reason = "duplicate"
        elif known.get(v) == "排除":
            reason = "excluded"
        elif None in v:
            reason = "invalid"
            if v[0] is None and rows[j].get("composition"):
                issues.append(j)
        elif j not in aligned:
            # A new, plausible observation is provisional until adjudicated.
            issues.append(j)
            reason = "review"
        extra.append({"index": j, "reason": reason})
        if j not in aligned:
            details.append({"ids": [], "index": j, "result": reason, "wrong": []})
    n, m = len(keys), len(rows)-len(ignored)
    ready = not failed and not issues
    return {**_counts(len(hits), m, n), "gold_count": n, "raw_count": len(case["targets"]),
            "full_hit": int(ready and not missing) if n else None,
            "exact": int(ready and not missing and not extra) if n else None,
            "empty_correct": int(ready and not extra and status == "COMPLETED") if not n else None,
            "status": "INFER_FAILED" if failed else "NEEDS_REVIEW" if issues else "COMPLETED",
            "unresolved": len(issues), "review_indices": issues, "matched": matched,
            "missing": missing, "extra": extra, "ignored": ignored, "alignment": details,
            "fields": {field: _counts(field_hits[field], m, n) for field in FIELDS},
            "sources": dict(sources), "bases": dict(bases), "diagnostics": diagnostics(rows)}


def summarize(results, cases):
    scores = [r["score"] for r in results if r["score"] is not None]
    positive = [s for s in scores if s["gold_count"]]
    total = len(cases)
    expected = sum(bool(c["targets"]) for c in cases)
    def combine(items):
        tp, fp, fn = (sum(s[k] for s in items) for k in ("tp", "fp", "fn"))
        return _counts(tp, tp + fp, tp + fn)
    def by(group):
        counters = defaultdict(Counter)
        for s in positive:
            for name, counts in s[group].items():
                counters[name].update(counts)
        return {k: {**v, "recall": v["hit"]/v["total"]} for k,v in counters.items()}
    full = sum(s["full_hit"] for s in positive)
    exact = sum(s["exact"] for s in positive)
    empty = sum(s["empty_correct"] or 0 for s in scores)
    return {**combine(positive), "scorer_version": "ionic_conductivity_v1",
            "official": len(scores) == total and all(s["status"] == "COMPLETED" for s in scores),
            "papers": total, "scored_papers": len(scores), "coverage": len(scores)/total,
            "positive_papers": expected, "empty_papers": total-expected,
            "empty_correct": empty, "empty_accuracy": empty/(total-expected) if total>expected else None,
            "empty_fp": sum(s["fp"] for s in scores if not s["gold_count"]),
            "gold_count": sum(len(units(c)) for c in cases),
            "raw_count": sum(len(c["targets"]) for c in cases),
            "inference_failed_papers": sum(s["status"] == "INFER_FAILED" for s in scores),
            "not_relevant_papers": sum(r["prediction"]["status"] == "NOT_RELEVANT" for r in results),
            "evaluation_failed_papers": total-len(scores),
            "unresolved": sum(s["unresolved"] for s in scores),
            "macro_f1": sum(s["f1"] for s in positive)/expected if expected else None,
            "full_hit_papers": full, "exact_papers": exact,
            "full_hit_rate": full/expected if expected else None, "exact_accuracy": exact/expected if expected else None,
            "fields": {f: combine([s["fields"][f] for s in positive]) for f in FIELDS},
            "sources": by("sources"), "bases": by("bases")}
