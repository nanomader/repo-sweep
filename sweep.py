"""Prepare a private review workspace and own the daily checkpoint transaction."""

import argparse
import concurrent.futures
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import uuid

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import report

MODELS = {"cc": ("claude-opus-5-5", "claude-fable-5-2"), "codex": ("gpt-6.2-sol", "gpt-6.2-astra")}
MAX_TEXT = 4 * 1024 * 1024
GIT_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
GIT_ENV.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="")


def git(repo, *args, data=None):
    return subprocess.run(
        ["git", "--no-pager", "--no-replace-objects", "-C", repo, *args],
        capture_output=True, check=True, input=data, env=GIT_ENV,
    ).stdout


def discover(root, gaps):
    def inaccessible(error):
        gaps.append(f"Could not inspect {error.filename} ({error.strerror})")

    for path, folders, files in os.walk(root, onerror=inaccessible):
        if ".git" in folders or ".git" in files:
            yield Path(path)
        folders[:] = sorted(f for f in folders if f not in {".git", ".repo-sweep-evidence"}
                            and not (Path(path) / f).is_symlink())


def inspect(repo, root, daily):
    try:
        head = git(repo, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    except subprocess.CalledProcessError:
        if git(repo, "symbolic-ref", "-q", "HEAD") and not git(repo, "for-each-ref", "--count=1"):
            return None
        raise
    branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD").decode().strip()
    if git(repo, "rev-parse", "--verify", "HEAD^{commit}").decode().strip() != head:
        raise ValueError("HEAD moved during discovery. Retry after switching branches.")
    info = dict(name=str(repo.relative_to(root)) if root != repo else repo.name, branch=branch, head=head)
    if daily:
        info["key"] = hashlib.sha256(os.fsencode(repo) + b"\0" + branch.encode()).hexdigest()
    return info


def initial_base(repo, info, state):
    # Earlier releases keyed the state folder by the supplied root or checkout.
    for root in (repo, *repo.parents):
        legacy = state / hashlib.sha256(os.fsencode(root)).hexdigest()[:16] / "checkpoints.json"
        if not legacy.is_file():
            continue
        saved = json.loads(legacy.read_text(encoding="utf-8"))
        try:
            if saved.get("checkout_path") == str(repo):
                old = saved["branches"].get(info["branch"], {}).get("checkpoint")
            else:
                relative = repo.name if root == repo else str(repo.relative_to(root))
                old = saved.get(relative, {}).get(info["branch"])
        except (KeyError, AttributeError):
            raise ValueError(f"Cannot interpret older checkpoint file {legacy}") from None
        if old is not None:
            return old
    return (git(repo, "rev-list", "--first-parent", "-1", "--before=24 hours ago", info["head"])
            .decode().strip() or git(repo, "hash-object", "-t", "tree", "--stdin", data=b"").decode().strip())


@contextlib.contextmanager
def checkpoints(state):
    """Lock only the atomic read and update, so independent reviews can overlap."""
    path = state / "checkpoints-v1.json"
    with (state / "checkpoints.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        entries = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if not isinstance(entries, dict):
            raise ValueError(f"Invalid checkpoint file {path}. Restore it before retrying.")
        original = dict(entries)
        yield entries
        if original != entries:
            with tempfile.NamedTemporaryFile("w", dir=state, delete=False) as out:
                temp = Path(out.name)
                try:
                    json.dump(entries, out, sort_keys=True)
                    out.flush()
                    os.fsync(out.fileno())
                    os.replace(temp, path)
                finally:
                    temp.unlink(missing_ok=True)


def valid_oid(oid):
    return isinstance(oid, str) and re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", oid)


def prepare_daily(repo, info, entries, state):
    key = info["key"]
    if key not in entries:
        base = initial_base(repo, info, state)
        if not valid_oid(base):
            raise ValueError("Invalid saved starting revision")
        entries[key] = [base, uuid.uuid4().hex]
    entry = entries[key]
    if (not isinstance(entry, list) or len(entry) != 2 or not valid_oid(entry[0])
            or not isinstance(entry[1], str) or not re.fullmatch(r"[a-f0-9]{32}", entry[1])):
        raise ValueError("Invalid checkpoint record. Restore checkpoints-v1.json before retrying.")
    base, info["generation"] = entry
    info["start"] = base
    empty = git(repo, "hash-object", "-t", "tree", "--stdin", data=b"").decode().strip()
    if base != empty:
        try:
            git(repo, "merge-base", "--is-ancestor", base, info["head"])
        except subprocess.CalledProcessError:
            info["fallback"] = "History changed or the saved revision is unavailable. Reviewed the current tree."
            base = empty
    info["base"] = base
    raw = git(repo, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--ignore-submodules=none",
              "--name-status", "-z", base, info["head"], "--")
    fields = raw.decode().split("\0")[:-1]
    info["changes"] = dict(zip(fields[1::2], fields[::2]))
    info["full_tree"] = base == empty


def should_advance(daily, saved, complete, current):
    return daily and saved and complete and current


def advance(state, inventory, complete, daily, saved):
    if not daily or not saved:
        return
    with checkpoints(state) as entries:
        for rid, info in inventory.items():
            current = entries.get(info["key"]) == [info["start"], info["generation"]]
            if should_advance(daily, saved, rid in complete, current):
                entries[info["key"]] = [info["head"], uuid.uuid4().hex]
            elif rid in complete and not current:
                print(f"{rid}: A newer checkpoint exists. Kept it unchanged.", file=sys.stderr)


def write_text(path, data):
    if b"\0" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as out:
        out.write(data)
    return True


def export(repo, revision, dest, selected=None):
    """Read blobs directly. Never check out files, expand links or run conversion filters."""
    dest.mkdir()
    omitted, executables = {}, []
    tree = git(repo, "ls-tree", "-rlz", revision)
    with subprocess.Popen(["git", "--no-replace-objects", "-C", repo, "cat-file", "--batch"],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=GIT_ENV) as batch:
        try:
            for record in tree.split(b"\0"):
                if not record:
                    continue
                metadata, name = record.split(b"\t", 1)
                name = name.decode()
                if selected is not None and name not in selected:
                    continue
                mode, kind, oid, size = metadata.split()
                if kind != b"blob" or mode not in (b"100644", b"100755"):
                    omitted[name] = "Link or submodule"
                    continue
                if int(size) > MAX_TEXT:
                    omitted[name] = "Larger than 4 MiB"
                    continue
                if not report.safe_path(name):
                    raise ValueError("Invalid path in Git tree")
                batch.stdin.write(oid + b"\n")
                batch.stdin.flush()
                if batch.stdout.readline().split() != [oid, kind, size]:
                    raise ValueError("Unable to read a committed blob")
                data = batch.stdout.read(int(size))
                if batch.stdout.read(1) != b"\n":
                    raise ValueError("Incomplete committed blob")
                if not write_text(dest / name, data):
                    omitted[name] = "Binary or not UTF8"
                elif mode == b"100755":
                    executables.append(name)
        finally:
            batch.stdin.close()
    if batch.returncode:
        raise ValueError("Git could not finish reading the revision")
    (dest.parent / (dest.name + "-executables.json")).write_text(json.dumps(executables))
    return omitted


def snapshot(repo, info, folder):
    folder.mkdir()
    meta = {"current": export(repo, info["head"], folder / "current")}
    if "changes" in info:
        (folder / "changes.json").write_text(json.dumps(info["changes"], indent=2))
        if info["changes"] and not info["full_tree"]:
            meta["before"] = export(repo, info["base"], folder / "before", info["changes"])
        if info["changes"]:
            modes = git(repo, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--summary",
                        info["base"], info["head"], "--")
            (folder / "modes.txt").write_bytes(modes)
    (folder / "omitted.json").write_text(json.dumps(meta, indent=2))
    info["omitted"] = sum(len(items) for items in meta.values())


def copy_evidence(root, workspace, gaps):
    source = root / ".repo-sweep-evidence"
    if not source.is_dir() or source.is_symlink():
        return
    for item in source.iterdir():
        if item.is_symlink() or not item.is_file() or item.stat().st_size > MAX_TEXT or not write_text(
            workspace / "evidence" / item.name, item.read_bytes()
        ):
            gaps.append(f"Skipped unsupported evidence file {item.name}")


def fetch_skill(workspace, owner, project, folder):
    repo = f"{owner}/{project}"
    try:
        raw = subprocess.run(["git", "ls-remote", "--exit-code", f"https://github.com/{repo}.git", "refs/heads/main"],
                             cwd=workspace, capture_output=True, timeout=20, check=True,
                             env=dict(GIT_ENV, GIT_ALLOW_PROTOCOL="https")).stdout
        sha = raw.split(b"\t")[0].decode()
        if not valid_oid(sha):
            raise ValueError("Invalid upstream revision")
        with tempfile.TemporaryFile() as archive:
            subprocess.run(["curl", "-qfsSL", "--proto", "=https", "--max-time", "40", "--max-filesize", "33554432",
                            f"https://codeload.github.com/{repo}/tar.gz/{sha}"], cwd=workspace,
                           stdout=archive, stderr=subprocess.PIPE, check=True)
            archive.seek(0)
            prefix = f"{project}-{sha}/{folder}/"
            dest = workspace / "guidance" / owner
            with tarfile.open(fileobj=archive, mode="r|gz") as files:
                for item in files:
                    if not (item.isfile() and item.name.startswith(prefix) and item.name.endswith(".md")):
                        continue
                    name = item.name[len(prefix):]
                    if item.size <= MAX_TEXT and report.safe_path(name):
                        write_text(dest / name, files.extractfile(item).read())
            if not (dest / "SKILL.md").is_file():
                raise ValueError("Missing skill entry point")
        return sha
    except (OSError, ValueError, subprocess.SubprocessError, tarfile.TarError):
        return None


def guidance(workspace, prompt):
    sources = re.findall(r"https://github.com/([\w-]+)/([\w-]+)/blob/main/([\w/-]+)/SKILL.md", prompt)
    if not sources:
        raise ValueError("No guidance links in the installed schedule")
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        tasks = {owner: pool.submit(fetch_skill, workspace, owner, project, folder)
                 for owner, project, folder in sources}
        return {owner: task.result() for owner, task in tasks.items()}


def agent_command(agent, premium, workspace):
    model = MODELS[agent][premium]
    if agent == "cc":
        return ["claude", "-p", "--model", model, "--effort", "xhigh", "--safe-mode", "--restricted",
                "--strict-mcp-config", "--no-session-persistence", "--tools", "Read,Grep,Glob",
                "--allowedTools", "Read,Grep,Glob", "--permission-mode", "dontAsk",
                "--output-format", "json", "--json-schema", json.dumps(report.SCHEMA)]
    cmd = ["codex", "--no-daemon", "-a", "never", "exec", "--model", model, "--skip-git-repo-check",
           "--ignore-user-config", "--ignore-rules", "--ephemeral", "--color", "never",
           "--output-schema", str(workspace / "schema.json")]
    for setting in ('model_reasoning_effort="xhigh"', 'approval_policy="never"', 'default_permissions="sweep"',
                    'permissions.sweep.filesystem={":minimal"="read",":workspace_roots"="read"}',
                    "permissions.sweep.network.enabled=false", 'shell_environment_policy.inherit="none"',
                    'cli_auth_credentials_store="auto"', 'web_search="disabled"', "project_doc_max_bytes=0"):
        cmd += ["-c", setting]
    for feature in ("apps", "plugins", "hooks", "multi_agent"):
        cmd += ["--disable", feature]
    return cmd + ["--enable", "skip_host_skill_discovery", "-"]


def review(agent, premium, workspace, prompt):
    (workspace / "schema.json").write_text(json.dumps(report.SCHEMA, indent=2))
    cmd = agent_command(agent, premium, workspace)
    try:
        proc = subprocess.run(cmd, input=prompt.encode(), capture_output=True, cwd=workspace)
    except FileNotFoundError:
        raise ValueError(f"Install {cmd[0]} and sign in before retrying.") from None
    if proc.returncode:
        detail = (proc.stderr + proc.stdout).lower()
        reason = "Check CLI version, authentication and model access."
        if b"not logged in" in detail or b"unauthorized" in detail or b"401" in detail:
            reason = f"Sign in to {cmd[0]} again before retrying."
        elif b"quota" in detail or b"rate limit" in detail:
            reason = "Usage limit reached. Retry after the limit resets."
        elif b"unknown option" in detail or b"unexpected argument" in detail:
            reason = "The CLI rejected an option. Update it and retry."
        raise ValueError(f"{cmd[0]} exited with status {proc.returncode}. {reason}")
    try:
        result = json.loads(proc.stdout)
        if agent == "cc":
            result = result["structured_output"]
        return result
    except (ValueError, KeyError, TypeError):
        raise ValueError(f"{cmd[0]} returned no valid structured review. Retry with a current CLI.") from None


def sweep(args):
    if not args.folder or not Path(args.folder).is_dir():
        raise ValueError("Supply an existing repository folder or parent directory.")
    root = Path(args.folder).resolve(strict=True)
    daily = args.schedule == "daily"
    gaps, inventory, paths = [], {}, {}
    repos = list(discover(root, gaps))
    if not repos and not gaps:
        print("No Git checkouts found")
        return 0
    state = Path.home() / ".local/state/repo-sweep"
    state.mkdir(parents=True, exist_ok=True)
    with checkpoints(state) if daily else contextlib.nullcontext() as entries:
        for i, repo in enumerate(repos, 1):
            try:
                info = inspect(repo, root, daily)
                if info is None:
                    continue
                if daily:
                    prepare_daily(repo, info, entries, state)
                inventory[f"r{i}"] = info
                paths[f"r{i}"] = repo
            except (OSError, subprocess.CalledProcessError, ValueError) as error:
                gaps.append(f"Cannot establish the revision or comparison for {repo}. {error}")
    if not inventory and not gaps:
        print("No commits to review")
        return 0
    if daily and not gaps and all(not row["changes"] and not row.get("fallback") for row in inventory.values()):
        print("No committed changes")
        return 0
    prompt = (HERE / (args.schedule + ".md")).read_text(encoding="utf-8")
    run = Path(tempfile.mkdtemp(prefix=args.schedule + "-", dir=state))
    skills, findings, reviews = {}, [], {}
    with tempfile.TemporaryDirectory(prefix="repo-sweep-") as tmp:
        workspace = Path(tmp).resolve()
        for rid, info in inventory.items():
            try:
                snapshot(paths[rid], info, workspace / rid)
            except (OSError, subprocess.CalledProcessError, ValueError) as error:
                info["error"] = f"Source unavailable. {error}"
        if any("error" not in row for row in inventory.values()):
            copy_evidence(root, workspace, gaps)
            skills = guidance(workspace, prompt)
            visible = {rid: {k: v for k, v in row.items() if k not in ("key", "generation", "changes")}
                       for rid, row in inventory.items()}
            (workspace / "inventory.json").write_text(json.dumps({"repositories": visible, "skills": skills}, indent=2))
            try:
                data = review(args.agent, args.premium_model, workspace, prompt)
                reviews, findings = report.validate(data, inventory, skills, workspace)
            except (OSError, ValueError) as error:
                gaps.append(str(error))
    complete = report.save(run, inventory, skills, reviews, findings, gaps, args.schedule)
    print(run / "report.html", flush=True)
    advance(state, inventory, complete, daily, saved=True)
    for reason in gaps:
        print(reason, file=sys.stderr)
    return 0 if not gaps and len(complete) == len(inventory) else 2


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(prog="repo-sweep", allow_abbrev=False)
    parser.add_argument("agent", choices=MODELS)
    parser.add_argument("folder")
    parser.add_argument("schedule", choices=("daily", "weekly"))
    parser.add_argument("--premium-model", action="store_true")
    try:
        return sweep(parser.parse_args())
    except (OSError, ValueError) as error:
        print(f"Repo Sweep stopped. {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
