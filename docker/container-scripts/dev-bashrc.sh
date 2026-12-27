#!/usr/bin/env bash
# Loaded by interactive and login Bash sessions inside the container.
if [ -n "${_DEV_MULTI_CLI_LOADED:-}" ]; then return 0; fi
_DEV_MULTI_CLI_LOADED=1
source "${DEV_COMMON:-/usr/local/lib/dev-envs/common.sh}"
dev_defaults
export NPM_CONFIG_PREFIX="${VAULT_ROOT}/_local/${ENV_NAME}/npm-global"
export NPM_CONFIG_CACHE="${NPM_CONFIG_CACHE:-${VAULT_ROOT}/shared/cache/npm}"
export PNPM_HOME="${VAULT_ROOT}/_local/${ENV_NAME}/pnpm"
export npm_config_store_dir="${npm_config_store_dir:-${VAULT_ROOT}/shared/cache/pnpm}"
export PNPM_STORE_DIR="${PNPM_STORE_DIR:-${VAULT_ROOT}/shared/cache/pnpm}"
export N_PREFIX="${VAULT_ROOT}/_local/${ENV_NAME}/n"
export UV_TOOL_DIR="${DEV_HOME}/.local/share/uv/tools"
export UV_TOOL_BIN_DIR="${DEV_HOME}/.local/bin"
export UV_PYTHON_INSTALL_DIR="${DEV_HOME}/.local/share/uv/python"
export UV_CACHE_DIR="${UV_CACHE_DIR:-${VAULT_ROOT}/shared/cache/uv}"
export UV_LINK_MODE="${UV_LINK_MODE:-copy}"
export PIP_CACHE_DIR="${PIP_CACHE_DIR:-${VAULT_ROOT}/shared/cache/pip}"
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-${VAULT_ROOT}/shared/cache/ms-playwright}"
export MISE_CACHE_DIR="${MISE_CACHE_DIR:-${VAULT_ROOT}/shared/cache/mise}"
export GOMODCACHE="${GOMODCACHE:-${VAULT_ROOT}/shared/cache/go/mod}"
export CARGO_HOME="${CARGO_HOME:-${VAULT_ROOT}/_local/${ENV_NAME}/cargo}"
export RUSTUP_HOME="${RUSTUP_HOME:-${VAULT_ROOT}/_local/${ENV_NAME}/rustup}"
export PATH="${DEV_HOME}/.local/bin:${NPM_CONFIG_PREFIX}/bin:${PNPM_HOME}:${N_PREFIX}/bin:${CARGO_HOME}/bin:${VAULT_ROOT}/shared/bin:${VAULT_ROOT}/shared/pnpm:${VAULT_ROOT}/shared/npm-global/bin:/usr/local/share/npm-global/bin:${PATH}"
export CLAUDE_CONFIG_DIR="${CLAUDE_CONFIG_DIR:-${DEV_HOME}/.claude}"
export CODEX_HOME="${CODEX_HOME:-${DEV_HOME}/.codex}"
export GH_CONFIG_DIR="${GH_CONFIG_DIR:-${DEV_HOME}/.config/gh}"
export GIT_CONFIG_GLOBAL="${GIT_CONFIG_GLOBAL:-${DEV_HOME}/.gitconfig}"
if [ -z "${GIT_SSH_COMMAND:-}" ]; then
    printf -v GIT_SSH_COMMAND 'ssh -F /dev/null -o IdentityAgent=none -o IdentitiesOnly=yes -i %q' "${DEV_HOME}/.ssh/id_ed25519"
    export GIT_SSH_COMMAND
fi
export HISTSIZE=10000 HISTFILESIZE=20000
shopt -s histappend
alias global-npm='dev-pkg global npm'
alias local-npm='dev-pkg local npm'
alias global-pnpm='dev-pkg global pnpm'
alias local-pnpm='dev-pkg local pnpm'
alias global-uv='dev-pkg global uv'
alias local-uv='dev-pkg local uv'

use-cli() {
    local cli="${1:-status}" profile="${2:-}" variable
    if [ "$cli" = status ]; then cli-status; return; fi
    if [ "$cli" = reset ]; then
        export CLAUDE_CONFIG_DIR="${DEV_HOME}/.claude" CODEX_HOME="${DEV_HOME}/.codex"
        export GH_CONFIG_DIR="${DEV_HOME}/.config/gh" GIT_CONFIG_GLOBAL="${DEV_HOME}/.gitconfig"
        : # agy uses the persistent home link
        printf -v GIT_SSH_COMMAND 'ssh -F /dev/null -o IdentityAgent=none -o IdentitiesOnly=yes -i %q' "${DEV_HOME}/.ssh/id_ed25519"
        export GIT_SSH_COMMAND
        return
    fi
    cli="$(dev_cli "$cli")" || return 1
    if [ "$profile" = reset ]; then
        case "$cli" in
            claude) export CLAUDE_CONFIG_DIR="${DEV_HOME}/.claude" ;;
            codex) export CODEX_HOME="${DEV_HOME}/.codex" ;;
            agy) : ;; # agy uses the persistent home link
            gh)
                export GH_CONFIG_DIR="${DEV_HOME}/.config/gh" GIT_CONFIG_GLOBAL="${DEV_HOME}/.gitconfig"
                printf -v GIT_SSH_COMMAND 'ssh -F /dev/null -o IdentityAgent=none -o IdentitiesOnly=yes -i %q' "${DEV_HOME}/.ssh/id_ed25519"
                export GIT_SSH_COMMAND
                ;;
        esac
        return
    fi
    dev_name "$profile" || return 1
    if [ ! -d "${VAULT_ROOT}/${cli}/${profile}" ]; then echo 'Perfil ausente.' >&2; return 1; fi
    dev_profile_context "$cli" "$profile"
}

proj() {
    local request="${1:-}"
    if [ -z "$request" ]; then
        find /workspace /ext -mindepth 1 -maxdepth 1 -type d 2>/dev/null || true
        return
    fi
    case "/${request}/" in *'/../'*) echo 'Caminho inválido.' >&2; return 1 ;; esac
    if [ -d "/ext/${request}" ]; then cd "/ext/${request}" || return 1
    else mkdir -p "/workspace/${request}" && cd "/workspace/${request}" || return 1; fi
}

_dev_prompt() {
    local cli path badge="${ENV_NAME}"
    # Follow links on every prompt, so persistent switches appear in new commands.
    for cli in claude codex agy gh; do
        case "$cli" in
            claude) path="${CLAUDE_CONFIG_DIR}" ;;
            codex) path="${CODEX_HOME}" ;;
            agy) path="${DEV_HOME}/.gemini" ;;
            gh) path="${GH_CONFIG_DIR}" ;;
        esac
        path="$(readlink -f "$path")"
        [ "$cli" != agy ] || path="${path%/.gemini}"
        badge+=" ${cli}:${path##*/}"
    done
    PS1="[${badge}] \w\$ "
}
if [[ $- == *i* ]]; then PROMPT_COMMAND=_dev_prompt; fi
