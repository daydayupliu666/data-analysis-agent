# ARCHITECTURE.md — 智能数据分析助手 开发架构参考

本文档为项目的技术架构、模块命名约定、安全设计与跨平台工程规范的总参考，供团队协作与代码审查时对齐。

## 1. 项目定位

面向 CSV 数据的 **AI Agent 智能任务编排平台**，实现端到端闭环分析并支持多轮对话追问：

`CSV 上传与数据画像 -> 意图理解与复杂度路由 -> 任务拆解 -> 多工具计算 -> 反思迭代/重规划 -> 图表与可溯源结构化报告`

## 2. 技术栈

| 层级 | 方案 | 选型理由 |
| :--- | :--- | :--- |
| 语言与运行时 | Python 3.11+（Conda / Docker `python:3.11-slim`） | 异步生态成熟，依赖兼容性好 |
| 后端框架 | FastAPI + Uvicorn + AsyncIO + `python-multipart` | 原生异步、自动 OpenAPI 文档、SSE 支持 |
| Agent 编排 | 纯 Python 自研 `AgentEngine` + `ComplexityRouter` | 完全可控的推理链路，无第三方框架黑盒 |
| 大模型接入 | `openai` Python SDK（OpenAI 兼容协议，默认对接阿里百炼 Qwen-Max） | 协议标准化，可替换任意兼容服务 |
| 数据校验与配置 | Pydantic v2 (`pydantic>=2.7`) + `pydantic-settings` + `python-dotenv` | 类型安全、自动环境变量注入 |
| 持久化与向量库 | SQLite + ChromaDB（长期记忆双写 SQLite 副本降级） | 零外部依赖，离线可运行 |
| 数据分析与绘图 | Pandas + NumPy + Matplotlib + `chardet` + `decimal.Decimal` | 业界标准数据分析栈 |
| 流式推送 | Server-Sent Events (SSE) | 单向实时推送，浏览器原生支持 |
| 前端界面 | React 18 + TypeScript + Vite + TailwindCSS | 组件化、类型安全、构建高效 |
| 容器与测试 | Docker Compose + pytest + pytest-asyncio + httpx | 一键部署，全链路回归 |

## 3. 核心模块与命名约定

- **`AgentEngine`**：Agent 编排总引擎，统一管理 ReAct 与 Plan-and-Execute 双模式执行循环，通过 SSE 异步生成器向外推送推理事件流。
- **`ComplexityRouter`**：可解释任务复杂度路由器，基于关键词规则、数据规模与维度特征打分，输出 `RouteDecision`（路由模式、复杂度得分、命中规则列表）。
- **`ExecutionPlan`**：Plan-and-Execute 模式下的结构化子任务计划模型，包含子任务依赖关系；执行过程中任一子任务失败或证据不足时触发 Replan 重新规划。
- **`ToolRegistry`**：可插拔工具注册表，基类 `BaseTool` + `@tool_register` 装饰器，自动由 Pydantic 模型导出 JSON Schema 供 LLM 函数调用。
- **`ToolOutcome`**：工具统一返回契约，校验或执行失败时携带结构化 `error_type` 与 `repair_hint` 回传模型，驱动自动修正。
- **`AnalysisReport`**：最终报告强契约模型，将本地计算证据（表格、指标、图表路径、`evidence_id` 引用）与文字结论分离，确保可溯源、防幻觉。
- **`Repository`**：数据持久化仓储层，将对话上下文、执行步数、Token 统计、运行日志统一绑定 `run_id` 写入 SQLite（7 张表）。

## 4. 目录结构

```text
data-analysis-agent/
├── ARCHITECTURE.md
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
│   ├── pyproject.toml
│   ├── requirements.txt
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
├── data/                        # 运行时数据目录（示例 CSV 入库，uploads 不进库）
├── artifacts/                   # 运行时图表 PNG 输出目录（不进库）
├── scripts/
│   ├── generate_sample_data.py  # 固定种子生成 2,912 行仿真业务 CSV
│   └── run_smoke_2912.py        # 2,912 行批量实测脚本（24 组汇总表 + 3 张图表）
└── eval/
    ├── benchmark_24.json        # 24 条标准评测集
    ├── run_eval.py              # 六维量化评测与消融对比脚本
    └── results/                 # 评测输出 CSV / Markdown 报告
```

## 5. 跨平台兼容规范（Windows + Linux Docker）

1. **超时控制**：统一使用 `asyncio.wait_for()` 配合 `ThreadPoolExecutor` 或子进程超时，不使用 `signal.SIGALRM`（Windows 不支持）。
2. **路径处理**：所有路径拼接与白名单校验使用 `pathlib.Path`，不手写 `/` 或 `\` 拼接字符串。
3. **文本编码**：所有文本文件读写（JSON/CSV/Markdown/日志）显式指定 `encoding="utf-8"`。
4. **Matplotlib 中文字体**：配置跨平台回退列表 `["SimHei", "Microsoft YaHei", "Noto Sans CJK SC", "WenQuanYi Zen Hei", "DejaVu Sans"]`，设置 `axes.unicode_minus = False`；`backend/Dockerfile` 安装 `fonts-noto-cjk`、`fonts-wqy-zenhei` 字体包。

## 6. 事件循环保护

Pandas 计算、SQLite 读写、Matplotlib 绘图、ChromaDB 查询等同步阻塞操作在 FastAPI 异步链路中通过 `ThreadPoolExecutor` / `asyncio.to_thread()` 卸载，不阻塞主事件循环。

## 7. 工具约束与自愈设计

每个工具 Schema 包含 `When-to-use`、`When-not-to-use` 与 `risk_level` 字段，帮助 LLM 正确选择工具；参数 Pydantic 校验失败时封装为 `ToolOutcome(ok=False, error_type="validation_error", repair_hint=...)` 回传模型，驱动自动修正重试。

## 8. 纵深安全护栏

- **SQL 只读**：仅放行 `SELECT` / `WITH` 只读查询，正则拦截高危关键词（`DROP`、`INSERT`、`UPDATE`、`DELETE`、`ALTER`、`ATTACH` 等），叠加 SQLite URI 只读连接（`?mode=ro`）。
- **Python 统计沙箱**：执行前经 AST 静态校验屏蔽危险库与内置函数（`os`、`sys`、`subprocess`、`eval`、`exec`、`__import__` 等），在受限命名空间执行；仅预置只读副本 `df` 与 `pd`、`np`，要求结果赋值给 `result`。
- **路径白名单**：文件读写经 `pathlib.Path.resolve()` 白名单校验，防 `../` 路径穿越；产物访问仅限 `artifacts` 目录。
- **HITL 人工审批**：高风险操作（如 `data_export`）挂起执行并推送 `hitl_required` SSE 事件，等待前端审批接口确认后恢复。
- **容错熔断**：瞬态失败指数退避重试（最多 3 次），安全拦截与参数校验错误不重试；同 `run_id` 同工具连续失败触发熔断器并给出替代工具建议。

## 9. 长期记忆容灾

ChromaDB 写入同步双写 SQLite 副本；ChromaDB 异常时自动降级查询 SQLite 副本并标记 `chroma_degraded=True`，确保长期记忆不可用时系统仍正常运行。

## 10. 精确数值计算

计算器工具使用 `decimal.Decimal` 确保高精度数值运算。

## 11. 离线可测试

提供 `LLM_MODE=mock` 模式（内置 `MockLLMClient` 确定性桩模型），确保在未配置 API Key 时即可跑通全量 pytest（166 条），实现离线功能回归。

## 12. 常用开发命令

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