"""Isolated test doubles for review-only graph fixtures, plus decisions for real runs."""
import json
import os
from pathlib import Path
import tempfile
from uuid import uuid4

from lib.harness.dispatch import private_storage as storage, legacy_records as originals
from lib.harness.qa import acceptance, verification_evidence
from lib.harness.task_graph import records

_TEST_STATE = None


def rows(item, ref):
    result = []
    for platform in item["platforms"]:
        for expected in item["requirements"]:
            row = {"writer_id": item["writer_id"], "platform": platform, "state": "fixture scenario",
                   "requirement": expected, "observed": "verified expected fixture result", "run_sha256": ref["sha256"]}
            if item["ui"]:
                row.update(visual="fixture layout compared", accessibility="fixture focus checked",
                           baseline=(item["baselines"] or ["des-baseline-001"])[0])
            result.append(row)
    return result


def project_check(pack, root=None):
    if pack["standards_contract"]["index_fingerprint"] is None:
        return {}
    from lib.documents.project_reading import material
    _, _, digest, remaining = material(root or Path.cwd(), pack)
    excluded = [{"paths": remaining, "reason": "outside fixture scope"}] if remaining else []
    return {"project_read": {"sha256": digest, "excluded": excluded}}


def self_check(pack, receipt):
    rules = [rule for leaf in pack["standards_contract"]["leaves"] for rule in leaf["rule_ids"]]
    paths = list(receipt["files"] or receipt.get("outcome", {}).get("reviewed_paths", []) or pack["task"]["owned_paths"])
    return {**project_check(pack, Path(receipt["project"])), "rule_checks": [{"rule_ids": rules, "paths": paths, "observation": "fixture source inspected"}],
            "acceptance": rows(acceptance.target(pack["task"]), receipt["checks"][0]["run_evidence"])}


def run_rows(refs):
    result = []
    for ref in refs:
        run = records.decode(records.read_record(Path(ref["path"])))
        pack = records.decode(records.read_record(Path(run["task_pack"]["path"])))
        result.extend(rows(acceptance.target(pack["task"]), ref))
    return result


def historical_capture_registry(root):
    """An unregistered graph may coexist with sealed historical QA receipts.

    Only the test fixture supplies the old read-only catalog. Production must
    continue to reject a missing catalog when a historical PM slot exists.
    """
    import sqlite3
    from contextlib import closing
    from lib.harness.dispatch import legacy_ledger

    folder = storage.legacy_project_dir(root) / ".admission"
    with storage.state_directory(folder, create=True):
        path = folder / "active.sqlite3"
        path.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.executescript(f"""
                PRAGMA user_version={legacy_ledger.LEDGER_VERSION};
                CREATE TABLE project(identity TEXT);
                CREATE TABLE registrations(path TEXT PRIMARY KEY, owner TEXT, disposition TEXT);
                CREATE TABLE requests(request TEXT PRIMARY KEY);
                CREATE TABLE pending(path TEXT PRIMARY KEY);
            """)
            conn.execute("INSERT INTO project VALUES (?)", (legacy_ledger._identity(root),))


def stage_details(pack, body):
    """Model a sealed Reviewer run for graph tests that have no live registered host."""
    global _TEST_STATE
    if not pack.get("acceptance_targets"):
        return {}
    if not os.environ.get(storage.STATE_HOME_ENV):
        _TEST_STATE = tempfile.TemporaryDirectory()
        os.environ[storage.STATE_HOME_ENV] = str(Path(_TEST_STATE.name).resolve())
    root = Path.cwd()
    task = pack["task"]
    pm = "codex:" + str(uuid4())
    _, scratch = verification_evidence._scratch(root, pm, task["request_id"])
    scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
    state = storage.legacy_project_dir(root) / records.digest(pm.encode())
    with storage.state_directory(state, create=True):
        pass
    details = {"findings": [], "verification": [], "acceptance": []}
    for item in pack["acceptance_targets"]:
        platform = item["platforms"][0]
        name = "verification-run-" + uuid4().hex
        probe = {"platform": platform, "tool": sorted(acceptance.TOOLS.get(platform, {"fixture"}))[-1],
                 "interaction": "fixture loaded", "visual": "layout compared", "accessibility": "focus checked"}
        output = scratch / (name + ".log")
        output.write_bytes(b"fixture loaded\nlayout compared\nfocus checked\n")
        command = "fixture-e2e-" + platform
        snapshot = {"identity": {"project": str(root), "pm_id": pm, "request_id": task["request_id"],
                                "task_id": task["id"], "agent_ref": task["agent_ref"], "record": str(root / "graph")},
                    "command_plan": {"run": command, "expected": "exit 0", "probe": probe}}
        run = {"schema_version": 1, "task_pack": {"sha256": records.digest(body)}, "snapshot": snapshot,
               "review": None, "result": {"command": command, "exit_code": 0, "status": "passed",
                          "probe_matched": acceptance.matched(snapshot["command_plan"], output, records.digest(output.read_bytes())),
                          "output": {"path": str(output), "sha256": records.digest(output.read_bytes())}}}
        path = output.with_suffix(".json")
        path.write_text(json.dumps(run))
        ref = {"path": str(path), "sha256": records.digest(path.read_bytes())}
        originals.preserve_original(root, path, ref["sha256"])
        originals.preserve_original(root, output, run["result"]["output"]["sha256"])
        storage.save_json(state / ("verification-run-" + ref["sha256"] + ".json"), ref)
        details["verification"].append({"command": command, "exit_code": 0,
                                        "log_ref": "verification-run:" + str(path) + "@" + ref["sha256"]})
        details["acceptance"].extend(rows(item, ref))
    return {"review_details": details}
