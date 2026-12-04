#!/usr/bin/env python3
from __future__ import annotations

import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nixal_vps import VpsNyxOS


def _ssh_string(value: bytes) -> bytes:
    return len(value).to_bytes(4, "big") + value


def _ed25519_fixture() -> str:
    blob = _ssh_string(b"ssh-ed25519") + _ssh_string(bytes(range(32)))
    return "ssh-ed25519 " + base64.b64encode(blob).decode("ascii") + " nyxal-test-comment"


def _ecdsa_fixture(curva: str = "nistp256") -> str:
    pontos_geradores = {
        "nistp256": (
            "046b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296"
            "4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5"
        ),
        "nistp384": (
            "04aa87ca22be8b05378eb1c71ef320ad746e1d3b628ba79b9859f741e082542a385502f25"
            "dbf55296c3a545e3872760ab73617de4a96262c6f5d9e98bf9292dc29f8f41dbd289a147c"
            "e9da3113b5f0b8c00a60b1ce1d7e819d7a431d7c90ea0e5f"
        ),
        "nistp521": (
            "0400c6858e06b70404e9cd9e3ecb662395b4429c648139053fb521f828af606b4d3dbaa14"
            "b5e77efe75928fe1dc127a2ffa8de3348b3c1856a429bf97e7e31c2e5bd66"
            "011839296a789a3bc0045c8a5fb42c7d1bd998f54449579b446817afbd17273e662c97ee72"
            "995ef42640c550b9013fad0761353c7086a272c24088be94769fd16650"
        ),
    }
    tipo = "ecdsa-sha2-" + curva
    blob = (
        _ssh_string(tipo.encode("ascii"))
        + _ssh_string(curva.encode("ascii"))
        + _ssh_string(bytes.fromhex(pontos_geradores[curva]))
    )
    return tipo + " " + base64.b64encode(blob).decode("ascii")


def _rsa_fixture(bits: int = 2048, exponent: bytes = b"\x01\x00\x01") -> str:
    modulus_bytes = (bits + 7) // 8
    modulus_value = (1 << (bits - 1)) | 1
    modulus = modulus_value.to_bytes(modulus_bytes, "big")
    if modulus[0] & 0x80:
        modulus = b"\x00" + modulus
    blob = _ssh_string(b"ssh-rsa") + _ssh_string(exponent) + _ssh_string(modulus)
    return "ssh-rsa " + base64.b64encode(blob).decode("ascii")


def _detectar_recursos_com_fixture(
    cgroup_text: str,
    mountinfo_text: str | None,
    *,
    afinidade: set[int],
    negados: frozenset[str] = frozenset(),
    meminfo_text: str | None = None,
) -> tuple[int, int]:
    leitura_original = Path.read_text

    def leitura_fixture(caminho: Path, *args: object, **kwargs: object) -> str:
        nome = str(caminho)
        if nome == "/proc/self/cgroup":
            return cgroup_text
        if nome == "/proc/self/mountinfo":
            if mountinfo_text is None:
                raise PermissionError("mountinfo indisponível")
            return mountinfo_text
        if nome == "/proc/meminfo" and meminfo_text is not None:
            return meminfo_text
        if nome in negados:
            raise PermissionError("leitura de cgroup negada")
        return leitura_original(caminho, *args, **kwargs)

    with (
        patch.object(Path, "read_text", autospec=True, side_effect=leitura_fixture),
        patch("nixal_vps.os.sched_getaffinity", return_value=afinidade),
    ):
        return VpsNyxOS.recursos_disponiveis()


class VpsNyxOSTest(unittest.TestCase):
    def setUp(self) -> None:
        self._recursos_patch = patch.object(
            VpsNyxOS, "recursos_disponiveis", return_value=(32768, 16)
        )
        self._recursos_patch.start()
        self.addCleanup(self._recursos_patch.stop)

    def test_provisionar_inclui_canal_virtio_para_qemu_guest_agent(self) -> None:
        with tempfile.TemporaryDirectory() as diretorio:
            raiz = Path(diretorio)
            storage = raiz / "storage"
            storage.mkdir()
            imagem = storage / "base.img"
            imagem.write_bytes(b"fixture image")
            comandos: list[list[str]] = []

            def fake_run(command: list[str], **_kwargs: object):
                argv = list(command)
                comandos.append(argv)
                if argv[0] == "/usr/bin/cloud-localds":
                    Path(argv[1]).write_bytes(b"cloud-init seed")
                elif argv[0] == "/usr/bin/qemu-img" and "convert" in argv:
                    Path(argv[-1]).write_bytes(b"qcow2 disk")
                return __import__("subprocess").CompletedProcess(
                    args=argv, returncode=0, stdout="", stderr=""
                )

            with patch.object(VpsNyxOS, "STORAGE", storage):
                vps = VpsNyxOS()
                with (
                    patch.object(vps, "_tool", side_effect=lambda name: f"/usr/bin/{name}"),
                    patch("nixal_vps.subprocess.run", side_effect=fake_run),
                ):
                    resultado = vps.provisionar(
                        nome="vps-agent",
                        image_path=str(imagem),
                        disk_gb=8,
                        autostart=False,
                        ssh_public_key=_ed25519_fixture(),
                    )

            self.assertTrue(resultado["sucesso"])
            virt_install = [cmd for cmd in comandos if cmd[0] == "/usr/bin/virt-install"]
            self.assertEqual(len(virt_install), 1)
            command = virt_install[0]
            self.assertIn("--channel", command)
            index = command.index("--channel")
            self.assertEqual(
                command[index + 1],
                "unix,target.type=virtio,target.name=org.qemu.guest_agent.0",
            )

    def test_autostart_nao_confirmado_e_reportado_sem_negar_criacao_da_vm(self) -> None:
        with tempfile.TemporaryDirectory() as diretorio:
            raiz = Path(diretorio)
            storage = raiz / "storage"
            storage.mkdir()
            imagem = storage / "base.img"
            imagem.write_bytes(b"fixture image")
            comandos: list[list[str]] = []

            def fake_run(command: list[str], **_kwargs: object):
                argv = list(command)
                comandos.append(argv)
                if argv[0] == "/usr/bin/cloud-localds":
                    Path(argv[1]).write_bytes(b"cloud-init seed")
                elif argv[0] == "/usr/bin/qemu-img" and "convert" in argv:
                    Path(argv[-1]).write_bytes(b"qcow2 disk")
                return __import__("subprocess").CompletedProcess(
                    args=argv, returncode=0, stdout="", stderr=""
                )

            with patch.object(VpsNyxOS, "STORAGE", storage):
                vps = VpsNyxOS()
                with (
                    patch.object(vps, "_tool", side_effect=lambda name: f"/usr/bin/{name}"),
                    patch("nixal_vps.subprocess.run", side_effect=fake_run),
                    patch.object(
                        vps,
                        "action",
                        return_value={
                            "sucesso": False,
                            "estado": "acao_falhou",
                            "motivo": "autostart não confirmado",
                        },
                    ) as action,
                ):
                    resultado = vps.provisionar(
                        nome="vps-agent",
                        image_path=str(imagem),
                        disk_gb=8,
                        autostart=True,
                        ssh_public_key=_ed25519_fixture(),
                    )

            self.assertTrue(resultado["sucesso"])
            self.assertEqual(resultado["estado"], "vps_criada_com_aviso")
            self.assertTrue(resultado["autostart"])
            self.assertFalse(resultado["autostart_confirmado"])
            self.assertEqual(resultado["avisos"], ["autostart_nao_confirmado"])
            action.assert_called_once_with("vps-agent", "autostart")
            self.assertTrue(any(cmd[0] == "/usr/bin/virt-install" for cmd in comandos))

    def test_falha_virt_install_so_remove_discos_quando_ausencia_do_dominio_e_confirmada(self) -> None:
        for dominios, preservar in (("vps-agent\n", True), ("", False)):
            with self.subTest(preservar=preservar), tempfile.TemporaryDirectory() as diretorio:
                raiz = Path(diretorio)
                storage = raiz / "storage"
                storage.mkdir()
                imagem = storage / "base.img"
                imagem.write_bytes(b"fixture image")

                def fake_run(command: list[str], **_kwargs: object):
                    argv = list(command)
                    if argv[0] == "/usr/bin/cloud-localds":
                        Path(argv[1]).write_bytes(b"cloud-init seed")
                        codigo = 0
                        stderr = ""
                    elif argv[0] == "/usr/bin/qemu-img" and "convert" in argv:
                        Path(argv[-1]).write_bytes(b"qcow2 disk")
                        codigo = 0
                        stderr = ""
                    elif argv[0] == "/usr/bin/virt-install":
                        codigo = 1
                        stderr = "falha simulada ao iniciar domínio"
                    else:
                        codigo = 0
                        stderr = ""
                    return __import__("subprocess").CompletedProcess(
                        args=argv, returncode=codigo, stdout="", stderr=stderr
                    )

                with patch.object(VpsNyxOS, "STORAGE", storage):
                    vps = VpsNyxOS()
                    with (
                        patch.object(vps, "_tool", side_effect=lambda name: f"/usr/bin/{name}"),
                        patch("nixal_vps.subprocess.run", side_effect=fake_run),
                        patch.object(
                            vps,
                            "_run",
                            return_value=__import__("subprocess").CompletedProcess(
                                args=["virsh", "list", "--all", "--name"],
                                returncode=0,
                                stdout=dominios,
                                stderr="",
                            ),
                        ) as list_domains,
                    ):
                        with self.assertRaisesRegex(RuntimeError, "falha simulada"):
                            vps.provisionar(
                                nome="vps-agent",
                                image_path=str(imagem),
                                disk_gb=8,
                                autostart=False,
                                ssh_public_key=_ed25519_fixture(),
                            )
                        list_domains.assert_called_once_with("list", "--all", "--name", timeout=10)

                disco = storage / "vps-agent.qcow2"
                seed = storage / "vps-agent-seed.img"
                if preservar:
                    self.assertTrue(disco.is_file())
                    self.assertTrue(seed.is_file())
                else:
                    self.assertFalse(disco.exists())
                    self.assertFalse(seed.exists())

    def test_provisionamento_rejeita_limites_e_tipos_ambiguos_antes_de_criar_artefatos(self) -> None:
        with tempfile.TemporaryDirectory() as diretorio:
            raiz = Path(diretorio)
            storage = raiz / "storage"
            storage.mkdir()
            imagem = storage / "base.img"
            imagem.write_bytes(b"fixture image")
            casos = (
                ({"memory_mb": True}, "memoria_vps_invalida"),
                ({"memory_mb": 32769}, "memoria_vps_invalida"),
                ({"vcpus": False}, "vcpus_vps_invalido"),
                ({"vcpus": 17}, "vcpus_vps_invalido"),
                ({"disk_gb": 257}, "disco_vps_invalido"),
                ({"disk_gb": 8.0}, "disco_vps_invalido"),
                ({"autostart": "true"}, "autostart_vps_invalido"),
            )
            with patch.object(VpsNyxOS, "STORAGE", storage):
                vps = VpsNyxOS()
                with (
                    patch.object(vps, "_tool", return_value="/usr/bin/fake-tool") as tool,
                    patch("nixal_vps.subprocess.run") as run,
                ):
                    for parametros, motivo in casos:
                        with self.subTest(parametros=parametros):
                            with self.assertRaisesRegex(ValueError, motivo):
                                vps.provisionar(
                                    nome="vps-teste",
                                    image_path=str(imagem),
                                    ssh_public_key=_ed25519_fixture(),
                                    **parametros,
                                )
                    tool.assert_not_called()
                    run.assert_not_called()
            self.assertEqual(set(storage.iterdir()), {imagem})

    def test_provisionamento_rejeita_imagem_symlink_para_fora_do_storage(self) -> None:
        with tempfile.TemporaryDirectory() as diretorio:
            raiz = Path(diretorio)
            storage = raiz / "storage"
            storage.mkdir()
            imagem_externa = raiz / "base.img"
            imagem_externa.write_bytes(b"fixture image")
            imagem_link = storage / "base-link.img"
            imagem_link.symlink_to(imagem_externa)
            with patch.object(VpsNyxOS, "STORAGE", storage):
                vps = VpsNyxOS()
                with patch.object(vps, "_tool") as tool:
                    with self.assertRaisesRegex(ValueError, "imagem_vps_link_simbolico"):
                        vps.provisionar(
                            nome="vps-teste",
                            image_path=str(imagem_link),
                            ssh_public_key=_ed25519_fixture(),
                        )
                    tool.assert_not_called()

    def test_provisionamento_rejeita_symlink_em_diretorio_intermediario(self) -> None:
        with tempfile.TemporaryDirectory() as diretorio:
            raiz = Path(diretorio)
            storage = raiz / "storage"
            destino = storage / "dados"
            destino.mkdir(parents=True)
            (destino / "base.img").write_bytes(b"fixture image")
            atalho = storage / "atalho"
            atalho.symlink_to(destino, target_is_directory=True)
            with patch.object(VpsNyxOS, "STORAGE", storage):
                vps = VpsNyxOS()
                with patch.object(vps, "_tool") as tool:
                    with self.assertRaisesRegex(ValueError, "imagem_vps_link_simbolico"):
                        vps.provisionar(
                            nome="vps-teste",
                            image_path=str(atalho / "base.img"),
                            ssh_public_key=_ed25519_fixture(),
                        )
                    tool.assert_not_called()

    def test_caminhos_relativos_continuam_validos_apos_normalizacao_do_storage(self) -> None:
        with tempfile.TemporaryDirectory() as diretorio:
            raiz = Path(diretorio)
            storage = raiz / "storage"
            storage.mkdir()
            imagem = storage / "base.img"
            imagem.write_bytes(b"fixture image")
            with patch("nixal_vps.os.getcwd", return_value=str(raiz)):
                primeiro = VpsNyxOS._validar_imagem_no_storage("storage/base.img", "storage")
                segundo = VpsNyxOS._validar_imagem_no_storage("storage/base.img", str(storage.resolve()))
            self.assertEqual(primeiro, imagem.resolve())
            self.assertEqual(segundo, primeiro)

    def test_provisionamento_rejeita_imagem_fora_do_storage(self) -> None:
        with tempfile.TemporaryDirectory() as diretorio:
            raiz = Path(diretorio)
            storage = raiz / "storage"
            storage.mkdir()
            imagem_externa = raiz / "base.img"
            imagem_externa.write_bytes(b"fixture image")
            with patch.object(VpsNyxOS, "STORAGE", storage):
                vps = VpsNyxOS()
                with patch.object(vps, "_tool") as tool:
                    with self.assertRaisesRegex(ValueError, "imagem_fora_storage_vps"):
                        vps.provisionar(
                            nome="vps-teste",
                            image_path=str(imagem_externa),
                            ssh_public_key=_ed25519_fixture(),
                        )
                    tool.assert_not_called()

    def test_recursos_cgroup_v2_usa_ancestrais_e_preserva_nome_com_escape_literal(self) -> None:
        with tempfile.TemporaryDirectory() as diretorio:
            mount = Path(diretorio) / "cgroup2"
            leaf = mount / "tenant\\040azul" / "job"
            leaf.mkdir(parents=True)
            ancestral = leaf.parent
            (ancestral / "memory.max").write_text(str(1024 * 1024 * 1024), encoding="ascii")
            (ancestral / "memory.current").write_text(str(128 * 1024 * 1024), encoding="ascii")
            (leaf / "memory.max").write_text(str(2 * 1024 * 1024 * 1024), encoding="ascii")
            (leaf / "memory.current").write_text(str(256 * 1024 * 1024), encoding="ascii")
            (ancestral / "cpu.max").write_text("100000 100000", encoding="ascii")
            (leaf / "cpu.max").write_text("max 100000", encoding="ascii")
            mountinfo = f"29 23 0:42 / {mount} rw - cgroup2 cgroup rw\n"
            cgroup = "0::/tenant\\040azul/job\n"
            self._recursos_patch.stop()
            try:
                recursos = _detectar_recursos_com_fixture(
                    cgroup, mountinfo, afinidade=set(range(8))
                )
            finally:
                self._recursos_patch.start()
            self.assertEqual(recursos, (896, 1))

    def test_recursos_cgroup_v2_falha_fechado_se_diretorio_do_processo_nao_existir(self) -> None:
        with tempfile.TemporaryDirectory() as diretorio:
            mount = Path(diretorio) / "cgroup2"
            mount.mkdir()
            mountinfo = f"29 23 0:42 / {mount} rw - cgroup2 cgroup rw\\n"
            cgroup = "0::/tenant/job-inexistente\\n"

            self._recursos_patch.stop()
            try:
                with self.assertRaisesRegex(RuntimeError, "recursos_vps_indisponiveis"):
                    _detectar_recursos_com_fixture(
                        cgroup, mountinfo, afinidade={0, 1}
                    )
            finally:
                self._recursos_patch.start()

    def test_recursos_sem_controlador_memoria_usa_memavailable_com_reserva(self) -> None:
        with tempfile.TemporaryDirectory() as diretorio:
            mount = Path(diretorio) / "cgroup2"
            leaf = mount / "tenant" / "job"
            leaf.mkdir(parents=True)
            mountinfo = f"29 23 0:42 / {mount} rw - cgroup2 cgroup rw\\n"
            cgroup = "0::/tenant/job\\n"
            meminfo = "MemTotal: 1048576 kB\\nMemAvailable: 524288 kB\\n"

            self._recursos_patch.stop()
            try:
                recursos = _detectar_recursos_com_fixture(
                    cgroup,
                    mountinfo,
                    afinidade={0, 1, 2, 3},
                    meminfo_text=meminfo,
                )
            finally:
                self._recursos_patch.start()

            # 80% de 512 MiB realmente disponíveis, com quatro CPUs permitidas.
            self.assertEqual(recursos, (409, 4))

    def test_recursos_hibridos_usam_memoria_v2_cpu_v1_e_afinidade(self) -> None:
        with tempfile.TemporaryDirectory() as diretorio:
            raiz = Path(diretorio)
            mount_v2 = raiz / "cgroup2"
            mount_cpu_v1 = raiz / "cpu"
            leaf_v2 = mount_v2 / "tenant" / "job"
            leaf_cpu = mount_cpu_v1 / "tenant" / "job"
            leaf_v2.mkdir(parents=True)
            leaf_cpu.mkdir(parents=True)
            (leaf_v2 / "memory.max").write_text(str(2048 * 1024 * 1024), encoding="ascii")
            (leaf_v2 / "memory.current").write_text(str(512 * 1024 * 1024), encoding="ascii")
            # Em cgroup v1 os arquivos de quota existem em todos os níveis;
            # a quota do ancestral é a restrição efetiva neste fixture.
            (mount_cpu_v1 / "cpu.cfs_quota_us").write_text("-1", encoding="ascii")
            (mount_cpu_v1 / "cpu.cfs_period_us").write_text("100000", encoding="ascii")
            (leaf_cpu.parent / "cpu.cfs_quota_us").write_text("200000", encoding="ascii")
            (leaf_cpu.parent / "cpu.cfs_period_us").write_text("100000", encoding="ascii")
            (leaf_cpu / "cpu.cfs_quota_us").write_text("300000", encoding="ascii")
            (leaf_cpu / "cpu.cfs_period_us").write_text("100000", encoding="ascii")
            mountinfo = (
                f"29 23 0:42 / {mount_v2} rw - cgroup2 cgroup rw\n"
                f"30 23 0:43 / {mount_cpu_v1} rw - cgroup cgroup rw,cpu,cpuacct\n"
            )
            cgroup = "0::/tenant/job\n2:cpu,cpuacct:/tenant/job\n"
            self._recursos_patch.stop()
            try:
                recursos = _detectar_recursos_com_fixture(
                    cgroup, mountinfo, afinidade={0}
                )
            finally:
                self._recursos_patch.start()
            self.assertEqual(recursos, (1536, 1))

    def test_recursos_cgroup_falham_fechado_se_mountinfo_ou_limite_forem_ilegiveis(self) -> None:
        with tempfile.TemporaryDirectory() as diretorio:
            mount = Path(diretorio) / "cgroup2"
            leaf = mount / "tenant" / "job"
            leaf.mkdir(parents=True)
            (leaf / "memory.max").write_text(str(1024 * 1024 * 1024), encoding="ascii")
            (leaf / "memory.current").write_text(str(128 * 1024 * 1024), encoding="ascii")
            mountinfo = f"29 23 0:42 / {mount} rw - cgroup2 cgroup rw\n"
            cgroup = "0::/tenant/job\n"

            self._recursos_patch.stop()
            try:
                with self.assertRaisesRegex(RuntimeError, "recursos_vps_indisponiveis"):
                    _detectar_recursos_com_fixture(
                        cgroup, None, afinidade={0, 1}
                    )
                with self.assertRaisesRegex(RuntimeError, "recursos_vps_indisponiveis"):
                    _detectar_recursos_com_fixture(
                        cgroup,
                        mountinfo,
                        afinidade={0, 1},
                        negados=frozenset({str(leaf / "memory.max")}),
                    )
            finally:
                self._recursos_patch.start()

    def testrecursos_disponiveis_retorna_limites_validos(self) -> None:
        # Este teste avalia o detector real; os demais usam recursos mockados.
        self._recursos_patch.stop()
        try:
            memoria, cpus = VpsNyxOS.recursos_disponiveis()
        finally:
            self._recursos_patch.start()
        self.assertGreaterEqual(memoria, 0)
        self.assertGreaterEqual(cpus, 1)
        self.assertLessEqual(memoria, 32768)
        self.assertLessEqual(cpus, 16)

    def test_contexto(self) -> None:
        contexto = VpsNyxOS().contexto()
        self.assertEqual(contexto["backend"], "libvirt_kvm")
        self.assertIn("start", contexto["acoes"])
        self.assertIn("provisionar", VpsNyxOS.__dict__)

    def test_nome_invalido(self) -> None:
        vps = VpsNyxOS()
        with self.assertRaises(ValueError):
            vps._nome_valido("nome com espaço")
        with self.assertRaises(ValueError):
            vps._nome_valido("../escape")

    def test_status_sem_virsh(self) -> None:
        vps = VpsNyxOS()
        original = vps._tool
        vps._tool = lambda _name: None
        try:
            status = vps.status()
        finally:
            vps._tool = original
        self.assertFalse(status["operacional"])
        self.assertEqual(status["motivo"], "virsh_nao_instalado")

    def test_aceita_chave_ed25519_estruturalmente_valida_e_remove_comentario(self) -> None:
        key = _ed25519_fixture()
        normalized = VpsNyxOS._validar_chave_ssh(key)
        self.assertEqual(normalized.split(), key.split()[:2])
        self.assertNotIn("nyxal-test-comment", normalized)

    def test_aceita_chave_ecdsa_p256_estruturalmente_valida(self) -> None:
        key = _ecdsa_fixture()
        self.assertEqual(VpsNyxOS._validar_chave_ssh(key), key)

    def test_aceita_rsa_com_minimo_de_2048_bits_e_expoente_valido(self) -> None:
        chave = _rsa_fixture(2048)
        self.assertEqual(VpsNyxOS._validar_chave_ssh(chave), chave)

    def test_rejeita_rsa_fraco_ou_expoente_invalido(self) -> None:
        with self.assertRaisesRegex(ValueError, "ssh_public_key_invalida"):
            VpsNyxOS._validar_chave_ssh(_rsa_fixture(1024))
        with self.assertRaisesRegex(ValueError, "ssh_public_key_invalida"):
            VpsNyxOS._validar_chave_ssh(_rsa_fixture(2048, b"\x02"))

    def test_rejeita_quebras_de_linha_que_poderiam_injetar_cloud_init(self) -> None:
        key = _ed25519_fixture()
        malicious = key + "\n  runcmd:\n    - touch /tmp/nyxal-ssh-injection"
        with self.assertRaisesRegex(ValueError, "ssh_public_key_invalida"):
            VpsNyxOS._validar_chave_ssh(malicious)

    def test_aceita_chave_ecdsa_p384_com_ponto_valido(self) -> None:
        key = _ecdsa_fixture("nistp384")
        self.assertEqual(VpsNyxOS._validar_chave_ssh(key), key)

    def test_aceita_chave_ecdsa_p521_com_ponto_valido(self) -> None:
        key = _ecdsa_fixture("nistp521")
        self.assertEqual(VpsNyxOS._validar_chave_ssh(key), key)

    def test_rejeita_ponto_ecdsa_fora_da_curva(self) -> None:
        blob = (
            _ssh_string(b"ecdsa-sha2-nistp256")
            + _ssh_string(b"nistp256")
            + _ssh_string(b"\\x04" + bytes(range(64)))
        )
        key = "ecdsa-sha2-nistp256 " + base64.b64encode(blob).decode("ascii")
        with self.assertRaisesRegex(ValueError, "ssh_public_key_invalida"):
            VpsNyxOS._validar_chave_ssh(key)

    def test_rejeita_base64_invalido_e_tipo_de_chave_incoerente(self) -> None:
        with self.assertRaisesRegex(ValueError, "ssh_public_key_invalida"):
            VpsNyxOS._validar_chave_ssh("ssh-ed25519 not-base64***")
        blob = _ssh_string(b"ssh-rsa") + _ssh_string(b"e") + _ssh_string(b"n" * 128)
        key = "ssh-ed25519 " + base64.b64encode(blob).decode("ascii")
        with self.assertRaisesRegex(ValueError, "ssh_public_key_invalida"):
            VpsNyxOS._validar_chave_ssh(key)

    def test_provisionamento_rejeita_chave_invalida_antes_de_acessar_imagem(self) -> None:
        with self.assertRaisesRegex(ValueError, "ssh_public_key_invalida"):
            VpsNyxOS().provisionar(
                nome="vps-teste",
                image_path="/caminho/inexistente.img",
                ssh_public_key=_ed25519_fixture() + "\n  runcmd: [malicious]",
            )


    def test_cloud_init_sink_rejeita_chave_maliciosa_antes_de_invocar_ferramentas(self) -> None:
        with self.assertRaisesRegex(ValueError, "ssh_public_key_invalida"):
            VpsNyxOS()._criar_cloud_init(
                nome="vps-teste",
                username="ubuntu",
                ssh_public_key=_ed25519_fixture() + "\n  runcmd: [malicious]",
            )


    def test_provisionar_recusa_link_simbolico_pendente_no_disco(self) -> None:
        with tempfile.TemporaryDirectory() as diretorio:
            raiz = Path(diretorio)
            storage = raiz / "storage"
            storage.mkdir()
            imagem = storage / "base.img"
            imagem.write_bytes(b"fixture image")
            disco = storage / "vps-teste.qcow2"
            destino = storage / "destino-ausente.qcow2"
            disco.symlink_to(destino)

            with patch.object(VpsNyxOS, "STORAGE", storage):
                vps = VpsNyxOS()
                with (
                    patch.object(vps, "_tool", return_value="/usr/bin/fake-tool"),
                    patch("nixal_vps.subprocess.run") as run,
                ):
                    with self.assertRaisesRegex(FileExistsError, "artefato_vps_ja_existe"):
                        vps.provisionar(
                            nome="vps-teste",
                            image_path=str(imagem),
                            ssh_public_key=_ed25519_fixture(),
                        )
                    run.assert_not_called()

            self.assertTrue(disco.is_symlink())
            self.assertFalse(destino.exists())

    def test_cloud_init_recusa_links_simbolicos_pendentes_nos_artefatos(self) -> None:
        for indice, nome_artefato in enumerate((
            "vps-teste-seed.img",
            "vps-teste-user-data.yaml",
            "vps-teste-meta-data.yaml",
        )):
            with self.subTest(artefato=nome_artefato), tempfile.TemporaryDirectory() as diretorio:
                storage = Path(diretorio)
                alvo = storage / f"alvo-ausente-{indice}"
                artefato = storage / nome_artefato
                artefato.symlink_to(alvo)

                with patch.object(VpsNyxOS, "STORAGE", storage):
                    vps = VpsNyxOS()
                    with patch.object(vps, "_tool") as tool:
                        with self.assertRaisesRegex(FileExistsError, "artefato_cloud_init_ja_existe"):
                            vps._criar_cloud_init(
                                nome="vps-teste",
                                username="ubuntu",
                                ssh_public_key=_ed25519_fixture(),
                            )
                        tool.assert_not_called()

                self.assertTrue(artefato.is_symlink())
                self.assertFalse(alvo.exists())

    def test_cloud_init_recusa_diretorio_de_armazenamento_simbolico(self) -> None:
        with tempfile.TemporaryDirectory() as diretorio:
            raiz = Path(diretorio)
            storage_real = raiz / "storage-real"
            storage_real.mkdir()
            storage_link = raiz / "storage-link"
            storage_link.symlink_to(storage_real, target_is_directory=True)

            with patch.object(VpsNyxOS, "STORAGE", storage_link):
                vps = VpsNyxOS()
                with patch.object(vps, "_tool") as tool:
                    with self.assertRaisesRegex(RuntimeError, "storage_vps_link_simbolico"):
                        vps._criar_cloud_init(
                            nome="vps-teste",
                            username="ubuntu",
                            ssh_public_key=_ed25519_fixture(),
                        )
                    tool.assert_not_called()
                self.assertFalse(any(storage_real.iterdir()))


if __name__ == "__main__":
    unittest.main()
