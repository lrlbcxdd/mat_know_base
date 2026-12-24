"""Small synchronous CLI using the same benchmark service as the Web UI."""
import json
from pathlib import Path


def arguments(subparsers):
    parser = subparsers.add_parser("bench", help="Versioned benchmarks: infer, eval and export independently")
    parser.add_argument("operation", choices=["list", "create", "versions", "draft", "validate", "publish",
        "draft-ionics", "import-results", "infer", "eval", "retry", "infer-run", "eval-run", "export", "freeze-project"])
    parser.add_argument("identifier", nargs="?")
    parser.add_argument("--input", help="Manifest or result-bundle JSON")
    parser.add_argument("--with-documents", action="store_true", help="Prepare verified PDFs locally for draft-ionics")
    parser.add_argument("--output", help="New export file; existing files are never overwritten")
    parser.add_argument("--space-id")
    parser.add_argument("--model", default="openai/DeepSeek-V4.1-Flash-1017")
    parser.add_argument("--initial-only", action="store_true")
    parser.add_argument("--evaluate-after", action="store_true")
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--case-id", action="append")


def execute(client, args):
    service, identifier = client.benchmarks, args.identifier
    def read():
        if not args.input:
            raise ValueError("--input is required")
        return json.loads(Path(args.input).read_text(encoding="utf-8"))
    if args.operation != "list" and not identifier:
        raise ValueError("identifier is required")
    op = args.operation
    if op == "list": result = service.list()
    elif op == "create": result = service.create(identifier)
    elif op == "versions": result = service.versions(identifier)
    elif op == "draft-ionics":
        from .ionics.dataset import load_release
        if not args.input:
            raise ValueError("A frozen release lockfile is required")
        manifest = load_release(args.input, service if args.with_documents else None)
        version = service.create_version(identifier, manifest)
        result = {"version_id": version["id"], **service.validate_version(version["id"])}
    elif op == "draft": result = service.create_version(identifier, read())
    elif op == "validate": result = service.validate_version(identifier)
    elif op == "publish": result = service.publish(identifier)
    elif op == "freeze-project": result = service.freeze_project(identifier)
    elif op == "import-results": result = service.import_bundle(identifier, read())
    elif op == "infer":
        if not args.space_id:
            raise ValueError("--space-id is required")
        run = service.create_infer(identifier, {"space_id": args.space_id, "model": args.model,
            "mode": "initial_only" if args.initial_only else "initial_and_postprocess", "evaluate_after": args.evaluate_after})
        result = service.infer(run["id"])
    elif op == "retry":
        run = service.retry_infer(identifier, args.case_id)
        result = service.infer(run["id"])
    elif op == "eval":
        run = service.create_eval(identifier, {"model": args.model, "reuse_judge": not args.no_cache})
        result = service.evaluate(run["id"])
    elif op == "infer-run": result = service.infer_run(identifier)
    elif op == "eval-run": result = service.eval_run(identifier)
    else:
        if not args.output:
            raise ValueError("--output is required")
        path = Path(args.output)
        data, _, _ = service.export(identifier, path.suffix.lstrip("."))
        with path.open("xb") as stream:
            stream.write(data)
        result = {"output": str(path.resolve()), "bytes": len(data)}
    print(json.dumps(result, ensure_ascii=False, indent=2))
