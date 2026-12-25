# lab-study

装进 Claude Code、Codex、Antigravity 和 DeepSeek Harness 的学习插件，帮你真正读懂一个代码仓库。

读代码、搜代码、讲代码，交给你已经在用的 Claude Code、Codex、Antigravity 或 DeepSeek Harness。lab-study 只补它们缺的**学习层**：

- **先说、再讲、再检验。** 讲新内容前先让你说说自己的理解；讲完出一道费曼检验题，让你用自己的话讲清楚。不直接给答案，最多给两级线索。
- **三档难度，对应面试官层层追问的顺序。** 第 1 档说清是什么，第 2 档说清怎么做，第 3 档说清为什么（设计取舍）。你自己选档；准备面试时可以开“连环追问模式”，同一个点从第 1 档一路问到第 3 档。
- **四种提问风格。** 带教导师（默认）、友善面试官、压力面试官、同事讨论，随时可以换，下次开会话自动沿用。风格只改说话方式，不改评分和追问规则。
- **跨会话的掌握账本。** 记住你每个概念懂到第几档、哪里混淆过。下次开会话，直接从薄弱处接着学。你在题后反馈里说“太抠细节”“没用”，下次出题会避开。代码改了，之前“已掌握”的概念会提醒你复核。
- **阅读路线。** 先看全貌（入口、核心模块、谁调用谁），再从按依赖图重要性圈出的候选里，挑 3–5 个值得深挖、面试会问的技术点。

插件本身**不调用任何模型接口**，也不需要任何密钥。它只在检查新版本时联网，每天最多一次，可以关（见[更新](#更新)）。题目评分由你正在用的宿主模型完成，追问上限、“要过答案最高 3 分”这类规则由插件在本地强制执行。

## 安装

### 最快：让 Agent 帮你装

把下面这句话发给 Claude Code、Codex 或 Antigravity：

```text
按 https://github.com/IIN-EC-Lab-of-BUPT/lab-study 的 README 里「给 Agent 的安装步骤」，帮我安装 lab-study 学习插件。
```

它会检查环境、装好插件，需要装 uv 时会先问你。装完新开一个会话就能用。

### 自己动手装

#### 1. 先装 uv

插件的本地服务由 [uv](https://docs.astral.sh/uv/) 启动，它会自动准备 Python 和依赖，不需要你手动建虚拟环境。

```powershell
winget install --id=astral-sh.uv -e
```

macOS / Linux：

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

校园网下载慢时，可以给 uv 配国内镜像，例如设置环境变量 `UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple`。

#### 2. 装插件

**Claude Code**

```text
/plugin marketplace add IIN-EC-Lab-of-BUPT/lab-study
/plugin install lab-study@lab-study
```

装好后新开一个会话，用 `/lab-study:study` 开始。

**Codex**

```text
codex plugin marketplace add IIN-EC-Lab-of-BUPT/lab-study
```

然后在 Codex 里输入 `/plugins` 安装，新开会话生效，用 `$study` 开始。如果插件里的本地服务在 Codex 里没有启动，可以手动添加：

```text
codex mcp add lab-study -- uvx --from git+https://github.com/IIN-EC-Lab-of-BUPT/lab-study@v0.4.0 lab-study mcp
```

**Antigravity**

```text
agy plugin install https://github.com/IIN-EC-Lab-of-BUPT/lab-study
```

装好后新开一个会话，说“学一下这个项目”开始。开会话时会自动注入上次的学习进度。

**DeepSeek Harness（DSH）**

桌面版：打开 **插件** 页，点 **添加插件**，填 `github:IIN-EC-Lab-of-BUPT/lab-study`，安装后启用。命令行（`dsh web`）：

```text
dsh plugin --profile web add github:IIN-EC-Lab-of-BUPT/lab-study
```

装好后重启 DSH、新开一个会话，说“学一下这个项目”，或用 `/study` 开始。DSH 没有开会话时自动注入进度的 hook，进度由 `study` 技能开场时读取。

**不装插件也能用。** 把 `skills/study/` 复制到项目的 `.claude/skills/study/`（Claude Code）或 `.agents/skills/study/`（Codex、Antigravity）。没有本地服务时，学习进度会记在项目根目录的 `.lab-study-progress.md` 里（会被加进 `.git/info/exclude`，不进 git）。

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
     codex mcp add lab-study -- uvx --from git+https://github.com/IIN-EC-Lab-of-BUPT/lab-study@v0.4.0 lab-study mcp
     ```
     再把本仓库的 `skills/study/` 目录复制到用户项目的 `.agents/skills/study/`。
   - **Antigravity**：运行 `agy plugin install https://github.com/IIN-EC-Lab-of-BUPT/lab-study`，再运行 `agy plugin list`，看到 `lab-study (enabled, …)`、组件为 1 skill、1 MCP server、1 hook 就说明装好了。

3. **预先下载依赖。** 运行下面的命令，让第一次开会话时不用等下载（首次一般几秒到半分钟，看网速）：
   ```text
   uvx --from git+https://github.com/IIN-EC-Lab-of-BUPT/lab-study@v0.4.0 lab-study --help
   ```
   能看到 `mcp` 和 `hook` 两个子命令就说明装好了。

4. **告诉用户怎么开始。** 新开一个会话才会生效。Claude Code 里用 `/lab-study:study`，Codex 里用 `$study`，Antigravity 里说“学一下这个项目”。

## 更新

有新版时，开场读进度会顺带提醒你一句，**不会自己更新**：插件会在你的电脑上运行代码，什么时候换由你决定。更新后新开一个会话生效，掌握账本会保留。

| 宿主 | 更新方式 | 自动更新 |
|---|---|---|
| Claude Code | `claude plugin marketplace update lab-study`，再 `claude plugin update lab-study@lab-study` | 默认关。想开就运行 `/plugin`，在 **Marketplaces** 里选 lab-study 打开 |
| Codex | `codex plugin marketplace upgrade lab-study` | 新版 Codex 启动时会自动更新从 Git 添加的市场 |
| Antigravity | 重新运行 `agy plugin install https://github.com/IIN-EC-Lab-of-BUPT/lab-study` | 没有 |
| DeepSeek Harness | 在插件页或 dsh-market 里点更新 | 默认关 |

只复制了 `skills/study/` 的话，要自己重新复制一次。用 `codex mcp add` 手动添加的，要把命令里的版本号改成新版再添加一次。0.2.0 及更早的版本没有提醒功能，需要手动更新一次。

仓库原来在 `chameleonn4/lab-study`，0.4.0 起迁到 `IIN-EC-Lab-of-BUPT/lab-study`。旧地址会自动跳转，已经装好的不用重装，按上表更新即可。

**提醒是怎么查的。** 本地服务启动时在后台读取本仓库在 GitHub 上的公开标签列表，每天最多一次，不发送学习记录、代码或项目信息。查不到就跳过。结果缓存在 `~/.lab-study/update-check.json`，所以刚发布的新版可能下一次开会话才提醒。

**关掉提醒和联网检查：** 在 `~/.lab-study/` 里新建一个名为 `no-update-check` 的空文件，或者直接对 Agent 说“别再提醒 lab-study 更新”。

## 数据放在哪

| 数据 | 位置 | 会不会上传 |
|---|---|---|
| 掌握账本（检验记录、回答原文、路线进度） | `~/.lab-study/ledger.sqlite`，可用环境变量 `LAB_STUDY_HOME` 改目录 | 不会，只在你的电脑上 |
| 代码和对话 | 由宿主（Claude Code / Codex / Antigravity / DSH）处理 | 和你平时使用宿主一样 |
| 插件本体（Claude Code） | `~/.claude/plugins/cache/lab-study/`；市场副本在 `~/.claude/plugins/marketplaces/lab-study/`；启用记录在 `~/.claude/settings.json` | 不会 |
| 插件本体（Antigravity） | `~/.gemini/config/plugins/lab-study/` | 不会 |
| 本地服务的 Python 环境 | uv 的缓存目录（`uv cache dir` 可查） | 不会 |

在 Claude Code 里卸载：`claude plugin uninstall lab-study@lab-study`；在 Antigravity 里卸载：`agy plugin uninstall lab-study`。卸载不会删掉掌握账本，要清空记录就删 `~/.lab-study/`。

`lab-study` 的 `export_stats` 工具可以导出匿名统计（检验次数、通过率、好题比例），只含计数，不含代码和回答原文。

## 它由哪些部分组成

| 部分 | 位置 | 做什么 |
|---|---|---|
| skill | `skills/study/SKILL.md` | 告诉宿主模型怎么教：先说、再讲、再检验，三档难度，不直接给答案 |
| Antigravity 入口 | `.antigravity-plugin/plugin.json`、`mcp_config.json`、`hooks.json` | Antigravity 只读这几个文件名：插件清单、本地服务、开会话时注入进度的 hook |
| DSH 入口 | `package.json`、`cordis.patch.yml`、`dsh/index.js` | 在 DeepSeek Harness 里注册 study 技能，并用它自带的 MCP 客户端启动本地服务 |
| 本地 MCP 服务 | `src/lab_study/` | 14 个工具：读进度、记提问风格、生成路线、出题、给线索、记录回答、查掌握记录等 |
| SessionStart hook | `hooks/hooks.json` | Claude Code 开会话时注入“学到哪了”，最多 1,500 字；没有记录时什么都不输出 |

`src/lab_study/` 按依赖从底层到上层：

| 模块 | 做什么 |
|---|---|
| `workspace.py` | 仓库文件的安全边界：只读项目里的文件，挡掉路径穿越和链接 |
| `symbols.py` | 按 Python 语法树把代码切成函数、类、方法，算内容指纹 |
| `anchors.py` | 智能锚点：记住一段代码在哪；代码挪了能找回，改了能发现 |
| `routes.py` | 依赖图 + PageRank，生成“全貌 + 深挖候选”两层路线 |
| `checks.py` | 费曼检验：三档难度、隐藏评分标准、两级线索、最多两轮追问 |
| `ledger.py` | SQLite 掌握账本：按档记录、漂移检查、题后反馈、匿名统计 |
| `updates.py` | 新版本提醒：后台查标签、缓存结果，只提醒不更新 |
| `server.py` | 把上面这些接成 MCP 工具 |
| `cli.py` | 命令入口：`lab-study mcp`、`lab-study hook session-start` |

## 开发

代码从 [langgraph-project-assistant](https://github.com/chameleonn4/langgraph-project-assistant) 迁移而来：每个模块先原样复制旧代码，再删减重写，提交历史保留了这个过程。模块文档里说的“旧 `xxx.py`”指那个仓库里的文件。

```bash
uv run python -m unittest discover -s tests/lab_study -t .
```

测试全部离线，不需要网络和密钥。本地试跑服务：

```bash
uvx --from . lab-study mcp
```

## 现状

0.4.0，早期试用版。0.4.0 起仓库迁到实验室组织，许可证改为 Apache 2.0，功能没有变化；0.3.0 支持 Antigravity，新增新版本提醒；0.2.0 新增四种提问风格；题后反馈里学生嫌“没用”或“太抠细节”的题，下次开会话会提醒宿主避开。目前只对 Python 代码做符号级解析，其他语言按行处理。实验室共享路线和踩坑记录（目标仓库里的 `.study/` 目录）已设计，暂未实现。

## 许可证

[Apache License 2.0](LICENSE)，版权声明见 [NOTICE](NOTICE)。0.3.0 及更早的版本以 MIT 许可证发布。

由[北京邮电大学电子工程学院智能信息网络与电磁兼容实验室](https://github.com/IIN-EC-Lab-of-BUPT)发布，主要开发者：[chameleonn4](https://github.com/chameleonn4)。
