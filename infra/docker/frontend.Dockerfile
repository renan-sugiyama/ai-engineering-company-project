FROM node:22-alpine

WORKDIR /workspace
ARG APP_DIR
COPY packages/telemetry ./packages/telemetry
COPY ${APP_DIR}/package*.json ./${APP_DIR}/
RUN npm ci --prefix "${APP_DIR}" \
  && sha256sum "${APP_DIR}/package.json" "${APP_DIR}/package-lock.json" | sha256sum | cut -d ' ' -f 1 > "${APP_DIR}/node_modules/.compose-dependencies-hash"