# ─────────────── asset build stage ───────────────
# Node exists only here. It minifies the frontend and writes .gz/.br siblings; the runtime image
# below copies the result and contains neither Node nor node_modules.
FROM node:22-slim AS assets
WORKDIR /build
COPY package.json package-lock.json ./
# Not --omit=optional: esbuild ships its platform binary (@esbuild/linux-x64) as an OPTIONAL
# dependency, so omitting them installs an esbuild that cannot run and fails this stage.
RUN npm ci --no-audit --no-fund
COPY assets ./assets
COPY frontend/static ./frontend/static
COPY scripts/build_assets.mjs ./scripts/build_assets.mjs
RUN node scripts/build_assets.mjs

# ─────────────── runtime ───────────────
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# Replace the frontend sources with the minified, precompressed build. COPY merges, so images,
# fonts and anything the build stage skipped stay as they came from the context. app/core/assets.py
# hashes whatever is on disk, so ?v=<hash> becomes the hash of the minified bytes with no code
# change, and PrecompressedStaticFiles finds the .br/.gz siblings beside them.
COPY --from=assets /build/build/assets ./assets
COPY --from=assets /build/build/frontend/static ./frontend/static
RUN groupadd --system --gid 10001 solar91 \
    && useradd --system --uid 10001 --gid solar91 --no-create-home solar91
USER 10001:10001
EXPOSE 8000
CMD ["sh", "scripts/render_start.sh"]
