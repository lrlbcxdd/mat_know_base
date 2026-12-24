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
