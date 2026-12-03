#!/usr/bin/env bash
set -euo pipefail
source "${DEV_COMMON:-/usr/local/lib/dev-envs/common.sh}"
dev_defaults
dev_read_state "${VAULT_ROOT}/_state/${ENV_NAME}.env"
for cli in claude codex gemini gh; do
    key="${cli^^}_PROFILE"
    dev_apply_profile "$cli" "${!key}"
done
dev_write_state

local_base="${VAULT_ROOT}/_local/${ENV_NAME}"
mkdir -p "${local_base}/local/bin" "${local_base}/local/share/uv/tools" \
    "${local_base}/local/share/uv/python" "${local_base}/npm-global/bin" \
    "${local_base}/n/bin" "${local_base}/vscode-server" \
    "${VAULT_ROOT}/shared/bin" "${VAULT_ROOT}/shared/npm-global/bin" \
    "${VAULT_ROOT}/shared/skills" "${VAULT_ROOT}/shared/vscode-extensions" \
    "${VAULT_ROOT}/_history/${ENV_NAME}"
dev_link "${local_base}/local" "${DEV_HOME}/.local"
dev_link "${local_base}/vscode-server" "${DEV_HOME}/.vscode-server"
dev_link "${VAULT_ROOT}/shared/vscode-extensions" "${local_base}/vscode-server/extensions"
touch "${VAULT_ROOT}/_history/${ENV_NAME}/.bash_history"
dev_link "${VAULT_ROOT}/_history/${ENV_NAME}/.bash_history" "${DEV_HOME}/.bash_history"
# PATH is set in the image; shells also apply per-environment Node/npm/uv paths.
dev-pkg sync-skills >/dev/null
if [ "${DEV_AUTO_EXTENSIONS:-true}" = true ]; then
    dev-extensions --wait > "${local_base}/vscode-extensions.log" 2>&1 &
fi
exec "$@"
