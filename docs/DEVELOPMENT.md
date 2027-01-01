# 内部结构与开发

## 它由哪些部分组成

| 部分 | 位置 | 做什么 |
|---|---|---|
| 学习 skill | `skills/study/SKILL.md` | 告诉宿主模型怎么教：先说、再讲、再检验，三档难度，不直接给答案 |
| 面试 skill | `skills/interview/SKILL.md` | 告诉宿主模型怎么面：边问边引导，从项目引出八股，面试中不透露分数，结束后给复盘 |
| Antigravity 入口 | `.antigravity-plugin/plugin.json`、`mcp_config.json`、`hooks.json` | Antigravity 只读这几个文件名：插件清单、本地服务、开会话时注入进度的 hook |
| DSH 入口 | `package.json`、`cordis.patch.yml`、`dsh/index.js` | 在 DeepSeek Harness 里注册 study 和 interview 两个技能，并用它自带的 MCP 客户端启动本地服务 |
| 本地 MCP 服务 | `src/lab_study/` | 18 个工具：读进度、记提问风格、生成路线、出题、给线索、记录回答、开始和结束面试、看学习树、查掌握记录等 |
| SessionStart hook | `hooks/hooks.json` | Claude Code 开会话时注入“学到哪了”，最多 1,500 字；没有记录时什么都不输出 |

`src/lab_study/` 按依赖从底层到上层：

| 模块 | 做什么 |
|---|---|
| `workspace.py` | 仓库文件的安全边界：只读项目里的文件，挡掉路径穿越和链接 |
| `symbols.py` | 按 Python 语法树把代码切成函数、类、方法，算内容指纹 |
| `anchors.py` | 智能锚点：记住一段代码在哪；代码挪了能找回，改了能发现 |
| `routes.py` | 依赖图 + PageRank，生成“全貌 + 深挖候选”两层路线 |
| `checks.py` | 费曼检验：三档难度、隐藏评分标准、两级线索、最多两轮追问 |
| `interviews.py` | 面试的计算部分：挑候选话题、汇总复盘 |
| `page.py` | 学习树和面试复盘共用的网页外壳 |
| `recap.py` | 面试复盘图：每个话题一条根，扎到第几档；有文字版和网页版 |
| `tree.py` | 学习树：由路线和掌握记录算出每片叶子，画成文字版和网页版 |
| `ledger.py` | SQLite 掌握账本：按档记录、漂移检查、面试场次、八股记录、题后反馈、匿名统计 |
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

## 匿名统计

`export_stats` 工具可以导出匿名统计（检验次数、面试场数、通过率、好题比例），只含计数，不含代码和回答原文。

## 其他数据位置

| 数据 | 位置 |
|---|---|
| 插件本体（Claude Code） | `~/.claude/plugins/cache/lab-study/`；市场副本在 `~/.claude/plugins/marketplaces/lab-study/`；启用记录在 `~/.claude/settings.json` |
| 插件本体（Antigravity） | `~/.gemini/config/plugins/lab-study/` |
| 学习树网页 | `~/.lab-study/trees/`，每个仓库一个文件，每次覆盖 |
| 面试复盘网页 | `~/.lab-study/interviews/`，每场面试一个文件，含回答原文 |
| 新版本检查的缓存 | `~/.lab-study/update-check.json` |
| 本地服务的 Python 环境 | uv 的缓存目录（`uv cache dir` 可查） |

## 版本记录

- **0.5.0**：学习和面试拆成两个 skill，共用一份账本；新增面试场次、八股题、面试复盘，以及每个要点是“自己讲出、引导后讲出、没讲出”的记录。面试官风格归面试，旧账本打开时自动迁移；原来的“连环追问模式”并入面试。新增学习树（`show_tree`）和面试复盘图。修正：概念已经通过，但那道题没有关联路线步骤时，路线仍显示未完成。面试的规则由服务端把关：前一档没通过不能问更深的档（学生主动要求除外），一个要点都没讲出来时先给一次线索，给线索时必须一起记下学生刚才的回答，每条要点不超过 50 个字。修正：混淆的概念格式不对时不再悄悄丢掉，掌握记录里不再自动编优点。修正：仓库里的 git worktree（例如 `.claude/worktrees/`）不再被当成项目代码扫描，路线不会再推荐重复的副本。
- **0.4.0**：仓库从 `chameleonn4/lab-study` 迁到 `IIN-EC-Lab-of-BUPT/lab-study`，旧地址会自动跳转；许可证改为 Apache 2.0。功能没有变化。
- **0.3.0**：支持 Antigravity，新增新版本提醒。
- **0.2.0**：新增四种提问风格；学生嫌“没用”或“太抠细节”的题，下次开会话会提醒宿主避开。

实验室共享路线和踩坑记录（目标仓库里的 `.study/` 目录）已设计，暂未实现。
