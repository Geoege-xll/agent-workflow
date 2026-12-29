#!/usr/bin/env python3
"""Run workflow maintenance from an independently pinned, extracted host package."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import sys


PACKAGE = Path(__file__).resolve().parents[2]


def _read(path):
    if any(node.is_symlink() for node in (path, *path.parents)):
        raise ValueError("maintenance source requires a physical path")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 4 * 1024 * 1024:
            raise ValueError("maintenance source requires a single-link regular file")
        body = stream.read(4 * 1024 * 1024 + 1)
        if len(body) != info.st_size or len(body) > 4 * 1024 * 1024:
            raise ValueError("maintenance source changed during reading")
        return body


def _sha(body):
    return hashlib.sha256(body).hexdigest()


def verified_package(manifest_path, pin, host):
    # Authenticate the manifest and the bootstrap import closure before loading
    # any code from this independent copy. Never resolve through an active plugin.
    body = _read(manifest_path)
    if _sha(body) != pin:
        raise ValueError("independent candidate manifest digest differs")
    manifest = json.loads(body)
    sources = _read(PACKAGE / "sources.json")
    if _sha(sources) != manifest["runtime_sources_sha256"][host]:
        raise ValueError("independent maintenance package digest differs")
    metadata = json.loads(sources)
    for name in ("plugins/__init__.py", "plugins/runtime_store.py", "plugins/source_pack.py"):
        if _sha(_read(PACKAGE / name)) != metadata["payload_sha256"][name]:
            raise ValueError("independent maintenance bootstrap digest differs")
    sys.path.insert(0, str(PACKAGE))
    from plugins import runtime_store
    manifest, _ = runtime_store._parse_manifest(body, pin, host)
    runtime_store._verify(PACKAGE, manifest, host)
    from plugins import source_pack
    reader = source_pack._AnchoredWorkerImports(metadata)
    preference = "plugins/dispatch_preferences.py"
    reader.digests[preference] = metadata["payload_sha256"][preference]
    sys.meta_path.insert(0, reader)
    return runtime_store


class Parser(argparse.ArgumentParser):
    def error(self, message):
        print(json.dumps({"status": "blocked", "code": "contract_invalid", "next_action": "inspect_original_contract"}), file=sys.stderr)
        raise SystemExit(2)


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--host", choices=("codex", "claude"), required=True)
    parser.add_argument("--manifest", type=Path, required=True, help="original candidate-manifest.json")
    parser.add_argument("--manifest-sha256", required=True, help="independently trusted candidate manifest digest")
    parser.add_argument("--data-root", type=Path, required=True, help="original physical host plugin-data directory")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", allow_abbrev=False)
    prototype = commands.add_parser("prototype-doctor", allow_abbrev=False)
    prototype.add_argument("--project", type=Path, required=True)
    prototype.add_argument("--adapter", required=True)
    prototype.add_argument("--pages", required=True, nargs="+")
    prototype.add_argument("--review-data-dir", type=Path,
                           help="explicit original private review directory")
    for operation in ("cleanup", "permissions"):
        command = commands.add_parser(operation, allow_abbrev=False)
        mode = command.add_mutually_exclusive_group()
        mode.add_argument("--interactive", action="store_true", help="show and authorize the complete plan in the native desktop dialog")
        mode.add_argument("--native-question", action="store_true", help="prepare one exact native PM question")
        mode.add_argument("--native-decision", help="consume the matching observed native decision from the original PM")
        command.add_argument("--project", type=Path)
        command.add_argument("--pm")
        command.add_argument("--history", action="store_true", help="select the current account stable history scope")
    project_cleanup = commands.add_parser("project-cleanup-check", allow_abbrev=False)
    project_cleanup.add_argument("--project", type=Path, required=True)
    project_cleanup.add_argument("--paths", nargs="+", required=True)
    project_cleanup.add_argument("--archive-equivalence", action="append", nargs=2, default=[])
    project_cleanup.add_argument("--expect-revision")
    history_index = commands.add_parser("register-history", allow_abbrev=False)
    history_index.add_argument("--project", type=Path, required=True)
    history_index.add_argument("--pm", required=True)
    history_index.add_argument("--entry", type=Path, required=True)
    history_index.add_argument("--entry-sha256", required=True)
    recover = commands.add_parser("recover", allow_abbrev=False)
    recover.add_argument("--project", type=Path, required=True)
    recover.add_argument("--pm", required=True)
    recover.add_argument("--stopped-task", help="only verify and settle this task's original STOPPED receipt")
    interrupted = commands.add_parser("recover-cleanup", allow_abbrev=False)
    interrupted.add_argument("--transaction", required=True)
    interrupted.add_argument("--history", action="store_true", help="recover a transaction in the current account stable history scope")
    guard = commands.add_parser("guard-permissions", allow_abbrev=False)
    guard.add_argument("--interactive", action="store_true")
    for name in ("runtime-preflight", "runtime-activate", "runtime-preview-rollback", "runtime-rollback",
                 "runtime-preview-cleanup", "runtime-cleanup", "runtime-restore"):
        command = commands.add_parser(name, allow_abbrev=False)
        if name in {"runtime-preflight", "runtime-activate", "runtime-restore"}:
            command.add_argument("--candidate-manifest", type=Path)
            command.add_argument("--candidate-sha256")
        if name in {"runtime-preflight", "runtime-activate"}:
            command.add_argument("--origin-root", type=Path, action="append", default=[])
            command.add_argument("--origin-sha256", action="append", default=[])
        if name in {"runtime-preview-cleanup", "runtime-cleanup"}:
            command.add_argument("--active", required=True)
            command.add_argument("--backup", required=True, type=Path)
            command.add_argument("--backup-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        runtime_store = verified_package(args.manifest, args.manifest_sha256, args.host)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, ImportError) as exc:
        print(json.dumps({"status": "blocked", "code": "original_invalid", "next_action": "preserve_and_inspect_original",
                          "detail": str(exc)}, ensure_ascii=False))
        return 1
    from lib.maintenance import workflow
    from lib.runtime.contracts import fault_details, require
    from lib.runtime.private_files import physical_name
    try:
        data = physical_name(args.data_root, directory=True)
        require(data == args.data_root and not PACKAGE.is_relative_to(data) and not data.is_relative_to(PACKAGE),
                "maintenance copy and host storage must be independent physical roots")
        key = "PLUGIN_DATA" if args.host == "codex" else "CLAUDE_PLUGIN_DATA"
        os.environ[key] = str(data)
        require(runtime_store.plugin_data_root(args.host) == data, "host data root differs")
        from lib.harness.dispatch import session_storage
        parent = session_storage.namespace(data, args.host)
        history = parent / session_storage.STABLE if parent is not None else None
        scope = data
        if getattr(args, "history", False):
            require(history is not None and physical_name(history, directory=True) == history,
                    "missing original native history scope")
            scope = history
        if args.command == "doctor":
            result = {"status": "checked", "package": str(PACKAGE), "manifest_sha256": args.manifest_sha256,
                      "cleanup": workflow.preview(data, args.host, "cleanup"),
                      "permissions": workflow.preview(data, args.host, "permissions")}
            if history is not None and history.is_dir():
                result["history"] = {"cleanup": workflow.preview(history, args.host, "cleanup"),
                                     "permissions": workflow.preview(history, args.host, "permissions")}
        elif args.command == "prototype-doctor":
            from lib.documents.prototype_file_entry import diagnose_delivery
            project = physical_name(args.project, directory=True)
            require(project == args.project and not data.is_relative_to(project) and not project.is_relative_to(data),
                    "original project differs from maintenance data root")
            result = diagnose_delivery(project, args.adapter, args.pages,
                                        data_dir=args.review_data_dir or data / "prototype-reviews")
        elif args.command == "project-cleanup-check":
            from lib.maintenance import project_cleanup
            project = physical_name(args.project, directory=True)
            require(project == args.project and not data.is_relative_to(project) and not project.is_relative_to(data),
                    "original project differs from maintenance data root")
            result = project_cleanup.preview(data, args.host, project, args.paths, args.archive_equivalence,
                                             expected=args.expect_revision)
        elif args.command == "register-history":
            project = physical_name(args.project, directory=True)
            require(project == args.project and not data.is_relative_to(project) and not project.is_relative_to(data),
                    "original project differs from maintenance data root")
            result = workflow.register_history(data, args.host, project, args.pm, args.entry, args.entry_sha256)
        elif args.command == "recover":
            project = physical_name(args.project, directory=True)
            require(project == args.project and not data.is_relative_to(project) and not project.is_relative_to(data),
                    "original project differs from maintenance data root")
            result = workflow.recover_plan(data, args.host, project, args.pm, PACKAGE, args.manifest_sha256,
                                           stopped_task=args.stopped_task)
        elif args.command == "recover-cleanup":
            result = workflow.recover_cleanup(scope, args.host, args.transaction)
        elif args.command == "guard-permissions":
            result = workflow.guard_permissions(args.host, interactive=args.interactive)
        elif args.command.startswith("runtime-"):
            result = workflow.runtime_action(runtime_store, args)
        elif args.interactive:
            result = workflow.apply_desktop(scope, args.host, args.command)
        elif args.native_question:
            require(args.project is not None and args.pm, "native question requires the original PM and project")
            result = workflow.prepare_native(scope, args.host, args.command,
                                             physical_name(args.project, directory=True), args.pm)
        elif args.native_decision:
            result = workflow.apply_native(scope, args.host, args.command, args.native_decision)
        else:
            result = workflow.preview(scope, args.host, args.command)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, ImportError, RecursionError) as exc:
        result = {"status": "blocked", **fault_details(exc), "detail": str(exc)}
        if transaction := getattr(exc, "maintenance_transaction", None):
            result.update(transaction=transaction, next_action="recover_cleanup_transaction")
        print(json.dumps(result, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
