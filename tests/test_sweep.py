"""Offline regression tests. Each scenario uses disposable local Git history."""

import argparse
import contextlib
import hashlib
import io
import itertools
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import report
import sweep


def commit(repo, text, old=False):
    (repo / "code.txt").write_text(text)
    cmd = ["git", "-C", repo, "-c", "core.hooksPath=/dev/null", "-c", "user.name=Example",
           "-c", "user.email=fixture@example.invalid"]
    env = dict(sweep.GIT_ENV)
    if old:
        env.update(GIT_AUTHOR_DATE="2020-01-01T10:00:00Z", GIT_COMMITTER_DATE="2020-01-01T10:00:00Z")
    subprocess.run(cmd + ["add", "."], check=True, env=env)
    subprocess.run(cmd + ["commit", "-qm", "Fixture"], check=True, env=env)
    return sweep.git(repo, "rev-parse", "HEAD").decode().strip()


def review(rid, **updates):
    return dict(dict(repo=rid, summary="Traced public output", requires=[], gaps=[], skills=[]), **updates)


def finding(title):
    return dict({field: "Test" for field in report.FIELDS}, title=title, severity="high",
                confidence="high", locations=["r1/current/code.txt:1"])


class ReviewTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo = self.make_repo("a test")
        self.base = commit(self.repo, "baseline", old=True)
        self.head = commit(self.repo, "new")
        self.state = self.root / "private/.local/state/repo-sweep"
        self.checkpoint = self.state / "checkpoints-v1.json"
        self.args = argparse.Namespace(folder=str(self.repo), agent="codex", premium_model=False, schedule="daily")
        self.data = dict(reviews=[review("r1")], findings=[])
        self.skills = {"getsentry": "a" * 40, "trailofbits": None}
        self.start_patch(patch.object(Path, "home", return_value=self.root / "private"))
        self.start_patch(patch.object(sweep, "guidance", return_value=self.skills))
        self.agent = self.start_patch(patch.object(sweep, "review", return_value=self.data))

    def make_repo(self, name):
        repo = self.root / name
        subprocess.run(["git", "init", "-q", "-b", "main", repo], env=sweep.GIT_ENV, check=True)
        return repo

    def start_patch(self, mock):
        self.addCleanup(mock.stop)
        return mock.start()

    def run_review(self, code=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.assertEqual(sweep.sweep(self.args), code, out.getvalue())
        return out.getvalue()

    def bases(self):
        return {entry[0] for entry in json.loads(self.checkpoint.read_text()).values()}

    def test_committed_sources_only_and_no_changes_shortcut(self):
        (self.repo / "code.txt").write_text("dirty")
        (self.repo / ".env").write_text("untracked")
        def read(agent, premium, workspace, prompt):
            self.assertFalse(workspace.is_relative_to(self.repo))
            self.assertEqual((workspace / "r1/current/code.txt").read_text(), "new")
            self.assertEqual((workspace / "r1/before/code.txt").read_text(), "baseline")
            self.assertFalse((workspace / "r1/current/.env").exists())
            return self.data
        self.agent.side_effect = read
        self.run_review()
        self.assertEqual(self.bases(), {self.head})
        self.assertEqual(self.run_review(), "No committed changes\n")
        self.agent.assert_called_once()

    def test_no_checkout_empty_checkout_and_invalid_root(self):
        self.args.folder = ""
        with self.assertRaises(ValueError):
            self.run_review()
        empty = self.root / "empty"
        empty.mkdir()
        self.args.folder = str(empty)
        self.assertIn("No Git checkouts", self.run_review())
        self.make_repo("empty/child")
        self.assertIn("No commits", self.run_review())
        self.agent.assert_not_called()

    def test_older_baseline_survives_failure_and_retry(self):
        self.agent.side_effect = ValueError("Invalid response")
        self.assertIn("Invalid response", self.run_review(2))
        self.assertEqual(self.bases(), {self.base})
        self.agent.side_effect = None
        with patch.object(sweep, "initial_base", side_effect=AssertionError("Retry changed its cutoff")):
            self.run_review()
        self.assertEqual(self.bases(), {self.head})

    def test_report_save_failure_and_weekly_leave_checkpoint_unchanged(self):
        with patch.object(report, "save", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.run_review()
        self.assertEqual(self.bases(), {self.base})
        records = self.checkpoint.read_bytes()
        self.args.schedule = "weekly"
        self.run_review()
        self.assertEqual(records, self.checkpoint.read_bytes())

    def test_missing_review_and_skills_block_only_dependent_checkouts(self):
        self.args.folder = str(self.root)
        b = self.make_repo("b")
        c = self.make_repo("c")
        d = self.make_repo("d")
        b_base = commit(b, "base", old=True)
        commit(b, "unreviewed")
        c_head = commit(c, "good")
        d_base = commit(d, "start", old=True)
        commit(d, "missing")
        self.data["reviews"] = [review("r1", requires=["r2"]), review("r2", skills=["trailofbits"]), review("r3")]
        path = self.run_review(2).splitlines()[0]
        self.assertEqual(self.bases(), {self.base, b_base, c_head, d_base})
        html = Path(path).read_text()
        for message in ["Partial coverage", "Required review incomplete", "Required guidance unavailable", "Missing review"]:
            self.assertIn(message, html)

    def test_late_writer_cannot_undo_a_completed_sweep(self):
        def overlap(*unused):
            self.agent.side_effect = None
            self.new = commit(self.repo, "newer")
            self.run_review()
            return self.data
        self.agent.side_effect = overlap
        self.assertIn("newer checkpoint", self.run_review())
        self.assertEqual(self.bases(), {self.new})

    def test_legacy_and_rewritten_history(self):
        path = self.state / hashlib.sha256(os.fsencode(self.repo)).hexdigest()[:16]
        path.mkdir(parents=True)
        (path / "checkpoints.json").write_text(json.dumps({
            "checkout_path": str(self.repo), "branches": {"main": {"checkpoint": "1" * 40}}}))
        html = Path(self.run_review().strip()).read_text()
        self.assertIn("History changed", html)
        self.assertEqual(self.bases(), {self.head})

    def test_corrupt_state_is_preserved(self):
        self.state.mkdir(parents=True)
        self.checkpoint.write_text("invalid")
        with self.assertRaises(ValueError):
            self.run_review()
        self.assertEqual(self.checkpoint.read_text(), "invalid")
        self.agent.assert_not_called()

    def test_invalid_finding_never_advances(self):
        item = finding("Incorrect result")
        self.data["findings"].append(item)
        for ref in ["r1/current/code.txt:999", "r1/current/../code.txt:1", "r2/current/code.txt:1"]:
            item["locations"] = [ref]
            self.run_review(2)
            self.assertEqual(self.bases(), {self.base})

    def test_bad_line_keeps_other_finding_and_checkpoint(self):
        self.args.folder = str(self.root)
        other = self.make_repo("b")
        other_head = commit(other, "independent")
        self.data["reviews"].append(review("r2"))
        self.data["findings"] = [dict(finding("Invalid"), locations=["r1/current/code.txt:20"]),
                                 dict(finding("Verified"), locations=["r2/current/code.txt:1"])]
        html = Path(self.run_review(2).strip()).read_text()
        self.assertIn("Discarded a finding", html)
        self.assertIn("<h2>Verified</h2>", html)
        self.assertEqual(self.bases(), {self.base, other_head})

    def test_branch_checkpoints_are_independent(self):
        self.run_review()
        sweep.git(self.repo, "switch", "-q", "-c", "second")
        other = commit(self.repo, "branch change")
        self.run_review()
        self.assertEqual(self.bases(), {self.head, other})

    def test_report_escapes_text_and_orders_findings(self):
        first = finding("A <script>example</script> & more")
        first["severity"] = "medium"
        self.data["findings"] = [first, finding("Priority")]
        path = Path(self.run_review().strip())
        html = path.read_text()
        self.assertEqual(html.count("<script>"), 1)
        self.assertLess(html.index("Priority"), html.index("&lt;script&gt;"))
        self.assertIn(self.head, html)
        self.assertEqual(html.count("<article>"), 2)
        self.assertNotIn("$digest", html)

    def test_symlinks_are_never_followed(self):
        (self.repo / "link").symlink_to(self.root)
        commit(self.repo, "more")
        def inspect(agent, premium, workspace, prompt):
            self.assertFalse((workspace / "r1/current/link").exists())
            self.assertIn("link", (workspace / "r1/omitted.json").read_text())
            return self.data
        self.agent.side_effect = inspect
        self.run_review()

    def test_models_and_agent_restrictions(self):
        for agent, premium in itertools.product(sweep.MODELS, [False, True]):
            args = sweep.agent_command(agent, premium, self.root)
            self.assertEqual(args[args.index("--model") + 1], sweep.MODELS[agent][premium])
            self.assertNotIn("--yolo", args)
            self.assertNotIn("--dangerously-skip-permissions", args)
            if agent == "cc":
                self.assertIn("--safe-mode", args)
                self.assertIn("--restricted", args)
                self.assertIn("Read,Grep,Glob", args)
            else:
                self.assertIn("project_doc_max_bytes=0", args)
                self.assertIn("permissions.sweep.network.enabled=false", args)
                self.assertIn('permissions.sweep.filesystem={":minimal"="read",":workspace_roots"="read"}', args)
