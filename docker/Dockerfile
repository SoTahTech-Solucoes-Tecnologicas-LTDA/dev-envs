FROM docker:29-cli AS docker-cli
FROM ghcr.io/astral-sh/uv:latest AS uv

FROM mcr.microsoft.com/devcontainers/base:ubuntu-24.04

LABEL description="Ambiente Dev Isolado Multi-Conta (Claude Code, OpenAI Codex, Google Gemini CLI)"

ARG USER_UID=1000
ARG USER_GID=1000
ARG CLAUDE_VERSION=latest
ARG CODEX_VERSION=latest
ARG GEMINI_VERSION=latest
# Match the actual host user, including machines whose UID is not 1000.
RUN if [ "$(id -g vscode)" != "$USER_GID" ]; then \
        if getent group "$USER_GID" >/dev/null; then usermod -g "$USER_GID" vscode; \
        else groupmod -g "$USER_GID" vscode; fi; fi \
    && if [ "$(id -u vscode)" != "$USER_UID" ]; then usermod -u "$USER_UID" vscode; fi \
    && chown -R vscode:$(id -gn vscode) /home/vscode

# Evita prompts interativos durante build
ENV DEBIAN_FRONTEND=noninteractive

# 1. Instala Node.js 22 LTS + Ferramentas essenciais de desenvolvimento e rede
RUN curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
    && apt-get update && apt-get install -y --no-install-recommends \
       nodejs \
       python3 \
       python3-pip \
       python3-venv \
       pipx \
       build-essential \
       git \
       gh \
       curl \
       wget \
       jq \
       ripgrep \
       fd-find \
       tmux \
       htop \
       tree \
       nano \
       vim \
       unzip \
       zip \
       rsync \
       ca-certificates \
       gnupg \
       iputils-ping \
       net-tools \
       lsof \
       procps \
       sqlite3 \
    && rm -rf /var/lib/apt/lists/*

# 2. Configura diretório global do NPM pertencente ao usuário vscode (UID/GID ajustados ao host)
#    Isso permite atualizar ou instalar novos CLIs de dentro do container sem sudo!
ENV NPM_CONFIG_PREFIX=/usr/local/share/npm-global
ENV PATH="/usr/local/share/npm-global/bin:/home/vscode/.local/bin:${PATH}"

RUN mkdir -p /usr/local/share/npm-global \
    && chown -R vscode:$(id -gn vscode) /usr/local/share/npm-global

# 3. Instala os 3 CLIs oficiais como usuário vscode (UID/GID ajustados ao host)
USER vscode
RUN npm install -g \
    "@anthropic-ai/claude-code@${CLAUDE_VERSION}" \
    "@openai/codex@${CODEX_VERSION}" \
    "@google/gemini-cli@${GEMINI_VERSION}"

COPY --from=uv /uv /uvx /usr/local/bin/

# Cliente e plugins pertencem à imagem, sem binários montados do host.
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker-cli /usr/local/libexec/docker/cli-plugins/ /usr/local/lib/docker/cli-plugins/

# 4. Copia os scripts de gerenciamento interno dos CLIs e Entrypoint
USER root
COPY container-scripts/dev-common.sh /usr/local/lib/dev-envs/common.sh
COPY container-scripts/cli-status /usr/local/bin/cli-status
COPY container-scripts/switch-cli /usr/local/bin/switch-cli
COPY container-scripts/cli-run /usr/local/bin/cli-run
COPY container-scripts/cli-profile /usr/local/bin/cli-profile
COPY container-scripts/cli-login /usr/local/bin/cli-login
COPY container-scripts/cli-update /usr/local/bin/cli-update
COPY container-scripts/dev-extensions /usr/local/bin/dev-extensions
COPY container-scripts/dev-pkg /usr/local/bin/dev-pkg
COPY container-scripts/dev-bashrc.sh /etc/profile.d/dev-bashrc.sh
COPY home-links.py /usr/local/lib/dev-envs/home-links.py
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod +x \
    /usr/local/bin/cli-status \
    /usr/local/bin/switch-cli \
    /usr/local/bin/cli-run \
    /usr/local/bin/cli-profile \
    /usr/local/bin/cli-login \
    /usr/local/bin/cli-update \
    /usr/local/bin/dev-extensions \
    /usr/local/bin/dev-pkg \
    /usr/local/bin/entrypoint.sh \
    /etc/profile.d/dev-bashrc.sh \
    && echo '\n# Carrega utilitários de múltiplos CLIs (use-cli, prompt, variáveis)\nif [ -f /etc/profile.d/dev-bashrc.sh ]; then source /etc/profile.d/dev-bashrc.sh; fi' >> /etc/bash.bashrc \
    && echo '\nif [ -f /etc/profile.d/dev-bashrc.sh ]; then source /etc/profile.d/dev-bashrc.sh; fi' >> /home/vscode/.bashrc \
    && chown vscode:$(id -gn vscode) /home/vscode/.bashrc

# 5. Define variáveis padrão de diretórios de configuração (apontando para symlinks gerenciados)
ENV PATH="/home/vscode/.local/bin:/vault/shared/bin:/vault/shared/npm-global/bin:/usr/local/share/npm-global/bin:${PATH}"
ENV CLAUDE_CONFIG_DIR=/home/vscode/.claude
ENV CODEX_HOME=/home/vscode/.codex
ENV GH_CONFIG_DIR=/home/vscode/.config/gh
ENV GIT_CONFIG_GLOBAL=/home/vscode/.gitconfig

USER vscode
WORKDIR /workspace

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
