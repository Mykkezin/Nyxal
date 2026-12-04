#!/usr/bin/env bash
set -euo pipefail

# Read only the one non-secret storage setting from the systemd EnvironmentFile.
# Never source a file that may also contain API tokens.
ENV_FILE="${HOME}/.config/nyxal/nyxal.env"
if [[ -z "${NYXOS_VPS_STORAGE:-}" && -f "${ENV_FILE}" && ! -L "${ENV_FILE}" ]]; then
    CONFIGURED_STORAGE="$(awk -F= '$1 == "NYXOS_VPS_STORAGE" { value = substr($0, index($0, "=") + 1) } END { print value }' "${ENV_FILE}")"
    if [[ -n "${CONFIGURED_STORAGE}" ]]; then
        NYXOS_VPS_STORAGE="${CONFIGURED_STORAGE}"
    fi
fi

STORAGE="${NYXOS_VPS_STORAGE:-/var/lib/libvirt/images/nyxos-vps-storage}"
if [[ ! "${STORAGE}" =~ ^/[A-Za-z0-9._/-]+$ ]]; then
    echo "ERRO: caminho de NYXOS_VPS_STORAGE inválido; use caminho absoluto sem espaços." >&2
    exit 1
fi
URL="${NYXOS_VPS_BASE_IMAGE_URL:-https://cloud-images.ubuntu.com/releases/noble/release/ubuntu-24.04-server-cloudimg-amd64.img}"
TARGET="${STORAGE}/ubuntu-24.04-server-cloudimg-amd64.img"
BASE_URL="${URL%/*}"
SUMS_URL="${NYXOS_VPS_SHA256SUMS_URL:-${BASE_URL}/SHA256SUMS}"
FILENAME="$(basename -- "${TARGET}")"
SIDECAR="${TARGET}.sha256"

for tool in sha256sum awk mktemp mv setfacl getent sudo realpath; do
    if ! command -v "${tool}" >/dev/null 2>&1; then
        echo "ERRO: ferramenta obrigatória ausente: ${tool}" >&2
        exit 1
    fi
done
if ! command -v curl >/dev/null 2>&1 && ! command -v wget >/dev/null 2>&1; then
    echo "ERRO: curl ou wget é necessário." >&2
    exit 1
fi
if ! getent passwd libvirt-qemu >/dev/null; then
    echo "ERRO: a conta libvirt-qemu não existe." >&2
    exit 1
fi

if [[ ! -d "${STORAGE}" || -L "${STORAGE}" ]]; then
    echo "ERRO: storage VPS ainda não foi preparado ou é um link simbólico: ${STORAGE}" >&2
    echo "Execute primeiro: bash deploy/vps/preparar_storage_vps.sh" >&2
    exit 1
fi
STORAGE="$(realpath -e -- "${STORAGE}")"
TARGET="${STORAGE}/${FILENAME}"
SIDECAR="${TARGET}.sha256"
if ! sudo -u libvirt-qemu test -x "${STORAGE}"; then
    echo "ERRO: libvirt-qemu não consegue atravessar ${STORAGE}; corrija as ACLs antes do download." >&2
    exit 1
fi

# Never write through a pre-existing symlink or special file in the shared directory.
for path in "${TARGET}" "${SIDECAR}"; do
    if [[ -L "${path}" ]]; then
        echo "ERRO: destino não pode ser link simbólico: ${path}" >&2
        exit 1
    fi
done
if [[ -e "${TARGET}" && ! -f "${TARGET}" ]]; then
    echo "ERRO: o destino da imagem existe e não é arquivo regular: ${TARGET}" >&2
    exit 1
fi
if [[ -e "${SIDECAR}" && ! -f "${SIDECAR}" ]]; then
    echo "ERRO: o sidecar SHA-256 existe e não é arquivo regular: ${SIDECAR}" >&2
    exit 1
fi

# QEMU can write to the shared storage directory. Download only in a private
# staging directory (0700) so it cannot plant a symlink at a temporary filename.
STAGING_DIR="$(mktemp -d "${STORAGE}/.nyxos-vps-download.XXXXXX")"
chmod 0700 "${STAGING_DIR}"
SUMS_TMP="${STAGING_DIR}/SHA256SUMS"
IMAGE_TMP="${STAGING_DIR}/${FILENAME}"
SIDECAR_TMP="${STAGING_DIR}/${FILENAME}.sha256"
trap 'rm -rf -- "${STAGING_DIR}"' EXIT

download() {
    local url="$1"
    local destination="$2"
    if command -v curl >/dev/null 2>&1; then
        curl -fL --retry 3 --retry-delay 2 --connect-timeout 20 -o "${destination}" "${url}"
    else
        wget --tries=3 --timeout=20 -O "${destination}" "${url}"
    fi
}

verify_sha256() {
    local file="$1"
    local expected="$2"
    local actual
    actual="$(sha256sum "${file}" | awk '{print $1}')"
    if [[ "${actual}" != "${expected}" ]]; then
        echo "ERRO: hash SHA-256 não confere para ${file}." >&2
        echo "Esperado: ${expected}" >&2
        echo "Obtido:   ${actual}" >&2
        return 1
    fi
    printf '%s  %s\\n' "${expected}" "${FILENAME}" > "${SIDECAR_TMP}"
    chmod 0600 "${SIDECAR_TMP}"
    echo "SHA-256 OK: ${actual}"
}

publish_sidecar() {
    # The private staging file is atomically renamed into the shared directory.
    mv -fT -- "${SIDECAR_TMP}" "${SIDECAR}"
    setfacl -m 'u:libvirt-qemu:r--' -- "${SIDECAR}"
    if ! sudo -u libvirt-qemu test -r "${SIDECAR}"; then
        echo "ERRO: libvirt-qemu não consegue ler o sidecar SHA-256." >&2
        return 1
    fi
}

echo "Obtendo a lista SHA-256 oficial:"
echo "  ${SUMS_URL}"
download "${SUMS_URL}" "${SUMS_TMP}"

EXPECTED="$(awk -v file="${FILENAME}" '($2 == "*" file || $2 == file) { print $1; exit }' "${SUMS_TMP}")"
if [[ ! "${EXPECTED}" =~ ^[[:xdigit:]]{64}$ ]]; then
    echo "ERRO: SHA-256 de ${FILENAME} não encontrado na lista oficial; nenhuma imagem foi instalada." >&2
    exit 1
fi

if [[ -f "${TARGET}" ]]; then
    echo "Imagem base já existe; verificando contra a lista oficial atual:"
    if verify_sha256 "${TARGET}" "${EXPECTED}"; then
        # Repair only the read ACL for the verified base image; never replace it.
        setfacl -m 'u:libvirt-qemu:r--' -- "${TARGET}"
        if ! sudo -u libvirt-qemu test -r "${TARGET}"; then
            echo "ERRO: libvirt-qemu não consegue ler a imagem base verificada." >&2
            exit 2
        fi
        publish_sidecar
        echo "Imagem base Ubuntu 24.04 verificada:"
        echo "  ${TARGET}"
        exit 0
    fi
    echo "A imagem existente foi preservada sem alteração. Se for antiga, mova-a manualmente após decidir se deseja substituí-la." >&2
    exit 2
fi

echo "Baixando imagem base oficial (o arquivo atual tem aproximadamente 600 MB):"
echo "  ${URL}"
download "${URL}" "${IMAGE_TMP}"

if ! verify_sha256 "${IMAGE_TMP}" "${EXPECTED}"; then
    exit 2
fi

# Atomic rename replaces a directory entry; it never follows a target symlink.
mv -fT -- "${IMAGE_TMP}" "${TARGET}"
setfacl -m 'u:libvirt-qemu:r--' -- "${TARGET}"
if ! sudo -u libvirt-qemu test -r "${TARGET}"; then
    echo "ERRO: libvirt-qemu não consegue ler a imagem base verificada." >&2
    exit 2
fi
publish_sidecar

echo "Imagem base Ubuntu 24.04 preparada e verificada por SHA-256:"
echo "  ${TARGET}"
echo "Hash registrado em:"
echo "  ${SIDECAR}"
