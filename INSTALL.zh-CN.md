# 架构审查 Skill：安装与使用

本项目按 [MIT 许可证](LICENSE) 开源，任何人都可以下载、使用、修改和分发，无需邀请或激活码。AI 编程工具及模型服务由使用者自行准备。

## 准备

- 支持读取项目文件、执行 Python 脚本的 AI 编程工具。
- Python 3.9 或更高版本；脚本只使用标准库，无需 pip 安装依赖。
- Git（可选，不安装 Git 时使用 ZIP）。

## 在 Codex 中安装

直接把这句话发给 Codex：

```text
使用 $skill-installer 安装 https://github.com/liujianpeng678-hash/architecture-review-free 。SKILL.md 位于仓库根目录，请安装完整目录。
```

也可以在 Windows PowerShell、macOS 或 Linux 终端执行：

```sh
git clone https://github.com/liujianpeng678-hash/architecture-review-free.git "$HOME/.agents/skills/architecture-review-free"
```

此路径依据 [Codex 官方技能文档](https://learn.chatgpt.com/docs/build-skills)。如果你已经通过安装器或旧版本安装在其他位置，请保留一份有效安装，避免同名 Skill 重复注册。发现不了新技能时重启 Codex。

没有 Git：点击 [下载 ZIP](https://github.com/liujianpeng678-hash/architecture-review-free/archive/refs/heads/main.zip)，解压完整目录，将目录名改为 `architecture-review-free`，放入用户目录的 `.agents/skills/`。最终结构应为 `.agents/skills/architecture-review-free/SKILL.md`，不要多套一层目录。

## 开始使用

在 Codex 中打开要审查的项目，然后发送：

```text
用 $architecture-review-report-only 审查当前项目的模块职责、依赖关系和代码质量，基于代码证据生成交互式架构图和中文报告。
```

后续修改项目后，可以发送：

```text
用 $architecture-review-report-only 增量更新上次审查，说明哪些模块变了、哪些结论需要重新验证。
```

免费仓库沿用原调用名。只保留一份安装。独立安装自带简版目标与规划流程。首次完整留版后打开 `.codemap/audit-site.html` 切换整版报告。请按代理给出的实际路径打开 HTML 报告。报告包含总览、核心架构、推荐架构、重要问题、解决方案。总览显示可比较的运行耗时、分项贡献和回退，缺测与不可比单独标明。可并排核对本版和原始基线，并从页头进入和返回专业模式。默认保留现有架构。审查、选择或复制不授权修改项目。获准按推荐架构调整时，必须先[备份并验证恢复](reference/WORKFLOW.md#架构策略与恢复门禁)。

其他 AI 编程工具可以使用它们支持的 Skill 目录；也可以让代理读取本项目的 `SKILL.md` 并按其执行。必须保留 `scripts/`、`reference/` 和 `assets/` 等完整资源。

## 更新与反馈

Git 安装用户执行（安装在其他位置时替换路径）：

```sh
git -C "$HOME/.agents/skills/architecture-review-free" pull --ff-only
```

如果修改过安装目录里的文件，先保存你的改动。ZIP 用户重新下载，并保留旧目录备份后替换。

问题反馈请到 [GitHub Issues](https://github.com/liujianpeng678-hash/architecture-review-free/issues)，附上操作系统、Python 版本、复现步骤和脱敏后的报错。
