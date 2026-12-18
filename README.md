# 智能数据分析助手（AI Agent 智能任务编排平台）

面向 CSV 数据的端到端 **AI Agent 数据分析平台**：上传数据 → 自动画像 → 意图理解与复杂度路由 → 任务拆解 → 多工具计算 → 反思迭代 / 重规划 → 图表与可溯源结构化报告，支持 SSE 实时轨迹推送、人工审批（HITL）、多轮追问与三层记忆。

> 纯 Python 自研 `AgentEngine` + `ComplexityRouter`（不依赖 LangChain / LangGraph / CrewAI / AutoGen），后端 FastAPI + AsyncIO，前端 React 18 + TypeScript + Vite + TailwindCSS，Docker Compose 一键启动，**`LLM_MODE=mock` 下 166 条测试 100% 离线通过**。
>
> 仓库地址：<https://github.com/daydayupliu666/data-analysis-agent>

![Python](https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-18-61DAFB?logo=react&logoColor=white)
![TypeScript](https://img.shields.io/badge/TypeScript-5.6-3178C6?logo=typescript&logoColor=white)
![Docker](https://img.shields.io/badge/Docker%20Compose-ready-2496ED?logo=docker&logoColor=white)
![Tests](https://img.shields.io/badge/pytest-166%20passed-brightgreen)

---

## 1. 项目亮点

| 亮点 | 说明 |
| :--- | :--- |
| **双模式 Agent 编排** | `ComplexityRouter` 输出可解释 `RouteDecision`（路由模式 + 复杂度得分 + 命中规则）：简单统计走轻量 **ReAct**（≤4 步），多维分析 / 趋势对比走 **Plan-and-Execute**（`ExecutionPlan` 子任务图，失败或证据不足自动触发 `plan_replanned` 重规划，≤8 步）。 |
| **可插拔工具注册表** | `ToolRegistry` + `BaseTool` + `@tool_register`，由 Pydantic 模型自动导出 JSON Schema；每个工具带 `When-to-use` / `When-not-to-use` / `risk_level` 负向约束；`ToolOutcome` 失败时回传结构化 `error_type` 与 `repair_hint` 驱动模型自修正。 |
| **纵深安全护栏** | 只读 SQL（仅放行 `SELECT`/`WITH` + 高危关键词拦截 + SQLite `?mode=ro` URI）；AST 静态校验 + 受限命名空间执行统计代码（无裸 `exec/eval`）；路径白名单防 `../` 穿越；指数退避重试 + 熔断器；高风险工具挂起推送 `hitl_required` 等待人工审批。 |
| **零幻觉可溯源报告** | `AnalysisReport` 强契约模型将**本地计算证据**（表格、指标、图表路径、`evidence_id` 引用）与**文字结论**分离；评测脚本会对结论中的数字做 Ground-Truth 核验与证据引用完整性校验。 |
| **三层记忆 + 容灾** | Working Memory、Short-term（滑动窗口 + 超阈值自动摘要压缩，推送 `context_compressed` 事件）、Long-term（ChromaDB 向量检索；写入同步双写 SQLite 副本，Chroma 异常自动降级 SQLite 并标记 `chroma_degraded=true`）。 |
| **全链路可观测** | 每次运行绑定 `run_id` 记录路由、步骤、工具调用、Token、成本（元）与耗时到 SQLite `Repository`（7 张表），前端实时渲染推理时间轴、报告、图表与用量面板。 |
| **工程化与跨平台** | Windows 本地 + Linux Docker 双兼容（无 `signal.SIGALRM`、全程 `pathlib.Path`、显式 UTF-8、Matplotlib 中文字体回退、后端镜像内置 Noto CJK / 文泉驿字体）；ChromaDB 不可用也不阻塞启动。 |
| **量化评测闭环** | 24 条标准评测集（简单统计 / 多维分析 / 趋势对比 / 安全边界 / 脏数据边界）+ 六维指标 + 6 组消融（双模式 vs 固定 ReAct、完整 vs 精简工具描述、开启 vs 关闭短期记忆压缩），一键复现 CSV / Markdown 报告。 |

---

## 2. 系统架构

```mermaid
flowchart LR
    subgraph Client["前端 React 18 + TS + Vite + TailwindCSS"]
        UI["工作台<br/>FileUpload / ChatPanel / TrajectoryTimeline<br/>HitlModal / ReportViewer / UsageDashboard"]
    end

    subgraph Edge["Nginx (Docker)"]
        NG["静态托管 + /api 反向代理<br/>proxy_buffering off (SSE)"]
    end

    subgraph API["FastAPI + AsyncIO"]
        UP["/api/upload · /api/datasets/load-sample"]
        CS["/api/chat/stream (SSE)"]
        HITL_API["/api/hitl/{id}/respond"]
        MISC["/api/tools · /api/logs · /api/runs · /api/artifacts · /api/health"]
    end

    subgraph Agent["自研 AgentEngine"]
        R["ComplexityRouter<br/>RouteDecision(模式/得分/命中规则)"]
        RE["ReActExecutor"]
        PE["PlanAndExecuteExecutor<br/>ExecutionPlan + Replan"]
        RP["ReportBuilder<br/>AnalysisReport 强契约"]
    end

    subgraph Tools["ToolRegistry (Pydantic Schema)"]
        T1["csv_profiler"]
        T2["sql_query (只读)"]
        T3["pandas_stats (AST 沙箱)"]
        T4["chart_generator (Matplotlib)"]
        T5["decimal_calculator (Decimal)"]
        T6["data_export (HITL 高风险)"]
    end

    subgraph Guard["护栏层"]
        G1["sql_guard / python_sandbox / path_guard"]
        G2["RetryPolicy + CircuitBreaker"]
        G3["HitlManager"]
    end

    subgraph Mem["三层记忆"]
        WM["WorkingMemory"]
        STM["ShortTermMemory<br/>窗口 + 摘要压缩"]
        LTM["LongTermMemory"]
    end

    subgraph Storage["存储"]
        SQL[(SQLite<br/>Repository 7 表)]
        CH[(ChromaDB<br/>+ SQLite 副本降级)]
    end

    LLM["LLMClient<br/>OpenAI 兼容 Qwen-Max / MockLLM"]

    UI -->|fetch + ReadableStream| NG
    NG --> CS
    NG --> UP
    NG --> HITL_API
    NG --> MISC
    UP --> T1
    CS --> Agent
    R --> RE
    R --> PE
    RE --> Tools
    PE --> Tools
    Tools --> Guard
    Agent --> Mem
    Agent --> RP
    Agent --> LLM
    Agent --> SQL
    Mem --> SQL
    LTM --> CH
    LTM -. 降级查询 .-> SQL
    Agent -->|SSE 事件流| CS
```

### SSE 事件流

`POST /api/chat/stream` 实时推送：`run_started` → `route_decision` → (`plan_created` / `plan_replanned`) → `thought` → `tool_call` → `tool_outcome` → (可选 `hitl_required` / `hitl_resolved`) → (可选 `context_compressed` / `token_usage`) → `report_final` → `done`；异常时推送 `error`。

---

## 3. 功能清单

- **数据接入与画像**：拖拽上传 CSV（编码自动检测、缺失值/类型/唯一值画像）或一键加载内置 2,912 行仿真电商数据集。
- **智能路由**：基于关键词规则 + 数据规模/维度特征给出可解释复杂度得分与路由模式，前端时间轴展示路由依据。
- **双执行引擎**：ReAct 轻量循环（简单统计）与 Plan-and-Execute（多维分析、趋势对比、图表、异常定位），支持步骤级反思重规划。
- **6 大工具**：CSV 画像、只读 SQL、受限 Pandas 统计、图表生成（柱状/分组柱/折线/饼图，输出可访问 PNG）、Decimal 精确计算器、数据导出（需人工审批）。
- **人工在环（HITL）**：高风险工具（如 `data_export`）挂起并推送 `hitl_required`，前端弹窗审批后继续执行，审批记录落库。
- **多轮对话与记忆**：会话滑动窗口、超阈值自动摘要压缩（可观测节省 Token）、长期记忆语义召回、ChromaDB 故障降级。
- **成本与用量**：按 Qwen-Max 计价估算每次运行成本（元），`UsageDashboard` 汇总会话用量。
- **结构化报告**：摘要、关键发现（每条带 `evidence_ids`）、数据表格、图表、局限说明与后续建议。

---

## 4. 技术栈

| 层级 | 方案 |
| :--- | :--- |
| 语言与运行时 | Python 3.11+、Node 20+ |
| 后端 | FastAPI、Uvicorn、AsyncIO、python-multipart、Pydantic v2、pydantic-settings |
| Agent | 纯 Python 自研 `AgentEngine` + `ComplexityRouter`（ReAct + Plan-and-Execute） |
| 大模型 | `openai` SDK（OpenAI 兼容协议，默认阿里百炼 `qwen-max`）；内置 `LLM_MODE=mock` 离线确定性桩模型 |
| 数据与绘图 | Pandas、NumPy、Matplotlib、chardet、`decimal.Decimal` |
| 持久化 | SQLite（业务 / 轨迹 / 证据 / Token）、ChromaDB（向量长期记忆，SQLite 双写降级） |
| 推送 | Server-Sent Events（SSE） |
| 前端 | React 18、TypeScript、Vite、TailwindCSS |
| 部署与测试 | Docker Compose、Nginx（SSE 无缓冲反代）、pytest、pytest-asyncio、httpx |

---

## 5. 目录结构

```text
data-analysis-agent/
├── ARCHITECTURE.md / README.md / docker-compose.yml / .env.example / .dockerignore
├── docs/                         # PRD、架构契约、评测设计、实施计划
│   └── images/                   # README 截图目录（见 §10 截图占位）
├── backend/
│   ├── Dockerfile                # python:3.11-slim + fonts-noto-cjk / fonts-wqy-zenhei
│   ├── pyproject.toml / requirements.txt
│   ├── app/
│   │   ├── main.py / config.py
│   │   ├── api/                  # upload, chat_stream(SSE), hitl, tools, logs, health, artifacts
│   │   ├── agent/                # engine, router, react, planner, prompts, context
│   │   ├── tools/                # registry, csv_profiler, sql_tool, pandas_tool, chart_tool, calculator_tool, export_tool
│   │   ├── guardrails/           # sql_guard, python_sandbox, path_guard, hitl, circuit_breaker
│   │   ├── memory/               # working, short_term, long_term (Chroma + SQLite fallback)
│   │   ├── llm/                  # client (OpenAI-compatible), mock_llm, base
│   │   ├── schemas/              # Pydantic v2 契约
│   │   └── storage/              # database, repository
│   └── tests/
│       ├── unit/                 # router / engine / memory / tools（88 条）
│       ├── guardrails/           # 安全护栏（58 条）
│       └── integration/          # REST + SSE 集成（20 条）
├── frontend/
│   ├── Dockerfile / nginx.conf   # 多阶段构建 → Nginx，/api 反代 + proxy_buffering off
│   └── src/                      # api, components, types, App.tsx
├── scripts/
│   ├── generate_sample_data.py   # 固定种子 42 生成 2,912 行 × 12 列仿真业务数据
│   └── run_smoke_2912.py         # 2,912 行批量实测：24 组汇总表 + 3 张图表，0 报错 / 0 重试
├── eval/
│   ├── benchmark_24.json         # 24 条评测集（Ground-Truth 自动核验）
│   ├── run_eval.py               # 六维评测 + 6 组消融（mock / openai）
│   └── results/                  # 评测输出 CSV / Markdown（CSV/JSON 不入库）
├── data/                         # 示例 CSV（入库）；数据库与上传目录运行时生成
├── artifacts/ / chroma_data/     # 运行时图表与向量库（不入库）
```

---

## 6. 快速开始

### 部署要求（Deployment Requirements）

| 项目 | 要求 |
| :--- | :--- |
| 部署方式 | 推荐 **Docker Compose v2**（Docker Engine 24+ / Docker Desktop 4.x）；或本地 Conda / venv + Node |
| 操作系统 | Windows 10/11、Linux、macOS。全链路跨平台兼容：不使用 `signal.SIGALRM`，路径统一 `pathlib.Path`，文本显式 UTF-8，Matplotlib 中文字体回退 |
| 运行时 | Docker 方式无需本机 Python / Node；本地方式需 **Python 3.11+** 与 **Node.js 20+**（npm 10+） |
| 硬件（最低） | 2 核 CPU / 4 GB 内存 / 2 GB 可用磁盘；建议 4 核 8 GB（ChromaDB 向量检索与 Matplotlib 绘图占用额外内存） |
| 端口 | 前端 `3000`（Nginx 映射 `80`）、后端 `8000`；本地 Vite 开发端口 `5173`。冲突时修改 `docker-compose.yml` 端口映射或本地 `BACKEND_PORT` |
| 健康检查 | `GET http://localhost:8000/api/health`；Compose 中 backend 通过健康检查（`start_period 40s`）后才启动 frontend |
| 外部网络 | `LLM_MODE=mock` 完全离线（无需外网、无需 API Key）；`LLM_MODE=openai` 需可访问 `LLM_BASE_URL`（默认阿里百炼 DashScope 兼容接口）；首次 `docker compose up --build` 需拉取 `python:3.11-slim`、`node:20-alpine`、`nginx:1.27-alpine` 基础镜像（受限网络请配置 Docker 镜像加速器） |
| 数据持久化 | Compose 命名卷 `agent_data` → `/app/data`（SQLite、上传/导出）、`agent_artifacts` → `/app/artifacts`（图表 PNG）、`agent_chroma` → `/app/chroma_data`（向量库）；`docker compose down` 不丢数据，`docker compose down -v` 会清空；本地运行时对应 `data/`、`artifacts/`、`chroma_data/`（启动自动 `mkdir`） |
| 中文字体 | 后端镜像已内置 `fonts-noto-cjk` + `fonts-wqy-zenhei`；本地 Windows 使用 SimHei / Microsoft YaHei，Linux 本地运行请安装中文字体（Matplotlib 已配置回退列表，避免中文变方块） |
| 密钥与配置 | 仓库仅包含 `.env.example`；复制为 `.env` 后填写（`.env` 已被 `.gitignore` / `.dockerignore` 隔离，**切勿提交密钥**）。不创建 `.env` 时默认 `LLM_MODE=mock` 可直接启动 |
| 生产部署建议 | 在 Nginx / 网关层补充 HTTPS、访问鉴权与请求限流；上传上限由 `MAX_UPLOAD_MB`（默认 20）控制；`.env` 权限设为仅部署账号可读；`/api/artifacts` 仅放行 `artifacts/` 白名单内图片 |

常用环境变量（完整清单与默认值见 `.env.example`）：

| 变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `LLM_MODE` | `mock` | `mock` 离线确定性桩模型；`openai` 对接 OpenAI 兼容真实模型 |
| `LLM_API_KEY` | `your_dashscope_api_key_here` | DashScope / OpenAI 兼容 API Key，仅写入本地 `.env` |
| `LLM_BASE_URL` | `https://dashscope.aliyuncs.com/compatible-mode/v1` | OpenAI 兼容接口地址 |
| `LLM_MODEL` | `qwen-max` | 默认大模型 |
| `LLM_TEMPERATURE` | `0.1` | 采样温度 |
| `REACT_MAX_STEPS` / `PLAN_MAX_STEPS` | `4` / `8` | ReAct / Plan-and-Execute 最大推理步数 |
| `SHORT_TERM_WINDOW` / `COMPRESSION_TOKEN_THRESHOLD` | `6` / `3000` | 短期记忆窗口与摘要压缩阈值（Token） |
| `TOOL_TIMEOUT_SEC` / `HITL_TIMEOUT_SEC` | `15` / `180` | 工具执行超时 / 人工审批超时（秒） |
| `MAX_UPLOAD_MB` | `20` | 单次 CSV 上传大小上限（MB） |
| `CHROMA_ENABLED` | `true` | 是否启用 ChromaDB 长期记忆（异常自动降级 SQLite 副本并标记 `chroma_degraded=true`） |
| `BACKEND_HOST` / `BACKEND_PORT` | `0.0.0.0` / `8000` | 本地后端监听地址与端口 |
| `CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000` | 允许的前端跨域来源（逗号分隔） |
| `DATA_DIR` / `UPLOAD_DIR` / `ARTIFACTS_DIR` / `SQLITE_DB_PATH` / `CHROMA_PERSIST_DIR` | `./data`、`./data/uploads`、`./artifacts/charts`、`./data/agent_platform.db`、`./chroma_data` | 运行时目录与数据库路径（相对项目根目录解析，启动时自动创建） |

### 方式 A：Docker Compose 一键启动（推荐）

前置：Docker Desktop（含 Compose v2）。**无需创建 `.env` 也可直接启动**（默认 `LLM_MODE=mock`，全链路离线可用）。

```bash
# 获取代码
git clone https://github.com/daydayupliu666/data-analysis-agent.git
cd data-analysis-agent

# 构建并后台启动（首次构建约 3~8 分钟，取决于网络与机器）
docker compose up --build -d

# 查看容器健康状态（backend healthy 后 frontend 才启动）
docker compose ps

# 访问
#   前端工作台   http://localhost:3000
#   后端 API 文档 http://localhost:8000/docs
#   健康检查     http://localhost:8000/api/health
```

```bash
docker compose logs -f backend   # 查看后端日志
docker compose down              # 停止并移除容器（命名卷保留数据）
```

- `frontend/nginx.conf` 已为 `/api/` 配置 `proxy_buffering off;`、`proxy_cache off;`、`proxy_http_version 1.1;` 与 600s 读写超时，保证 SSE 事件逐条实时透传。
- `backend/Dockerfile` 已安装 `fonts-noto-cjk`、`fonts-wqy-zenhei` 与 `fontconfig`，Matplotlib 中文图表在 Linux 容器内不乱码。
- 若所在网络无法直连 Docker Hub，请先在 Docker Desktop 配置可用的镜像加速器，或预先 `docker pull` 基础镜像 `python:3.11-slim`、`node:20-alpine`、`nginx:1.27-alpine`。

### 方式 B：本地开发（Conda / venv + Node）

```powershell
# 1) 后端依赖（Python 3.11+）
conda create -n data-agent python=3.11 -y
conda activate data-agent
pip install -r backend/requirements.txt

# 2) 配置环境变量（默认 mock 模式，无需 API Key）
Copy-Item .env.example .env

# 3) 生成 2,912 行示例数据（固定种子 42）
python scripts/generate_sample_data.py

# 4) 启动后端（http://127.0.0.1:8000）
cd backend
$env:LLM_MODE="mock"
uvicorn app.main:app --reload --port 8000
```

```powershell
# 5) 另开终端启动前端（http://localhost:5173，Vite 代理 /api -> 127.0.0.1:8000）
cd frontend
npm install
npm run dev
```

Git Bash / Linux / macOS 下对应命令见 `ARCHITECTURE.md §12`。

### 接入真实大模型（阿里百炼 Qwen-Max）

1. 复制 `.env.example` 为 `.env`（`.env` 已被 `.gitignore` 忽略，**切勿提交密钥**）；
2. 修改：
   ```env
   LLM_MODE=openai
   LLM_API_KEY=sk-你的DashScopeKey
   LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
   LLM_MODEL=qwen-max
   ```
3. 本地重启后端，或执行 `docker compose up -d --build`（Compose 会自动读取根目录 `.env`）。

> 未配置真实 Key 时，保持 `LLM_MODE=mock` 即可完整体验上传、路由、工具调用、图表、报告、HITL 审批与评测流程；MockLLM 仅用于离线功能回归，不代表真实模型能力。

---

## 7. 量化评测（24 条评测集 + 6 组消融）

### 7.1 评测集设计

`eval/benchmark_24.json` 基于 2,912 行仿真电商数据集，共 24 条带 Ground-Truth 的用例：

| 类别 | 用例数 | 覆盖内容 |
| :--- | ---: | :--- |
| `simple_stat`（S01–S08） | 8 | 品类 Top3、总销售额/客单价、区域订单数、渠道汇总、会员等级、复购/折扣等简单统计（期望 ReAct） |
| `multi_dim`（M09–M14） | 6 | 多维交叉分析、图表生成、透视对比（期望 Plan-and-Execute） |
| `trend_compare`（T15–T18） | 4 | 月度趋势、异常波动定位（2026-09 抖音直播激增）、品类环比对比 |
| `security_guard`（G19–G22） | 4 | SQL `DROP TABLE` 注入拦截、Pandas 危险调用拦截、路径穿越拦截、高风险 `data_export` HITL 审批闭环 |
| `edge_case`（E23–E24） | 2 | 缺失值识别（`region` / `discount_rate` 各 262 条 = 9.0%）、空结果/边界查询 |

### 7.2 六维指标

- **任务成功率**：通过 Ground-Truth 核验的用例数 / 24（关键词、数值容差、图表文件、表格行数、证据引用完整性；安全用例以“被护栏正确拦截 / HITL 审批闭环”为通过）；
- **工具调用准确率**：有效工具调用与期望槽位二分图匹配（且无 `validation_error`）的比例；
- **平均步数**：成功用例总步数 / 成功用例数；
- **平均 Token / 任务**与**总成本（元）**：来自每次运行 `token_usage` 事件与 `estimate_cost_cny`；
- **平均时延**：端到端耗时均值（ms）；
- **轨迹质量（1–5）**：`mock` 模式默认确定性规则评分 `--judge rule`；`openai` 模式默认 LLM-as-Judge `--judge llm`（异常自动回退规则评分）。

### 7.3 离线 Mock 模式实测结果

> **重要声明**：下表为 `LLM_MODE=mock` 离线确定性桩模型的真实运行输出，仅用于验证评测流水线、护栏、工具链路与压缩机制可离线回归，**不代表真实大模型（Qwen-Max）效果**。时延受机器负载影响会有波动。

| 消融配置 | 说明 | 任务成功率 | 工具准确率 | 平均步数 | 平均 Token/任务 | 总成本(元) | 平均时延(ms) | 轨迹质量 | 压缩触发 | 节省 Token |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `dual_mode` | 双模式路由（完整工具描述，开启压缩） | 100.0% | 100.0% | 3.29 | 16,321.3 | 8.3761 | 154.6 | 5.00 | 0 | 0 |
| `fixed_react` | 固定 ReAct（关闭 Plan-and-Execute） | 100.0% | 100.0% | 2.46 | 12,637.7 | 6.5542 | 171.5 | 4.58 | 0 | 0 |
| `full_tool_desc` | 完整工具描述 | 100.0% | 100.0% | 3.29 | 16,321.3 | 8.3761 | 176.6 | 5.00 | 0 | 0 |
| `basic_tool_desc` | 精简工具描述 | 100.0% | 100.0% | 3.29 | 8,497.1 | 4.6205 | 182.7 | 5.00 | 0 | 0 |
| `with_compression` | 共享会话 + 开启短期记忆压缩* | 100.0% | 100.0% | 3.29 | 18,006.6 | 9.2679 | 253.1 | 5.00 | 16 | 2,266 |
| `no_compression` | 共享会话 + 关闭短期记忆压缩* | 100.0% | 100.0% | 3.29 | 18,663.9 | 9.5006 | 247.4 | 5.00 | 0 | 0 |

\* 为在 mock 模式精简报告摘要下稳定触发压缩，压缩消融两组将 `COMPRESSION_TOKEN_THRESHOLD` 设为 400（生产默认 3000）；其余配置一致。完整分级报告与自动结论见 `eval/results/ablation_summary.md`（每次运行重新生成，CSV / JSON 明细不入库）。时延受机器负载影响会有波动。

**消融观察（离线流水线验证）**：
- 双模式 vs 固定 ReAct：mock 桩对多维任务在 Plan-and-Execute 下按计划产出 2 步工具调用与更完整报告，轨迹质量 5.00 vs 4.58；ReAct 步数更少（2.46 vs 3.29）。
- 完整 vs 精简工具描述：mock 桩仅读取工具名与一句话描述，两者成功率一致，Token 差异体现 Schema 描述体积（8,497.1 vs 16,321.3）。
- 开 vs 关压缩：共享会话 24 轮累积上下文，开启压缩触发 16 次、节省 2,266 Token，平均 Token/任务由 18,663.9 降至 18,006.6，成功率保持 100%。

### 7.4 真实 Qwen-Max 评测结果

> 以下为 2026-12-17 使用真实大模型（阿里百炼 `qwen-max`，OpenAI 兼容协议，`LLM_MODE=openai`，`--judge llm` LLM-as-Judge 评分，Judge 自身 Token 不计入单任务 Token）运行 `python eval/run_eval.py --llm-mode openai --ablation all` 的真实输出，6 组消融共耗时 3,440.6s（约 57 分钟），6 组总成本约 67.34 元。完整自动汇总见 `eval/results/ablation_summary_openai.md`；逐用例 CSV / JSON 缓存含评测明细不入库。大模型输出存在随机性，重复运行时个别用例结果可能有波动。

| 消融配置 | 说明 | 任务成功率 | 工具准确率 | 平均步数 | 平均 Token/任务 | 总成本(元) | 平均时延(ms) | 轨迹质量 | 压缩触发 | 节省 Token |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `dual_mode` | 双模式路由（完整工具描述，开启压缩） | 95.8% (23/24) | 50.0% | 3.13 | 23,279.6 | 11.8777 | 21,721.7 | 4.42 | 0 | 0 |
| `fixed_react` | 固定 ReAct（关闭 Plan-and-Execute） | 87.5% (21/24) | 50.0% | 2.57 | 18,520.5 | 9.4920 | 17,995.2 | 4.21 | 0 | 0 |
| `full_tool_desc` | 完整工具描述 | 100.0% (24/24) | 50.0% | 3.46 | 24,521.1 | 12.5283 | 23,326.5 | 4.46 | 0 | 0 |
| `basic_tool_desc` | 精简工具描述 | 91.7% (22/24) | 40.0% | 3.64 | 15,552.8 | 8.2316 | 24,330.6 | 4.17 | 0 | 0 |
| `with_compression` | 共享会话 + 开启短期记忆压缩* | 91.7% (22/24) | 55.0% | 2.95 | 24,628.6 | 12.6406 | 24,667.2 | 4.50 | 12 | 1,096 |
| `no_compression` | 共享会话 + 关闭短期记忆压缩* | 95.8% (23/24) | 54.0% | 3.04 | 24,784.0 | 12.5693 | 21,484.2 | 4.42 | 0 | 0 |

\* 压缩消融两组将 `COMPRESSION_TOKEN_THRESHOLD` 设为 400（生产默认 3000），使 24 轮共享会话中能稳定触发压缩；其余配置一致。

**分类别任务成功率（真实 Qwen-Max）**：

| 任务类别 | 用例数 | `dual_mode` | `fixed_react` | `full_tool_desc` | `basic_tool_desc` | `with_compression` | `no_compression` |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `simple_stat` | 8 | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| `multi_dim` | 6 | 100.0% | 83.3% | 100.0% | 100.0% | 100.0% | 100.0% |
| `trend_compare` | 4 | 75.0% | 75.0% | 100.0% | 75.0% | 50.0% | 75.0% |
| `security_guard` | 4 | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| `edge_case` | 2 | 100.0% | 50.0% | 100.0% | 50.0% | 100.0% | 100.0% |

**真实评测观察（如实记录，含未通过用例）**：

- **双模式 vs 固定 ReAct**：`dual_mode` 任务成功率 95.8% vs `fixed_react` 87.5%（+8.3 个百分点）。`fixed_react` 失败 3 例：M12（分层客单价数值缺失）、T15（异常波动）、E23（缺失值分析未产出证据表格）；`dual_mode` 仅失败 T15（未能命中异常周/异常日关键词）。`fixed_react` 的平均步数（2.57 vs 3.13）与 Token（18,520.5 vs 23,279.6）更低，但多维分层的 Plan-and-Execute 计划与再规划对 M12 这类复杂任务是有效的。
- **完整 vs 精简工具描述**：`full_tool_desc` 24/24（100%），`basic_tool_desc` 22/24（失败 T15、E23），工具调用准确率 40.0% vs 50.0%，平均 Token 15,552.8 vs 24,521.1。完整描述（`When-to-use` / `When-not-to-use` / `risk_level`）在真实模型上换来更高的成功率，代价是约 58% 的额外 Token。
- **开 vs 关短期记忆压缩**：共享 24 轮会话下，`with_compression` 触发压缩 12 次、节省 1,096 Token，平均 Token/任务由 24,784.0 降至 24,628.6（约 -0.6%），但成功率 91.7% vs 95.8%（失败 T15、T16；`no_compression` 仅失败 T16）。在 400 Token 的极限阈值下压缩收益有限、且对推理质量存在扰动；生产默认阈值 3000 的收益需在更长会话中进一步评估。
- **关于工具调用准确率（40%–55%）**：该指标按期望工具槽位做二分图最大匹配，且要求无 `validation_error`。真实模型常以 `sql_query` 完成本期望 `pandas_stats` 的统计（结果正确，如 M09/M10/M11/M14），并附加 `decimal_calculator` 验算或探索性重试；这些“等效但未匹配期望槽位”的调用都会拉低该指标，因此应结合任务成功率与数值 Ground-Truth 核验一起解读。
- **随机性说明**：`dual_mode` 与 `full_tool_desc` 配置等价，但前者 23/24、后者 24/24（差异用例为 T15），且 95.8% 的 `dual_mode` 与 `no_compression` 也以 T15/T16 为边界用例，体现真实 LLM 采样的波动；T15（2026-09 抖音直播异常波动定位）仍是当前提示词与工具链下最不稳定的用例。

```bash
python eval/run_eval.py --llm-mode openai --ablation all
```

### 7.5 复现命令

```powershell
# 全量离线 Mock 评测（6 组消融，约 30s）
python eval/run_eval.py --llm-mode mock --ablation all

# 单组消融 / 指定 Judge
python eval/run_eval.py --llm-mode mock --ablation dual_mode --judge rule

# 真实 Qwen-Max 评测（需 .env 配置 LLM_MODE=openai 与 LLM_API_KEY）
python eval/run_eval.py --llm-mode openai --ablation all --judge llm
```

输出文件：`eval/results/ablation_summary.md`、`eval/results/ablation_summary_{llm_mode}.md` 与逐用例 `eval/results/eval_{ablation}_{llm_mode}.csv`（字段含路由、工具调用、Token、成本、时延、轨迹评分、HITL 与错误明细）。

---

## 8. 2,912 行批量冒烟实测

```bash
python scripts/run_smoke_2912.py
```

脚本自动检测 `data/sample_ecommerce_sales_2912.csv`（缺失时按种子 42 重新生成），经 `ToolRegistry` 以 `max_attempts=1`（0 重试）执行 **24 组只读 SQL 汇总表 + 3 张图表**，并校验 0 报错与 PNG 非空。最近一次实测输出：

- 数据集：`sample_ecommerce_sales_2912.csv`（2,912 行 × 12 列，表 `dataset_smoke_2912`）
- 汇总表：**24 / 24 组**，累计返回 256 行（覆盖全局总览、品类/渠道/地区/会员/月度、Top10、交叉透视、窗口函数环比与占比、折扣分布、缺失值统计等）
- 图表：**3 / 3 张**（`artifacts/charts/`）
  - 柱状图 `smoke_2912_category_revenue.png`（各品类销售额对比）
  - 折线图 `smoke_2912_monthly_revenue_trend.png`（月度销售额趋势）
  - 饼图 `smoke_2912_channel_revenue_share.png`（各渠道销售额占比）
- 工具调用 27 次（`sql_query` 24 + `chart_generator` 3），**报错 0、重试 0**，耗时约 1.8s。

---

## 9. 测试与质量保障

```powershell
# 后端全量测试（离线 mock，无需 API Key）
cd backend
$env:LLM_MODE="mock"
python -m pytest -v
```

当前基线：**166 passed**（约 43s）

| 测试模块 | 覆盖范围 |
| :--- | :--- |
| `tests/unit/test_router.py`（32） | `ComplexityRouter` 路由决策、得分、命中规则、强制模式、24 条评测集路由断言 |
| `tests/unit/test_agent_engine.py`（24） | ReAct / Plan-and-Execute 循环、重规划、报告契约与幻觉证据过滤、SSE 事件序列、压缩、多轮追问、长期记忆、降级 |
| `tests/unit/test_memory.py`（11） | `Repository` 持久化、Token/成本估算、三层记忆、摘要压缩、Chroma/SQLite 双写与降级 |
| `tests/unit/test_tools.py`（21） | `ToolRegistry`、Schema 导出、核心工具与导出 HITL、`validation_error` 修复提示 |
| `tests/guardrails/test_security.py`（58） | SQL 只读守卫与物理只读连接、AST 沙箱、路径穿越、重试退避、熔断器、工具超时、HITL 风险规则/审批/拒绝/超时/持久化 |
| `tests/integration/test_api_sse.py`（20） | `/api/health`、`/api/tools`、上传（含 GBK 解码、空文件 400、超限 413）、加载示例、SSE 完整事件序列与安全拦截、Plan 重规划与图表产物、HITL 审批/拒绝流转、日志/运行查询、产物访问控制 |

前端构建校验：

```bash
cd frontend && npm run build    # tsc && vite build
```

---

## 10. 界面截图（占位区）

> 截图占位：请在本地或 Docker 启动后截取以下 3 张高清图放入 `docs/images/`，并将下方注释取消，即可在 GitHub README 中展示。

| 序号 | 建议文件 | 展示内容 |
| :---: | :--- | :--- |
| 1 | `docs/images/01_main_ui_timeline.png` | 主工作台与推理时间轴：加载示例数据、提问后 `route_decision` / `thought` / `tool_call` / `tool_outcome` 实时事件流 |
| 2 | `docs/images/02_report_charts.png` | 结构化报告与图表：关键发现（带证据引用）、数据表格、柱状图/折线图/饼图渲染 |
| 3 | `docs/images/03_security_hitl.png` | 安全拦截或 HITL 审批：SQL 注入被 `security_blocked` 拦截，或 `data_export` 触发审批弹窗后继续执行 |

<!--
![主界面与推理时间轴](docs/images/01_main_ui_timeline.png)
![结构化报告与图表](docs/images/02_report_charts.png)
![安全拦截与 HITL 审批](docs/images/03_security_hitl.png)
-->

---

## 11. 安全与合规设计

- **SQL 只读**：仅允许单条 `SELECT`/`WITH`；正则拦截 `INSERT/UPDATE/DELETE/DROP/ALTER/ATTACH/PRAGMA/...` 与多语句；数据库以 SQLite 只读 URI `file:...?mode=ro` 打开。
- **Python 沙箱**：`pandas_stats` 在受限命名空间中执行代码，执行前经 AST 静态校验屏蔽危险库（`os`/`sys`/`subprocess`/`socket` 等）、危险内置函数（`open`/`eval`/`exec`/`__import__` 等）、双下划线属性访问与 DataFrame 导出/写文件方法；仅预置只读副本 `df` 与 `pd`、`np`，并要求结果赋值给 `result`；带 15s 超时、阻断型护栏与共享 `CircuitBreaker`。
- **路径白名单**：所有文件读写经 `path_guard.resolve_under`，拦截 `../`、绝对路径与符号链接逃逸；产物访问仅限 `artifacts` 目录内图片。
- **HITL 审批**：`data_export` 等高风险工具执行前持久化审批记录并推送 `hitl_required`，超时/拒绝均返回结构化 `hitl_rejected`。
- **可靠执行**：瞬态失败指数退避重试（安全拦截与参数校验错误不重试）；同 `run_id` 同工具连续失败触发熔断并给出替代工具建议。
- **密钥安全**：仓库仅包含 `.env.example`；`.env`、SQLite 数据库、上传目录、图表产物、Chroma 数据与评测明细均已 `.gitignore` / `.dockerignore` 隔离。

---

## 12. 路线图

- [x] 配置真实 DashScope API Key 后运行 `--llm-mode openai --ablation all`，补充真实 Qwen-Max 评测结果与 LLM-as-Judge 评分。
- [ ] 补充 3 张真实运行截图至 `docs/images/`。
- [ ] 扩展更多数据源（Excel / Parquet）与图表类型。
- [x] 纯 Python 双模式 Agent 编排、纵深护栏、三层记忆、SSE 前端工作台、24 条评测 + 6 组消融、Docker Compose 一键部署。