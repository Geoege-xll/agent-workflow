"""首次交付前追加需求，使用真实文件与私有签收，宿主终态由现有夹具提供。"""

from copy import deepcopy
import unittest

from lib.delivery.worktree_cli import git, head, scope
from lib.harness.dispatch import task_delivery, task_pool
from lib.harness.qa import writer_outcome
from lib.harness.task_graph import records
from tests.harness.dispatch import test_writer_outcomes as fixtures
from tests.harness.task_graph.test_scheduler_boundaries import no_document_change


class RevisionBaselineTest(unittest.TestCase):
    def setUp(self):
        self.flow = fixtures.WriterOutcomeTest()
        self.addCleanup(self.flow.doCleanups)
        self.flow.setUp()
        f = self.f = self.flow.f
        self.command = "cat src/one"
        f.start(checks=[self.command], owned=["src/one", "src/absent"])
        self.token, self.initial = f.read_delivery(f.target, f.agent)
        self.file = f.root / "src/one"

    def revise(self, number):
        f = self.f
        fields = {"controlled_document_projection": no_document_change(), "goal": f"Append feature {number}"}
        f.update({"tasks": {"api": {"revise": {"set": fields, "source": f"user:append-{number}"}}}})
        args = f.root, f.pm, f.agent, f.request, "api"
        self.token = task_delivery.refresh(*args, self.token, installed=None)["delivery_credential"]
        task_delivery.read_task(*args, self.token, installed=None)
        task_delivery.acknowledge(*args, self.token, number, f"fixture:revision-{number}", installed=None)

    def submit(self, *paths, diff=None):
        options = [arg for path in paths for arg in ("--changed-path", path)]
        run = self.f.delivery_cli("api", self.token, "run-verification", "--check-command", self.command, *options)
        return self.flow.submit("api", run["writer_verification"], diff=diff)["writer"]

    def test_two_accepted_revisions_keep_the_unsubmitted_change(self):
        f = self.f
        base = head(f.root)
        self.file.write_text("written before revision one\n")
        git(f.root, "add", "--", "src/one")
        git(f.root, "commit", "-m", "fixture change")
        diff = f.write("delta.json", {"repositories": [scope(f.root, base, head(f.root))]})
        self.revise(1)
        self.revise(2)
        self.assertEqual("RUNNING", self.submit("src/one", "src/absent")["state"])
        result = self.submit("src/one", diff=diff)
        self.assertEqual("BUILD_VERIFIED", result["state"], result)

    def test_approved_history_survives_two_native_failures(self):
        from unittest.mock import patch
        from lib.harness.dispatch import project_recovery

        f, case = self.f, self.flow
        writer = f.agent, f.child
        paths = ["src/one", "src/absent/legacy"]
        base = head(f.root)
        (f.root / "src/absent").mkdir()
        (f.root / paths[1]).write_text("legacy\n")
        with patch.object(writer_outcome, "_continuous_paths", return_value=None):
            self.revise(1)

        def run(*options):
            return f.delivery_cli("api", self.token, "run-verification", "--check-command", self.command, *options)

        for revision in range(1, 4):
            if revision == 2:
                paths.append("src/absent/added")
                (f.root / paths[-1]).write_text("added in the first repair\n")
            if revision == 3:
                (f.root / paths[1]).write_text("legacy repaired again\n")
            self.file.write_text(f"change {revision}\n")
            git(f.root, "add", "--", *paths)
            git(f.root, "commit", "-m", f"change {revision}")
            current = scope(f.root, base, head(f.root))
            diff = f.write(f"full-{revision}.json", {"repositories": [current]})
            if revision > 1:
                partial = run("--changed-path", paths[0])
                rejected = case.submit("api", partial["writer_verification"])
                self.assertIn("full cumulative paths", rejected["writer"]["reason"])
            if revision == 3:
                # 只交最早授权的 A/B，即使 A/B 本轮都有新差异，也不能漏掉上一轮已送审的 C。
                omitted = run("--changed-path", paths[0], "--changed-path", paths[1])
                rejected = case.submit("api", omitted["writer_verification"])
                self.assertIn("full cumulative paths", rejected["writer"].get("reason", ""))
            result = run(*(option for path in paths for option in ("--changed-path", path)))
            delivery = result["writer_verification"]
            if revision == 1:
                with patch.object(project_recovery, "_actor", return_value=dict(current="before")):
                    preview = case.submit("api", delivery, diff=diff, history="--preview-history")
                with patch.object(project_recovery, "_actor", return_value=dict(current="after", previous="before")):
                    ready = case.submit("api", delivery, diff=diff, history=preview["apply_flag"])
            else:
                wrong = f.write("wrong.json", {"repositories": [dict(current, base_revision=head(f.root))]})
                rejected = case.submit("api", delivery, diff=wrong)
                self.assertIn("approved Git bases", rejected["qa"]["reason"])
                ready = case.submit("api", delivery, diff=diff)
            self.assertEqual("ready", ready["qa"]["status"], ready)
            if revision == 3:
                reviewed = case.independent_review(paths, [result["evidence"]])
                self.assertEqual([current], reviewed["repositories"])
                break
            finding = {"blocking": True, "severity": "P1", "owner_role": "xy-backend",
                       "detail": "rework", "next_step": "correct change", "evidence_refs": ["src/one:1"]}
            failed = case.independent_review(paths, [result["evidence"]], finding=finding)
            f.update({"tasks": {"api": {"rework_from_qa": failed["rework"][0]["rework_from_qa"]}}})
            f.update({"tasks": {"api": {"set": {"state": "RUNNING"}}}})
            f.agent, f.child = writer
            args = f.root, f.pm, f.agent, f.request, "api"
            self.token = task_delivery.refresh(*args, self.token, installed=None)["delivery_credential"]
            task_delivery.read_task(*args, self.token, installed=None)
            task_delivery.acknowledge(*args, self.token, revision + 1, "fixture:rework", installed=None)
            empty = run("--outcome", "no_change", "--reason", "unchanged after revision")
            self.assertIn("cumulative file delivery", case.submit("api", empty["writer_verification"])["writer"]["reason"])

    def test_reverting_the_change_is_not_a_new_delivery(self):
        original = self.file.read_bytes()
        self.file.write_text("unsubmitted\n")
        self.revise(1)
        self.file.write_bytes(original)
        self.assertEqual("RUNNING", self.submit("src/one")["state"])

    def test_only_additive_ownership_preserves_the_original_before_image(self):
        f = self.f
        index = task_pool._project_pool(f.root) / records.digest(f.pm.encode()) / "index.json"
        grant = task_delivery._read(index, f.identity)
        first = grant["facts"]["writer_files"]["files"]["src/one"]
        self.file.write_text("before added authority\n")
        (f.root / "src/added").write_text("already there at the time of expansion\n")
        task = dict(self.initial["task_pack"]["task"], task_revision=1,
                    owned_paths=["src/one", "src/absent", "src/added"])

        def capture():
            facts = deepcopy(grant["facts"])
            facts["revision"] = [1, None]
            writer_outcome.capture_baseline(f.root, task, facts, grant)
            return facts

        expanded = capture()
        self.assertIsNone(expanded["writer_baseline"])
        files = expanded["writer_files"]["files"]
        self.assertEqual(first, files["src/one"])
        self.assertEqual(records.file_digest(f.root, "src/added"), files["src/added"][0])
        git(f.root / "src", "init", "-b", "main")
        self.assertNotEqual(first, capture()["writer_files"]["files"]["src/one"])

    def test_unrelated_or_unaccepted_grant_cannot_supply_a_before_image(self):
        f = self.f
        index = task_pool._project_pool(f.root) / records.digest(f.pm.encode()) / "index.json"
        grant = task_delivery._read(index, f.identity)
        self.file.write_text("other work\n")
        for case in ("agent", "thread", "unread", "gap", "path", "missing"):
            with self.subTest(case=case):
                previous = deepcopy(grant)
                facts = deepcopy(grant["facts"])
                facts["revision"] = [1, None]
                task = dict(self.initial["task_pack"]["task"], task_revision=1)
                if case == "agent":
                    facts["identity"]["agent_ref"]["agent_id"] = "different"
                elif case == "thread":
                    facts["thread"] = "different"
                elif case == "unread":
                    previous["accepted"] = None
                elif case == "gap":
                    task["task_revision"] = 2
                elif case == "path":
                    task["owned_paths"] = ["src/one"]
                else:
                    previous["facts"].pop("writer_files")
                writer_outcome.capture_baseline(f.root, task, facts, previous)
                self.assertEqual(records.file_digest(f.root, "src/one"), facts["writer_files"]["files"]["src/one"][0])


class UpgradeDeliveryTest(unittest.TestCase):
    """只还原旧签发事实格式。私有签收、原生输入解析、Git、验证与独立 QA 结算走现有入口。"""

    def test_legacy_cumulative_delivery(self):
        import json
        from unittest.mock import patch
        from lib.harness.dispatch import project_recovery

        case = fixtures.WriterOutcomeTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        f = case.f
        sizes = {"api": 33, "web": 34, "routing": 18}
        folders = {"api": "src/api", "web": "client/new", "routing": "src/routing"}
        command = "cat src/one"
        client = f.root / "client"
        client.mkdir()
        git(client, "init", "-b", "main")
        git(client, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "--allow-empty", "-m", "baseline")
        original = fixtures.fixtures.writer_graph

        def graph(*args, **kwargs):
            source, qa = original(*args, **kwargs)
            template, reviewer = source["tasks"]
            writers = []
            for key, folder in folders.items():
                writer = deepcopy(template)
                writer.update(id=key, agent_alias=key + "-writer", owned_paths=[folder], semantic_locks=[],
                              verification_commands=[command])
                for document in writer["controlled_document_access"]["documents"]:
                    document["applies_to"] = [folder]
                writers.append(writer)
            source["tasks"] = [*writers, reviewer]
            return source, qa

        with patch.object(fixtures.fixtures, "writer_graph", graph):
            f.start()
        parent = f.native / f"rollout-2026-12-05T13-00-00-{f.owner}.jsonl"
        parent.write_text(json.dumps(dict(type="session_meta", payload=dict(id=f.owner, cwd=str(f.root)))) + "\n")

        def message(text):
            with parent.open("a") as out:
                out.write(json.dumps(dict(type="event_msg", payload=dict(type="user_message", message=text))) + "\n")

        self.enterContext(patch.object(project_recovery, "_check_actor", return_value=f.owner))
        capture = writer_outcome.capture_baseline

        def legacy(root, task, facts, previous):
            capture(root, task, facts, previous)
            facts["writer_files"].pop("absent_roots", None)
            facts["writer_files"].pop("origin_revision", None)
            facts["writer_files"].pop("owners", None)

        base = head(f.root)
        paths, runs = [], []
        for key, size in sizes.items():
            with patch.object(writer_outcome, "capture_baseline", legacy):
                token, _ = f.read_delivery(f.target, f.agent) if key == "api" else case.bind(key)
            folder = folders[key]
            (f.root / folder).mkdir()
            names = [f"{folder}/file-{i}" for i in range(size)]
            for name in names:
                (f.root / name).write_text("historical change\n")
            paths.extend(names)
            for revision in range(1, {"api": 2, "web": 1, "routing": 0}[key] + 1):
                fields = {"controlled_document_projection": no_document_change(), "goal": f"Append {revision}"}
                f.update({"tasks": {key: {"revise": {"set": fields, "source": "user:append"}}}})
                args = f.root, f.pm, f.agent, f.request, key
                with patch.object(writer_outcome, "capture_baseline", legacy):
                    token = task_delivery.refresh(*args, token, installed=None)["delivery_credential"]
                task_delivery.read_task(*args, token, installed=None)
                task_delivery.acknowledge(*args, token, revision, "fixture:revision", installed=None)
            (f.root / names[0]).write_text("new delta\n")
            if key == "web":
                # 独立子仓的未跟踪文件不会出现在 git diff HEAD 中。保留可双向验证的补丁。
                body = b"".join(git(client, "diff", "--binary", "--no-index", "--", "/dev/null",
                                    name.removeprefix("client/"), allowed=(1,)) for name in names)
                patch_ref = f.write("client.patch", body)
                web = dict(path="client", base_revision=head(client), head_revision=head(client),
                           diff_fingerprint=patch_ref["sha256"], changed_paths=sorted(names))
            else:
                git(f.root, "add", "--", folder)
                git(f.root, "commit", "-m", key)
            repos = [scope(f.root, base, head(f.root))]
            diffs = {}
            if key != "api":
                repos.append(web)
                diffs["client"] = patch_ref
            diff = f.write(key + ".json", {"scope_ref": {"repositories": repos}, "diffs": diffs})
            options = [arg for name in names for arg in ("--changed-path", name)]
            run = f.delivery_cli(key, token, "run-verification", "--check-command", command, *options)
            proof = run["writer_verification"]
            runs.append(run["evidence"])
            if key == "routing":
                # 最后一位触发者不能缩小其他作者已批准的历史范围。
                partial = f.write("partial.json", {"repositories": repos[:1]})
                result = case.submit(key, proof, diff=partial)
                self.assertIn("full historical", result["qa"]["reason"])
                result = case.submit(key, proof, diff=diff)
                self.assertEqual("ready", result["qa"]["status"], result)
                break
            before = f.sha
            blocked = case.submit(key, proof, diff=diff)
            self.assertIn("--preview-history", blocked["writer"]["reason"])
            self.assertEqual("preview_historical_writer_delivery", blocked["writer"]["next_action"])
            self.assertEqual(sorted(names[1:]), blocked["writer"]["historical_paths"])
            message("核对历史变更")
            preview = case.submit(key, proof, diff=diff, history="--preview-history")
            self.assertEqual("preview", preview.get("status"), preview)
            self.assertNotIn("confirm_sha256", preview)
            self.assertEqual(sorted(names[1:]), preview["historical_paths"])
            self.assertEqual(before, f.sha)
            confirm = preview["apply_flag"]
            self.assertEqual("--apply-history", confirm)
            early = case.submit(key, proof, diff=diff, history=confirm)
            self.assertIn("native user confirmation", early["writer"]["reason"])
            changed_scope = f.write(key + "-other.json", {"scope_ref": {"repositories": repos}, "diffs": diffs})
            if key == "api":
                # 同一输入不得覆盖另一份预览。即便随后原生用户回复相同短语，最初的预览也已失效。
                conflict = case.submit(key, proof, diff=changed_scope, history="--preview-history")
                self.assertIn("conflicting previews", conflict["writer"]["reason"])
                message(preview["user_message"])
                invalid = case.submit(key, proof, diff=diff, history=confirm)
                self.assertIn("conflicting previews", invalid["writer"]["reason"])
                preview = case.submit(key, proof, diff=diff, history="--preview-history")
            message(preview["user_message"])
            stale = case.submit(key, proof, diff=changed_scope, history=confirm)
            self.assertIn("scope or snapshot changed", stale["writer"]["reason"])
            self.assertEqual(before, f.sha)
            applied = case.submit(key, proof, diff=diff, history=confirm)
            self.assertEqual("BUILD_VERIFIED", applied["writer"]["state"], applied)
            self.assertNotEqual("ready", applied["qa"]["status"])
            # 收口按原件保存授权时的补丁，复用原实例时仍看到未掺入其他字段的原生终态。
            from lib.harness.settlement import closeout
            writer = next(w for w in f.load()["tasks"] if w["id"] == key)
            entry = writer["acceptance_evidence"][-1]
            build = records.decode(entry.removeprefix(task_pool.BUILD_VERIFICATION_PREFIX))
            self.assertNotIn("historical_review", build["native_result"])
            preserved = list(closeout._build_references(entry, f.original))
            self.assertEqual(len(set(preserved)), len(preserved))
            self.assertIn(closeout.evidence_path(diff), preserved)
            if key == "web":
                self.assertIn(closeout.evidence_path(patch_ref), preserved)
        reviewed = case.independent_review(sorted(paths), runs)
        self.assertEqual(85, len(paths))
        self.assertEqual(sorted(paths), sorted(p for repo in reviewed["repositories"] for p in repo["changed_paths"]))
