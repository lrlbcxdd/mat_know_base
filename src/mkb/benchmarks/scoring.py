"""Pure backbone matching and scoring; LLM grouping cannot change FP units."""
from __future__ import annotations

import re

AA = frozenset("ACDEFGHIKLMNPQRSTVWY")
AA3 = dict(zip(
    ("Ala", "Arg", "Asn", "Asp", "Cys", "Gln", "Glu", "Gly", "His", "Ile", "Leu", "Lys", "Met", "Phe", "Pro", "Ser", "Thr", "Trp", "Tyr", "Val"),
    "ARNDCQEGHILKMFPSTWYV",
))
RESIDUE_WORD = re.compile("pSer|pThr|pTyr|" + "|".join(AA3))
SCORER_VERSION = "core_backbone_v1"


class SequenceReview(ValueError):
    """The evaluator cannot establish an identity; this is not an Agent FP."""


def _backbone(raw, notation_policy=None):
    if not isinstance(raw, str) or not raw.strip():
        return None
    s = re.sub(r"\s+", "", raw)
    if len(s) > 20000:
        raise SequenceReview("Sequence representation exceeds 20000 characters")
    s = re.sub(r"^(?:Ac|Ace|Acetyl|GlcNAc)-", "", s)
    s = re.sub(r"-(?:CONH2|NH2|COOH|OH)$", "", s)
    for residue, token in (("S", "pSer"), ("T", "pThr"), ("Y", "pTyr")):
        s = s.replace(residue + "[" + token + "]", residue).replace("[" + token + "]", residue)
    s = RESIDUE_WORD.sub(lambda m: AA3[m[0][1:] if m[0].startswith("p") else m[0]], s)
    s = s.replace("(DOPA)", "(Y)")
    # [P] may mean phosphate or an actual proline. Never infer the convention
    # from a candidate's notes or which interpretation happens to match GT.
    if re.search(r"[STY]\[P\](?!\d)", s):
        policy = notation_policy or {}
        convention = policy.get("attached_p", "ambiguous")
        if convention not in ("phosphate", "proline") or not policy.get("evidence", "").strip():
            raise SequenceReview("Ambiguous attached [P]: source-adjudicated notation policy required")
        if convention == "phosphate":
            s = re.sub(r"([STY])\[P\](?!\d)", r"\1", s)
    s = re.sub(r"([STY])(?:_p|\(p\))", r"\1", s)
    s = re.sub(r"(?<=[STY])p|p(?=[STY])", "", s).replace("-", "")
    # An explicit single-residue count (S5) has the same meaning as (S)5.
    s = re.sub(r"([ACDEFGHIKLMNPQRSTVWY])(\d+)", r"(\1)\2", s)
    for _ in range(10):
        total = len(s)
        def expand(match):
            nonlocal total
            unit = match[1] or match[3]
            try:
                times = int(match[2] or match[4] or "1")
            except ValueError:
                raise SequenceReview("Invalid explicit repeat") from None
            if times < 1 or len(unit) * times > 20000:
                raise SequenceReview("Invalid/oversized explicit repeat")
            total += len(unit) * times - len(match[0])
            if total > 20000:
                raise SequenceReview("Expanded sequence exceeds 20000 residues")
            return unit * times
        next_ = re.sub(r"\(([ACDEFGHIKLMNPQRSTVWY]+)\)(\d*)|\[([ACDEFGHIKLMNPQRSTVWY]+)\](\d*)", expand, s)
        if next_ == s:
            break
        s = next_
    if not s or not set(s) <= AA:
        raise SequenceReview("Unsupported sequence notation")
    return s


def backbone(raw, notation_policy=None):
    """Compatibility view. Scoring uses the diagnostic parser below."""
    try:
        return _backbone(raw, notation_policy)
    except SequenceReview:
        return None


def record_identity(record, notation_policy=None):
    normalized = record.get("normalized_sequence")
    if normalized is not None and normalized != "":
        if isinstance(normalized, str) and set(normalized) <= AA:
            return normalized, "saved normalized_sequence", None
        return None, "saved normalized_sequence", "Invalid nonempty normalized_sequence; raw fallback prohibited"
    raw = record.get("sequence")
    if raw is not None and not isinstance(raw, str):
        return None, "original sequence", "Sequence must be text"
    try:
        return _backbone(raw, notation_policy), "derived from original sequence", None
    except SequenceReview as exc:
        return None, "derived from original sequence", str(exc)


def record_backbone(record, notation_policy=None):
    seq, origin, _ = record_identity(record, notation_policy)
    return seq, origin


def rates(tp, fp, fn):
    return {"precision": tp / (tp + fp) if tp + fp else 0,
            "recall": tp / (tp + fn) if tp + fn else 0,
            "f1": 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else 0}


def finish(score):
    return {**score, **rates(score["tp"], score["fp"], score["fn"]),
            "full_hit": int(score["fn"] == 0 and not score["unresolved"]),
            "exact": int(score["fn"] == 0 and score["fp"] == 0 and not score["unresolved"])}


def rule_score(case, templates):
    targets = {t["backbone"]: t for t in case["targets"]}
    aux = set(case.get("auxiliary_backbones", [])) - set(targets)
    seen = set()
    matched, extra, ignored, identities, review = [], [], [], [], []
    for i, record in enumerate(templates, 1):
        seq, origin, issue = record_identity(record, case.get("notation_policy"))
        identity = {"template_id": f"T{i:03}", "backbone": seq, "origin": origin}
        if issue:
            review.append({"template_id": f"T{i:03}", "reason": issue})
            identities.append({**identity, "status": "NEEDS_REVIEW", "reason": issue})
            continue
        key = seq or (record.get("template_name"), record.get("sequence"))
        if key in seen:
            continue
        seen.add(key)
        name = record.get("template_name") or record.get("sequence") or f"T{i:03}"
        identities.append(identity)
        if seq in targets:
            matched.append(targets[seq]["target_id"])
        elif seq in aux:
            ignored.append(name)
        else:
            extra.append(name)
    missing = [t["target_id"] for s, t in targets.items() if s not in seen]
    return finish(dict(tp=len(matched), fp=len(extra), fn=len(missing), gold_count=len(targets),
                       matched=matched, missing=missing, extra=extra, ignored=ignored,
                       identities=identities, review_reasons=review, unresolved=len(review),
                       status="NEEDS_REVIEW" if review else "COMPLETED"))


def judge_score(case, templates, decision):
    targets = {t["target_id"]: t for t in case["targets"]}
    tp = fn = unresolved = 0
    matched, missing, ignored = [], [], []
    for item in decision["target_results"]:
        units = targets[item["target_id"]]["count_unit_ids"]
        if item["verdict"] == "hit":
            tp += len(units)
            matched.extend(units)
        else:
            fn += len(units)
            missing.extend(units)
            unresolved += len(units) if item["verdict"] == "uncertain" else 0
    records = {f"T{i:03}": record for i, record in enumerate(templates, 1)}
    extras, identity_classes = {}, {}
    for index, group in enumerate(decision["candidate_groups"]):
        sequences, absent = {}, []
        for tid in group["template_ids"]:
            seq, _, issue = record_identity(records[tid], case.get("notation_policy"))
            if issue and group["classification"] == "extra":
                unresolved += 1
            if seq:
                sequences.setdefault(seq, []).append(tid)
                identity_classes.setdefault(seq, set()).add(group["classification"])
            else:
                absent.append(tid)
        category = group["classification"]
        if category == "extra":
            for seq, ids in sequences.items():
                extras.setdefault(seq, {"backbone": seq, "template_ids": []})["template_ids"].extend(ids)
            if not sequences:
                extras[f"entity:{index}"] = {"template_ids": absent, "reason": group["reason"]}
                # Several unidentified records may be aliases or different
                # entities. Grouping alone cannot settle their FP count.
                if len(absent) > 1:
                    unresolved += 1
            elif absent:
                unresolved += 1
        elif category == "auxiliary":
            ignored.append(group["reason"])
        elif category == "uncertain":
            unresolved += 1
    unresolved += sum("extra" in labels and len(labels) > 1 for labels in identity_classes.values())
    return finish(dict(tp=tp, fp=len(extras), fn=fn, gold_count=sum(len(t["count_unit_ids"]) for t in targets.values()),
                       matched=matched, missing=missing, extra=list(extras.values()), ignored=ignored,
                       unresolved=unresolved, status="NEEDS_REVIEW" if unresolved else "COMPLETED"))


def summarize(rows, total_cases):
    scored = [r for r in rows if r.get("score") is not None]
    totals = {key: sum(r["score"][key] for r in scored) for key in ("tp", "fp", "fn", "gold_count")}
    complete = len(scored) == total_cases and not any(r["score"]["unresolved"] for r in scored)
    return {**totals, **rates(totals["tp"], totals["fp"], totals["fn"]),
            "papers": total_cases, "scored_papers": len(scored), "coverage": len(scored) / total_cases,
            "inference_failed_papers": sum(r.get("prediction", {}).get("status") in ("FAILED", "CANCELLED", "INTERRUPTED") for r in rows),
            "not_relevant_papers": sum(r.get("prediction", {}).get("status") == "NOT_RELEVANT" for r in rows),
            "evaluation_failed_papers": total_cases - len(scored),
            "official": complete, "full_hit_papers": sum(r["score"]["full_hit"] for r in scored),
            "exact_papers": sum(r["score"]["exact"] for r in scored),
            "full_hit_rate": sum(r["score"]["full_hit"] for r in scored) / total_cases,
            "exact_accuracy": sum(r["score"]["exact"] for r in scored) / total_cases,
            "weighted_paper_f1": sum(r["score"]["gold_count"] * r["score"]["f1"] for r in scored) / totals["gold_count"] if totals["gold_count"] else 0}
