# 02_ARCHITECTURE_AND_CONTRACTS — 系统架构、环境配置、强契约与接口协议规范

## 1. 总体系统架构

```mermaid
flowchart TB
    UI[React 18 + TypeScript 前端工作台] -->|REST Upload / Tools / Logs / HITL| API[FastAPI AsyncIO 后端]
    UI <-->|SSE 实时轨迹流| API

    API --> Engine[AgentEngine 编排引擎]
    Engine --> Router[ComplexityRouter 可解释路由]
    Router -->|简单统计| ReAct[步数受限 ReAct 执行器]
    Router -->|跨维对比/趋势分析| Planner[Plan-and-Execute + Replan 执行器]

    ReAct --> Guard[安全护栏与容错中间件\nSQL防注入 / AST沙箱 / 路径白名单 / HITL / 重试熔断]
    Planner --> Guard
    Guard --> Registry[ToolRegistry 可插拔工具注册表]

    Registry -->|Coroutine| Calc[Decimal 精确计算器]
    Registry -->|ThreadPool 卸载| Blocking[CSV画像 / 只读SQL / 受限Pandas / Matplotlib绘图]

    Engine --> Mem[三层记忆管理器\nWorking / Short-term摘要压缩 / Long-term]
    Mem --> Chroma[(ChromaDB 向量库)]
    Mem -.->|双写与故障降级| SQLite[(SQLite 业务与证据库)]

    Engine --> LLM[LLMClient\nOpenAI兼容协议 Qwen-Max / MockLLM]
    Engine --> Repo[Repository 仓储层\n绑定 run_id 轨迹/Token/日志]
    Repo --> SQLite
```

## 2. 全新环境配置模板（`.env.example` 与依赖基线）

在 Milestone 0 从零创建仓库时，请直接按以下模板生成 `.env.example`（并复制一份为本地 `.env`，开发初期默认 `LLM_MODE=mock`，联调真实模型时切换为 `openai`）：

```env
# LLM 接入模式：mock（离线单测/开发）或 openai（真实 Qwen-Max / OpenAI 兼容接口）
LLM_MODE=mock
LLM_API_KEY=your_dashscope_api_key_here
LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
LLM_MODEL=qwen-max
LLM_TEMPERATURE=0.1

# 数据与存储路径（相对项目根目录，代码启动时自动 mkdir）
DATA_DIR=./data
UPLOAD_DIR=./data/uploads
ARTIFACTS_DIR=./artifacts/charts
SQLITE_DB_PATH=./data/agent_platform.db
CHROMA_PERSIST_DIR=./chroma_data
CHROMA_ENABLED=true

# Agent 与记忆参数
REACT_MAX_STEPS=4
PLAN_MAX_STEPS=8
SHORT_TERM_WINDOW=6
COMPRESSION_TOKEN_THRESHOLD=3000
TOOL_TIMEOUT_SEC=15
HITL_TIMEOUT_SEC=180

# 后端服务与跨域配置
BACKEND_HOST=0.0.0.0
BACKEND_PORT=8000
CORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000
```

### 后端核心依赖建议 (`backend/requirements.txt`)
- `fastapi>=0.115.0,<1.0.0`
- `uvicorn[standard]>=0.30.0`
- `python-multipart>=0.0.9`
- `pydantic>=2.7.0,<3.0.0`
- `pydantic-settings>=2.3.0`
- `python-dotenv>=1.0.1`
- `openai>=1.40.0`
- `pandas>=2.2.0`
- `numpy>=1.26.0,<2.1.0`
- `matplotlib>=3.8.0`
- `chardet>=5.2.0`
- `chromadb>=0.5.0`
- `httpx>=0.27.0`
- `pytest>=8.2.0`
- `pytest-asyncio>=0.23.0`

## 3. 异步并发与 ThreadPool 卸载策略

FastAPI 运行在单线程 AsyncIO 事件循环上。为防止 Pandas 计算、SQLite 大查询、Matplotlib 渲染及 ChromaDB 向量检索阻塞 SSE 推送与并发请求：

1. 在 `backend/app/tools/registry.py` 中维护全局受控线程池：`ThreadPoolExecutor(max_workers=4, thread_name_prefix="agent_tool_")`。
2. 每个注册工具通过元数据 `is_blocking: bool` 声明阻塞特性：
   - `is_blocking=False`（如 `decimal_calculator`）：直接 `await tool.arun(params)` 在事件循环中执行。
   - `is_blocking=True`（如 `csv_profiler`, `sql_query`, `pandas_stats`, `chart_generator`）：通过 `loop.run_in_executor(executor, ...)` 卸载到线程池，并套用 `asyncio.wait_for(..., timeout=tool.timeout_sec)` 实现跨平台超时控制（Windows 与 Linux 均有效）。
3. Matplotlib 后端强制设置为非交互式 `Agg`（`matplotlib.use("Agg")`），且绘图过程加独立 `threading.Lock()`，避免多线程下 pyplot 全局状态污染。

## 4. 核心 Pydantic v2 数据契约

所有核心模型统一定义在 `backend/app/schemas/`，前后端 TypeScript 类型严格镜像以下字段。

### 4.1 路由与规划契约 (`schemas/agent.py`)

```python
from typing import Any, Literal
from pydantic import BaseModel, Field

class RouteDecision(BaseModel):
    mode: Literal["react", "plan_and_execute"]
    complexity_score: float = Field(ge=0.0, le=1.0)
    matched_rules: list[str] = Field(default_factory=list)
    reason: str
    max_steps: int = Field(ge=1, le=12)

class PlanStep(BaseModel):
    step_id: int
    title: str
    goal: str
    suggested_tool: str | None = None
    status: Literal["pending", "running", "completed", "failed", "skipped"] = "pending"
    result_summary: str | None = None

class ExecutionPlan(BaseModel):
    plan_version: int = 1
    objective: str
    steps: list[PlanStep]
    replan_reason: str | None = None
```

### 4.2 工具注册与参数自愈契约 (`schemas/tool.py`)

```python
from typing import Any, Literal
from pydantic import BaseModel, Field

class ToolMetadata(BaseModel):
    name: str
    version: str = "1.0.0"
    description: str
    when_to_use: str
    when_not_to_use: str
    risk_level: Literal["low", "medium", "high"] = "low"
    is_blocking: bool = True
    timeout_sec: float = 15.0
    json_schema: dict[str, Any]

class ToolOutcome(BaseModel):
    ok: bool
    tool_name: str
    evidence_id: str | None = None
    data: Any = None
    summary: str = ""
    error_type: Literal[
        "validation_error",
        "security_blocked",
        "timeout",
        "execution_error",
        "circuit_open",
        "hitl_rejected",
    ] | None = None
    error_message: str | None = None
    repair_hint: str | None = None
    duration_ms: int = 0
    artifact_paths: list[str] = Field(default_factory=list)
```

**参数自愈机制**：当 LLM 传入的参数未通过对应工具的 Pydantic Input Model 校验时，`ToolRegistry.execute()` 捕获 `ValidationError`，不抛 500，而是构造 `ToolOutcome(ok=False, error_type="validation_error", error_message=..., repair_hint="请按字段要求修正参数后重试")` 回传至 Agent Observation，引导模型下一轮自动修正。

### 4.3 可溯源分析报告契约 (`schemas/report.py`)

```python
from typing import Any
from pydantic import BaseModel, Field

class TableEvidence(BaseModel):
    evidence_id: str
    title: str
    columns: list[str]
    rows: list[list[Any]]
    row_count: int
    source_tool: str

class ChartEvidence(BaseModel):
    evidence_id: str
    title: str
    chart_type: str
    image_url: str
    description: str

class FindingItem(BaseModel):
    claim: str
    evidence_ids: list[str] = Field(default_factory=list)

class AnalysisReport(BaseModel):
    run_id: str
    summary: str
    findings: list[FindingItem] = Field(default_factory=list)
    tables: list[TableEvidence] = Field(default_factory=list)
    charts: list[ChartEvidence] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
```

**证据与结论分离**：`tables` 与 `charts` 由后端直接从本次 `run_id` 的本地工具 `ToolOutcome` 收集装配，绝不由 LLM 文本复述生成；LLM 仅负责撰写 `summary`、`findings`（引用已存在的 `evidence_id`）和 `limitations`。

## 5. `ComplexityRouter` 可解释路由规则

路由器采用“确定性规则打分 + 可解释原因”设计（不额外消耗昂贵 LLM 推理，响应 < 5ms）：

- **复杂度特征加分项**：
  - 包含多维/趋势/对比词（如“趋势”、“环比”、“同比”、“异常波动”、“相关性”、“交叉”、“分层”、“拆解”、“报告”）：`+0.35`
  - 同时要求图表与统计分析（如“画图”、“柱状图”、“折线图”、“饼图”、“可视化”）：`+0.25`
  - 含多步骤连接词或复合指令（如“先...再...”、“并且”、“同时找出”）：`+0.25`
  - 涉及跨月/多时间窗口对比（如“近两个月”、“各季度”、“每月”）：`+0.20`
  - 问题长度 > 35 字且包含多个实体条件：`+0.15`
- **路由阈值**：
  - `complexity_score < 0.45` -> `mode="react"`，`max_steps=4`
  - `complexity_score >= 0.45` -> `mode="plan_and_execute"`，`max_steps=8`
- 支持通过请求参数 `force_mode: "auto" | "react" | "plan_and_execute"` 覆盖，用于消融实验对照。

## 6. 三层记忆与双写降级设计

1. **WorkingMemory（内存态，绑定 `run_id`）**：保存 `ExecutionPlan`、已调用工具、已生成 `evidence_map`、当前步数与累计 Token。
2. **ShortTermMemory（SQLite 持久化 + 内存缓存，绑定 `session_id`）**：
   - 默认滑动窗口 `WINDOW_SIZE = 6` 轮。
   - 每次追加消息后估算上下文 Token；当历史 Token 超过 `COMPRESSION_TOKEN_THRESHOLD = 3000` 时，异步调用 LLM 将窗口之前的旧消息压缩为 `session_summary`（<= 400 字），替换原文并记录 `tokens_saved`。
3. **LongTermMemory（ChromaDB + SQLite 双写副本）**：
   - 写入：`save_memory(session_id, content, memory_type)` 先写 SQLite `long_term_memories` 表，再尝试写入 ChromaDB 集合（带超时保护）。
   - 检索：`retrieve_memories(query, top_k=3)` 优先查询 ChromaDB；若 ChromaDB 不可达、初始化失败或抛异常，自动捕获并降级为 SQLite 关键词打分 + 时间倒序检索，同时在健康状态与 `run_id` 日志中标记 `chroma_degraded=True`。

## 7. 纵深安全护栏与容错中间件

### 7.1 多层只读 SQL 防注入 (`guardrails/sql_guard.py`)
1. 去除 SQL 注释（`-- ...` 与 `/* ... */`）后，校验语句仅包含单条语句（禁止分号拼接多语句）。
2. 首关键词必须为 `SELECT` 或 `WITH`。
3. 正则黑名单拦截：`DROP|DELETE|UPDATE|INSERT|ALTER|CREATE|REPLACE|TRUNCATE|ATTACH|DETACH|PRAGMA|VACUUM|LOAD_EXTENSION`。
4. 连接层使用 `sqlite3.connect(f"file:{Path(db_path).resolve().as_posix()}?mode=ro", uri=True)` 物理只读打开（使用 `.as_posix()` 保证 Windows 路径在 SQLite URI 中合法）。

### 7.2 受限 Python 沙箱 (`guardrails/python_sandbox.py`)
1. AST 遍历拦截所有 `Import` / `ImportFrom`（除非白名单 `math`, `statistics`, `datetime`, `decimal`, `pandas`, `numpy`），明确禁止 `os`, `sys`, `subprocess`, `shutil`, `socket`, `pathlib`, `urllib`, `requests`, `ctypes`, `pickle`。
2. AST 拦截危险属性访问（`__subclasses__`, `__globals__`, `__builtins__`, `__class__`, `__import__`）及危险函数调用（`eval`, `exec`, `compile`, `open`, `input`, `getattr`, `setattr`, `delattr`）。
3. 执行环境仅提供精简 `__builtins__` 白名单与只读副本 `df = original_df.copy()`，经线程池执行并用 `asyncio.wait_for(..., timeout=10)` 控制超时。

### 7.3 路径白名单 (`guardrails/path_guard.py`)
- 所有文件路径必须经 `Path(p).resolve()` 规范化后，校验 `is_relative_to(allowed_root.resolve())`，拦截任何 `../` 或跨盘符越权访问。

### 7.4 HITL 人工审批机制 (`guardrails/hitl.py`)
- 内存注册表维护 `dict[approval_id, asyncio.Event]` 及持久化 SQLite `hitl_approvals` 记录。
- 命中高风险工具/策略时：写入 `pending` 记录 -> SSE 推送 `hitl_required` 事件 -> `await asyncio.wait_for(event.wait(), timeout=180)`。
- 前端调用 `POST /api/hitl/{approval_id}/respond` 提交 `{"approved": true/false, "comment": "..."}` -> 唤醒协程继续执行或返回 `ToolOutcome(ok=False, error_type="hitl_rejected")`。

### 7.5 超时重试、降级与熔断 (`guardrails/circuit_breaker.py`)
- 瞬态失败/超时采用指数退避重试（0.5s -> 1.0s -> 2.0s，最多 3 次；安全拦截与参数校验错误不盲目重试）。
- 工具级熔断器：同一 `run_id` 内某工具连续失败 3 次即打开熔断（返回 `circuit_open`），并在 `repair_hint` 中建议切换备用工具（如 `sql_query` 连续失败建议改用 `pandas_stats`）。

## 8. REST API 与 SSE 协议契约

| 方法与路径 | 说明 | 核心请求/响应字段 |
| :--- | :--- | :--- |
| `POST /api/upload` | 上传 CSV 并自动画像、入库 SQLite | Multipart `file` -> 返回 `dataset_id`, `table_name`, `profile` |
| `POST /api/datasets/load-sample` | 一键加载内置 2,912 行示例数据集 | 无必填参数 -> 返回与 `/api/upload` 相同结构 |
| `POST /api/chat/stream` | 发起对话分析（SSE 流式推送） | Body: `{session_id, dataset_id, message, force_mode?}` -> `text/event-stream` |
| `POST /api/hitl/{approval_id}/respond` | 提交人工审批结果 | Body: `{approved: bool, comment?: str}` -> `{status: "recorded"}` |
| `GET /api/tools` | 获取已注册工具清单与 Schema | 返回 `list[ToolMetadata]` |
| `GET /api/logs/{session_id}` | 查询会话下所有 `run_id` 及步骤日志、Token 统计 | 返回 `{session_id, total_tokens, total_cost_cny, runs: [...]}` |
| `GET /api/runs/{run_id}` | 查询单次运行的完整轨迹与报告 | 返回 `RunDetail` |
| `GET /api/artifacts/{filename}` | 获取生成的图表 PNG 文件（受路径白名单保护） | `image/png` |
| `GET /api/health` | 健康检查与组件状态 | 返回 `{status, sqlite_ok, chroma_ok, chroma_degraded, llm_mode}` |

### SSE 事件类型约定 (`POST /api/chat/stream`)

```text
event: <event_type>
data: {"run_id": "...", "timestamp": "...", "payload": { ... }}
```

标准 `<event_type>`：`run_started`、`route_decision`、`plan_created`、`plan_replanned`、`thought`、`tool_call`、`tool_outcome`、`hitl_required`、`hitl_resolved`、`token_usage`、`report_final`、`error`、`done`。

## 9. SQLite 核心表结构 (`storage/database.py`)

`Repository` 层统一管理以下 7 张核心表（首次启动自动 `CREATE TABLE IF NOT EXISTS`）：

1. `datasets`：`dataset_id (PK)`, `filename`, `table_name`, `file_path`, `row_count`, `col_count`, `profile_json`, `created_at`
2. `sessions`：`session_id (PK)`, `dataset_id`, `title`, `summary_text`, `created_at`, `updated_at`
3. `messages`：`id (PK)`, `session_id`, `run_id`, `role`, `content`, `token_estimate`, `is_compressed`, `created_at`
4. `runs`：`run_id (PK)`, `session_id`, `dataset_id`, `user_query`, `route_mode`, `route_reason`, `status`, `step_count`, `prompt_tokens`, `completion_tokens`, `total_tokens`, `estimated_cost_cny`, `duration_ms`, `chroma_degraded`, `report_json`, `created_at`
5. `run_steps`：`id (PK)`, `run_id`, `step_index`, `step_type`, `tool_name`, `input_json`, `output_json`, `ok`, `duration_ms`, `created_at`
6. `long_term_memories`：`memory_id (PK)`, `session_id`, `memory_type`, `content`, `keywords`, `chroma_synced`, `created_at`
7. `hitl_approvals`：`approval_id (PK)`, `run_id`, `tool_name`, `arguments_json`, `reason`, `status`, `comment`, `created_at`, `resolved_at`
