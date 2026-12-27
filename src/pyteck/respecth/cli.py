"""ReSpecTh batch entrypoint using the local workspace service."""
import argparse
from collections import Counter
from contextlib import contextmanager, ExitStack
from dataclasses import replace
import json
from pathlib import Path
import shutil
import tempfile

from .models import digest
from .reader import discover_experiments, load_experiment
from .runner import load_config, project_root
from .workspace_entry import check_config, connect, open_result, result_ref, show_error, submit, wait_attempt, write
from .yaml_io import load_yaml


def _parser():
    parser = argparse.ArgumentParser(prog="pyteck-respecth")
    parser.add_argument("--workspace", type=Path, help="Certified local workspace (defaults to PYTECK_WORKSPACE)")
    commands = parser.add_subparsers(dest="command", required=True)
    doctor = commands.add_parser("doctor", help="Probe the optional backend in isolation")
    doctor.add_argument("backend", choices=["chemkin", "chemkin_cli"])
    doctor.add_argument("--version")
    doctor.add_argument("--ansys-dir")
    doctor.add_argument("--location", type=Path)
    doctor.add_argument("--model", choices=["ignition", "profile", "pfr", "jsr", "flame", "burner_profile"])
    doctor.add_argument("--timeout", type=float, default=30)
    commands.add_parser("inventory", help="Read experiment XML").add_argument("root")
    for name in ("check", "run", "resume", "retry-failed", "recompute"):
        command = commands.add_parser(name)
        command.add_argument("config")
        if name == "run":
            for option in ("--retry-failed", "--force-rerun", "--discard-previous"):
                command.add_argument(option, action="store_true", help=argparse.SUPPRESS)
        if name in {"resume", "retry-failed"}:
            command.add_argument("--run-id", required=True)
            command.add_argument("--attempt-id", required=True)
    for name in ("score", "redraw", "snapshot"):
        command = commands.add_parser(name)
        command.add_argument("output")
        if name == "score":
            command.add_argument("--scoring-config")
        elif name == "redraw":
            command.add_argument("--figure-config")
    for name in ("cancel", "skip"):
        command = commands.add_parser(name)
        command.add_argument("--run-id", required=True)
        command.add_argument("--attempt-id", required=True)
        if name == "skip":
            command.add_argument("--task-id", required=True)
            command.add_argument("--case-id", required=True)
    compare = commands.add_parser("compare")
    compare.add_argument("output")
    compare.add_argument("sources", nargs="+")
    compare.add_argument("--dataset-policy", choices=["intersection", "union"], default="intersection")
    result = commands.add_parser("result").add_subparsers(dest="action", required=True)
    for action in ("inspect", "import", "export"):
        entry = result.add_parser(action)
        entry.add_argument("source", type=Path)
        if action == "export":
            entry.add_argument("destination", type=Path)
            entry.add_argument("--completeness", choices=["complete", "lightweight", "partial"], default="complete")
            entry.add_argument("--charts-only", action="store_true")
    project = commands.add_parser("project").add_subparsers(dest="action", required=True)
    export_project = project.add_parser("export")
    export_project.add_argument("project_id")
    export_project.add_argument("destination", type=Path)
    export_project.add_argument("--mode", choices=["inputs_and_simulations_only", "with_selected_batches",
                                                   "with_all_saved_batches"], default="inputs_and_simulations_only")
    export_project.add_argument("--selected", action="append", default=[])
    import_project = project.add_parser("import")
    import_project.add_argument("source", type=Path)
    import_project.add_argument("--name", required=True)
    analysis = commands.add_parser("analyze", help="Legacy analysis write path is disabled")
    analysis.add_argument("output")
    analysis.add_argument("--case")
    analysis.add_argument("--species")
    analysis.add_argument("--no-rop", action="store_true")
    analysis.add_argument("--row", type=int)
    analysis.add_argument("--target")
    analysis.add_argument("--reactions")
    analysis.add_argument("--temperature-proxy", action="store_true")
    analysis.add_argument("--time", type=float)
    return parser


def _print(data):
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _run(client, args):
    config = load_config(args.config)
    # Stable within a workspace without exposing the configuration's host path.
    simulation_id = digest(["cli", config.output])
    operation = {"check": "start", "run": "start", "retry-failed": "retry_failed"}.get(
        args.command, args.command)
    source = ({"run_id": args.run_id, "attempt_id": args.attempt_id}
              if operation in {"resume", "retry_failed"} else None)
    if config.retry_failed and operation != "retry_failed":
        raise ValueError("Use the retry-failed subcommand with a source run and attempt")
    if config.retry_failed:
        config = replace(config, retry_failed=False)
    plan = check_config(client, config, simulation_id=simulation_id, operation=operation, source_ref=source)
    if args.command == "check":
        _print(plan)
        return int(bool(plan["totals"]["B"]))
    receipt = submit(client, plan, source_ref=source)
    _print(receipt)
    latest = wait_attempt(client, receipt)
    _print(latest)
    if latest["phase"] != "completed" or latest["indeterminate"]:
        return 1
    marker = client.identity.path / latest["output_ref"] / "manifest.json"
    manifest = json.loads(marker.read_text(encoding="utf-8"))
    return int(any(result["status"] != "success" for result in manifest["results"]))


@contextmanager
def _exchange(client):
    """Use a short, one-time inbox for an explicitly selected local artifact."""
    from .project_archive import _check_ancestors

    exchange = client.identity.path / "exchange"
    exchange.mkdir(exist_ok=True)
    _check_ancestors(exchange)
    with tempfile.TemporaryDirectory(prefix="st-", dir=exchange) as temporary:
        yield Path(temporary)


def _transfer(source, destination):
    from .project_archive import _check_ancestors, _regular

    source, destination = Path(source).absolute(), Path(destination).absolute()
    _check_ancestors(source.parent)
    _check_ancestors(destination.parent)
    _regular(source)
    if source.stat().st_size > 65 * 1024 ** 3:
        raise ValueError("Archive exceeds the transfer limit")
    with source.open("rb") as original, destination.open("xb") as copy:
        try:
            shutil.copyfileobj(original, copy, 1024 * 1024)
        except BaseException:
            copy.close()
            destination.unlink(missing_ok=True)
            raise


@contextmanager
def _open_selection(client, source, *, importing=False):
    from .result_package import is_package, ResultPackageError, validated_result
    from .project_archive import _check_ancestors, _regular
    from .workspace_access import relative_ref

    source = Path(source).absolute()
    root = client.identity.path
    if source.resolve().is_relative_to(root) and not importing:
        if is_package(source):
            _check_ancestors(source.parent)
            _regular(source, directory=source.is_dir())
        yield open_result(client, source)
        return
    if not is_package(source):
        raise ValueError("External result sources must be a .ptresult.zip or a standalone package directory")
    with _exchange(client) as exchange:
        if source.is_dir():
            with validated_result(source, exchange) as (stage, head):
                if stage is None:
                    raise ResultPackageError(head)
                staging = exchange / "result.ptresult"
                shutil.copytree(stage, staging)
        else:
            staging = exchange / "result.ptresult.zip"
            _transfer(source, staging)
        selected = write(client, "resource.register",
                         payload={"relative": relative_ref(root, staging), "purpose": "result"})
        yield write(client, "result.import" if importing else "result.open",
                    payload={"resource_ref": selected["resource_ref"]})


def _project_archive(client, args):
    from .workspace_access import relative_ref

    root = client.identity.path
    with _exchange(client) as exchange:
        stored = exchange / "project.ptproj.zip"
        archive_ref = relative_ref(root, stored)
        if args.action == "import":
            _transfer(args.source, stored)
            return write(client, "archive.import", payload={"archive": archive_ref, "name": args.name})
        project = client.open_project(args.project_id)
        response = write(client, "archive.export", project_id=args.project_id, expected_revision=project["revision"],
                         payload={"archive": archive_ref, "mode": args.mode, "selected": args.selected})
        _transfer(stored, args.destination)
        return {**response, "archive": str(args.destination.absolute())}


def main(argv=None):
    parser = _parser()
    args = parser.parse_args(argv)
    command = args.command
    if command == "doctor":
        if args.backend == "chemkin_cli":
            from .backends.chemkin_cli import doctor_chemkin_cli

            if args.location and args.ansys_dir:
                parser.error("Use one installation location")
            data = doctor_chemkin_cli({key: value for key, value in
                (("version", args.version), ("location", args.location or args.ansys_dir))
                if value is not None}, model=args.model)
            _print(data)
            return int(data["code"] != "ok")
        if args.location or args.model:
            parser.error("--location and --model are specific to doctor chemkin_cli")
        from .backends.environment import doctor

        try:
            data = doctor({key: value for key, value in
                           (("version", args.version), ("ansys_dir", args.ansys_dir))
                           if value is not None}, timeout=args.timeout)
        except ValueError as error:
            data = {"available": False, "reason_code": "invalid_config", "reason": str(error)}
        _print(data)
        return int(not data.get("available"))
    if command == "inventory":
        experiments = [load_experiment(path) for path in discover_experiments(args.root)]
        _print({"xml_count": len(experiments),
                "points": sum(len(group.points) for exp in experiments for group in exp.groups),
                "measurement_values": sum(len(series.y) for exp in experiments for series in exp.observations),
                "types": dict(Counter(exp.kind for exp in experiments)),
                "parse_issues": {exp.path: exp.issues for exp in experiments if exp.issues}})
        return 0
    if command == "analyze":
        parser.error("Legacy analysis writes are disabled. Controlled stored-history analysis requires T08.")
    if command == "run" and (args.retry_failed or args.force_rerun or args.discard_previous):
        parser.error("Use resume, retry-failed or recompute. In-place discard is disabled.")
    from .result_package import ResultPackageError, export_result, inspect_result, is_package
    try:
        if command == "result" and args.action == "inspect":
            response = inspect_result(args.source)
            _print(response)
            return int(response["status"] != "ready")
        if command == "result" and args.action == "export":
            if not is_package(args.source) and not args.source.resolve().is_relative_to((args.workspace or project_root()).resolve()):
                raise ValueError("Native result exports must originate inside the selected workspace")
            response = export_result(args.source, args.destination, completeness=args.completeness, charts_only=args.charts_only)
            _print(response)
            return int(response["status"] != "ready")
        client = connect(args.workspace or project_root(), start=command not in {"cancel", "skip"})
        if command in {"check", "run", "resume", "retry-failed", "recompute"}:
            return _run(client, args)
        if command in {"cancel", "skip"}:
            details = {"task_id": args.task_id, "case_id": args.case_id} if command == "skip" else {}
            response = write(client, f"attempt.{command}", run_id=args.run_id, attempt_id=args.attempt_id,
                             payload=details)
        elif command == "project":
            response = _project_archive(client, args)
        elif command == "result":
            with _open_selection(client, args.source, importing=True) as response:
                pass
        elif command == "compare":
            from .workspace_access import relative_ref

            with ExitStack() as selected:
                opened = [selected.enter_context(_open_selection(client, path)) for path in args.sources]
                for head in opened:
                    if head.get("status") == "quarantined":
                        raise ResultPackageError(head)
                response = write(client, "result.combine", payload={
                    "sources": [result_ref(head) for head in opened],
                    "output": relative_ref(client.identity.path, args.output), "dataset_policy": args.dataset_policy})
        else:
            with _open_selection(client, args.output) as response:
                if response.get("status") == "quarantined":
                    raise ResultPackageError(response)
                if command != "snapshot":
                    config = args.figure_config if command == "redraw" else args.scoring_config
                    options = load_yaml(Path(config).read_text(encoding="utf-8")) if config else None
                    response = write(client, f"result.{command}",
                                     payload={**result_ref(response), "options": options})
        _print(response)
        return int(response.get("status") in {"quarantined", "degraded"})
    except ResultPackageError as error:
        _print({"error": {"code": "result_unavailable", "capability": error.capability,
                          "reason": str(error)}, "result": error.head})
        return 1
    except (OSError, ValueError, RuntimeError) as error:
        _print(show_error(error))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
