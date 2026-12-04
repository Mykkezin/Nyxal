#!/usr/bin/env bash
# Prepare a dedicated VPS image directory accessible to the system libvirt QEMU user.
# No existing storage, VM, pool, or user-home permissions are modified.
set -euo pipefail

fail() { printf 'ERRO: %s\n' "$1" >&2; exit 2; }
need() { command -v "$1" >/dev/null 2>&1 || fail "ferramenta obrigatória ausente: $1"; }

if [[ "${EUID}" -eq 0 ]]; then
    fail "execute como usuário normal; o script usa sudo apenas nas alterações necessárias"
fi

for tool in sudo getent id df awk realpath setfacl getfacl; do
    need "$tool"
done

if ! getent passwd libvirt-qemu >/dev/null; then
    fail "a conta de serviço libvirt-qemu não existe; não vou presumir a identidade do QEMU"
fi

if [[ -n "${NYXOS_VPS_STORAGE:-}" ]]; then
    STORAGE_TARGET="${NYXOS_VPS_STORAGE}"
else
    STORAGE_PARENT="${NYXOS_VPS_STORAGE_ROOT:-/var/lib/libvirt/images}"
    STORAGE_TARGET="${STORAGE_PARENT%/}/nyxos-vps-storage"
fi

[[ "${STORAGE_TARGET}" == /* ]] || fail "o caminho do storage precisa ser absoluto"
[[ "${STORAGE_TARGET}" =~ ^/[A-Za-z0-9._/-]+$ ]] || fail "o caminho do storage contém caracteres não permitidos"
TARGET_NAME="$(basename -- "${STORAGE_TARGET}")"
[[ "${TARGET_NAME}" != "." && "${TARGET_NAME}" != ".." ]] || fail "nome do storage inválido"

PARENT="$(dirname -- "${STORAGE_TARGET}")"
[[ -d "${PARENT}" ]] || fail "o diretório pai precisa existir; não vou criar nem reconfigurar o pool libvirt"
PARENT="$(realpath -e -- "${PARENT}")"
HOME_REAL="$(realpath -e -- "${HOME}")"
STORAGE_TARGET="${PARENT}/${TARGET_NAME}"

case "${STORAGE_TARGET}" in
    "${HOME_REAL}"|"${HOME_REAL}"/*)
        fail "storage dentro da home não é permitido: ${STORAGE_TARGET}"
        ;;
esac

# Validate QEMU traversal before creating or changing anything.
if ! sudo -u libvirt-qemu test -x "${PARENT}"; then
    fail "libvirt-qemu não consegue atravessar ${PARENT}; nenhuma pasta foi criada"
fi

if [[ -e "${STORAGE_TARGET}" || -L "${STORAGE_TARGET}" ]]; then
    fail "o destino já existe; nada será sobrescrito: ${STORAGE_TARGET}. Inspecione-o manualmente"
fi

FREE_KIB="$(df -Pk "${PARENT}" | awk 'NR==2 {print $4}')"
[[ "${FREE_KIB:-}" =~ ^[0-9]+$ ]] || fail "não consegui medir o espaço livre em ${PARENT}"
(( FREE_KIB >= 10 * 1024 * 1024 )) || fail "menos de 10 GiB livres no filesystem: $((FREE_KIB / 1024 / 1024)) GiB"

CONFIG_DIR="${HOME}/.config/nyxal"
for path in "${HOME}/.config" "${CONFIG_DIR}"; do
    [[ ! -L "${path}" ]] || fail "${path} não pode ser um link simbólico"
done
mkdir -p "${CONFIG_DIR}"
[[ -d "${CONFIG_DIR}" && ! -L "${CONFIG_DIR}" ]] || fail "diretório de configuração inválido"
chmod 700 "${CONFIG_DIR}"

ENV_FILE="${CONFIG_DIR}/nyxal.env"
if [[ -L "${ENV_FILE}" || ( -e "${ENV_FILE}" && ! -f "${ENV_FILE}" ) ]]; then
    fail "${ENV_FILE} precisa ser um arquivo regular, não um link"
fi

printf '%s\n' 'NyxOS VPS — preparação do storage do libvirt'
printf 'Diretório pai: %s\n' "${PARENT}"
printf 'Novo storage:  %s\n' "${STORAGE_TARGET}"
printf 'Conta QEMU:    libvirt-qemu (%s)\n' "$(id -gn libvirt-qemu)"
printf 'Espaço livre:  %s GiB\n' "$((FREE_KIB / 1024 / 1024))"
printf 'ACL será aplicada somente ao novo diretório; a home não será alterada.\n'
printf 'O pool VPS existente e quaisquer discos/domínios não serão modificados.\n'
read -r -p "Prosseguir? Digite 's' para confirmar [s/N]: " ANSWER
[[ "${ANSWER}" == "s" || "${ANSWER}" == "S" || "${ANSWER}" == "sim" || "${ANSWER}" == "SIM" ]] || {
    printf '%s\n' "Cancelado; nenhuma alteração foi feita."
    exit 0
}

QEMU_GROUP="$(id -gn libvirt-qemu)"
sudo mkdir -m 0700 -- "${STORAGE_TARGET}"
sudo chown "$(id -un):${QEMU_GROUP}" -- "${STORAGE_TARGET}"
sudo chmod 2770 -- "${STORAGE_TARGET}"
if ! sudo setfacl -m 'u:libvirt-qemu:rwx,d:u:libvirt-qemu:rwx' -- "${STORAGE_TARGET}"; then
    fail "ACL não aplicada; o diretório foi mantido para inspeção: ${STORAGE_TARGET}"
fi
if ! sudo -u libvirt-qemu test -r "${STORAGE_TARGET}" ||
   ! sudo -u libvirt-qemu test -w "${STORAGE_TARGET}" ||
   ! sudo -u libvirt-qemu test -x "${STORAGE_TARGET}"; then
    fail "libvirt-qemu ainda não consegue ler, gravar e atravessar o novo storage"
fi

# Update only NYXOS_VPS_STORAGE, preserving unrelated credentials and settings.
TMP_ENV="$(mktemp "${ENV_FILE}.tmp.XXXXXX")"
trap 'rm -f -- "${TMP_ENV:-}"' EXIT
chmod 600 "${TMP_ENV}"
if [[ -f "${ENV_FILE}" ]]; then
    awk -F= '$1 != "NYXOS_VPS_STORAGE" { print }' "${ENV_FILE}" > "${TMP_ENV}"
fi
printf 'NYXOS_VPS_STORAGE=%s\n' "${STORAGE_TARGET}" >> "${TMP_ENV}"
chmod 600 "${TMP_ENV}"
mv -f -- "${TMP_ENV}" "${ENV_FILE}"
trap - EXIT

printf '\nStorage preparado. ACL resultante:\n'
getfacl -cp "${STORAGE_TARGET}"
printf '\nPróximos passos:\n'
printf '  bash deploy/vps/preparar_base_ubuntu.sh\n'
printf '  systemctl --user restart nyxal-api.service\n'
printf '\nA API lê NYXOS_VPS_STORAGE de %s ao iniciar.\n' "${ENV_FILE}"
