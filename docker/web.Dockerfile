# MPM web UI (Next.js standalone build).
# Build context: repository root.
FROM node:24-alpine AS deps
WORKDIR /app
COPY frontend/nextjs/package.json frontend/nextjs/package-lock.json ./
RUN npm ci

FROM node:24-alpine AS build
WORKDIR /app
# Where the Next.js server proxies /api/*. Baked in at build time.
ARG BACKEND_INTERNAL_URL=http://api:8000
ENV BACKEND_INTERNAL_URL=${BACKEND_INTERNAL_URL} \
    NEXT_TELEMETRY_DISABLED=1
COPY --from=deps /app/node_modules ./node_modules
COPY frontend/nextjs/ ./
RUN npm run build

FROM node:24-alpine AS runtime
WORKDIR /app
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    HOSTNAME=0.0.0.0 \
    PORT=3000
COPY --from=build --chown=node:node /app/.next/standalone ./
COPY --from=build --chown=node:node /app/.next/static ./.next/static
# Loaded first: appends each visitor's real address to X-Forwarded-For.
COPY --chown=node:node frontend/nextjs/client-address.cjs ./client-address.cjs
USER node
EXPOSE 3000
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
    CMD wget -qO- http://127.0.0.1:3000/ >/dev/null || exit 1
CMD ["node", "--require", "./client-address.cjs", "server.js"]
