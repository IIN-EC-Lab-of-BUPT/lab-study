# lab-study

装进 Claude Code 和 Codex 的学习插件，帮你真正读懂一个代码仓库。

读代码、搜代码、讲代码，交给你已经在用的 Claude Code 或 Codex。lab-study 只补它们缺的**学习层**：

- **先说、再讲、再检验。** 讲新内容前先让你说说自己的理解；讲完出一道费曼检验题，让你用自己的话讲清楚。不直接给答案，最多给两级线索。
- **三档难度，对应面试官层层追问的顺序。** 第 1 档说清是什么，第 2 档说清怎么做，第 3 档说清为什么（设计取舍）。你自己选档；准备面试时可以开“连环追问模式”，同一个点从第 1 档一路问到第 3 档。
- **跨会话的掌握账本。** 记住你每个概念懂到第几档、哪里混淆过。下次开会话，直接从薄弱处接着学。代码改了，之前“已掌握”的概念会提醒你复核。
- **阅读路线。** 先看全貌（入口、核心模块、谁调用谁），再从按依赖图重要性圈出的候选里，挑 3–5 个值得深挖、面试会问的技术点。

插件本身**不调用任何模型接口**，也不需要任何密钥。题目评分由你正在用的宿主模型完成，追问上限、“要过答案最高 3 分”这类规则由插件在本地强制执行。

## 安装

### 1. 先装 uv

插件的本地服务由 [uv](https://docs.astral.sh/uv/) 启动，它会自动准备 Python 和依赖，不需要你手动建虚拟环境。

```powershell
winget install --id=astral-sh.uv -e
```

macOS / Linux：

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

校园网下载慢时，可以给 uv 配国内镜像，例如设置环境变量 `UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple`。

### 2. 装插件

**Claude Code**

```text
/plugin marketplace add chameleonn4/lab-study
/plugin install lab-study@lab-study
```

装好后新开一个会话，用 `/lab-study:study` 开始。

**Codex**

```text
codex plugin marketplace add chameleonn4/lab-study
```

然后在 Codex 里输入 `/plugins` 安装，新开会话生效，用 `$study` 开始。如果插件里的本地服务在 Codex 里没有启动，可以手动添加：

```text
codex mcp add lab-study -- uvx --from git+https://github.com/chameleonn4/lab-study@v0.1.0 lab-study mcp
```

**不装插件也能用。** 把 `skills/study/` 复制到项目的 `.claude/skills/study/`（Claude Code）或 `.agents/skills/study/`（Codex）。没有本地服务时，学习进度会记在项目根目录的 `.lab-study-progress.md` 里（会被加进 `.git/info/exclude`，不进 git）。

## 数据放在哪

| 数据 | 位置 | 会不会上传 |
|---|---|---|
| 掌握账本（检验记录、回答原文、路线进度） | `~/.lab-study/ledger.sqlite`，可用环境变量 `LAB_STUDY_HOME` 改目录 | 不会，只在你的电脑上 |
| 代码和对话 | 由宿主（Claude Code / Codex）处理 | 和你平时使用宿主一样 |

`lab-study` 的 `export_stats` 工具可以导出匿名统计（检验次数、通过率、好题比例），只含计数，不含代码和回答原文。

## 它由哪些部分组成

| 部分 | 位置 | 做什么 |
|---|---|---|
| skill | `skills/study/SKILL.md` | 告诉宿主模型怎么教：先说、再讲、再检验，三档难度，不直接给答案 |
| 本地 MCP 服务 | `src/lab_study/` | 13 个工具：读进度、生成路线、出题、给线索、记录回答、查掌握记录等 |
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

0.1.0，早期试用版。目前只对 Python 代码做符号级解析，其他语言按行处理。实验室共享路线和踩坑记录（目标仓库里的 `.study/` 目录）已设计，暂未实现。
