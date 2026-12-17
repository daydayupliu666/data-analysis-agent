# 后端镜像：Python 3.11-slim + 中文字体（Matplotlib 中文图表防方块乱码）
# 构建上下文为仓库根目录（见 docker-compose.yml）：
#   docker build -f backend/Dockerfile -t data-analysis-agent-backend .

FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MPLBACKEND=Agg \
    TZ=Asia/Shanghai

WORKDIR /app

# 安装跨平台中文字体回退列表所需字体（Noto Sans CJK SC / WenQuanYi Zen Hei）与 fontconfig
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        fonts-noto-cjk \
        fonts-wqy-zenhei \
        fontconfig \
    && fc-cache -fv \
    && rm -rf /var/lib/apt/lists/*

# 先安装依赖，充分利用 Docker 层缓存
COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt

# 复制后端源码与示例数据生成脚本（保留 /app/backend/app/config.py -> PROJECT_ROOT=/app 的目录层级）
COPY backend/ /app/backend/
COPY scripts/ /app/scripts/

# 固定种子预生成 2,912 行示例数据，并创建运行时目录（命名卷挂载后仍会自动 mkdir）
RUN python /app/scripts/generate_sample_data.py \
    && mkdir -p /app/data/uploads /app/artifacts/charts /app/chroma_data

WORKDIR /app/backend

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]