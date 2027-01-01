# --- bgutil PO-token provider (script mode, bina cookies try) ---
FROM node:22-slim AS bgutil-build
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates python3 make g++ \
    && rm -rf /var/lib/apt/lists/*
RUN git clone --depth 1 --single-branch --branch 2.0.2 \
      https://github.com/Brainicism/bgutil-ytdlp-pot-provider.git /bgutil \
    && cd /bgutil/server && npm ci && npx tsc && npm prune --omit=dev

FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
      ffmpeg ca-certificates libcairo2 libpango-1.0-0 libjpeg62-turbo libgif7 librsvg2-2 \
    && rm -rf /var/lib/apt/lists/*
# Node 22 binary (bgutil script + yt-dlp JS challenge ke liye)
COPY --from=node:22-slim /usr/local/bin/node /usr/local/bin/node
COPY --from=bgutil-build /bgutil/server /opt/bgutil/server
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py retro.html ./
CMD ["python", "bot.py"]
