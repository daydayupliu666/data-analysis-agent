# 04_IMPLEMENTATION_PLAN — 全新项目从零开发清单（Milestone 0 ~ 6）与 GitHub 交付指南

本文档面向**全新创建的空项目目录**（起始仅包含 `CLAUDE.md` 与 `docs/*.md`），将项目拆分为 **7 个原子化里程碑**。请按顺序逐个交给 Claude Code 执行，每完成一个里程碑先跑验收命令确认全绿，再 `git commit` 进入下一步。

## Milestone 0：全新仓库脚手架、依赖安装、SQLite Schema 与 2,912 行示例数据

### 目标产出
- 从零创建 `CLAUDE.md` 定义的完整目录骨架（含 `__init__.py`、`data/`、`artifacts/charts/`、`eval/results/`）。
- 创建 `.gitignore`（忽略 `.env`、`data/uploads/`、`data/*.db`、`artifacts/`、`chroma_data/`、`node_modules/`、`__pycache__/`、`.pytest_cache/`）。
- 按 `docs/02_ARCHITECTURE_AND_CONTRACTS.md` 创建 `.env.example` 与初始 `.env`（默认 `LLM_MODE=mock`）。
- 创建 `backend/requirements.txt` 与 `backend/pyproject.toml`（配置 `[tool.pytest.ini_options]`：`pythonpath = ["."]`、`asyncio_mode = "auto"`、`testpaths = ["tests"]`），并安装后端依赖。
- 实现 `backend/app/config.py`（启动时自动创建所需本地目录）、`backend/app/storage/database.py`（初始化 7 张 SQLite 表）与 `backend/app/schemas/` 全部 Pydantic v2 契约。
- 实现 `scripts/generate_sample_data.py`，生成精确 2,912 行的 `data/sample_ecommerce_sales_2912.csv`。

### 验收命令
```powershell
# PowerShell
pip install -r backend/requirements.txt
python -c "import fastapi, pydantic, pandas, matplotlib, chromadb, openai, pytest; print('DEPS OK')"
python scripts/generate_sample_data.py
python -c "import pandas as pd; df = pd.read_csv('data/sample_ecommerce_sales_2912.csv'); assert len(df) == 2912; print('CSV OK:', df.shape)"
```

### 给 Claude Code 的指令模板
> 当前是一个全新空项目目录，请先完整阅读 `CLAUDE.md` 与 `docs/` 下的 4 份文档，然后仅执行 `docs/04_IMPLEMENTATION_PLAN.md` 中的 **Milestone 0**：从零搭建目录结构、依赖清单、`.env.example`/`.env`、配置与 SQLite 初始化、Pydantic 契约及 2,912 行示例 CSV 生成器。完成后运行依赖与 CSV 验收命令确认全部通过。

---

## Milestone 1：可插拔 ToolRegistry 与 5 大核心工具

### 目标产出
- 实现 `backend/app/tools/registry.py`（`BaseTool`、`@tool_register`、`ToolRegistry`、自动 JSON Schema 生成、`ThreadPoolExecutor` 卸载、Pydantic 参数校验失败封装 `ToolOutcome` 自愈）。
- 实现 5 大工具：
  1. `csv_profiler.py`（编码自动检测、列类型与缺失值画像、SQLite 入库）
  2. `sql_query.py`（只读 SQLite 查询）
  3. `pandas_stats.py`（受限 Pandas 统计）
  4. `chart_generator.py`（Matplotlib `Agg` 线程安全绘图 + 中文字体回退，输出 PNG）
  5. `calculator_tool.py`（`decimal.Decimal` 精确运算）
- 每个工具补齐 `when_to_use`、`when_not_to_use` 与 `risk_level`。
- 编写 `backend/tests/unit/test_tools.py`。

### 验收命令
```powershell
cd backend; python -m pytest tests/unit/test_tools.py -v
```

### 给 Claude Code 的指令模板
> 继续执行 **Milestone 1**：实现 `ToolRegistry`（含 ThreadPool 卸载与 `ToolOutcome` 参数自愈）及 5 大核心工具（注意 Windows 兼容与 Matplotlib 中文字体回退），编写并跑通 `tests/unit/test_tools.py`。

---

## Milestone 2：纵深安全护栏、HITL 与容错熔断中间件

### 目标产出
- 实现 `backend/app/guardrails/sql_guard.py`（多层只读 SQL 拦截 + `mode=ro` URI 兼容 Windows 路径）。
- 实现 `backend/app/guardrails/python_sandbox.py`（AST 静态检查 + 受限命名空间 + 跨平台超时控制，禁止 `signal.SIGALRM`）。
- 实现 `backend/app/guardrails/path_guard.py`（`pathlib.Path.resolve()` 白名单校验防 `../` 穿越）。
- 实现 `backend/app/guardrails/hitl.py`（异步 `asyncio.Event` 挂起与审批恢复管理器）。
- 实现 `backend/app/guardrails/circuit_breaker.py`（指数退避最多 3 次重试 + 连续失败熔断器）。
- 将护栏与熔断中间件接入 `ToolRegistry.execute()`。
- 编写 `backend/tests/guardrails/test_security.py`。

### 验收命令
```powershell
cd backend; python -m pytest tests/guardrails/test_security.py -v
```

### 给 Claude Code 的指令模板
> 继续执行 **Milestone 2**：实现全部安全护栏、HITL 挂起恢复与重试熔断中间件并接入 `ToolRegistry`（严禁使用 `signal.SIGALRM`），编写并跑通 `tests/guardrails/test_security.py`。

---

## Milestone 3：三层记忆（含双写降级）与 Repository 持久化层

### 目标产出
- 实现 `backend/app/storage/repository.py`：统一将 `session_id`、`run_id`、对话消息、推理步骤、Token 统计、估算成本与最终报告持久化至 SQLite。
- 实现 `backend/app/memory/working.py`（工作记忆）。
- 实现 `backend/app/memory/short_term.py`（滑动窗口 + 超阈值自动摘要压缩）。
- 实现 `backend/app/memory/long_term.py`（ChromaDB 写入 + 双写 SQLite 副本 + ChromaDB 异常自动降级）。
- 编写 `backend/tests/unit/test_memory.py`（包含模拟 ChromaDB 异常的降级断言）。

### 验收命令
```powershell
cd backend; python -m pytest tests/unit/test_memory.py -v
```

### 给 Claude Code 的指令模板
> 继续执行 **Milestone 3**：实现 `Repository` 持久化层与三层记忆模块（确保 ChromaDB 双写 SQLite 副本与故障降级逻辑可测），编写并跑通 `tests/unit/test_memory.py`。

---

## Milestone 4：LLMClient、ComplexityRouter 与双模式 AgentEngine

### 目标产出
- 实现 `backend/app/llm/client.py`（`OpenAICompatibleLLMClient` 默认对接 Qwen-Max + `MockLLMClient` 离线确定性回放）。
- 实现 `backend/app/agent/router.py`（可解释 `ComplexityRouter`）。
- 实现 `backend/app/agent/react.py`（步数受限 ReAct 循环）。
- 实现 `backend/app/agent/planner.py`（Plan-and-Execute + 失败/证据不足触发 Replan）。
- 实现 `backend/app/agent/engine.py`（`AgentEngine` 统一编排、SSE 异步事件生成器、自动装配 `AnalysisReport` 实现本地证据与文字结论分离）。
- 编写 `backend/tests/unit/test_router.py` 及引擎核心单测。

### 验收命令
```powershell
cd backend; $env:LLM_MODE="mock"; python -m pytest tests/unit/ -v
```

### 给 Claude Code 的指令模板
> 继续执行 **Milestone 4**：实现 `LLMClient`（含 Mock 模式）、`ComplexityRouter`、ReAct、Plan-and-Execute（含 Replan）与 `AgentEngine`，确保最终输出通过 `AnalysisReport` 强契约校验，跑通全部 `tests/unit/` 测试。

---

## Milestone 5：FastAPI 异步接口与 React/TS 可视化工作台（从零初始化前端）

### 目标产出
- 后端 `backend/app/main.py` 与 `backend/app/api/` 实现全部接口与 CORS 配置，并编写 `backend/tests/integration/test_api_sse.py`。
- 从零初始化 `frontend/`（React 18 + TypeScript + Vite + TailwindCSS），在 `vite.config.ts` 配置 `/api` 代理至 `http://127.0.0.1:8000`：
  - CSV 拖拽上传 + “一键加载 2,912 行示例数据”按钮、数据画像卡片、工具列表抽屉
  - 多轮对话窗口 + 快捷提问按钮
  - SSE 实时推理时间轴（路由决策、执行计划、Thought/Action/Observation 折叠面板）
  - HITL 人工审批交互卡片（批准/拒绝）
  - 结构化 `AnalysisReport` 渲染（结论 + 证据引用标签 + 数据表格 + 图表 PNG 预览/下载）
  - Token 用量、成本、步数、ChromaDB 状态仪表盘与执行日志查看器

### 验收命令
```powershell
cd backend; $env:LLM_MODE="mock"; python -m pytest -v
cd ../frontend; npm install; npm run build
```

### 给 Claude Code 的指令模板
> 继续执行 **Milestone 5**：完成 FastAPI 全部接口与 SSE 集成测试，并从零初始化 `frontend/`（React 18 + TypeScript + Vite + TailwindCSS，配置 `/api` 代理）实现完整工作台界面，最后跑通后端全量 `pytest` 与前端 `npm run build`。

---

## Milestone 6：24 条评测与消融脚本、Docker Compose 与 GitHub 展示收尾

### 目标产出
- 编写 `eval/benchmark_24.json`（24 条完整评测用例）与 `eval/run_eval.py`（支持 `--llm-mode mock|openai` 与消融开关）。
- 编写 `scripts/run_smoke_2912.py`（针对 2,912 行 CSV 批量验证 24 组汇总表与 3 张图表 0 重试交付）。
- 编写 `backend/Dockerfile`（安装中文字体防图表乱码）、`frontend/Dockerfile` + `frontend/nginx.conf`（反向代理 `/api` 且关闭 SSE 缓冲 `proxy_buffering off;`）与根目录 `docker-compose.yml`。
- 撰写专业级 `README.md`（项目亮点、Mermaid 架构图、本地与 Docker 一键启动说明、评测复现命令、截图占位区）。

### 验收命令
```powershell
# 1. 全量回归测试
cd backend; $env:LLM_MODE="mock"; python -m pytest -v

# 2. 2,912 行批量实测脚本
cd ..; python scripts/run_smoke_2912.py

# 3. 24 条评测集 Mock 跑通验证
python eval/run_eval.py --llm-mode mock

# 4. Docker Compose 构建启动
docker compose up --build -d
```

### 给 Claude Code 的指令模板
> 继续执行 **Milestone 6**：补齐 `eval/benchmark_24.json`、`eval/run_eval.py`、`scripts/run_smoke_2912.py`、Docker Compose（注意 Nginx 关闭 SSE 缓冲、后端镜像安装中文字体）与专业版 `README.md`，逐条执行验收命令确保全绿。

---

## GitHub 简历展示上线检查清单

1. **绝不泄露密钥**：确认 `git status` 中不包含 `.env`、数据库文件与本地缓存；仓库仅提交 `.env.example`。
2. **补齐真实运行截图**：本地启动后截 3 张高清图放到 `docs/images/` 并嵌入 `README.md`（主界面与推理时间轴、结构化报告与图表、安全拦截或 HITL 审批卡片）。
3. **补齐真实评测结果**：在 `.env` 配置真实 Qwen-Max API Key 后运行 `python eval/run_eval.py --llm-mode openai`，将真实生成的消融对比结果写入 `README.md`。
4. **规范 Git 提交节奏**：每个 Milestone 单独提交一条规范 Commit（如 `feat(tools): implement ToolRegistry and 5 data analysis tools`），向面试官清晰呈现工程演进过程。
