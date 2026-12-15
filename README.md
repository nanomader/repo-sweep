# Repo Sweep finds bugs in committed code

![A cheerful desktop computer sends beams of light to a server, browser and book.](assets/banner.jpg)

**Daily** finds bugs introduced by recent commits. **Weekly** checks important workflows, even in unchanged code. Both explain who is affected, show the evidence and suggest a regression test. Neither edits your code.

| Use | For | Results |
| --- | --- | --- |
| [Agent skills](#agent-skills) | A review in your coding agent | Chat |
| [Command line](#command-line) | Repeated reviews across repositories | Local HTML report and daily checkpoints |

## Agent skills

With Node.js installed, run the [skills CLI](https://github.com/vercel-labs/skills) in your project. Choose your agent and either or both skills.

```sh
npx skills add nanomader/repo-sweep
```

Open a new chat in the project and ask your agent to use a skill by name.

- [repo-sweep-daily](skills/repo-sweep-daily/SKILL.md) reviews changes from the past 24 hours or since a commit you specify.
- [repo-sweep-weekly](skills/repo-sweep-weekly/SKILL.md) reviews the current commit and explains which workflows it checked.

Skills use your agent's permissions and local guidance. They need no launcher and save no checkpoints.

## Command line

On macOS 13 or later, install with Homebrew or [download the signed and notarized DMG](https://github.com/nanomader/repo-sweep/releases/latest). You need Git, Python 3.9 or later and a current Claude Code or Codex CLI.

```sh
brew install --cask nanomader/tap/repo-sweep
```

Sign in to your agent. Pass one Git checkout or a folder of checkouts.

```sh
repo-sweep cc ~/code daily
repo-sweep codex ~/code weekly
```

Open the HTML report at the printed path to see coverage gaps and copy findings. Reports, notes and checkpoints stay under `~/.local/state/repo-sweep/`.

| Agent | Default | With `--premium-model` |
| --- | --- | --- |
| Claude Code | Opus 5.5 | Fable 5.2 |
| Codex | GPT-6.2 Sol | GPT-6.2 Astra |

All models use `xhigh` reasoning.

### Daily reviews and retries

Each branch in each checkout starts with the past 24 hours. Its checkpoint advances only after a complete daily review and a saved report. A blocked review and any that depend on it keep their starting points. Weekly reviews leave checkpoints alone.

If history changed and the checkpoint no longer applies, the launcher reviews the whole tree. If all comparisons are empty, the launcher skips the agent.

Exit codes are `0` for success or no work, `2` for partial coverage or invalid arguments, and `1` for a fatal error. Fix the reported problem and rerun the command.

## Access and privacy

Hosted agents send material to their provider. Review only source you may share. Skills request a review without running project code. Only the launcher isolates committed text in a temporary workspace and restricts agent access.

The launcher records skipped files, including symbolic links, submodules, binaries, text that is not UTF8 and files over 4 MiB. Add optional redacted text files under `.repo-sweep-evidence/` in the supplied folder.

The launcher reads each linked guidance repository at one revision of `main` per review. Reports list revisions and flag missing required guidance.

## Verification

The [daily](daily.md) and [weekly](weekly.md) prompts provide the review rules for both formats. After changing them, run `python3 skills/build.py` to refresh the skills. Run `python3 -B -m unittest discover -s tests` for offline tests.

With Lean 4.28.0, run `python3 -B verification/check` to compare checkpoint rules with actual files across 32 cases. The proofs assume correct coverage decisions, fresh generations and atomic storage. The tests exercise those boundaries separately. Reviews do not require Lean.

When changing copy controls, open a report offline with two distinct briefs. Select only the second finding. **Copy selected** must match **Copy brief** for that finding exactly.

[License](LICENSE) · [Source notices](THIRD_PARTY.md)
