# Architecture Review · 免费版

[中文安装与使用](INSTALL.zh-CN.md) · [Download ZIP](https://github.com/liujianpeng678-hash/architecture-review-free/archive/refs/heads/main.zip)

Open `.codemap/audit-site.html` after the first complete retained review. Switch versions, inspect the core user flows, and compare evidence-backed proposals. Select a module to see which other modules must change with it. Professional mode keeps the dependency map and original scores available. The report shows current architecture, recommended architecture, up to three priority issues, and solutions. Plans default to preserving current boundaries. A recommended structural change requires explicit authorization, a protected backup and an isolated recovery check before work begins. [Recovery procedure](reference/WORKFLOW.md#架构策略与恢复门禁). Copying a proposal does not run it.

The public free package uses `$architecture-review-report-only` for compatibility. Keep only one installation. Python 3.9+ and a coding agent are sufficient. No activation, hosted dashboard or separate skill installation is required. Review records stay in the project. Keep reports private if they contain proprietary code or findings.

## Install

The current skill is published at the root of
[`liujianpeng678-hash/architecture-review-free`](https://github.com/liujianpeng678-hash/architecture-review-free).
Requires Python 3.9+ and an AI coding agent that can read local files and run
Python scripts. The engine uses only the Python standard library. Your agent/model
account is separate from this free skill.

For Codex, ask its skill installer:

```text
Use $skill-installer to install https://github.com/liujianpeng678-hash/architecture-review-free (the skill is at the repository root).
```

Or clone into the user skill directory documented by
[Codex](https://learn.chatgpt.com/docs/build-skills):

```sh
git clone https://github.com/liujianpeng678-hash/architecture-review-free.git "$HOME/.agents/skills/architecture-review-free"
```

The same command works in PowerShell. Keep only one installed copy if you already
use an older skill location. If the skill does not appear, restart Codex. Open your
target project and invoke **`$architecture-review-report-only`**, for example:

```text
Use $architecture-review-report-only to review this project's module boundaries and dependencies.
Explain findings with code evidence and generate the interactive report.
```

To update a Git installation, run `git -C "$HOME/.agents/skills/architecture-review-free" pull --ff-only`.
If you have edited the installed files, preserve those edits before updating.
Without Git, download the ZIP above and extract the complete repository folder into
the skill directory; `SKILL.md` must be directly inside `architecture-review-free`.
Other agents can use the complete folder in their supported skill location or read
its `SKILL.md` directly; automatic discovery depends on the host.

Keep all scripts, references and assets together. This version replaces the previous
repository-root implementation. Project audit data lives in the project's `.codemap/`
directory, not inside the installed skill.

## Review workflow

Ask your agent to follow [SKILL.md](SKILL.md) and the [report protocol](reference/READER.md).
The agent traces real operations and records module evidence, removal conditions, priorities and proposals. The HTML only renders recorded evidence. Missing information stays unverified. The default view has five tabs: Overview, Core Architecture, Recommended Architecture, Priority Issues, and Solutions. The version selector can compare a review with its recorded baseline. The header lets you enter Professional mode and return to the same review. The overview reports comparable runtime measurements, step-level contributions and regressions when evidence is available. It identifies missing measurements and incomparable runs explicitly. The first complete retained review creates the local version site. Reopen the same site after each update.

The project keeps its own audit state. Run these checks from the installed folder, replacing the project path:

```sh
python scripts/version.py status --root <project>
python scripts/version.py verify --root <project>
```

Existing Markdown reports and the previous dashboard command remain supported. To refresh a working report from existing state:

```sh
python scripts/render.py --state <project>/.codemap/modules.json --out-md <project>/.codemap/codemap.md
python scripts/dashboard.py --root <project> --state <project>/.codemap/modules.json --out-html <project>/.codemap/audit-dashboard.html --open
```

No audit data or application code is uploaded by the reporting scripts. Review the evidence before sharing reports. Repair commands require explicit scope, trusted tests and the original acceptance gates.

## What's new

- Incremental review reuses unchanged source evidence and keeps Git baseline changes distinct from working-tree changes. The review protocol calls for timing and evidence from the project's critical paths.
- The review filters low-value fallback items and records each established issue's trigger conditions, occurrence estimate and defense decision.
- The offline report shows first and follow-up reviews, version comparisons and measured project runtime changes. Synthetic performance examples stay outside retained reports.

## License

[MIT](LICENSE) © 2026 Xingyu Chen.
