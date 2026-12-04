#!/usr/bin/env bash
# Shared primitives; configuration files contain data, never executable shell.
VAULT_ROOT="${VAULT_ROOT:-/vault}"
DEV_HOME="${DEV_HOME:-/home/vscode}"
umask 077

dev_name() {
    [[ "${1:-}" =~ ^[a-z][a-z0-9-]{0,39}$ ]] || {
        echo 'Nome inválido: use letras minúsculas, números e hífens, começando com letra.' >&2
        return 1
    }
}

dev_cli() {
    case "${1:-}" in
        claude|codex|agy|gh) printf '%s\n' "$1" ;;
        git|github) printf 'gh\n' ;;
        *) echo 'CLI inválida: use claude, codex, agy ou gh.' >&2; return 1 ;;
    esac
}

dev_read_state() {
    local file="$1" key value
    [ -f "$file" ] || return 0
    while IFS='=' read -r key value || [ -n "$key" ]; do
        [ -n "$key" ] || continue
        [ "$key" != GEMINI_PROFILE ] || key=AGY_PROFILE
        case "$key" in
            CLAUDE_PROFILE|CODEX_PROFILE|AGY_PROFILE|GH_PROFILE)
                dev_name "$value" || return 1
                printf -v "$key" '%s' "$value"
                ;;
            *) echo "Estado inválido: ${file}" >&2; return 1 ;;
        esac
    done < "$file"
}

dev_defaults() {
    ENV_NAME="${ENV_NAME:-dev}"
    dev_name "$ENV_NAME" || return 1
    CLAUDE_PROFILE="${CLAUDE_PROFILE:-main}"
    CODEX_PROFILE="${CODEX_PROFILE:-main}"
    AGY_PROFILE="${AGY_PROFILE:-main}"
    GH_PROFILE="${GH_PROFILE:-main}"
    local profile
    for profile in "$CLAUDE_PROFILE" "$CODEX_PROFILE" "$AGY_PROFILE" "$GH_PROFILE"; do
        dev_name "$profile" || return 1
    done
}

dev_write_state() {
    local file="${VAULT_ROOT}/_state/${ENV_NAME}.env" temp
    mkdir -p "${VAULT_ROOT}/_state"
    temp="$(mktemp "${file}.XXXXXX")"
    printf 'CLAUDE_PROFILE=%s\nCODEX_PROFILE=%s\nAGY_PROFILE=%s\nGH_PROFILE=%s\n' \
        "$CLAUDE_PROFILE" "$CODEX_PROFILE" "$AGY_PROFILE" "$GH_PROFILE" > "$temp"
    mv -f "$temp" "$file"
}

dev_link() {
    local target="$1" link="$2"
    mkdir -p "$(dirname "$link")"
    if [ -e "$link" ] && [ ! -L "$link" ]; then
        if [ -e "${link}.pre-dev-envs" ]; then
            echo "Já existe backup de ${link}; verifique-o antes de continuar." >&2
            return 1
        fi
        mv "$link" "${link}.pre-dev-envs"
    fi
    ln -sfnT "$target" "$link"
}

dev_ensure_profile() {
    local cli="$1" profile="$2" file
    dev_cli "$cli" >/dev/null && dev_name "$profile" || return 1
    mkdir -p "${VAULT_ROOT}/${cli}/${profile}"
    if [ "$cli" = agy ]; then
        mkdir -p "${VAULT_ROOT}/agy/${profile}/.gemini"
    elif [ "$cli" = gh ]; then
        file="${VAULT_ROOT}/gh/${profile}/.gitconfig"
        if [ ! -f "$file" ]; then
            git config --file "$file" --add 'credential.https://github.com.helper' ''
            git config --file "$file" --add 'credential.https://github.com.helper' '!gh auth git-credential'
            git config --file "$file" --add 'credential.https://gist.github.com.helper' ''
            git config --file "$file" --add 'credential.https://gist.github.com.helper' '!gh auth git-credential'
        fi
    fi
}

dev_apply_profile() {
    local cli="$1" profile="$2"
    dev_ensure_profile "$cli" "$profile" || return 1
    case "$cli" in
        claude) dev_link "${VAULT_ROOT}/claude/${profile}" "${DEV_HOME}/.claude" ;;
        codex) dev_link "${VAULT_ROOT}/codex/${profile}" "${DEV_HOME}/.codex" ;;
        agy) dev_link "${VAULT_ROOT}/agy/${profile}/.gemini" "${DEV_HOME}/.gemini" ;;
        gh)
            dev_link "${VAULT_ROOT}/gh/${profile}" "${DEV_HOME}/.config/gh"
            dev_link "${VAULT_ROOT}/gh/${profile}/.gitconfig" "${DEV_HOME}/.gitconfig"
            mkdir -p "${VAULT_ROOT}/ssh/${profile}"
            chmod 700 "${VAULT_ROOT}/ssh/${profile}"
            dev_link "${VAULT_ROOT}/ssh/${profile}" "${DEV_HOME}/.ssh"
            ;;
    esac
}

dev_profile_context() {
    local cli="$1" profile="$2"
    case "$cli" in
        claude) export CLAUDE_CONFIG_DIR="${VAULT_ROOT}/claude/${profile}"; unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_CODE_OAUTH_TOKEN ;;
        codex) export CODEX_HOME="${VAULT_ROOT}/codex/${profile}"; unset OPENAI_API_KEY CODEX_API_KEY ;;
        agy)
            # The native TUI resolves ~/.gemini; unlike ACP it has no directory flag.
            # Refuse a temporary selection that the CLI would silently ignore.
            if [ "$(readlink -f "${DEV_HOME}/.gemini")" != "${VAULT_ROOT}/agy/${profile}/.gemini" ]; then
                echo 'Para trocar a conta agy, use switch-cli agy PERFIL e reabra o CLI.' >&2
                return 1
            fi
            export AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1
            unset GEMINI_API_KEY GOOGLE_API_KEY GOOGLE_APPLICATION_CREDENTIALS
            ;;
        gh)
            export GH_CONFIG_DIR="${VAULT_ROOT}/gh/${profile}"
            export GIT_CONFIG_GLOBAL="${VAULT_ROOT}/gh/${profile}/.gitconfig"
            unset GH_TOKEN GITHUB_TOKEN
            export GIT_SSH_COMMAND='ssh -F /dev/null -o IdentityAgent=none -o IdentitiesOnly=yes -o IdentityFile=none'
            if [ -f "${VAULT_ROOT}/ssh/${profile}/id_ed25519" ]; then
                printf -v GIT_SSH_COMMAND 'ssh -F /dev/null -i %q -o IdentitiesOnly=yes' "${VAULT_ROOT}/ssh/${profile}/id_ed25519"
                export GIT_SSH_COMMAND
            fi
            ;;
    esac
}
