#!/usr/bin/env bash
set -euo pipefail
source "${DEV_COMMON:-/usr/local/lib/dev-envs/common.sh}"
dev_defaults
dev_read_state "${VAULT_ROOT}/_state/${ENV_NAME}.env"
for cli in claude codex agy gh; do
    key="${cli^^}_PROFILE"
    dev_apply_profile "$cli" "${!key}"
done
dev_write_state
if [ -n "${DEV_COMPAT_HOME:-}" ]; then
    [[ "$DEV_COMPAT_HOME" =~ ^/home/[A-Za-z0-9_-]+$ ]] && [ "$DEV_COMPAT_HOME" != "$DEV_HOME" ] || {
        echo 'Caminho de compatibilidade inválido.' >&2; exit 1;
    }
    if [ -e "$DEV_COMPAT_HOME" ] && [ ! -L "$DEV_COMPAT_HOME" ]; then
        echo 'O caminho de compatibilidade já contém uma pasta real.' >&2; exit 1
    fi
    sudo ln -sfnT "$DEV_HOME" "$DEV_COMPAT_HOME"
fi

local_base="${VAULT_ROOT}/_local/${ENV_NAME}"
mkdir -p "${local_base}/local/bin" "${local_base}/local/share/uv/tools" \
    "${local_base}/local/share/uv/python" "${local_base}/npm-global/bin" \
    "${local_base}/pnpm" "${local_base}/n/bin" "${local_base}/vscode-server" \
    "${VAULT_ROOT}/shared/bin" "${VAULT_ROOT}/shared/npm-global/bin" \
    "${VAULT_ROOT}/shared/pnpm" "${VAULT_ROOT}/shared/skills" \
    "${VAULT_ROOT}/shared/vscode-extensions" "${VAULT_ROOT}/shared/cache/uv" \
    "${VAULT_ROOT}/shared/cache/pip" "${VAULT_ROOT}/shared/cache/npm" \
    "${VAULT_ROOT}/shared/cache/pnpm" "${VAULT_ROOT}/shared/cache/ms-playwright" \
    "${VAULT_ROOT}/_history/${ENV_NAME}"
dev_link "${local_base}/local" "${DEV_HOME}/.local"
dev_link "${local_base}/vscode-server" "${DEV_HOME}/.vscode-server"
dev_link "${VAULT_ROOT}/shared/vscode-extensions" "${local_base}/vscode-server/extensions"
touch "${VAULT_ROOT}/_history/${ENV_NAME}/.bash_history"
dev_link "${VAULT_ROOT}/_history/${ENV_NAME}/.bash_history" "${DEV_HOME}/.bash_history"
# PATH is set in the image; shells also apply per-environment Node/npm/uv paths.
python3 "${DEV_HOME_LINKS_SCRIPT:-/usr/local/lib/dev-envs/home-links.py}"
dev-pkg sync-skills >/dev/null
tmp_clean_age="${DEV_TMP_CLEAN_AGE_HOURS:-72}"
case "${tmp_clean_age,,}" in
    0|0h|off|false|disabled) ;;
    *)
        tmp_clean_bin="${DEV_TMP_CLEAN_SCRIPT:-$(command -v dev-tmp-clean 2>/dev/null || true)}"
        if [ -n "$tmp_clean_bin" ] && [ -x "$tmp_clean_bin" ]; then
            "$tmp_clean_bin" --root "${DEV_TMP_ROOT:-/tmp}" --max-age-hours "$tmp_clean_age" >/dev/null 2>&1 || true
        fi
        ;;
esac
if [ "${DEV_AUTO_EXTENSIONS:-true}" = true ]; then
    dev-extensions --wait > "${local_base}/vscode-extensions.log" 2>&1 &
fi
exec "$@"
