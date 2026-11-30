FROM mcr.microsoft.com/playwright:v1.64.1-noble@sha256:2f05f8a734509a7b3f26a912639488ee08f58a7b292d14d62271bcff9038768f

WORKDIR /opt/nix-verify
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
USER pwuser
ENTRYPOINT ["node", "node_modules/playwright-core/cli.js", "run-server"]
