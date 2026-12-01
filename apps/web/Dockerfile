# Node 22: the npm 10.8.2 bundled with node:20-alpine stalls before downloading
# any tarball for this dependency tree (and never recovers); node:22's npm
# 10.9 installs it in ~30s. The dev dependencies (jsdom 30 and its deps)
# also declare Node >= 22.
FROM node:22-alpine AS deps
WORKDIR /app
COPY apps/web/package.json ./
RUN npm install --no-audit --no-fund

FROM node:22-alpine AS build
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY apps/web/package.json ./package.json
COPY apps/web/index.html ./index.html
COPY apps/web/vite.config.js ./vite.config.js
COPY apps/web/src ./src
COPY packages/xflows-catalog ./packages/xflows-catalog
COPY packages/workflow-spec ./packages/workflow-spec
RUN npm run build

FROM node:22-alpine
WORKDIR /app
RUN npm install -g serve --no-audit --no-fund
COPY --from=build /app/dist ./dist
EXPOSE 10100
CMD ["serve", "-s", "dist", "-l", "10100"]
