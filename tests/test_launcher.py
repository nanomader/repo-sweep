"""Exercise the installed layout without contacting providers or GitHub."""

import itertools
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from test_sweep import commit

APP = Path(os.environ.get("REPO_SWEEP_PACKAGE", Path(__file__).resolve().parents[1]))

# These programs stand in only for upstream requests and the agent CLIs.
GIT = '''#!/bin/bash
if [[ $1 == ls-remote ]]; then
    printf '%040d\\trefs/heads/main\\n' 1
else
    exec "$REAL_GIT_BIN" "$@"
fi
'''

CURL = '''#!/usr/bin/env python3
import io, sys, tarfile
owner, project, _, sha = sys.argv[-1].split("/")[-4:]
folder = {"cloudflare":"skills/security-audit",
          "supabase":"skills/supabase-postgres-best-practices",
          "getsentry":"skills/find-bugs",
          "trailofbits":"plugins/variant-analysis/skills/variant-analysis"}[owner]
with tarfile.open(fileobj=sys.stdout.buffer, mode="w|gz") as archive:
    member = tarfile.TarInfo(project+"-"+sha+"/"+folder+"/SKILL.md")
    member.size = 4
    archive.addfile(member, io.BytesIO(b"test"))
'''

AGENT = '''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv
assert args[args.index("--model")+1] == os.environ["EXPECTED_MODEL"]
assert Path.cwd() != Path(os.environ["TARGET"])
assert Path("r1/current/code.txt").read_text() == "the requested checkout"
assert not Path("r1/current/unsaved").exists()
assert not Path(".claude").exists()
assert (Path("guidance/cloudflare/SKILL.md")).read_text() == "test"
assert all(json.loads(Path("inventory.json").read_text())["skills"].values())
assert sys.stdin.read() == Path(os.environ["EXPECTED_PROMPT"]).read_text()
result = {"reviews":[dict(repo="r1", summary="Checked output", gaps=[], skills=["cloudflare"], requires=[])],
          "findings":[]}
if Path(args[0]).name == "claude":
    assert "--restricted" in args and "--safe-mode" in args
    assert "--dangerously-skip-permissions" not in args
    result = {"structured_output":result}
else:
    assert "--yolo" not in args and "project_doc_max_bytes=0" in args
    assert "approval_policy=\\"never\\"" in args
print(json.dumps(result))
'''


class LauncherTests(unittest.TestCase):
    def test_installed_routing_and_directory_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            target = root / "requested project"
            other = root / "elsewhere"
            (other / target.name).mkdir(parents=True)
            subprocess.run(["git", "init", "-q", "-b", "main", target], check=True)
            commit(target, "the requested checkout")
            (target / "unsaved").touch()
            (target / ".claude").mkdir()
            (target / ".claude/settings.json").write_text("{}")
            tools = root / "bin"
            tools.mkdir()
            launcher = tools / "repo-sweep"
            launcher.symlink_to(APP / "repo-sweep")
            for name, body in {"git": GIT, "curl": CURL, "claude": AGENT, "codex": AGENT}.items():
                (tools / name).write_text(body)
                (tools / name).chmod(0o700)
            env = dict(PATH=str(tools) + ":" + os.environ["PATH"], CDPATH=str(other),
                       TARGET=str(target), REAL_GIT_BIN=shutil.which("git"), HOME=str(root))
            for invalid in ("", "absent"):
                p = subprocess.run([launcher, "cc", invalid, "weekly"], cwd=root, env=env, capture_output=True)
                self.assertEqual(p.returncode, 1)
                self.assertIn(b"existing repository", p.stderr)
            models = {"cc": ("claude-opus-5-5", "claude-fable-5-2"), "codex": ("gpt-6.2-sol", "gpt-6.2-astra")}
            for agent, schedule, premium in itertools.product(models, ["daily", "weekly"], [False, True]):
                with self.subTest(agent=agent, schedule=schedule, premium=premium):
                    env.update(HOME=str(root / f"{agent}-{schedule}-{premium}"),
                               EXPECTED_PROMPT=str(APP / (schedule + ".md")), EXPECTED_MODEL=models[agent][premium])
                    cmd = [launcher, agent, target.name, schedule] + (["--premium-model"] if premium else [])
                    p = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True, timeout=30)
                    self.assertEqual(p.returncode, 0, p.stderr)
                    report = Path(p.stdout.strip())
                    self.assertTrue(report.is_relative_to(env["HOME"]))
                    self.assertIn("Complete coverage", report.read_text())
                    self.assertIn("0 findings", report.read_text())
