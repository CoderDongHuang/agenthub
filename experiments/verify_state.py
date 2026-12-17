"""Regression checks for crash state, approvals, timeout and concurrent lifecycle calls."""

from concurrent.futures import ThreadPoolExecutor
import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import fencelet


class StateChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.output = ROOT / "experiments" / "results" / (time.strftime("%Y%m%d-%H%M%S") + "-state")
        cls.repository = cls.output / "repository"
        cls.repository.mkdir(parents=True)
        fencelet.git(cls.repository, "init", "-b", "main")
        fencelet.git(cls.repository, "config", "user.name", "Fencelet Verification")
        fencelet.git(cls.repository, "config", "user.email", "verification@localhost")
        (cls.repository / "example.txt").write_text("first\n" + "middle\n" * 40 + "last\n", encoding="utf-8")
        fencelet.git(cls.repository, "add", "example.txt")
        fencelet.git(cls.repository, "commit", "-m", "Initial fixture")
        cls.store = fencelet.Store(cls.repository)
        cls.store.initialize()

    def setUp(self):
        self.task_id = fencelet.create_task(self.store, SimpleNamespace(
            task="Fixture task", base="HEAD", timeout=0.05, codex=sys.executable))

    def tearDown(self):
        self.store.update(self.task_id, status="cancelled", server_pid=None, server_token=None)
        fencelet.cleanup_task(self.store, self.task_id, True)

    def cli(self, *arguments, environment=None):
        return subprocess.run([sys.executable, str(ROOT / "fencelet.py"), "--repo",
                               str(self.repository), *arguments], capture_output=True,
                              text=True, encoding="utf-8", env=environment)

    def test_snapshot_overlap_and_real_merge_conflict(self):
        other = fencelet.create_task(self.store, SimpleNamespace(
            task="Second review fixture", base="HEAD", timeout=10, codex=sys.executable))
        first = Path(self.store.get(self.task_id)["worktree"])
        second = Path(self.store.get(other)["worktree"])
        try:
            source = (first / "example.txt").read_text(encoding="utf-8")
            (first / "example.txt").write_text(source.replace("first", "first task"), encoding="utf-8")
            (second / "example.txt").write_text(source.replace("last", "second task"), encoding="utf-8")
            (first / "new.txt").write_text("untracked", encoding="utf-8")
            fencelet.git(first, "add", "example.txt")
            before = fencelet.git(first, "ls-files", "--stage").stdout
            shown = self.cli("show", self.task_id, "--diff")
            self.assertEqual(shown.returncode, 0, shown.stderr)
            self.assertCountEqual(json.loads(shown.stdout)["files"], ["example.txt", "new.txt"])
            self.assertEqual(fencelet.git(first, "ls-files", "--stage").stdout, before)
            result = self.cli("check", self.task_id, other)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["modified_file_overlap"], {"example.txt": [self.task_id, other]})
            self.assertEqual(json.loads(result.stdout)["outcome"], "merge_only")
            (second / "example.txt").write_text(source.replace("first", "conflicting task"), encoding="utf-8")
            result = self.cli("check", self.task_id, other)
            self.assertEqual(result.returncode, 1)
            self.assertFalse(json.loads(result.stdout)["clean"])
            self.assertEqual(json.loads(result.stdout)["outcome"], "conflict")
            self.assertIsNone(json.loads(result.stdout)["candidate_tree"])
            self.assertEqual(self.cli("check", self.task_id, self.task_id).returncode, 1)
            self.assertEqual(self.cli("cleanup", self.task_id).returncode, 1)
            self.assertEqual(fencelet.git(self.repository, "status", "--porcelain").stdout, "")
        finally:
            fencelet.cleanup_task(self.store, other, True)

    def test_check_runs_validation_against_the_combined_candidate(self):
        other = fencelet.create_task(self.store, SimpleNamespace(
            task="Second validation fixture", base="HEAD", timeout=10, codex=sys.executable))
        self.addCleanup(fencelet.cleanup_task, self.store, other, True)
        first = Path(self.store.get(self.task_id)["worktree"])
        second = Path(self.store.get(other)["worktree"])
        original = (first / "example.txt").read_text(encoding="utf-8")
        (first / "example.txt").write_text(original.replace("first", "first task"), encoding="utf-8")
        (second / "example.txt").write_text(original.replace("last", "last task"), encoding="utf-8")
        command = [sys.executable, "-c",
                   "from pathlib import Path; text=Path('example.txt').read_text(); "
                   "assert 'first task' in text and 'last task' in text"]
        result = self.cli("check", self.task_id, other, "--test", *command)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report["clean"])
        self.assertTrue(report["validation"]["passed"], report["validation"])
        self.assertEqual(report["outcome"], "passed")
        tree = report["candidate_tree"]
        self.assertEqual(fencelet.git(self.repository, "cat-file", "-t", tree).stdout.strip(), "tree")
        self.assertEqual(report["validation"]["command"], command)
        self.assertEqual(report["validation"]["cwd"], ".")
        self.assertEqual(fencelet.git(self.repository, "status", "--porcelain").stdout, "")

        failing_command = [sys.executable, "-c", "raise SystemExit(7)"]
        result = self.cli("check", self.task_id, other, "--test", *failing_command)
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report["clean"])
        self.assertFalse(report["validation"]["passed"])
        self.assertEqual(report["validation"]["exit_code"], 7)
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["candidate_tree"], tree)
        self.assertEqual(fencelet.git(self.repository, "status", "--porcelain").stdout, "")

        timeout_command = [sys.executable, "-c", "import time; time.sleep(5)"]
        result = self.cli("check", self.task_id, other, "--test-timeout", "0.1",
                          "--test", *timeout_command)
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertFalse(report["validation"]["passed"])
        self.assertTrue(report["validation"]["timed_out"])
        self.assertEqual(report["outcome"], "timed_out")
        self.assertEqual(fencelet.git(self.repository, "worktree", "list", "--porcelain").stdout.count("worktree "), 3)

    def test_validation_uses_sanitized_environment_and_rejects_checkout_mutation(self):
        previous = os.environ.get("FENCELET_TEST_SECRET")
        os.environ["FENCELET_TEST_SECRET"] = "do-not-pass"
        self.addCleanup(lambda: os.environ.__setitem__("FENCELET_TEST_SECRET", previous)
                        if previous is not None else os.environ.pop("FENCELET_TEST_SECRET", None))
        command = [sys.executable, "-c", "import os; assert 'FENCELET_TEST_SECRET' not in os.environ"]
        report = json.loads(self.cli("check", self.task_id, "--test", *command).stdout)
        self.assertEqual(report["outcome"], "passed", report)
        self.assertEqual(report["validation"]["environment"], "sanitized")
        self.assertIsNotNone(report["validation"]["removed_environment_hash"])
        mutating = [sys.executable, "-c", "from pathlib import Path; Path('mutation.txt').write_text('changed')"]
        result = self.cli("check", self.task_id, "--test", *mutating)
        self.assertEqual(result.returncode, 1)
        mutated = json.loads(result.stdout)
        self.assertEqual(mutated["outcome"], "failed")
        self.assertTrue(mutated["validation"]["candidate_modified"])

    def test_repository_policy_pins_validation_and_requires_claims(self):
        policy_path = self.repository / fencelet.POLICY_FILENAME
        policy_path.write_text(json.dumps({
            "version": 1,
            "claims_required": True,
            "validation": {"command": [sys.executable, "-c", "pass"],
                            "cwd": ".", "timeout_seconds": 5, "environment": "sanitized"}
        }), encoding="utf-8")
        self.addCleanup(policy_path.unlink)
        shown = self.cli("policy", "show")
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertEqual(json.loads(shown.stdout)["claims_required"], True)
        result = self.cli("check", self.task_id)
        self.assertEqual(result.returncode, 1)
        report = json.loads(result.stdout)
        self.assertEqual(report["outcome"], "policy_violation")
        self.assertTrue(report["policy"]["claims_required"])
        self.store.update(self.task_id, status="completed")
        policy_path.write_text(policy_path.read_text(encoding="utf-8").replace('"timeout_seconds": 5',
                                                                            '"timeout_seconds": 6'),
                               encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "policy changed"):
            fencelet.decide_review(self.store, report["review_id"], "accept", "Reject stale policy")
        mismatch = self.cli("check", self.task_id, "--test", sys.executable, "-c", "different")
        self.assertEqual(mismatch.returncode, 1)
        self.assertIn("does not match", mismatch.stderr)

    def test_clean_git_merge_can_break_a_cross_file_contract(self):
        other = fencelet.create_task(self.store, SimpleNamespace(
            task="Consumer", base="HEAD", timeout=10, codex=sys.executable))
        self.addCleanup(fencelet.cleanup_task, self.store, other, True)
        producer = Path(self.store.get(self.task_id)["worktree"])
        consumer = Path(self.store.get(other)["worktree"])
        (producer / "api.py").write_text("def greet(name): return name\n", encoding="utf-8")
        (consumer / "use.py").write_text("from api import greet\ngreet()\n", encoding="utf-8")
        result = self.cli("check", self.task_id, other, "--test", sys.executable, "-B", "use.py")
        report = json.loads(result.stdout)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(report["modified_file_overlap"], {})
        self.assertTrue(report["clean"])
        self.assertEqual(report["outcome"], "failed")
        self.assertIn("TypeError", report["validation"]["output"])
        (consumer / "use.py").write_text("from api import greet\ngreet('Ada')\n", encoding="utf-8")
        fixed = self.cli("check", self.task_id, other, "--test", sys.executable, "-B", "use.py")
        self.assertEqual(fixed.returncode, 0, fixed.stderr)
        self.assertEqual(json.loads(fixed.stdout)["outcome"], "passed")
        self.assertNotEqual(json.loads(fixed.stdout)["candidate_tree"], report["candidate_tree"])
        self.store.update(other, shared_node_modules="frontend")
        for ids in ((self.task_id, other), (other, self.task_id)):
            result = self.cli("check", *ids, "--test", sys.executable, "-V")
            self.assertEqual(result.returncode, 1)
            self.assertIn("different shared dependency settings", result.stderr)

    def test_brand_and_legacy_database_compatibility(self):
        self.assertEqual(self.store.directory.name, ".fencelet")
        self.assertTrue(self.store.get(self.task_id)["branch"].startswith("codex/fencelet-"))
        self.assertEqual(fencelet.git(self.repository, "status", "--porcelain").stdout, "")
        old_cli = subprocess.run([sys.executable, str(ROOT / "agenthub.py"), "--repo",
                                  str(self.repository), "status"], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(old_cli.returncode, 0, old_cli.stderr)
        self.assertIn(self.task_id, [t["id"] for t in json.loads(old_cli.stdout)["tasks"]])
        repository = self.output / "legacy"
        fencelet.git(self.repository, "clone", "-q", str(self.repository), str(repository))
        original = fencelet.Store(repository)
        original.initialize()
        original.directory.rename(repository / ".agenthub")
        legacy = fencelet.Store(repository)
        self.assertEqual(legacy.directory.name, ".agenthub")
        legacy.initialize()
        self.assertFalse(original.directory.exists())
        self.assertEqual(fencelet.git(repository, "status", "--porcelain").stdout, "")
        original.directory.mkdir()
        original.database.touch()
        with self.assertRaisesRegex(RuntimeError, "Both"):
            fencelet.Store(repository)

    def test_review_rejects_a_changed_task_branch(self):
        row = self.store.get(self.task_id)
        fencelet.git(row["worktree"], "switch", "-c", "different-branch")
        try:
            result = self.cli("check", self.task_id)
            self.assertEqual(result.returncode, 1)
            self.assertIn("branch changed", result.stderr)
        finally:
            fencelet.git(row["worktree"], "switch", row["branch"])

    def test_exact_path_claims_are_atomic_and_released_on_cleanup(self):
        args = SimpleNamespace(task="Claim a file", base="HEAD", timeout=10,
                               codex=sys.executable, claim=["src/api.py"])
        owner = fencelet.create_task(self.store, args)
        self.addCleanup(fencelet.cleanup_task, self.store, owner, True)
        self.assertEqual(self.store.claims(owner), ["src/api.py"])
        with self.assertRaisesRegex(RuntimeError, "already claimed"):
            fencelet.create_task(self.store, SimpleNamespace(
                task="Same file", base="HEAD", timeout=10, codex=sys.executable,
                claim=["src/api.py"]))
        with self.assertRaisesRegex(RuntimeError, "literal repository-relative"):
            fencelet.create_task(self.store, SimpleNamespace(
                task="Invalid path", base="HEAD", timeout=10, codex=sys.executable,
                claim=["../outside.py"]))
        second = fencelet.create_task(self.store, SimpleNamespace(
            task="Different file", base="HEAD", timeout=10, codex=sys.executable,
            claim=["src/ui.py"]))
        self.addCleanup(fencelet.cleanup_task, self.store, second, True)
        fencelet.cleanup_task(self.store, owner, True)
        replacement = fencelet.create_task(self.store, args)
        self.addCleanup(fencelet.cleanup_task, self.store, replacement, True)

    def test_concurrent_path_claim_conflict_has_one_winner(self):
        request = SimpleNamespace(task="Concurrent claim", base="HEAD", timeout=10,
                                  codex=sys.executable, claim=["services/api.py"])

        def create():
            try:
                return ("created", fencelet.create_task(self.store, request))
            except RuntimeError as error:
                return ("rejected", str(error))

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: create(), range(2)))
        created = [value for kind, value in outcomes if kind == "created"]
        rejected = [value for kind, value in outcomes if kind == "rejected"]
        self.assertEqual(len(created), 1, outcomes)
        self.assertEqual(len(rejected), 1, outcomes)
        self.assertIn("already claimed", rejected[0])
        self.addCleanup(fencelet.cleanup_task, self.store, created[0], True)

    def test_claim_scope_blocks_candidate_acceptance_and_is_reported(self):
        claimed = fencelet.create_task(self.store, SimpleNamespace(
            task="Claimed fixture", base="HEAD", timeout=10, codex=sys.executable,
            claim=["expected.py"]))
        self.addCleanup(fencelet.cleanup_task, self.store, claimed, True)
        worktree = Path(self.store.get(claimed)["worktree"])
        (worktree / "unexpected.py").write_text("value = 1\n", encoding="utf-8")
        result = self.cli("check", claimed)
        report = json.loads(result.stdout)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(report["outcome"], "out_of_scope")
        self.assertEqual(report["out_of_scope"], {claimed: ["unexpected.py"]})
        self.assertIsNone(report["validation"])
        self.store.update(claimed, status="completed")
        with self.assertRaisesRegex(RuntimeError, "passing, tested"):
            fencelet.decide_review(self.store, report["review_id"], "accept", "review")
        self.assertEqual(fencelet.decide_review(
            self.store, report["review_id"], "decline", "Declared path did not match the diff")["decision"], "decline")

    def test_audit_export_verifies_tampering_and_review_acceptance_is_frozen(self):
        other = fencelet.create_task(self.store, SimpleNamespace(
            task="Second acceptance fixture", base="HEAD", timeout=10, codex=sys.executable))
        self.addCleanup(fencelet.cleanup_task, self.store, other, True)
        first, second = (Path(self.store.get(task)["worktree"]) for task in (self.task_id, other))
        (first / "example.txt").write_text("first accepted\n", encoding="utf-8")
        (second / "extra.txt").write_text("second accepted\n", encoding="utf-8")
        command = [sys.executable, "-c", "from pathlib import Path; "
                   "assert 'accepted' in Path('example.txt').read_text() and "
                   "Path('extra.txt').exists()"]
        checked = self.cli("check", self.task_id, other, "--test", *command)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        report = json.loads(checked.stdout)
        self.assertEqual(report["outcome"], "passed")
        self.store.update(self.task_id, status="completed")
        self.store.update(other, status="completed")
        accepted = fencelet.decide_review(self.store, report["review_id"], "accept", "Tests and diff reviewed")
        self.assertEqual(accepted["candidate_tree"], report["candidate_tree"])
        with self.assertRaisesRegex(RuntimeError, "already decided"):
            fencelet.decide_review(self.store, report["review_id"], "decline", "Changed my mind")
        review_file = self.output / "review.json"
        exported = fencelet.review_export(self.store, report["review_id"], output=review_file)
        self.assertEqual(exported["candidate_tree"], report["candidate_tree"])
        shown = self.cli("review", "show", report["review_id"])
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertTrue(json.loads(shown.stdout)["sealed"])
        self.assertTrue(json.loads(review_file.read_text(encoding="utf-8"))["sealed"])
        self.assertTrue(fencelet.review_export(
            self.store, None, input_path=review_file)["valid"])
        exported_cli = self.cli("review", "export", report["review_id"],
                                "--output", str(self.output / "review-cli.json"))
        self.assertEqual(exported_cli.returncode, 0, exported_cli.stderr)
        exported_review = json.loads(review_file.read_text(encoding="utf-8"))
        tampered_review = self.output / "review-tampered.json"
        exported_review["report"]["candidate_tree"] = "0" * 40
        tampered_review.write_text(json.dumps(exported_review), encoding="utf-8")
        self.assertFalse(fencelet.review_export(
            self.store, None, input_path=tampered_review)["valid"])
        redacted = fencelet.redact_review({"validation": {
            "command": ["--api-key=secret-value", r"C:\Users\Alice\repo"],
            "output": "Bearer abc.def api_key: value"}})
        self.assertIn("[REDACTED]", redacted["validation"]["command"][0])
        self.assertIn("[LOCAL_USER_PATH]", redacted["validation"]["command"][1])
        self.assertNotIn("secret-value", json.dumps(redacted, ensure_ascii=False))
        with self.store.connect() as connection:
            with self.assertRaisesRegex(Exception, "append-only"):
                connection.execute("UPDATE audit_events SET type='rewritten' WHERE seq=1")
            with self.assertRaisesRegex(Exception, "append-only"):
                connection.execute("DELETE FROM audit_events WHERE seq=1")
            with self.assertRaisesRegex(Exception, "immutable"):
                connection.execute("UPDATE reviews SET report='{}' WHERE id=?", (report["review_id"],))
            with self.assertRaisesRegex(Exception, "retained"):
                connection.execute("DELETE FROM reviews WHERE id=?", (report["review_id"],))

        export = self.output / "audit.jsonl"
        self.assertTrue(fencelet.audit_command(self.store, "export", output=export)["valid"])
        checked_audit = fencelet.audit_command(self.store, "verify", input_path=export)
        self.assertTrue(checked_audit["valid"])
        audit_cli = self.cli("audit", "verify", "--input", str(export))
        self.assertEqual(audit_cli.returncode, 0, audit_cli.stderr)
        self.assertTrue(fencelet.review_export(
            self.store, None, input_path=review_file, audit_path=export)["valid"])
        self.assertFalse(fencelet.review_export(
            self.store, None, input_path=tampered_review, audit_path=export)["valid"])
        rebound_tamper = json.loads(review_file.read_text(encoding="utf-8"))
        rebound_tamper["report"]["candidate_tree"] = "f" * 40
        rebound_tamper["sha256"] = fencelet.hashlib.sha256(
            fencelet.canonical_json(rebound_tamper["report"]).encode("utf-8")).hexdigest()
        rebound_file = self.output / "review-rebound-tamper.json"
        rebound_file.write_text(json.dumps(rebound_tamper), encoding="utf-8")
        self.assertFalse(fencelet.review_export(
            self.store, None, input_path=rebound_file, audit_path=export)["valid"])
        entries = export.read_text(encoding="utf-8").splitlines()
        envelope, event = json.loads(entries[0]), json.loads(entries[1])
        valid_export = self.output / "audit-anchor-valid.jsonl"
        valid_export.write_text("\n".join(entries) + "\n", encoding="utf-8")
        self.assertFalse(fencelet.audit_command(
            self.store, "verify", input_path=valid_export, anchor="f" * 64)["valid"])
        event["data"]["decision"] = "decline"
        entries[1] = json.dumps(event, ensure_ascii=False)
        export.write_text("\n".join(entries) + "\n", encoding="utf-8")
        self.assertFalse(fencelet.audit_command(self.store, "verify", input_path=export)["valid"])
        self.assertFalse(fencelet.verify_audit_entries([{"seq": 1}])["valid"])
        audit_cli = self.cli("audit", "verify", "--input", str(export))
        self.assertEqual(audit_cli.returncode, 1)
        self.assertFalse(fencelet.review_export(
            self.store, None, input_path=review_file, audit_path=export)["valid"])
        review_cli = self.cli("review", "verify", "--input", str(tampered_review))
        self.assertEqual(review_cli.returncode, 1)
        stale = self.cli("check", self.task_id, other, "--test", *command)
        stale_report = json.loads(stale.stdout)
        (first / "example.txt").write_text("changed after review\n", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "changed after this review"):
            fencelet.decide_review(self.store, stale_report["review_id"], "accept", "Review stale candidate")

    def test_review_acceptance_requires_completed_tasks_and_unchanged_target(self):
        worktree = Path(self.store.get(self.task_id)["worktree"])
        (worktree / "valid.py").write_text("value = 1\n", encoding="utf-8")
        checked = self.cli("check", self.task_id, "--test", sys.executable, "-B", "-c",
                           "from pathlib import Path; assert Path('valid.py').read_text()")
        report = json.loads(checked.stdout)
        self.assertEqual(report["outcome"], "passed")
        with self.assertRaisesRegex(RuntimeError, "not completed"):
            fencelet.decide_review(self.store, report["review_id"], "accept", "Needs complete task")
        self.store.update(self.task_id, status="completed")
        (self.repository / "target-moved.txt").write_text("new target\n", encoding="utf-8")
        fencelet.git(self.repository, "add", "target-moved.txt")
        fencelet.git(self.repository, "commit", "-m", "Move review target")
        with self.assertRaisesRegex(RuntimeError, "target moved"):
            fencelet.decide_review(self.store, report["review_id"], "accept", "Stale target")

    def test_acceptance_rejects_a_report_that_no_longer_matches_its_seal(self):
        checked = self.cli("check", self.task_id, "--test", sys.executable, "-c", "pass")
        self.assertEqual(checked.returncode, 0, checked.stderr)
        report = json.loads(checked.stdout)
        with self.store.connect() as connection:
            connection.execute("DROP TRIGGER reviews_report_no_update")
            connection.execute("UPDATE reviews SET report=report || ' ' WHERE id=?", (report["review_id"],))
            connection.execute("""CREATE TRIGGER reviews_report_no_update
                BEFORE UPDATE OF id,created,report,report_hash,audit_seal_hash ON reviews
                BEGIN SELECT RAISE(ABORT, 'sealed review reports are immutable'); END""")
        with self.assertRaisesRegex(RuntimeError, "Stored report hash does not match"):
            fencelet.decide_review(self.store, report["review_id"], "accept", "Reject a modified report")

    def test_interrupted_creation_and_worker_pid_reuse(self):
        self.store.update(self.task_id, status="creating", worker_pid=None,
                          worker_token=None, created=time.time() - 30)
        self.store.reconcile()
        self.assertEqual(self.store.get(self.task_id)["status"], "ready")
        self.store.update(self.task_id, status="running", worker_pid=os.getpid(),
                          worker_token="different-process-start-time")
        self.store.reconcile()
        self.assertEqual(self.store.get(self.task_id)["status"], "lost")

    def test_cli_diff_uses_utf8_under_legacy_output_encoding(self):
        worktree = Path(self.store.get(self.task_id)["worktree"])
        content = "中文 review 🌍\n"
        (worktree / "unicode.txt").write_text(content, encoding="utf-8")
        environment = dict(os.environ, PYTHONIOENCODING="gbk:strict", PYTHONUTF8="0")
        shown = self.cli("show", self.task_id, "--diff", environment=environment)
        self.assertEqual(shown.returncode, 0, shown.stderr)
        result = json.loads(shown.stdout)
        self.assertIn(content.rstrip(), result["diff"])
        self.assertIn("unicode.txt", result["files"])

    @unittest.skipUnless(os.name == "nt", "Windows directory launcher")
    def test_open_task_uses_registered_directory(self):
        import io
        with patch.object(sys, "argv", [str(ROOT / "fencelet.py"), "--repo", str(self.repository), "open", self.task_id]), \
             patch.object(os, "startfile") as open_directory, \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(fencelet.main(), 0)
        worktree = self.store.get(self.task_id)["worktree"]
        open_directory.assert_called_once_with(worktree)
        self.assertEqual(json.loads(output.getvalue())["opened"], worktree)

    def test_shared_dependencies_are_prepared_and_cleanup_preserves_source(self):
        repository = self.output / "dependency-fixture"
        repository.mkdir()
        fencelet.git(repository, "init", "-b", "main")
        fencelet.git(repository, "config", "user.name", "Fencelet Verification")
        fencelet.git(repository, "config", "user.email", "verification@localhost")
        pattern = "node_modules/" if os.name == "nt" else "node_modules"
        (repository / ".gitignore").write_text(pattern + "\n", encoding="utf-8")
        package = repository / "frontend"
        package.mkdir()
        (package / "package.json").write_text('{"name":"fixture"}\n', encoding="utf-8")
        (package / "package-lock.json").write_text('{"lockfileVersion":3}\n', encoding="utf-8")
        (package / "node_modules").mkdir()
        marker = package / "node_modules" / "preserve.txt"
        marker.write_text("shared", encoding="utf-8")
        fencelet.git(repository, "add", ".")
        fencelet.git(repository, "commit", "-m", "Dependency fixture")
        store = fencelet.Store(repository)
        store.initialize()
        configured = subprocess.run([sys.executable, str(ROOT / "fencelet.py"), "--repo", str(repository),
                                     "init", "--share-node-modules", "frontend"],
                                    capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(configured.returncode, 0, configured.stderr)
        task = fencelet.create_task(store, SimpleNamespace(task="Dependencies", base="HEAD", timeout=10, codex=sys.executable))
        worktree = Path(store.get(task)["worktree"])
        try:
            task_lock = worktree / "frontend/package-lock.json"
            task_lock.write_text("different", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "differs"):
                fencelet.prepare_node_modules(store, store.get(task))
            task_lock.write_bytes((package / "package-lock.json").read_bytes())
            if os.name != "nt":
                ignore = worktree / ".gitignore"
                ignore.write_text("node_modules/\n", encoding="utf-8")
                with self.assertRaisesRegex(RuntimeError, "without a trailing slash"):
                    fencelet.prepare_node_modules(store, store.get(task))
                self.assertFalse(os.path.lexists(worktree / "frontend/node_modules"))
                ignore.write_text(pattern + "\n", encoding="utf-8")
            original_popen = subprocess.Popen

            def fake_worker(arguments, **kwargs):
                if "_worker" in arguments:
                    return SimpleNamespace(pid=os.getpid())
                return original_popen(arguments, **kwargs)

            with patch.object(fencelet.subprocess, "Popen", side_effect=fake_worker):
                result = fencelet.launch(store, task)
            destination = worktree / "frontend/node_modules"
            self.assertTrue(destination.samefile(package / "node_modules"))
            self.assertEqual((destination / "preserve.txt").read_text(), "shared")
            self.assertTrue(result["dependency"]["shared"])
            self.assertEqual(fencelet.prepare_node_modules(store, store.get(task))["source"], str(package / "node_modules"))
            self.assertEqual(fencelet.git(worktree, "status", "--porcelain").stdout, "")
            store.update(task, status="cancelled", worker_pid=None, worker_token=None)
            self.assertEqual(fencelet.show_task(store, task)["files"], [])
            real_git = fencelet.git
            removed = []

            def check_removal(repo, *args, **kwargs):
                if args[:2] == ("worktree", "remove"):
                    self.assertFalse(os.path.lexists(Path(args[-1]) / "frontend/node_modules"))
                    removed.append(args[-1])
                return real_git(repo, *args, **kwargs)

            with patch.object(fencelet, "git", side_effect=check_removal):
                report = fencelet.merge_check(store, [task], "HEAD", [
                    sys.executable, "-c", "from pathlib import Path; "
                    "assert Path('node_modules/preserve.txt').read_text() == 'shared'"], test_cwd="frontend")
            self.assertEqual(report["outcome"], "passed", report)
            self.assertEqual(len(removed), 1)
            self.assertTrue(destination.samefile(package / "node_modules"))
        finally:
            store.update(task, status="cancelled", worker_pid=None, worker_token=None)
            fencelet.cleanup_task(store, task, True)
        self.assertEqual(marker.read_text(), "shared")
        self.assertFalse(worktree.exists())
        with self.assertRaisesRegex(RuntimeError, "inside"):
            fencelet.shared_dependency_path(store, "../elsewhere")

    def test_legacy_session_path_is_recovered_from_log(self):
        output = self.store.directory / "tasks" / self.task_id
        output.mkdir(parents=True, exist_ok=True)
        row = self.store.get(self.task_id)
        row["thread_id"] = "00000000-0000-0000-0000-000000000000"
        path = str(output / "rollout-fixture.jsonl")
        record = {"message": {"result": {"thread": {"id": row["thread_id"],
                  "path": path, "cwd": row["worktree"]}}}}
        (output / "events.jsonl").write_text(json.dumps(record) + "\ntruncated", encoding="utf-8")
        self.assertEqual(fencelet.resume_parameters(row, output)["path"], path)
        (output / "events.jsonl").write_text("truncated", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "ambiguous"):
            fencelet.resume_parameters(row, output)

    def test_launch_failure_rolls_back_and_duplicate_launch_is_rejected(self):
        original_popen = subprocess.Popen

        def fail_worker(arguments, **kwargs):
            if "_worker" in arguments:
                raise OSError("Fixture worker launch failure")
            return original_popen(arguments, **kwargs)

        with patch.object(fencelet.subprocess, "Popen", side_effect=fail_worker):
            with self.assertRaisesRegex(OSError, "Fixture worker"):
                fencelet.launch(self.store, self.task_id)
        self.assertEqual(self.store.get(self.task_id)["status"], "ready")

        def fake_worker(arguments, **kwargs):
            if "_worker" in arguments:
                return SimpleNamespace(pid=os.getpid())
            return original_popen(arguments, **kwargs)

        def launch_once():
            try:
                return fencelet.launch(self.store, self.task_id)["status"]
            except RuntimeError:
                return "rejected"

        with patch.object(fencelet.subprocess, "Popen", side_effect=fake_worker):
            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(lambda _: launch_once(), range(2)))
        self.assertCountEqual(outcomes, ["starting", "rejected"])

    def test_review_serializes_cleanup_and_protects_active_worktrees(self):
        with self.store.review([self.task_id]):
            self.store.update(self.task_id, reply="Other writes remain available during review")
            started = threading.Event()

            def cleanup():
                started.set()
                return fencelet.cleanup_task(self.store, self.task_id, True)

            pool = ThreadPoolExecutor(max_workers=1)
            future = pool.submit(cleanup)
            self.assertTrue(started.wait(timeout=2))
            time.sleep(0.1)
            self.assertFalse(future.done())
        self.assertEqual(future.result(timeout=10)["status"], "cleaned")
        pool.shutdown()
        self.store.update(self.task_id, status="running", worker_pid=os.getpid(),
                          worker_token=fencelet.process_token(os.getpid()))
        with self.assertRaisesRegex(RuntimeError, "active"):
            fencelet.show_task(self.store, self.task_id)
        with self.assertRaisesRegex(RuntimeError, "active"):
            fencelet.cleanup_task(self.store, self.task_id, True)

    def run_fake_turn(self, mode):
        store, task_id = self.store, self.task_id
        test = self
        self.store.update(task_id, status="starting", worker_pid=os.getpid(),
                          stop_requested=int(mode == "stop"))
        sent = []

        class FakeClient:
            def __init__(self, executable, workspace, output, event_handler, approval_handler):
                self.process = SimpleNamespace(pid=0)
                self.observed = []
                self.event_handler = event_handler
                self.approval_handler = approval_handler

            def emit(self, message):
                self.observed.append(message)
                self.event_handler(message)

            def call(self, method, params, timeout=30):
                if method == "thread/start":
                    return {"thread": {"id": "fixture-thread", "cwd": str(test.store.get(task_id)["worktree"])}}
                if method == "turn/start":
                    self.emit({"method": "turn/started", "params": {"turn": {"id": "fixture-turn"}}})
                    if mode == "approval":
                        self.approval_handler(self, {"id": 7,
                            "method": "item/commandExecution/requestApproval", "params": {"command": "pwd"}})
                    return {"turn": {"id": "fixture-turn"}}
                test.assertEqual(method, "turn/interrupt")
                self.emit({"method": "turn/completed", "params": {
                    "turn": {"id": "fixture-turn", "status": "interrupted"}}})
                return {}

            def send(self, message):
                sent.append(message)

            def receive(self, deadline):
                if mode == "approval":
                    if not sent:
                        approval = store.approvals(task_id)[0]
                        test.assertEqual(test.cli("approve", approval["id"], "--decision", "decline").returncode, 0)
                        test.assertEqual(test.cli("approve", approval["id"], "--decision", "accept").returncode, 1)
                    else:
                        self.emit({"method": "thread/tokenUsage/updated", "params": {"tokenUsage": {"total": {"totalTokens": 42}}}})
                        self.emit({"method": "item/completed", "params": {"item": {
                            "type": "agentMessage", "phase": "final_answer", "text": "Fixture completed"}}})
                        self.emit({"method": "turn/completed", "params": {
                            "turn": {"id": "fixture-turn", "status": "completed"}}})
                else:
                    time.sleep(0.01)
                raise TimeoutError("Fixture receive timeout")

            def close(self):
                pass

        with patch.object(fencelet, "Client", FakeClient):
            exit_code = fencelet.run_worker(store, task_id)
        return store.get(task_id), sent, exit_code

    def test_approval_is_delivered_once_and_result_is_persisted(self):
        self.store.update(self.task_id, timeout=10)
        row, sent, exit_code = self.run_fake_turn("approval")
        self.assertEqual(exit_code, 0, row)
        self.assertEqual(row["status"], "completed")
        self.assertEqual(sent, [{"id": 7, "result": {"decision": "decline"}}])
        self.assertEqual(json.loads(row["usage"])["total"]["totalTokens"], 42)
        self.assertEqual(row["reply"], "Fixture completed")
        self.assertEqual(self.store.approvals(self.task_id), [])

    def test_timeout_interrupt_is_persisted(self):
        row, _, exit_code = self.run_fake_turn("timeout")
        self.assertEqual((row["status"], exit_code), ("timed_out", 1))

    def test_stop_interrupt_is_persisted(self):
        row, _, exit_code = self.run_fake_turn("stop")
        self.assertEqual((row["status"], exit_code), ("cancelled", 1))


if __name__ == "__main__":
    unittest.main(verbosity=2)
