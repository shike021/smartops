FROM node:20-alpine AS build

WORKDIR /app
COPY cloud/frontend/package.json cloud/frontend/package.json
COPY cloud/frontend/pnpm-lock.yaml cloud/frontend/pnpm-lock.yaml
COPY cloud/frontend/pnpm-workspace.yaml cloud/frontend/pnpm-workspace.yaml
COPY cloud/frontend/tsconfig.json cloud/frontend/vite.config.ts cloud/frontend/index.html cloud/frontend/
COPY cloud/frontend/src cloud/frontend/src
WORKDIR /app/cloud/frontend
RUN corepack enable && corepack prepare pnpm@10.13.1 --activate && pnpm install --frozen-lockfile && pnpm run build

FROM nginx:1.27-alpine
COPY --from=build /app/cloud/frontend/dist /usr/share/nginx/html
COPY cloud/frontend/nginx.conf /etc/nginx/conf.d/default.conf
