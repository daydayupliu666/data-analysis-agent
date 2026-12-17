# 01_PRD — 智能数据分析助手产品需求与能力映射文档

## 1. 产品概述

**智能数据分析助手（AI Agent 智能任务编排平台）** 是一个面向 CSV 结构化数据的自主分析系统。用户上传 CSV 文件并用中文自然语言提问后，系统自主完成 **数据画像 -> 意图理解 -> 任务拆解 -> 工具计算 -> 反思迭代 -> 图表与可溯源报告** 的完整闭环，同时通过前端实时展示推理轨迹、工具调用结果、人工审批（HITL）与 Token 成本消耗。

## 2. 简历核心亮点与工程落地映射表

以下表格确保每一项需要展示的能力都有明确的源码实现、接口暴露与测试验证：

| 维度 | 核心能力描述 | 对应后端/前端模块 | 验收标准 |
| :--- | :--- | :--- | :--- |
| 双模式编排与智能路由 | `AgentEngine` + 可解释 `ComplexityRouter`；简单统计走步数受限 ReAct，跨维对比/趋势分析自动切换 Plan-and-Execute（`ExecutionPlan` + 失败/证据不足 Replan） | `backend/app/agent/router.py`, `engine.py`, `react.py`, `planner.py` | 路由结果可解释（输出规则与得分）；复杂任务支持动态 Replan |
| 异步防阻塞卸载 | 基于 FastAPI + AsyncIO 按阻塞特性区分协程与 `ThreadPool` 线程池卸载 | `backend/app/tools/registry.py`, `backend/app/api/chat.py` | 阻塞工具（Pandas/SQLite/绘图）经线程池执行，SSE 心跳与并发接口不卡顿 |
| 可插拔工具与参数自愈 | `ToolRegistry` 统一注册 5 类工具（CSV 画像、只读 SQL、受限 Pandas、图表绘制、`Decimal` 精确计算器）；Pydantic 自动生成 JSON Schema + `When-to-use / When-not-to-use` + 风险等级；校验失败封装 `ToolOutcome` 回传自修正；超时重试与熔断 | `backend/app/tools/*`, `backend/app/guardrails/circuit_breaker.py` | 写一个带 `@tool_register` 的函数即可接入；参数错误自动回传模型修正；连续失败触发熔断 |
| 三层记忆与降级 | 工作记忆 + 短期滑动窗口（超阈值自动摘要压缩）+ ChromaDB 长期向量记忆，双写 SQLite 副本在向量服务异常时自动降级 | `backend/app/memory/*` | 超出窗口阈值触发摘要压缩并记录节省 Token；ChromaDB 故障时无缝切 SQLite 副本 |
| 纵深安全护栏与报告契约 | 多层只读 SQL 防注入、受限 Python 沙箱（屏蔽 `os`/`sys`）、路径白名单、HITL 人工审批；`AnalysisReport` 强契约实现本地计算证据与文字结论分离 | `backend/app/guardrails/*`, `backend/app/schemas/report.py` | 攻击性 SQL/Python/路径穿越 100% 拦截；高风险操作前端暂停待审批；报告严格绑定证据 ID |
| 六维量化评测与全链路交付 | `Repository` 层将上下文、步数、Token 与日志绑定 `run_id` 并通过 SSE 推送；24 条评测集 + 消融对照 + 2,912 行实测数据 + Docker Compose + `pytest` 回归 | `backend/app/storage/repository.py`, `eval/*`, `scripts/generate_sample_data.py`, `docker-compose.yml` | 一键跑通 `pytest` 与 24 条评测脚本；Docker Compose 一键拉起前后端 |

## 3. 核心功能需求

### 3.1 数据接入与自动画像

1. 支持前端拖拽或点击上传 `.csv` 文件（单文件默认上限 20MB，可配置）。
2. 自动检测文件编码（UTF-8 / UTF-8-SIG / GBK / GB18030），避免中文乱码。
3. 上传后自动生成**数据画像（Dataset Profile）**：总行数、总列数、字段名与推断类型、各列缺失值数量与占比、数值列基础统计（最小/最大/均值）、前 5 行样例预览。
4. 自动将清洗列名后的 CSV 导入 SQLite（每个上传数据集生成独立表名并记录元数据），供只读 SQL 工具直接查询。

### 3.2 智能对话分析与多轮追问

1. **单步简单问答**：如“销售额最高的 3 个品类是什么？”、“上月总订单量是多少？”，由 `ComplexityRouter` 路由至步数受限的 ReAct 模式（默认上限 4 步），低延迟、低 Token 返回结果。
2. **多步复杂分析**：如“对比近两个月各品类销售趋势，找出异常波动点并生成图表与分析报告”，自动路由至 Plan-and-Execute 模式，先生成结构化 `ExecutionPlan`，再逐步执行；若某子步骤失败或返回数据不足以支撑结论，触发 Replan 补充或改道。
3. **多轮上下文追问**：支持同一 `session_id` 下连续追问，如“把上面的柱状图换成折线图”、“只看华东区再算一次环比”。

### 3.3 五大核心工具规范

| 工具名 | 阻塞特性 | 风险等级 | 核心能力 | 负向约束（When-not-to-use） |
| :--- | :--- | :--- | :--- | :--- |
| `csv_profiler` | 阻塞（ThreadPool） | `low` | 读取数据集结构、列类型、缺失值、样本行 | 不要用于全量聚合计算或绘图 |
| `sql_query` | 阻塞（ThreadPool） | `low` | 对已入库的 SQLite 表执行只读 `SELECT` 查询 | 不要执行任何写操作（`DROP`/`DELETE`/`UPDATE`）；复杂统计/分位数优先用 Pandas |
| `pandas_stats` | 阻塞（ThreadPool） | `medium` | 在受限沙箱中执行 Pandas 统计、透视、同比/环比、异常值检测 | 不要导入系统库、读写任意文件或直接绘图 |
| `chart_generator` | 阻塞（ThreadPool） | `low` | 使用 Matplotlib 生成高质量 PNG 图表（柱状图、折线图、饼图、分组对比图）并返回可访问 URL | 不要在没有真实汇总数据时凭空编造数据画图 |
| `decimal_calculator` | 非阻塞（Coroutine） | `low` | 使用 `decimal.Decimal` 执行精确加减乘除、百分比、增长率计算 | 不要用于大表批量运算，仅用于精确数值校验与指标计算 |

说明：为便于演示 HITL 人工审批机制，工具系统还需支持在策略规则命中高风险动作时（例如：请求执行大范围导出、触发敏感字段全量明细提取、或调用标记为 `risk_level="high"` 的扩展工具）暂停执行并进入审批流程。

### 3.4 三层记忆与上下文压缩

1. **工作记忆（Working Memory）**：绑定单次 `run_id`，保存当前任务目标、`ExecutionPlan`、已执行步骤轨迹、工具产出的本地证据（DataFrame 摘要、SQL 结果表、图表路径）。
2. **短期记忆（Short-term Memory）**：绑定 `session_id`，采用滑动窗口保留最近 N 轮完整对话（默认 `N=6`）；当历史估算 Token 超过阈值（如 `3000` tokens）时，自动触发 LLM 摘要压缩，将较早对话压缩为结构化摘要并保留最近关键轮次，同时记录压缩前后 Token 差值。
3. **长期记忆（Long-term Memory）**：将用户分析偏好（如“偏好折线图”“金额保留两位小数”）与历史关键分析结论向量化写入 ChromaDB，同时**双写一份到 SQLite 副本表**；跨会话按语义检索召回 Top-K 注入 Prompt。当 ChromaDB 服务不可用或查询异常时，自动降级查询 SQLite 副本并标记 `memory_degraded=true`。

### 3.5 纵深安全护栏与容错自愈

1. **只读 SQL 防注入**：词法/正则检查拦截多语句分号注入与写操作关键词 + SQLite URI 只读连接（`?mode=ro`）双层防护。
2. **受限 Python 沙箱**：AST 静态检查禁止危险模块与内置函数 + 受限 `globals`（仅暴露 `pd`, `np`, `df`, 安全内置函数）+ 执行超时控制（默认 10s）。
3. **路径白名单**：所有 CSV 读取、图表落盘、日志写入严格限定在 `DATA_DIR` 与 `ARTIFACTS_DIR` 内，拒绝任何规范化后越界的路径。
4. **参数自愈与熔断**：工具参数校验失败返回结构化 `ToolOutcome`（含字段错误与修复提示）让 LLM 重试；超时采用指数退避重试（最多 3 次）；SQL 查询失败可降级提示切用 `pandas_stats`；单工具连续失败达到阈值（如 3 次）触发熔断，避免死循环消耗 Token。
5. **HITL 人工审批**：命中高风险操作时挂起协程，通过 SSE 通知前端弹出审批卡片，用户点击“批准”或“拒绝”后恢复执行或安全中止。
6. **证据与结论分离**：最终回答必须通过 `AnalysisReport` Pydantic 校验，文字结论需引用具体 `evidence_id`（对应 SQL/Pandas 计算结果或图表），防止模型编造未计算的数字。

### 3.6 React/TS Web 平台界面需求

前端采用现代化数据分析工作台布局（三区或左右双栏 + 顶部状态栏），无需花哨冗余动画，重点突出工程专业感与可观测性：

1. **左侧边栏（数据源与会话管理）**：
   - CSV 拖拽上传区 + 一键加载内置“2,912 行示例数据集”按钮（方便面试官/访问者零准备直接体验）。
   - 当前数据集画像卡片（行数、列数、缺失率、字段类型标签、前 5 行预览弹窗）。
   - 已注册工具清单抽屉（调用 `GET /api/tools`，展示工具名、风险等级、描述）。
   - 会话切换与新建会话。
2. **中间主区（智能对话与报告区）**：
   - 多轮聊天窗口 + 快捷提问建议按钮（如“销售额前三品类”、“对比近两月趋势并画图”、“测试 DROP TABLE 安全拦截”）。
   - 实时推理过程折叠面板（基于 SSE）：按时间轴展示 `路由决策 -> 执行计划 -> Thought -> Action(参数) -> Observation(耗时/状态)`。
   - HITL 人工审批交互卡片：展示待审批操作详情、风险等级与“批准执行 / 拒绝”按钮。
   - 结构化分析报告渲染：清晰分区展示文字结论、可排序数据表格、内嵌高清图表 PNG（支持点击放大/下载）、证据溯源标签。
3. **右侧/顶部观测面板（用量与日志仪表盘）**：
   - 当前会话与单次任务的 Prompt/Completion Token 消耗、估算成本、执行步数、响应耗时、当前路由模式徽章。
   - 系统健康指示灯（Backend / SQLite / ChromaDB 正常或已降级状态）。
   - 执行日志追踪按钮（按 `session_id` / `run_id` 查看完整 JSON 轨迹）。
