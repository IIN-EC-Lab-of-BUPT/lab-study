# lab-study

帮你真正读懂一个代码仓库的学习插件，包括 AI 替你写的代码。支持 Claude Code、Codex、Antigravity 和 DeepSeek Harness，可以边开发边学习，也可以用来准备项目面试。

> 已被 DeepSeek Harness 插件市场 [dsh-market](https://github.com/dsh-market/dsh-market) 收录（[收录条目](https://github.com/awesome-dsh-plugin/awesome-dsh-plugin/blob/main/data/plugins/IIN-EC-Lab-of-BUPT__lab-study.yml)）。

## 它能做什么

- **阅读路线：** 用依赖图和 PageRank 圈出核心代码，先看全貌，再挑 3–5 个值得深挖的技术点。
- **费曼检验：** 先让你说自己的理解，再讲解，最后出题让你用自己的话讲清楚。卡住时最多给两级线索，不直接给答案。
- **三档难度：** 是什么 → 怎么做 → 为什么这样设计。
- **模拟面试：** 拿你自己的项目当面试题，边问边引导，也会顺着代码问到八股。结束后给复盘：每个话题问到第几档，哪些是自己讲出的、哪些是引导后才讲出的。
- **提问风格：** 学习时选带教导师（默认）或同事讨论，面试时选友善面试官（默认）或压力面试官。
- **学习树：** 说一句“看看学习树”，就能看到哪些通过了、哪些待复核、哪些代码改过要再确认。叶子只有通过检验才会变绿。
- **掌握账本：** 跨会话记住你懂到第几档、哪里混淆过；代码改动后，提醒你复核学过的概念。

插件不调用任何模型接口，也不需要密钥，讲解和评分由你正在用的 Agent 完成。学习记录只存在你的电脑上。

## 安装

**最快的办法：** 把下面这句话发给 Claude Code、Codex 或 Antigravity，装完新开一个会话。

```text
按 https://github.com/IIN-EC-Lab-of-BUPT/lab-study 的 README 里「给 Agent 的安装步骤」，帮我安装 lab-study 学习插件。
```

**手动安装：** 先装 [uv](https://docs.astral.sh/uv/)（Windows：`winget install --id=astral-sh.uv -e`；macOS / Linux：`curl -LsSf https://astral.sh/uv/install.sh | sh`），再按你用的工具选一行。装好后新开一个会话。

| 工具 | 安装 | 开始学习 / 模拟面试 |
|---|---|---|
| Claude Code | `/plugin marketplace add IIN-EC-Lab-of-BUPT/lab-study`，再 `/plugin install lab-study@lab-study` | `/lab-study:study` / `/lab-study:interview` |
| Codex | `codex plugin marketplace add IIN-EC-Lab-of-BUPT/lab-study`，再在 Codex 里用 `/plugins` 安装 | `$study` / `$interview` |
| Antigravity | `agy plugin install https://github.com/IIN-EC-Lab-of-BUPT/lab-study` | 说“学一下这个项目” / “面试我” |
| DeepSeek Harness 桌面版 | **插件** 页 → **添加插件**，填 `github:IIN-EC-Lab-of-BUPT/lab-study`，安装后启用并重启 | `/study` / `/interview` |
| DeepSeek Harness 命令行 | `dsh plugin --profile web add github:IIN-EC-Lab-of-BUPT/lab-study`，再重启 `dsh web` | `/study` / `/interview` |

- 下载慢时，可以设置环境变量 `UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple`。
- 不想装插件，可以只把 `skills/` 下的 `study/` 和 `interview/` 复制到项目的 `.claude/skills/`（Claude Code）或 `.agents/skills/`（Codex、Antigravity），进度会记在项目根目录的 `.lab-study-progress.md` 里，不进 git。

## 给 Agent 的安装步骤

> 这一节写给替用户安装插件的 Agent。按顺序做，每一步都告诉用户结果。只运行下面列出的命令。

1. **检查 git 和 uv。** 运行 `git --version` 和 `uv --version`。
   - 两个都能输出版本号就进入第 2 步。
   - 没有 git：插件市场和第 3 步都要用 git 从 GitHub 拉代码。告诉用户先装 git（Windows 可用 `winget install --id=Git.Git -e`，同样要**用户同意后**再装），装好后新开一个终端再继续。
   - 没装：先问用户“lab-study 需要 uv 来启动本地服务，要我帮你装吗？”，**用户同意后**再装：
     - Windows：`winget install --id=astral-sh.uv -e`；没有 winget 时用 `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`。
     - macOS / Linux：`curl -LsSf https://astral.sh/uv/install.sh | sh`。
   - 装完后当前终端可能还找不到 `uv`，新开一个终端再运行 `uv --version` 确认。
   - 用户在国内、下载很慢时，告诉用户可以设置环境变量 `UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple`。

2. **装插件。** 按你自己是哪个宿主选一组命令：
   - **Claude Code**（需要 2.1.337 及以上）：先运行 `claude --version`，版本低于 2.1.337 时请用户先升级 Claude Code，不要继续。版本够就运行：
     ```text
     claude plugin marketplace add IIN-EC-Lab-of-BUPT/lab-study
     claude plugin install lab-study@lab-study
     ```
     第一条输出里的 `SSH not configured, cloning via HTTPS` 是正常提示，不是报错。装完运行 `claude plugin list`，看到 `lab-study@lab-study`、状态 `enabled` 就说明插件装好了。
   - **Codex**（这一组还没实测）：运行 `codex plugin marketplace add IIN-EC-Lab-of-BUPT/lab-study`，然后请用户在 Codex 里输入 `/plugins` 选择安装 lab-study。如果这条命令不存在或失败，改用后备方案：
     ```text
     codex mcp add lab-study -- uvx --from git+https://github.com/IIN-EC-Lab-of-BUPT/lab-study@v0.5.0 lab-study mcp
     ```
     再把本仓库 `skills/` 下的 `study/` 和 `interview/` 两个目录复制到用户项目的 `.agents/skills/`。
   - **Antigravity**：运行 `agy plugin install https://github.com/IIN-EC-Lab-of-BUPT/lab-study`，再运行 `agy plugin list`，看到 `lab-study (enabled, …)`、组件为 2 skills、1 MCP server、1 hook 就说明装好了。

3. **预先下载依赖。** 运行下面的命令，让第一次开会话时不用等下载（首次一般几秒到半分钟，看网速）：
   ```text
   uvx --from git+https://github.com/IIN-EC-Lab-of-BUPT/lab-study@v0.5.0 lab-study --help
   ```
   能看到 `mcp` 和 `hook` 两个子命令就说明装好了。

4. **告诉用户怎么开始。** 新开一个会话才会生效。Claude Code 里用 `/lab-study:study`，Codex 里用 `$study`，Antigravity 里说“学一下这个项目”。想模拟面试，把 `study` 换成 `interview`，或直接说“面试我”。

## 更新

有新版时，开场会提醒你一句，不会自己更新。更新后新开一个会话生效，掌握账本会保留。

| 工具 | 更新方式 |
|---|---|
| Claude Code | `claude plugin marketplace update lab-study`，再 `claude plugin update lab-study@lab-study` |
| Codex | `codex plugin marketplace upgrade lab-study` |
| Antigravity | 重新运行安装命令 |
| DeepSeek Harness | 在插件页或 dsh-market 里点更新 |

用 `codex mcp add` 手动添加的，把命令里的版本号改成新版再添加一次；只复制了 `skills/` 的，重新复制一次。0.2.0 及更早的版本不会提醒，需要手动更新。

检查新版本时会读取本仓库在 GitHub 上的公开标签，每天最多一次，不发送学习记录、代码或项目信息。想关掉，就在 `~/.lab-study/` 里新建一个名为 `no-update-check` 的空文件，或对 Agent 说“别再提醒 lab-study 更新”。

## 数据与卸载

- 掌握账本在 `~/.lab-study/ledger.sqlite`，学习树和面试复盘的网页在旁边的 `trees/`、`interviews/` 里（复盘含你的回答原文），都不会上传，可用环境变量 `LAB_STUDY_HOME` 改目录。代码和对话由你用的 Agent 处理，和平时一样。
- 卸载：Claude Code 用 `claude plugin uninstall lab-study@lab-study`，Antigravity 用 `agy plugin uninstall lab-study`。卸载不会删掉账本，要清空记录就删 `~/.lab-study/`。

## 现状

0.5.0，早期试用版。目前只对 Python 代码做符号级解析，其他语言按行处理。内部结构和开发方法见 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)。

## 许可证

[Apache License 2.0](LICENSE)，版权声明见 [NOTICE](NOTICE)。0.3.0 及更早的版本以 MIT 许可证发布。

由[北京邮电大学电子工程学院智能信息网络与电磁兼容实验室](https://github.com/IIN-EC-Lab-of-BUPT)发布，主要开发者：[chameleonn4](https://github.com/chameleonn4)。
