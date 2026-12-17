# CLAUDE.md — 智能数据分析助手（AI Agent 智能任务编排平台）

本文件为项目根目录下的开发总规范（供 Claude Code 在每次会话启动时自动读取）。

## 0. 项目状态声明（全新空目录绿地开发）

- 本仓库是一个**全新创建的空项目文件夹（Greenfield）**，起始时仅包含 `CLAUDE.md` 与 `docs/` 下的 4 份设计文档，**不存在任何历史遗留代码**。
- 请直接从零创建所有目录、依赖文件、配置模板、源码、测试与 Docker 编排，不要搜索或假设存在旧文件。
- 所有脚本在读写 `data/`、`artifacts/`、`chroma_data/`、`eval/results/` 前，必须自动执行 `Path(...).mkdir(parents=True, exist_ok=True)`，防止空目录首次运行报路径不存在错误。

## 1. 项目定位与核心目标

本项目是面向 CSV 数据的 **AI Agent 智能任务编排平台（智能数据分析助手）**，实现以下端到端闭环，并支持多轮对话追问：

`CSV 上传与数据画像 -> 意图理解与复杂度路由 -> 任务拆解 -> 多工具计算 -> 反思迭代/重规划 -> 图表与可溯源结构化报告`

本项目将作为求职作品集部署至 GitHub，**所有代码模块、类命名、工程特性与评测脚本必须与文档中的架构契约严格对齐**，确保可本地一键启动（含 Docker Compose）、可离线回归测试、可量化评测。

## 2. 锁定技术栈与依赖基线（严禁擅自替换）

| 层级 | 锁定方案 | 明确禁止 |
| :--- | :--- | :--- |
| 语言与运行时 | Python 3.11+（Conda 虚拟环境 / Docker `python:3.11-slim`） | 禁止使用仅 3.13+ 特性 |
| 后端框架 | FastAPI + Uvicorn + AsyncIO + `python-multipart` | 禁止 Flask / Django |
| Agent 编排 | 纯 Python 自研 `AgentEngine` + `ComplexityRouter` | **禁止引入 LangChain / LangGraph / CrewAI / AutoGen** |
| 大模型接入 | `openai` Python SDK（OpenAI 兼容协议，默认对接阿里百炼 Qwen-Max） | 禁止硬编码 API Key |
| 数据校验与配置 | Pydantic v2 (`pydantic>=2.7`) + `pydantic-settings` + `python-dotenv` | 禁止 Pydantic v1 语法 |
| 持久化与向量库 | SQLite + ChromaDB（长期记忆双写 SQLite 副本降级） | 禁止强依赖外部云数据库 |
| 数据分析与绘图 | Pandas + NumPy + Matplotlib + `chardet` + `decimal.Decimal` | 禁止无沙箱 `exec()` / `eval()` |
| 流式推送 | Server-Sent Events (SSE) | 禁止轮询替代流式轨迹 |
| 前端界面 | React 18 + TypeScript + Vite + TailwindCSS | **禁止使用 Streamlit / Gradio** |
| 容器与测试 | Docker Compose + pytest + pytest-asyncio + httpx | 禁止跳过单测交付 |

## 3. 核心命名契约（必须严格保持一致）

- `AgentEngine`：Agent 编排总引擎，统一管理 ReAct 与 Plan-and-Execute 执行循环。
- `ComplexityRouter`：可解释任务复杂度路由器，输出 `RouteDecision`（含路由模式、得分与命中规则）。
- `ExecutionPlan`：Plan-and-Execute 模式下的结构化子任务计划模型，支持失败或证据不足时触发 Replan。
- `ToolRegistry`：可插拔工具注册表（基类 `BaseTool` + `@tool_register` 装饰器），自动由 Pydantic 模型导出 JSON Schema。
- `ToolOutcome`：工具统一返回契约，校验或执行失败时携带结构化 `error_type` 与 `repair_hint` 回传模型自修正。
- `AnalysisReport`：最终报告强契约模型，将本地计算证据（表格、指标、图表路径、证据引用）与文字结论分离。
- `Repository`：数据持久化仓储层，将对话上下文、执行步数、Token 统计、运行日志统一绑定 `run_id` 写入 SQLite。

## 4. 目标仓库目录结构（由 Milestone 0 从零创建）

```text
data-analysis-agent/
├── CLAUDE.md
├── README.md
├── docker-compose.yml
├── .env.example
├── .gitignore
├── docs/
│   ├── 01_PRD.md
│   ├── 02_ARCHITECTURE_AND_CONTRACTS.md
│   ├── 03_EVAL_DATA_AND_BENCHMARK.md
│   └── 04_IMPLEMENTATION_PLAN.md
├── backend/
│   ├── Dockerfile
│   ├── pyproject.toml           # 必须配置 pytest pythonpath=["."] 与 asyncio_mode="auto"
│   ├── requirements.txt         # 精确兼容版本清单，方便本地 Conda 与 Docker 一致安装
│   ├── app/
│   │   ├── __init__.py
│   │   ├── main.py
│   │   ├── config.py
│   │   ├── api/                 # upload, chat_stream(SSE), hitl, tools, logs, health
│   │   ├── agent/               # engine.py, router.py, react.py, planner.py, prompts.py
│   │   ├── tools/               # registry.py, csv_profiler.py, sql_tool.py, pandas_tool.py, chart_tool.py, calculator_tool.py
│   │   ├── guardrails/          # sql_guard.py, python_sandbox.py, path_guard.py, hitl.py, circuit_breaker.py
│   │   ├── memory/              # working.py, short_term.py, long_term.py (Chroma + SQLite fallback)
│   │   ├── llm/                 # client.py (OpenAI-compatible + MockLLMClient)
│   │   ├── schemas/             # Pydantic v2 契约定义
│   │   └── storage/             # database.py, repository.py
│   └── tests/                   # unit/, guardrails/, integration/
├── frontend/
│   ├── Dockerfile
│   ├── nginx.conf
│   ├── package.json
│   ├── tsconfig.json
│   ├── vite.config.ts           # 开发期 proxy /api -> http://127.0.0.1:8000
│   └── src/
│       ├── api/                 # REST & SSE 客户端
│       ├── components/          # FileUpload, ChatPanel, TrajectoryTimeline, HitlModal, ReportViewer, UsageDashboard
│       ├── types/               # 与后端 Pydantic 对齐的 TS 接口
│       └── App.tsx
├── data/                        # 运行时数据目录（仅内置 sample CSV 或由脚本生成，uploads 进 .gitignore）
├── artifacts/                   # 运行时图表 PNG 输出目录（进 .gitignore）
├── scripts/
│   ├── generate_sample_data.py  # 固定种子生成 2,912 行仿真业务 CSV
│   └── run_smoke_2912.py        # 2,912 行批量实测脚本（24 组汇总表 + 3 张图表）
└── eval/
    ├── benchmark_24.json        # 24 条标准评测集
    ├── run_eval.py              # 六维量化评测与消融对比脚本
    └── results/                 # 评测输出 CSV / Markdown 报告
```

## 5. 跨平台（Windows 本地 + Linux Docker）与工程安全红线

1. **Windows 兼容铁律**：
   - **禁止使用 `signal.SIGALRM`** 实现超时控制（Windows 不支持 `SIGALRM`），统一使用 `asyncio.wait_for()` 配合 `ThreadPoolExecutor` 或子进程超时。
   - 所有路径拼接与白名单校验必须使用 `pathlib.Path`，禁止手写 `/` 或 `\` 拼接字符串。
   - 所有文本文件读写（JSON/CSV/Markdown/日志）必须显式指定 `encoding="utf-8"`。
   - Matplotlib 绘图必须配置跨平台中文字体回退列表 `["SimHei", "Microsoft YaHei", "Noto Sans CJK SC", "WenQuanYi Zen Hei", "DejaVu Sans"]` 并设置 `axes.unicode_minus = False`，防止 Windows 与 Docker 中图表中文变方块；`backend/Dockerfile` 需安装中文字体包（如 `fonts-noto-cjk` 或 `fonts-wqy-zenhei`）。
2. **防事件循环阻塞**：Pandas 计算、SQLite 读写、Matplotlib 绘图、ChromaDB 查询在 FastAPI 异步链路中必须通过 `ThreadPoolExecutor` / `asyncio.to_thread()` 卸载，不得阻塞主事件循环。
3. **工具负向约束与自愈**：每个工具 Schema 必须包含 `When-to-use`、`When-not-to-use` 与 `risk_level`；参数 Pydantic 校验失败必须封装为 `ToolOutcome(ok=False, error_type="validation_error", repair_hint=...)` 回传模型自修正。
4. **纵深安全护栏**：
   - SQL 工具仅放行 `SELECT` / `WITH` 只读查询，正则拦截高危关键词并叠加 SQLite URI 只读连接（`?mode=ro`）。
   - Python 统计工具经 AST 静态校验屏蔽危险库/内置函数，并在受限命名空间执行。
   - 文件读写严格限制在工作目录白名单内，防 `../` 路径穿越。
   - 高风险操作必须挂起并推送 `hitl_required` SSE 事件，等待人工审批接口确认后恢复。
5. **长期记忆容灾**：ChromaDB 写入同步双写 SQLite 副本；ChromaDB 异常时自动降级查询 SQLite 副本并标记 `chroma_degraded=True`。
6. **精确数值计算**：计算器工具必须使用 `decimal.Decimal`。
7. **离线可测试**：必须提供 `LLM_MODE=mock` 模式，确保新建项目在未配置 API Key 时即可 100% 跑通全量 `pytest`。

## 6. 文档导航与协作工作流

请严格按以下顺序阅读文档并从 Milestone 0 开始逐步开发：

1. `docs/01_PRD.md`：完整业务需求、简历能力映射与前后端交互验收标准。
2. `docs/02_ARCHITECTURE_AND_CONTRACTS.md`：系统架构、`.env.example` 模板、Pydantic 契约、SQLite 表结构、REST 与 SSE 协议。
3. `docs/03_EVAL_DATA_AND_BENCHMARK.md`：2,912 行仿真数据集、24 条评测集、消融实验与 `pytest` 测试矩阵。
4. `docs/04_IMPLEMENTATION_PLAN.md`：按 Milestone 0 到 Milestone 6 逐步从零搭建，每完成一个 Milestone 必须运行验收命令全绿后再进入下一步。

## 7. 常用本地验证命令（区分 PowerShell 与 Git Bash）

```powershell
# PowerShell（Windows 默认终端）
python scripts/generate_sample_data.py
cd backend; $env:LLM_MODE="mock"; python -m pytest -v
```

```bash
# Git Bash / Linux / macOS
python scripts/generate_sample_data.py
cd backend && LLM_MODE=mock python -m pytest -v

# 启动后端开发服务
cd backend && uvicorn app.main:app --reload --port 8000

# 前端构建校验
cd frontend && npm run build

# Docker Compose 一键启动
docker compose up --build
```
