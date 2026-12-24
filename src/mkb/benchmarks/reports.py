"""Exports are views of persisted scores; exporting never runs a model."""
from __future__ import annotations

import io

from mkb.exceptions import ValidationError

from .models import canonical


def export(service, identifier, format):
    run = service.eval_run(identifier)
    version = service.version(run["version_id"])
    data = {"schema_version": "1", "evaluation": run, "benchmark_version": version,
            "bundle": service.bundle(run["bundle_id"])}
    if format == "json":
        for result in run["cases"]:
            for name in ("judge_input", "raw_response", "decision"):
                if result.get(name):
                    reference = result[name]
                    result[name + "_object"] = reference
                    result[name] = service.repo.read_json(reference)
        return canonical(data), "application/json", f"bench_{identifier}.json"
    if format != "xlsx":
        raise ValidationError("Export format must be json or xlsx")
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    summary = wb.active
    summary.title = "评测汇总"
    summary.append(["指标", "值"])
    for key, value in run.get("summary", {}).items():
        if isinstance(value, (str, int, float, bool)):
            summary.append([key, value])
    summary.append(["评测状态", run["state"]])
    cases = wb.create_sheet("逐篇对照")
    cases.append(["Case", "论文", "方式", "状态", "TP", "FP", "FN", "P", "R", "F1", "核心全命中", "完全正确", "错误"])
    definitions = {c["case_id"]: c for c in version["manifest"]["cases"]}
    for result in run["cases"]:
        case = definitions[result["case_id"]]
        score = result.get("score") or {}
        cases.append([case["case_id"], case["title"], case["method"], result["status"],
                      *[score.get(k) for k in ("tp", "fp", "fn", "precision", "recall", "f1", "full_hit", "exact")],
                      result.get("error") or result.get("prediction", {}).get("error")])
    from .ionics import table
    if table(version["manifest"]) == "measurements":
        _ionic_sheets(wb, run, definitions)
    else:
        raw = wb.create_sheet("结果与GT")
        raw.append(["Case", "GT", "完整templates", "Judge原始返回", "提取状态", "结果来源"])
        import json
        for result in run["cases"]:
            raw_response = service.repo.read_json(result["raw_response"]) if result.get("raw_response") else None
            values = [result["case_id"], json.dumps(definitions[result["case_id"]]["targets"], ensure_ascii=False),
                      json.dumps(result["prediction"]["templates"], ensure_ascii=False), json.dumps(raw_response, ensure_ascii=False),
                      result["prediction"]["status"], json.dumps(result["prediction"].get("provenance", {}), ensure_ascii=False)]
            # Excel cells have a hard length limit. Full JSON is always available in the JSON export.
            raw.append([v if len(v) <= 32000 else v[:31900] + "\n[超过Excel单元格限制，完整内容见JSON导出]" for v in values])
    for sheet in wb:
        sheet.freeze_panes = "B2"
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="203C50")
        for row in sheet.iter_rows(min_row=2):
            for cell in row:
                cell.alignment = Alignment(vertical="top", wrap_text=True)
                # Treat all external strings as data, never as Excel formulas.
                if isinstance(cell.value, str) and cell.value.startswith(("=", "+", "-", "@")):
                    cell.data_type = "s"
        for column in sheet.columns:
            sheet.column_dimensions[column[0].column_letter].width = 38 if len(column) < 3 else 25
    stream = io.BytesIO()
    wb.save(stream)
    return stream.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", f"bench_{identifier}.xlsx"


def _ionic_sheets(wb, run, definitions):
    import json
    from .ionics.values import FIELDS
    table = wb.create_sheet("实验记录对照")
    table.append(["论文", "GT 编号", "预测行", "判断", "差异字段", "GT 化学式", "GT 温度", "GT S/cm",
                  "下限", "上限", "预测化学式", "预测温度", "预测 S/cm", "样品条件", "提取来源", "GT 来源"])
    raw = wb.create_sheet("测量原始记录")
    raw.append(["论文", "角色", "行号或 GT 编号", "完整记录 JSON"])
    for result in run["cases"]:
        pid = result["case_id"]
        targets = {t["target_id"]: t for t in definitions[pid]["targets"]}
        rows = result["prediction"]["measurements"]
        for rid, t in targets.items():
            raw.append([pid, "GT", rid, json.dumps(t, ensure_ascii=False)])
        for j, r in enumerate(rows, 1):
            raw.append([pid, "Agent", j, json.dumps(r, ensure_ascii=False)])
        score = result.get("score") or {}
        records = score.get("alignment", []) + [dict(ids=[], result=r["reason"], index=r["index"], wrong=[])
                                                for r in score.get("ignored", [])]
        for line in records:
            target = targets[line["ids"][0]] if line["ids"] else {}
            gold = target.get("measurement", {})
            j = line["index"]
            row = rows[j] if j is not None else {}
            values = [pid, ", ".join(line["ids"]), j+1 if j is not None else None, line["result"],
                      ", ".join(line["wrong"]), *(gold.get(k) for k in FIELDS),
                      target.get("lower"), target.get("upper"), *(row.get(k) for k in FIELDS),
                      row.get("sample_condition"), row.get("source"), gold.get("source")]
            table.append([json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for v in values])
    metrics = wb.create_sheet("分类指标")
    metrics.append(["类别", "项目", "TP", "FP", "FN", "P", "R", "F1", "单位数"])
    for key in ("fields", "sources", "bases"):
        for name, value in (run.get("summary") or {}).get(key, {}).items():
            metrics.append([key, name, value.get("tp", value.get("hit")), value.get("fp"), value.get("fn"),
                            value.get("precision"), value["recall"], value.get("f1"), value.get("total")])
