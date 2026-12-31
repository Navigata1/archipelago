"""Exercise G1 against real example contracts and a local stand-in for nsb."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
EXAMPLES = HERE.parent / "examples"
REPORT = {"schemaVersion": 1, "verdict": "ready", "policyRevision": "a" * 64}


class Kickoff(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.idea = self.root / "idea.lock.json"
        self.plan = self.root / "plan.lock.json"
        self.report = self.root / "preview.json"
        self.handoff = self.root / "handoff.md"
        self.handoff.write_bytes(b"Scope: example only\n")
        self.state = self.root / "ops/mission/state.json"
        self.journal = self.state.with_name("journal.md")
        for lock in (self.idea, self.plan):
            lock.write_bytes((EXAMPLES / lock.name).read_bytes())
        self.data = json.loads(self.plan.read_bytes())
        self.data["verdict"].update(nbcliReport=self.report.name, policyRevision=REPORT["policyRevision"])
        self.report.write_text(json.dumps(REPORT))
        self.tool = self.root / "trusted nsb"
        self.stub()

    def stub(self, body="print(open('preview.json').read())"):
        self.tool.write_text("#!/usr/bin/env python3\nimport sys\n"
                             "assert sys.argv[1:] == ['preview', '--json']\n" + body + "\n")
        self.tool.chmod(0o700)

    def invoke(self, script, *args):
        return subprocess.run([sys.executable, "-B", HERE / script, *args],
                              cwd=self.root.parent, text=True, capture_output=True)

    def kickoff(self, ok=False, verified=True, handoff=False):
        self.plan.write_text(json.dumps(self.data))
        args = ["--repo", "example/project", "--repo-path", self.root,
                "--idea", self.idea, "--plan", self.plan, "--out", self.state]
        if verified:
            args.extend(["--verify-preview", self.tool])
        if handoff:
            args.extend(["--handoff", self.handoff.name])
        result = self.invoke("kickoff.py", *args)
        self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        if not ok:
            self.assertFalse(self.state.exists())
            self.assertFalse(self.journal.exists())
        return result

    def test_recheck_single_gate_after_input_changes(self):
        phase = self.data["phases"][0]
        phase["gates"] = [
            {"id": "G1", "title": "Receipt", "command": "python3 verify.py"},
            {"id": "G2", "title": "Independent", "command": "python3 count.py"},
        ]
        self.data["phases"] = [phase]
        self.kickoff(ok=True)
        (self.root / "verify.py").write_text(
            "from pathlib import Path\nprint(Path('receipt').read_text())\n"
            "raise SystemExit(Path('receipt').read_text() != 'pass')\n")
        (self.root / "count.py").write_text(
            "with open('runs','a') as f: f.write('x')\n")

        def run(*args, ok=True):
            result = subprocess.run([sys.executable, HERE / "loop.py", *args],
                                    cwd=self.root, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0 if ok else 1, result.stderr)
            return json.loads(self.state.read_bytes())["phases"][0]["gates"]

        receipt = self.root / "receipt"
        receipt.write_text("pass")
        normal = ("run-gates", phase["id"])
        repeat = (*normal, "--recheck", "G1")
        run(*repeat, ok=False)
        original = run(*normal)
        original_bytes = (self.root / original[0]["evidence"]).read_bytes()
        receipt.write_text("stale")
        self.assertEqual(run(*normal), original)  # pending-only mode still skips passes
        self.assertEqual(run(*normal, "--recheck", "unknown", ok=False), original)
        failed = run(*repeat, ok=False)
        self.assertEqual(failed[0]["status"], "failed")
        self.assertEqual(failed[1], original[1])
        run("close-phase", phase["id"], ok=False)
        receipt.write_text("pass")
        recovered = run(*repeat)
        self.assertEqual(recovered[0]["status"], "passed")
        self.assertEqual(len({g[0]["evidence"] for g in (original, failed, recovered)}), 3)
        self.assertIn(b"stale", (self.root / failed[0]["evidence"]).read_bytes())
        self.assertEqual((self.root / original[0]["evidence"]).read_bytes(), original_bytes)
        self.assertEqual((self.root / "runs").read_text(), "x")
        run("verify-ledger")
        run("close-phase", phase["id"])
        run(*repeat, ok=False)

    def test_legacy_examples(self):
        self.data = json.loads(self.plan.read_bytes())
        self.kickoff(verified=False, handoff=True)
        self.kickoff()  # opt-in cannot silently skip the missing pin
        self.kickoff(ok=True, verified=False)
        self.assertIn("Preview not run", self.journal.read_text())
        self.assertIn("identity unverified", self.journal.read_text())

    def test_both_contracts_and_named_approval(self):
        self.data["hitl"]["approvedBy"] = " "
        self.kickoff()
        result = self.invoke("validate_contracts.py", self.idea, self.plan)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("[PASS] idea.lock", result.stdout)
        self.assertIn("[FAIL] plan.lock", result.stdout)
        self.data["hitl"]["approvedBy"] = "fixture"
        approved = self.data["hitl"]["approvedAt"]
        self.data["hitl"]["approvedAt"] = "2026-02-31T12:30:00Z"
        self.kickoff()
        self.data["hitl"]["approvedAt"] = approved
        self.data["verdict"]["adversarialFindingsResolved"] = False
        self.kickoff()
        self.data["verdict"]["adversarialFindingsResolved"] = True
        idea = json.loads(self.idea.read_bytes())
        del idea["domain"]
        self.idea.write_text(json.dumps(idea))
        self.kickoff()

    def test_same_timestamps_and_report_path_for_validator_and_kickoff(self):
        for invalid in ("2026-02-31T12:00:00Z", "2026-02-28T12:00:00+01:60", "2026-02-28"):
            self.data["frozenAt"] = invalid
            self.plan.write_text(json.dumps(self.data))
            self.assertNotEqual(self.invoke("validate_contracts.py", self.plan).returncode, 0)
            self.kickoff()
        self.data["frozenAt"] = "2026-02-28T12:00:00.1Z"
        self.data["verdict"]["nbcliReport"] = " "
        self.plan.write_text(json.dumps(self.data))
        self.assertNotEqual(self.invoke("validate_contracts.py", self.plan).returncode, 0)
        self.kickoff()
        self.data["verdict"]["nbcliReport"] = self.report.name
        self.kickoff(ok=True)
        self.assertEqual(self.invoke("validate_contracts.py", self.plan).returncode, 0)

    def test_pinned_inputs_and_handoff(self):
        self.kickoff(verified=False)
        self.kickoff(ok=True, handoff=True)
        result = self.invoke("validate_contracts.py", self.state)
        self.assertEqual(result.returncode, 0, result.stdout)
        evidence = json.loads(self.state.read_bytes())["archipelago"]["governance"]["kickoffEvidence"]
        for key in ("idea", "plan", "report", "handoff"):
            digest = hashlib.sha256(getattr(self, key).read_bytes()).hexdigest()
            self.assertEqual(evidence[key + "Sha256"], digest)
        self.assertEqual(evidence["previewSha256"], hashlib.sha256(self.report.read_bytes() + b"\n").hexdigest())
        self.assertEqual(evidence["policyRevision"], REPORT["policyRevision"])

    def test_blank_names_in_state(self):
        self.kickoff(ok=True, handoff=True)
        original = self.state.read_bytes()
        for field in ("report", "handoff"):
            with self.subTest(field=field):
                state = json.loads(original)
                state["archipelago"]["governance"]["kickoffEvidence"][field] = "  "
                self.state.write_text(json.dumps(state))
                self.assertNotEqual(self.invoke("validate_contracts.py", self.state).returncode, 0)

    def test_blank_handoff_name_with_existing_content(self):
        self.handoff = self.root / "  "
        self.handoff.write_bytes(b"present")
        self.kickoff(handoff=True)

    def test_traversal_to_existing_executable(self):
        (self.root / "sub").mkdir()
        self.tool = self.root / "sub" / ".." / self.tool.name
        self.kickoff()

    @unittest.skipIf(sys.platform == "win32", "POSIX execute bits")
    def test_non_executable_tool(self):
        self.tool.chmod(0o600)
        self.assertIn("--verify-preview", self.kickoff().stderr)

    def test_matching_warning(self):
        self.report.write_text(json.dumps(dict(REPORT, verdict="warning")))
        self.kickoff()  # plan still says ready
        self.data["verdict"]["nbcli"] = "warning"
        self.kickoff(ok=True)

    def test_plan_constraints_and_no_early_execution(self):
        self.stub("open('ran', 'w').close()\nprint(open('preview.json').read())")
        for key, value in (("nbcli", "blocked"), ("policyRevision", "A" * 64),
                           ("policyRevision", "a" * 63), ("policyRevision", "b" * 64)):
            old = self.data["verdict"][key]
            self.data["verdict"][key] = value
            self.kickoff()
            self.data["verdict"][key] = old
        self.data["ideaLock"] = "idea-other"
        self.kickoff()
        self.assertFalse((self.root / "ran").exists())

    def test_missing_or_invalid_evidence(self):
        self.report.unlink()
        self.kickoff()
        for bad in (dict(REPORT, policyRevision="b" * 64), dict(REPORT, schemaVersion=True),
                    dict(REPORT, schemaVersion=1.0), dict(REPORT, verdict="blocked"),
                    dict(REPORT, extra=True), {}):
            with self.subTest(report=bad):
                self.report.write_text(json.dumps(bad))
                self.kickoff()
        self.report.write_text('{"verdict":"blocked",' + json.dumps(REPORT)[1:])
        self.kickoff()

    def test_fresh_result_required_and_inputs_rechecked(self):
        for body in ("raise SystemExit(2)", "print('malformed')",
                     *(f"print({json.dumps(dict(REPORT, **change))!r})" for change in (
                         {"verdict": "warning"}, {"verdict": "blocked"}, {"policyRevision": "b" * 64})),
                     *(f"print(open('preview.json').read())\nopen({path.name!r}, 'a').write(' ')"
                       for path in (self.idea, self.plan, self.handoff, self.report))):
            with self.subTest(body=body):
                self.stub(body)
                self.kickoff(handoff=True)

    def test_local_inputs_only(self):
        self.handoff.unlink()
        self.kickoff(handoff=True)
        self.handoff.symlink_to(self.idea)
        self.kickoff(handoff=True)
        self.data["verdict"]["nbcliReport"] = str(self.report)
        self.kickoff()
        self.data["verdict"]["nbcliReport"] = f"../{self.root.name}/preview.json"
        self.kickoff()
        self.data["verdict"]["nbcliReport"] = self.report.name
        self.tool = Path("nsb")
        self.kickoff()


if __name__ == "__main__":
    unittest.main()
