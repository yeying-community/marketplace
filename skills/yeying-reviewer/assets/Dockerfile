# Build in the assets directory, inspect and pin the resulting local image ID.
FROM node:22-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends python3 ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && npm install -g @openai/codex@0.180.0 @anthropic-ai/claude-code@2.1.328 \
    && codex --version && claude --version
USER 65534:65534
