FROM node:24-alpine AS build
WORKDIR /web
COPY . .
# One step for all three, on purpose. When the download of a package for this processor breaks off, `npm ci` skips it
# and still reports success. As a step of its own, Docker would keep that broken folder, and every new try would fail.
# The cache keeps the downloads, so a new try gets only what is missing.
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund && npm test && npm run build

# Only the files of the live demo:  docker build --target demo --output web/dist-demo web
FROM scratch AS demo
COPY --from=build /web/dist-demo /

FROM nginxinc/nginx-unprivileged:1.28-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /web/dist /usr/share/nginx/html
EXPOSE 8080
