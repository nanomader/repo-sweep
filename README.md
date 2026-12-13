# Repo Sweep finds bugs across your repositories and shows what is worth fixing

![A cheerful desktop computer sends beams of light to a server, browser and book.](assets/banner.jpg)

## Install

On macOS 13 or later, install with Homebrew or [download the signed and notarized DMG](https://github.com/nanomader/repo-sweep/releases/latest).

```sh
brew install --cask nanomader/tap/repo-sweep
```

You need Git, Python 3.9 or later and a current Claude Code or Codex CLI. Sign in to the agent you want to use. The launcher uses the Python standard library.

## Run a sweep

Point either agent at a Git checkout or a folder of checkouts. Run the command whenever you want a review.

```sh
repo-sweep cc ~/code daily
repo-sweep codex ~/code weekly
```

- **Daily** compares committed behavior before and after a change. It follows affected code into unchanged consumers and exits before calling an agent when all comparisons are empty. [Daily prompt](daily.md)
- **Weekly** asks what each project provides and who relies on it. It looks for supported cases where the actual result breaks that promise, including in unchanged code. [Weekly prompt](weekly.md)

Open the local HTML report at the printed path. It lists coverage gaps, evidence and proposed regression tests. Copy the brief for one finding, select several, or copy all. Reports, review notes and daily checkpoints stay under `~/.local/state/repo-sweep/`.

## Daily reviews and retries

Each checkout path and checked out branch has its own starting revision. The first run covers the past 24 hours. If history has changed and the starting revision no longer applies, the report identifies the review of the entire current tree.

A daily review saves its starting revision before asking the agent. Only a completed review with a saved report can advance it. A blocked review keeps its starting point, including when a required review in another checkout is incomplete. Independent checkouts can advance. Weekly reviews leave daily checkpoints alone.

The command exits with `0` for complete coverage or no work, `2` for partial coverage or invalid arguments, and `1` for a fatal error. Check the report for the reason and rerun the same command after resolving it.

## Model options

| Agent | Default | With `--premium-model` |
| --- | --- | --- |
| Claude Code | Opus 5.5 | Fable 5.2 |
| Codex | GPT-6.2 Sol | GPT-6.2 Astra |

All models use `xhigh` reasoning. Append the flag to select the premium model.

```sh
repo-sweep codex ~/code weekly --premium-model
```

## Access and privacy

The launcher reads committed text directly from Git into a temporary workspace. It skips symbolic links, submodule entries, binary files, files outside UTF8 and files larger than 4 MiB. It records omissions for the reviewer. To include redacted evidence, place small text files directly under `.repo-sweep-evidence/` in the supplied folder.

The agent starts in the temporary workspace with restricted access. Claude uses its file reading tools. Codex uses a read only permission profile with network access disabled for its commands. Hosted agents send the material they read to their provider. Review only source you are authorized to share.

The launcher resolves each linked GitHub repository's `main` branch once per review and prepares Markdown from that revision. The report lists the revisions used. Missing required guidance makes the affected review partial.

## Verification

Run `python3 -B -m unittest discover -s tests` for offline regression tests. With Lean 4.28.0 available, run `python3 -B verification/check` to check the checkpoint rules and compare the model with the actual checkpoint files across 32 cases. The proofs assume correct coverage decisions, fresh generations and atomic storage. The tests exercise those boundaries separately. Running a sweep does not require Lean.

When changing a copy control, open a generated report from disk with the browser offline. Use a report with at least two findings that have distinct briefs. Select only the second finding and press **Copy selected**. Its copied text must match **Copy brief** for that finding exactly.

[License](LICENSE) · [Source notices](THIRD_PARTY.md)
