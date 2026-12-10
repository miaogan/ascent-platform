# 控制台生产镜像：多阶段构建。
# build 阶段产出 dist，运行阶段 nginx 只托管静态产物与同源反代，
# 最终镜像不含 node 与源码（体积与攻击面都小）。

FROM node:22-alpine AS build

WORKDIR /app

# 必须连同 lockfile 一起拷并用 npm ci：只拷 package.json + npm install 会让每次构建
# 重新解析依赖范围，同一 commit 两次构建可能装出不同依赖树（前端产物哈希随之漂移）。
#
# NPM_REGISTRY 是**可选**构建参数，默认官方源。国内拉 registry.npmjs.org 常掉到几十 kB/s，
# 此时用镜像源构建即可，不动 lockfile：
#   docker compose build --build-arg NPM_REGISTRY=https://registry.npmmirror.com web
ARG NPM_REGISTRY=https://registry.npmjs.org
COPY package.json package-lock.json ./
RUN npm ci --registry "$NPM_REGISTRY"

COPY . .

# package.json 的 build = tsc --noEmit && vite build —— 类型错误即构建失败，
# 等价于把前端门禁（typecheck）前移进镜像构建。
RUN npm run build


FROM nginx:1.27-alpine

# 只搬构建产物与自定义反代配置；覆盖镜像自带的 default.conf。
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 80
