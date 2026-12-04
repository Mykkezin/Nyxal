#!/usr/bin/env python3
from __future__ import annotations

import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent
STORAGE_HELPER = ROOT / "deploy" / "vps" / "preparar_storage_vps.sh"
BASE_HELPER = ROOT / "deploy" / "vps" / "preparar_base_ubuntu.sh"
INSTALLER = ROOT / "deploy" / "vps" / "instalar_nyxos_vps.sh"
VPS_MODULE = ROOT / "nixal_vps.py"


class TesteStorageVpsLibvirt(unittest.TestCase):
    def test_scripts_shell_de_storage_passam_bash_n(self) -> None:
        for script in (STORAGE_HELPER, BASE_HELPER, INSTALLER):
            with self.subTest(script=script.name):
                result = subprocess.run(
                    ["bash", "-n", str(script)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, msg=result.stderr)

    def test_helper_exige_conta_qemu_e_verifica_travessia_do_pai(self) -> None:
        source = STORAGE_HELPER.read_text(encoding="utf-8")
        self.assertIn("getent passwd libvirt-qemu", source)
        self.assertIn('sudo -u libvirt-qemu test -x "${PARENT}"', source)
        self.assertIn('sudo -u libvirt-qemu test -r "${STORAGE_TARGET}"', source)
        self.assertIn('sudo -u libvirt-qemu test -w "${STORAGE_TARGET}"', source)

    def test_helper_confirma_antes_de_criar_e_aplica_acl_restrita(self) -> None:
        source = STORAGE_HELPER.read_text(encoding="utf-8")
        confirm = source.index('read -r -p "Prosseguir? Digite')
        create = source.index('sudo mkdir -m 0700 -- "${STORAGE_TARGET}"')
        chown = source.index('sudo chown "$(id -un):${QEMU_GROUP}"')
        mode = source.index('sudo chmod 3770 -- "${STORAGE_TARGET}"')
        acl = source.index("sudo setfacl -m")
        self.assertLess(confirm, create)
        self.assertLess(create, chown)
        self.assertLess(chown, mode)
        self.assertLess(mode, acl)
        self.assertNotIn("chmod 777", source)
        self.assertNotIn("chown -R", source)
        self.assertNotIn("virsh pool-edit", source)
        self.assertIn('"${HOME_REAL}"|"${HOME_REAL}"/*', source)

    def test_helper_preserva_outras_configuracoes_do_arquivo_env(self) -> None:
        source = STORAGE_HELPER.read_text(encoding="utf-8")
        self.assertIn('awk -F= \'$1 != "NYXOS_VPS_STORAGE" { print }\'', source)
        self.assertIn('NYXOS_VPS_STORAGE=%s', source)
        self.assertIn('chmod 600 "${TMP_ENV}"', source)

    def test_backend_e_download_usam_o_mesmo_storage_padrao(self) -> None:
        backend = VPS_MODULE.read_text(encoding="utf-8")
        base = BASE_HELPER.read_text(encoding="utf-8")
        expected = "/var/lib/libvirt/images/nyxos-vps-storage"
        self.assertIn(f'"{expected}"', backend)
        self.assertIn(f'NYXOS_VPS_STORAGE:-{expected}', base)

    def test_download_exige_storage_preparado_e_nao_cria_diretorio_sem_acl(self) -> None:
        source = BASE_HELPER.read_text(encoding="utf-8")
        self.assertIn('[[ ! -d "${STORAGE}" || -L "${STORAGE}" ]]', source)
        self.assertIn('sudo -u libvirt-qemu test -x "${STORAGE}"', source)
        self.assertIn("preparar_storage_vps.sh", source)
        self.assertNotIn('mkdir -p "${STORAGE}"', source)

    def test_instalador_instala_dependencia_acl(self) -> None:
        source = INSTALLER.read_text(encoding="utf-8")
        self.assertIn("acl", source)

    def test_matriz_minima_reflete_todas_as_entradas(self) -> None:
        matrix = (ROOT / ".github" / "matriz-validacao-raiz.txt").read_text(encoding="utf-8")
        workflow = (ROOT / ".github" / "workflows" / "nyxal-root-test-matrix.yml").read_text(encoding="utf-8")
        count = len([line for line in matrix.splitlines() if line.strip()])
        self.assertEqual(count, 107)
        self.assertIn("minimo=107", workflow)

    def test_downloader_usa_staging_privado_e_publicacao_atomica(self) -> None:
        source = (ROOT / "deploy" / "vps" / "preparar_base_ubuntu.sh").read_text(encoding="utf-8")
        self.assertIn('mktemp -d "${STORAGE}/.nyxos-vps-download.XXXXXX"', source)
        self.assertIn('chmod 0700 "${STAGING_DIR}"', source)
        self.assertIn('mv -fT -- "${IMAGE_TMP}" "${TARGET}"', source)
        self.assertIn("setfacl -m 'u:libvirt-qemu:r--'", source)
        self.assertNotIn('IMAGE_TMP="${TARGET}.part"', source)
        self.assertNotIn('SUMS_TMP="${STORAGE}/.SHA256SUMS.$"', source)

    def test_instalador_informa_o_helper_sem_criar_storage_na_home(self) -> None:
        source = INSTALLER.read_text(encoding="utf-8")
        self.assertIn("deploy/vps/preparar_storage_vps.sh", source)
        self.assertIn("deploy/vps/preparar_base_ubuntu.sh", source)
        self.assertNotIn('mkdir -p "${HOME}/NyxOS/VPS"', source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
