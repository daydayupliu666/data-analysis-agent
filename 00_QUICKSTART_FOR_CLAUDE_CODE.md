# 00_QUICKSTART_FOR_CLAUDE_CODE — 全新空目录从零启动开发指引

这套文档专为全新空项目文件夹（从零搭建）优化，已完全对齐你的简历技术栈（`Python + FastAPI + AsyncIO + Qwen-Max API + Pydantic + SQLite + ChromaDB + Pandas + SSE + React/TS + Docker Compose + pytest`），并已处理好 Windows 本地开发（Conda / PowerShell / Git Bash）与 Docker Linux 部署的跨平台兼容细节。

## 第一步：创建全新项目文件夹并放入文档

在本地新建一个完全空白的目录（例如 `data-analysis-agent`），只放入这 5 个文档，其他所有代码目录、虚拟环境、配置文件均由后续步骤自动生成：

```
data-analysis-agent/
├── CLAUDE.md                                  # 必须放在项目根目录（Claude Code 启动时自动读取）
└── docs/
    ├── 01_PRD.md                              # 产品需求与简历亮点映射表
    ├── 02_ARCHITECTURE_AND_CONTRACTS.md       # 系统架构、Pydantic 契约、SQLite 表与 SSE 协议
    ├── 03_EVAL_DATA_AND_BENCHMARK.md          # 2,912 行示例数据、24 条评测集与测试规范
    └── 04_IMPLEMENTATION_PLAN.md              # 从零初始化到上线的 7 个里程碑（Milestone 0 ~ 6）

```

## 第二步：初始化 Git、准备 Conda 环境并启动 Claude Code

在 **PowerShell** 或 **Git Bash** 中执行：

```
# 1. 创建新目录并初始化 Git
mkdir data-analysis-agent
cd data-analysis-agent
git init
mkdir docs

# 2. 创建独立的 Python 3.11 虚拟环境（强烈推荐，避免污染系统环境）
conda create -n data-agent python=3.11 -y
conda activate data-agent

# 3. 确认 Node.js 已安装（前端 React/TS 需要 Node 18+）
node -v
npm -v

# 4. 将 CLAUDE.md 放进根目录、4 份文档放进 docs/ 后，在根目录启动 Claude Code：
claude

```

## 第三步：按 Milestone 0 -> 6 逐步推进

因为是全新空目录，**不要一次性让 Claude Code 写完整个项目**。直接复制 `docs/04_IMPLEMENTATION_PLAN.md` 中每个 Milestone 末尾的指令模板，逐个阶段执行：

1. **Milestone 0 会先搭好全部脚手架**：自动创建目录、`.gitignore`、`.env.example`、`backend/requirements.txt`、`backend/pyproject.toml`、安装 Python 依赖、初始化 SQLite 表并生成 2,912 行示例 CSV。

2. **每完成一个 Milestone 先跑验收命令**：所有验收均支持离线 Mock 模式（无需先填 API Key），全绿后再执行 `git add . && git commit -m "..."`，既防改乱又能留下漂亮的 GitHub 提交历史。

3. **上线前最后一步**：把 `.env` 中的 `LLM_MODE` 改为 `openai` 并填入阿里百炼 `Qwen-Max` API Key，运行真实 24 条评测与界面截图，补齐 `README.md` 后推送 GitHub。