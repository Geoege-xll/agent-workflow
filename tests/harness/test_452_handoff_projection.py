"""Bounded model handoff and exact originals, using the previous same-fault evidence reader."""
from argparse import ArgumentParser
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4
from unittest.mock import patch

from lib.harness.dispatch import private_storage as storage, session_flow, session_roles
from lib.runtime import record_io as records
from lib.runtime.contracts import TaskGraphError
from tests.harness import test_452_faults as previous


class ProjectionReplay(unittest.TestCase):
    setUp = previous.OriginalFaultReplay.setUp

    def test_actual_scale(self):
        original = Path(self.review["instructions"]["activation_file"]).read_bytes()
        changes, = [json.loads(line) for line in original.decode().splitlines()
                    if line.startswith("[") and len(line) > 30_000]
        scope = self.review["scope"]
        context = self.review["instructions"]["review_context"]
        originals = self.review["instructions"]["review_runs"]
        receipt_sizes = []
        for run in originals:
            body = Path(run["path"]).read_bytes()
            self.assertEqual(records.digest(body), run["sha256"])
            receipt_sizes.append(len(body))
        print(f"captured original activation: 1 file / {len(original)} B; mechanical files: {len(changes[0]['files'])}; "
              f"original command receipts: {len(receipt_sizes)} / {sum(receipt_sizes)} B ({receipt_sizes})")
        for host, isolated in (("codex", False), ("claude", False), ("codex", True)):
            marker = "xy-" + uuid4().hex
            pm = host + ":" + str(uuid4())
            profile = session_roles.resolve(self.project, pm, {"role": "xy-backend"}, "reviewer", "injected")
            if isolated:
                row, = changes
                packet = dict(marker=marker, reviewer="reviewer", thread=str(uuid4()), workspace=str(self.project),
                              approval={"scope": scope, "digest": row["approval"]},
                              source_baseline={"files": {name: value["before"] for name, value in row["files"].items()}},
                              git_bases={}, writer="writer", writer_workspace=str(self.project),
                              delivery={"snapshot": {"files": {name: value["after"] for name, value in row["files"].items()}},
                                        "changed": sorted(row["files"]), "repositories": row["repositories"], "runs": originals},
                              native_transcript_paths=[run["path"] for run in originals], review_context=context)
                sections = packet
            else:
                task = dict(approval={"scope": scope}, delivery={"repositories": self.review["repositories"]})
                sections = session_flow._compact_review_sections(task, {"review_changes": changes}, context, originals)
            results = []
            required_fields = storage.REVIEW_PACKET_FIELDS if isolated else storage.REVIEW_SHARED_FIELDS
            for indexed in (False, True):
                folder = self.home / (host + ("-isolated" if isolated else "-shared") + ("-index" if indexed else "-v1"))
                folder.mkdir(mode=0o700)
                ref = storage.store_review_handoff(folder, marker, sections, plan_folder=folder, indexed=indexed)
                contract = ("indexed-packet" if isolated else "indexed-pages") if indexed else ("packet-pages" if isolated else "pages")
                binding = dict(marker=marker, profile=profile, shared_nonce=None if isolated else "test",
                               host_permissions=not isolated, shared_workspace=not isolated,
                               review_handoff=ref, review_handoff_packet=isolated, review_originals_contract=contract)
                activation, (_, skills) = session_roles.bound_activation_bundle(binding)
                required = storage.review_handoff_files(folder, marker, ref, required_fields=required_fields,
                    expected_sections=sections, required_only=True)
                all_files = storage.review_handoff_files(folder, marker, ref, required_fields=required_fields)
                handoff_bytes = sum(Path(path).stat().st_size for path in required)
                activation_bytes = len(activation.encode())
                skills_bytes = sum(len(body.encode() if isinstance(body, str) else body) for _, body in skills)
                result = (len(required) + 1, handoff_bytes + activation_bytes)
                results.append(result)
                print(f"{host} {'isolated' if isolated else 'shared'} {'index-v2' if indexed else 'pages-v1'}: "
                      f"mandatory handoff {result[0]} / {result[1]} B (activation {activation_bytes} B, "
                      f"index {Path(ref['index_path']).stat().st_size if indexed else 0} B); "
                      f"original receipts {len(receipt_sizes)} / {sum(receipt_sizes)} B; Skills {len(skills)} / {skills_bytes} B; "
                      f"total model reads {result[0]+len(receipt_sizes)+len(skills)} / {result[1]+sum(receipt_sizes)+skills_bytes} B; "
                      f"all handoff data {len(all_files)} / {sum(Path(path).stat().st_size for path in all_files)} B")
                if indexed:
                    index = json.loads(Path(ref["index_path"]).read_bytes())
                    field = "delivery" if isolated else "review_changes"
                    section = next(row for row in index["sections"] if row["field"] == field)
                    on_demand = section["first_page"]
                    self.assertNotIn(on_demand, required)
                    raw = subprocess.check_output(["cat", "--", on_demand])
                    self.assertEqual(records.digest(raw), all_files[on_demand])
                    self.assertGreater(section["pages"], 2)
                    last = Path(on_demand).with_name(f"{marker}.review-{int(Path(on_demand).stem.rsplit('-',1)[-1])+section['pages']-1:04d}.txt")
                    self.assertNotIn(str(last), required)
                    last_body = last.read_bytes()
                    for damaged in (None, last_body + b"tampered"):
                        if damaged is None:
                            last.unlink()
                        else:
                            last.write_bytes(damaged)
                            last.chmod(0o600)
                        with self.assertRaises(TaskGraphError):
                            storage.review_handoff_files(folder, marker, ref, required_fields=required_fields, required_only=True)
                    last.write_bytes(last_body)
                    last.chmod(0o600)
                    self.assertEqual(required, storage.review_handoff_files(folder, marker, ref,
                                     required_fields=required_fields, required_only=True))
            self.assertLess(results[1][0], results[0][0] // 3)
            self.assertLess(results[1][1], results[0][1] // 3)


class ProjectionBound(unittest.TestCase):
    def test_mechanical_scale_and_exact_exceptions(self):
        measurements = []
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary).resolve()
            for size in (100, 5000):
                marker = "xy-" + uuid4().hex
                hashes = {f"file-{i:06d}": {"before": None, "after": ["a" * 64, 0]} for i in range(size)}
                hashes["unexpected"] = {"before": {"error": "unrecognized"}, "after": None}
                context = [{"previous_finding_untrusted": "precise finding", "business": "full"}]
                inputs = {f"input-{i:06d}": ["b" * 64, 0] for i in range(size)}
                inputs.update(missing=None, malformed=["b" * 64, 0o400])
                sections = dict(scope={"acceptance_items": ["exact item"], "inputs": ["input-dir"]},
                                review_changes=[{"files": hashes}], review_context=context,
                                source_baseline={"inputs": inputs}, review_runs=[{"command": "original command"}])
                ref = storage.store_review_handoff(folder, marker, sections, plan_folder=folder, indexed=True)
                required = storage.review_handoff_files(folder, marker, ref, required_only=True)
                index = json.loads(Path(ref["index_path"]).read_bytes())
                by_field = {row["field"]: json.loads("".join(Path(page["path"]).read_text().replace("\n", "")
                            for page in row["pages"])) for row in index["required"]}
                projection = by_field["review_changes"][0]["files"]
                self.assertEqual(projection["categories"]["added"], size)
                self.assertEqual(projection["exceptions"], {"unexpected": hashes["unexpected"]})
                self.assertEqual(by_field["review_context"], context)
                self.assertEqual(by_field["scope"], sections["scope"])
                self.assertEqual(by_field["review_runs"], sections["review_runs"])
                input_projection = by_field["source_baseline"]["inputs"]
                self.assertEqual(input_projection["categories"], {"present": size, "missing": 1})
                self.assertEqual(input_projection["exceptions"], {"malformed": inputs["malformed"]})
                measurements.append((len(required), sum(Path(path).stat().st_size for path in required)))
            self.assertEqual(measurements[0][0], measurements[1][0])
            self.assertLess(abs(measurements[1][1]-measurements[0][1]), 100)
            print(f"synthetic mechanical 100 -> 5000 entries: mandatory {measurements[0]} -> {measurements[1]}")


class NativeRegression(unittest.TestCase):
    def test_bound_v1_native_contract(self):
        # 模拟升级前实际 v1 分页绑定的冻结正文；验收完全使用当前正式代码。
        original_store = storage.store_review_handoff

        def old_store(*args, **kwargs):
            reference = original_store(*args, **dict(kwargs, indexed=False))
            self.assertEqual({"path", "sha256"}, set(reference))
            return reference

        case = previous.HandoffFaultTest()
        self.addCleanup(case.doCleanups)
        with patch.object(storage, "store_review_handoff", side_effect=old_store) as store:
            case.test_codex_large_review_requires_every_private_page_and_formal_receipt()
            store.assert_called()


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("--evidence-dir", type=Path, required=True)
    args, remaining = parser.parse_known_args()
    previous.EVIDENCE = args.evidence_dir.resolve(strict=True)
    unittest.main(argv=[__file__, *remaining])
