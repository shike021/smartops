FROM node:20-alpine AS build

WORKDIR /app
COPY center/frontend/package.json center/frontend/package.json
COPY center/frontend/pnpm-lock.yaml center/frontend/pnpm-lock.yaml
COPY center/frontend/pnpm-workspace.yaml center/frontend/pnpm-workspace.yaml
COPY center/frontend/tsconfig.json center/frontend/vite.config.ts center/frontend/index.html center/frontend/
COPY center/frontend/src center/frontend/src
WORKDIR /app/center/frontend
RUN corepack enable && corepack prepare pnpm@10.13.1 --activate && pnpm install --frozen-lockfile && pnpm run build

FROM nginx:1.27-alpine
COPY --from=build /app/center/frontend/dist /usr/share/nginx/html
COPY center/frontend/nginx.conf /etc/nginx/conf.d/default.conf
