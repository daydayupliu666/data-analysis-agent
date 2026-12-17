# 前端镜像：Node 20 多阶段构建 -> Nginx 静态托管 + /api 反向代理（关闭 SSE 缓冲）
# 构建上下文为 frontend/ 目录：
#   docker build -t data-analysis-agent-frontend ./frontend

FROM node:20-alpine AS build

WORKDIR /app

# 先复制依赖清单，利用层缓存
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund

COPY . .
RUN npm run build

FROM nginx:1.27-alpine

# 使用自定义 Nginx 站点配置替换默认配置（SPA 回退 + /api 反代 + SSE 无缓冲）
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 80

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD wget -q -O /dev/null http://127.0.0.1/ || exit 1

CMD ["nginx", "-g", "daemon off;"]