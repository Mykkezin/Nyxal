#!/usr/bin/env python3
"""NYXOS — controle local de VPS via libvirt/KVM.

A camada conversa somente com o hypervisor local. Não abre portas de rede,
não aceita comandos shell arbitrários e usa subprocesso com argumentos
separados. A operação de alteração continua explícita na API.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any


class VpsNyxOS:
    FONTE = "vps_nyxos"
    VERSAO = "1.0.0"
    URI = os.environ.get("NYXOS_VPS_LIBVIRT_URI", "qemu:///system")
    STORAGE = Path(
        os.environ.get(
            "NYXOS_VPS_STORAGE",
            "/var/lib/libvirt/images/nyxos-vps-storage",
        )
    )
    NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,62}$")

    def _tool(self, name: str) -> str | None:
        return shutil.which(name)

    def _run(
        self,
        *args: str,
        timeout: float = 20.0,
    ) -> subprocess.CompletedProcess[str]:
        virsh = self._tool("virsh")
        if not virsh:
            raise RuntimeError("virsh_nao_instalado")
        return subprocess.run(
            [virsh, "-c", self.URI, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def _require_ok(self, result: subprocess.CompletedProcess[str]) -> str:
        if result.returncode != 0:
            detalhe = (result.stderr or result.stdout).strip()
            raise RuntimeError(detalhe or f"virsh_exit_{result.returncode}")
        return result.stdout.strip()

    def _nome_valido(self, nome: str) -> str:
        if not isinstance(nome, str) or not self.NAME_RE.fullmatch(nome):
            raise ValueError("nome_vps_invalido")
        return nome

    @staticmethod
    def _validar_chave_ssh(chave: str) -> str:
        """Valida a estrutura OpenSSH e evita injeção de linhas no cloud-init."""
        if not isinstance(chave, str) or not chave.strip():
            raise ValueError("ssh_public_key_obrigatoria")
        valor = chave.strip()
        if len(valor) > 16384 or "\n" in valor or "\r" in valor:
            raise ValueError("ssh_public_key_invalida")

        padrao = re.fullmatch(
            r"(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp256|ecdsa-sha2-nistp384|"
            r"ecdsa-sha2-nistp521|sk-ssh-ed25519@openssh\.com|"
            r"sk-ecdsa-sha2-nistp256@openssh\.com)[ \t]+"
            r"([A-Za-z0-9+/]+={0,2})(?:[ \t]+[^\r\n]*)?",
            valor,
        )
        if not padrao:
            raise ValueError("ssh_public_key_invalida")
        tipo = padrao.group(1)
        try:
            blob = base64.b64decode(padrao.group(2), validate=True)
        except (ValueError, binascii.Error) as erro:
            raise ValueError("ssh_public_key_invalida") from erro

        def ler_campo(dados: bytes, posicao: int) -> tuple[bytes, int]:
            if posicao + 4 > len(dados):
                raise ValueError("ssh_public_key_invalida")
            tamanho = int.from_bytes(dados[posicao:posicao + 4], "big")
            inicio = posicao + 4
            fim = inicio + tamanho
            if tamanho <= 0 or fim > len(dados):
                raise ValueError("ssh_public_key_invalida")
            return dados[inicio:fim], fim

        try:
            nome_blob, posicao = ler_campo(blob, 0)
            if nome_blob.decode("ascii") != tipo:
                raise ValueError("ssh_public_key_invalida")
            if tipo in {"ssh-ed25519", "sk-ssh-ed25519@openssh.com"}:
                public_key, posicao = ler_campo(blob, posicao)
                if len(public_key) != 32:
                    raise ValueError("ssh_public_key_invalida")
                if tipo.startswith("sk-"):
                    aplicacao, posicao = ler_campo(blob, posicao)
                    if not aplicacao:
                        raise ValueError("ssh_public_key_invalida")
            elif tipo == "ssh-rsa":
                expoente, posicao = ler_campo(blob, posicao)
                modulo, posicao = ler_campo(blob, posicao)
                expoente_valor = int.from_bytes(expoente, "big", signed=False)
                modulo_valor = int.from_bytes(modulo, "big", signed=False)
                if (
                    expoente_valor < 3
                    or expoente_valor % 2 == 0
                    or modulo_valor <= expoente_valor
                    or modulo_valor % 2 == 0
                    or modulo_valor.bit_length() < 2048
                ):
                    raise ValueError("ssh_public_key_invalida")
            else:
                curva, posicao = ler_campo(blob, posicao)
                ponto, posicao = ler_campo(blob, posicao)
                tipo_ec = tipo.split("@", 1)[0]
                curva_esperada = tipo_ec.rsplit("nistp", 1)[-1]
                if curva.decode("ascii") != "nistp" + curva_esperada:
                    raise ValueError("ssh_public_key_invalida")
                parametros_curva = {
                    "256": (
                        int("FFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF", 16),
                        int("5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B", 16),
                        32,
                    ),
                    "384": (
                        int("FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFFFF0000000000000000FFFFFFFF", 16),
                        int("B3312FA7E23EE7E4988E056BE3F82D19181D9C6EFE8141120314088F5013875AC656398D8A2ED19D2A85C8EDD3EC2AEF", 16),
                        48,
                    ),
                    "521": (
                        (1 << 521) - 1,
                        int("0051953EB9618E1C9A1F929A21A0B68540EEA2DA725B99B315F3B8B489918EF109E156193951EC7E937B1652C0BD3BB1BF073573DF883D2C34F1EF451FD46B503F00", 16),
                        66,
                    ),
                }
                primo, constante_b, tamanho_coordenada = parametros_curva[curva_esperada]
                tamanho_ponto = 1 + 2 * tamanho_coordenada
                if len(ponto) != tamanho_ponto or not ponto.startswith(b"\x04"):
                    raise ValueError("ssh_public_key_invalida")
                coordenada_x = int.from_bytes(ponto[1:1 + tamanho_coordenada], "big")
                coordenada_y = int.from_bytes(ponto[1 + tamanho_coordenada:], "big")
                if (
                    coordenada_x >= primo
                    or coordenada_y >= primo
                    or (pow(coordenada_y, 2, primo) - (
                        pow(coordenada_x, 3, primo) - 3 * coordenada_x + constante_b
                    )) % primo != 0
                ):
                    raise ValueError("ssh_public_key_invalida")
                if tipo.startswith("sk-"):
                    aplicacao, posicao = ler_campo(blob, posicao)
                    if not aplicacao:
                        raise ValueError("ssh_public_key_invalida")
            if posicao != len(blob):
                raise ValueError("ssh_public_key_invalida")
        except (UnicodeDecodeError, ValueError, KeyError) as erro:
            raise ValueError("ssh_public_key_invalida") from erro

        # O comentário não é necessário para autenticação e poderia conter
        # caracteres com semântica especial no YAML; mantenha tipo e blob.
        return f"{tipo} {padrao.group(2)}"

    def _virsh_available(self) -> bool:
        return self._tool("virsh") is not None

    def status(self) -> dict[str, Any]:
        if not self._virsh_available():
            return {
                "sucesso": False,
                "estado": "indisponivel",
                "origem": self.FONTE,
                "versao": self.VERSAO,
                "backend": "libvirt_kvm",
                "motivo": "virsh_nao_instalado",
                "operacional": False,
            }

        try:
            version = self._require_ok(self._run("version", timeout=10))
            nodeinfo = self._require_ok(self._run("nodeinfo", timeout=10))
            domains = self._list_raw()
            return {
                "sucesso": True,
                "estado": "operacional",
                "origem": self.FONTE,
                "versao": self.VERSAO,
                "backend": "libvirt_kvm",
                "uri": self.URI,
                "operacional": True,
                "dominios": len(domains),
                "storage": str(self.STORAGE),
                "virsh": version.splitlines()[0] if version else "libvirt",
                "host": self._parse_nodeinfo(nodeinfo),
            }
        except Exception as erro:
            return {
                "sucesso": False,
                "estado": "erro_hypervisor",
                "origem": self.FONTE,
                "versao": self.VERSAO,
                "backend": "libvirt_kvm",
                "uri": self.URI,
                "operacional": False,
                "motivo": str(erro),
            }

    def _list_raw(self) -> list[str]:
        saida = self._require_ok(self._run("list", "--all", "--name"))
        return [linha.strip() for linha in saida.splitlines() if linha.strip()]

    @staticmethod
    def _parse_nodeinfo(texto: str) -> dict[str, Any]:
        dados: dict[str, Any] = {}
        for linha in texto.splitlines():
            if ":" not in linha:
                continue
            chave, valor = linha.split(":", 1)
            chave = chave.strip().lower().replace(" ", "_")
            valor = valor.strip()
            if valor.isdigit():
                dados[chave] = int(valor)
            else:
                dados[chave] = valor
        return dados

    def _ip_addresses(self, nome: str) -> list[str]:
        try:
            texto = self._require_ok(
                self._run("domifaddr", nome, "--source", "lease", timeout=10)
            )
        except Exception:
            return []

        ips: list[str] = []
        for linha in texto.splitlines():
            match = re.search(r"\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?:/\d{1,2})?\b", linha)
            if match:
                ip = match.group(0)
                if ip not in ips:
                    ips.append(ip)
        return ips

    def instances(self) -> dict[str, Any]:
        if not self._virsh_available():
            return {
                "sucesso": False,
                "estado": "indisponivel",
                "instancias": [],
                "motivo": "virsh_nao_instalado",
            }

        try:
            result: list[dict[str, Any]] = []
            for nome in self._list_raw():
                estado = self._require_ok(self._run("domstate", nome, timeout=10))
                info = self._require_ok(self._run("dominfo", nome, timeout=10))
                result.append(
                    {
                        "nome": nome,
                        "estado": estado.splitlines()[0] if estado else "desconhecido",
                        "ips": self._ip_addresses(nome),
                        "info": self._parse_dominfo(info),
                    }
                )
            return {
                "sucesso": True,
                "estado": "instancias_disponiveis",
                "origem": self.FONTE,
                "instancias": result,
            }
        except Exception as erro:
            return {
                "sucesso": False,
                "estado": "erro_listagem",
                "instancias": [],
                "motivo": str(erro),
            }

    @staticmethod
    def _parse_dominfo(texto: str) -> dict[str, Any]:
        dados: dict[str, Any] = {}
        for linha in texto.splitlines():
            if ":" not in linha:
                continue
            chave, valor = linha.split(":", 1)
            dados[chave.strip().lower().replace(" ", "_")] = valor.strip()
        return dados

    def action(self, nome: str, acao: str) -> dict[str, Any]:
        nome = self._nome_valido(nome)
        if acao not in {"start", "shutdown", "reboot", "destroy", "autostart", "autostart_off"}:
            raise ValueError("acao_vps_nao_permitida")

        comando = {
            "start": ("start", nome),
            "shutdown": ("shutdown", nome),
            "reboot": ("reboot", nome),
            "destroy": ("destroy", nome),
            "autostart": ("autostart", nome),
            "autostart_off": ("autostart", "--disable", nome),
        }[acao]

        try:
            saida = self._require_ok(self._run(*comando, timeout=60))
            return {
                "sucesso": True,
                "estado": "acao_executada",
                "origem": self.FONTE,
                "acao": acao,
                "nome": nome,
                "saida": saida,
            }
        except Exception as erro:
            return {
                "sucesso": False,
                "estado": "acao_falhou",
                "origem": self.FONTE,
                "acao": acao,
                "nome": nome,
                "motivo": str(erro),
            }

    def _criar_cloud_init(self, *, nome: str, username: str, ssh_public_key: str) -> Path:
        # Defense in depth: este sink nunca deve interpolar dados não validados
        # em user-data YAML, mesmo se um futuro chamador contornar provisionar().
        nome = self._nome_valido(nome)
        if not isinstance(username, str) or not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", username):
            raise ValueError("usuario_vps_invalido")
        ssh_public_key = self._validar_chave_ssh(ssh_public_key)

        storage_configurada = Path(self.STORAGE).expanduser()
        if storage_configurada.is_symlink():
            raise RuntimeError("storage_vps_link_simbolico")
        if not storage_configurada.is_dir():
            raise RuntimeError("storage_vps_nao_preparado")
        storage = storage_configurada.resolve()
        self.STORAGE = storage

        seed = storage / f"{nome}-seed.img"
        user_data_final = storage / f"{nome}-user-data.yaml"
        metadata_final = storage / f"{nome}-meta-data.yaml"
        # Do not follow dangling symlinks or overwrite artefacts left by earlier runs.
        for caminho in (seed, user_data_final, metadata_final):
            if caminho.is_symlink() or caminho.exists():
                raise FileExistsError("artefato_cloud_init_ja_existe")

        cloud_localds = self._tool("cloud-localds")
        if not cloud_localds:
            raise RuntimeError("cloud_localds_nao_instalado")

        user_data = (
            "#cloud-config\n"
            "users:\n"
            f"  - name: {username}\n"
            "    sudo: ALL=(ALL) NOPASSWD:ALL\n"
            "    groups: [adm, sudo]\n"
            "    shell: /bin/bash\n"
            "    ssh_authorized_keys:\n"
            f"      - {ssh_public_key.strip()}\n"
            "ssh_pwauth: false\n"
            "disable_root: true\n"
            "package_update: true\n"
            "packages:\n"
            "  - qemu-guest-agent\n"
            "runcmd:\n"
            "  - systemctl enable --now qemu-guest-agent || true\n"
        )
        metadata = (
            "instance-id: " + nome + "\n"
            "local-hostname: " + nome + "\n"
        )

        # Work in a private, unpredictable staging directory on the same filesystem.
        # The fixed final name is linked only after cloud-localds succeeds; os.link
        # fails rather than overwriting a path created concurrently by another process.
        with tempfile.TemporaryDirectory(
            prefix=f".{nome}-cloud-init-",
            dir=str(storage),
        ) as diretorio_temporario:
            temporario = Path(diretorio_temporario)
            seed_temporario = temporario / "seed.img"
            user_data_path = temporario / "user-data.yaml"
            metadata_path = temporario / "meta-data.yaml"

            with user_data_path.open("x", encoding="utf-8") as arquivo:
                arquivo.write(user_data)
            with metadata_path.open("x", encoding="utf-8") as arquivo:
                arquivo.write(metadata)

            result = subprocess.run(
                [
                    cloud_localds,
                    str(seed_temporario),
                    str(user_data_path),
                    str(metadata_path),
                ],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if result.returncode != 0:
                raise RuntimeError((result.stderr or result.stdout).strip() or "falha_cloud_localds")
            if seed_temporario.is_symlink() or not seed_temporario.is_file():
                raise RuntimeError("saida_cloud_localds_invalida")

            try:
                os.link(seed_temporario, seed)
            except FileExistsError as erro:
                raise FileExistsError("seed_vps_ja_existe") from erro
            try:
                # The dedicated DELTA storage uses a service-scoped group/ACL.
                os.chmod(seed, 0o640)
            except OSError:
                try:
                    seed.unlink()
                except OSError:
                    pass
                raise
        return seed

    @staticmethod
    def recursos_disponiveis() -> tuple[int, int]:
        """Calcula RAM e CPUs efetivos nas hierarquias cgroup do processo.

        Memória e CPU são resolvidas independentemente: hosts híbridos podem
        expor um controlador em cgroup v2 e outro em cgroup v1. Limites são
        herdados dos ancestrais visíveis e sempre combinados com a afinidade
        efetiva. Leituras negadas ou hierarquias não resolvidas falham fechadas.
        """

        def ler(path: Path) -> str | None:
            try:
                return path.read_text(encoding="ascii").strip()
            except FileNotFoundError:
                return None
            except (OSError, UnicodeError) as falha_leitura:
                raise RuntimeError("recursos_vps_indisponiveis") from falha_leitura

        def decodificar_mount_path(value: str) -> str:
            # Apenas campos de mountinfo usam escapes octais. /proc/self/cgroup
            # contém o caminho literal e não deve ser decodificado.
            return re.sub(
                r"\\([0-7]{3})",
                lambda match: chr(int(match.group(1), 8)),
                value,
            )

        def resolver_diretorio(
            cgroup_path: str,
            cgroup_mount_root: str,
            cgroup_mount_point: str,
        ) -> Path | None:
            cgroup = PurePosixPath(cgroup_path)
            root = PurePosixPath(cgroup_mount_root)
            mount = Path(cgroup_mount_point)
            if not cgroup.is_absolute() or not root.is_absolute():
                return None
            if ".." in cgroup.parts or ".." in root.parts:
                return None

            if cgroup == PurePosixPath("/") and root != PurePosixPath("/"):
                relativo = PurePosixPath(".")
            elif root == PurePosixPath("/") or cgroup == root or cgroup.is_relative_to(root):
                relativo = cgroup.relative_to(root)
            else:
                # Em namespaces de cgroup, o caminho pode ser relativo à raiz
                # exposta na montagem; mantenha os componentes originais.
                relativo = PurePosixPath(*cgroup.parts[1:])

            candidato = mount.joinpath(*relativo.parts)
            if candidato != mount and mount not in candidato.parents:
                return None
            return candidato

        def ancestrais(cgroup_directory: Path, cgroup_mount_point: str):
            raiz = Path(cgroup_mount_point)
            atual = cgroup_directory
            if atual != raiz and raiz not in atual.parents:
                return
            while True:
                yield atual
                if atual == raiz:
                    break
                atual = atual.parent

        try:
            linhas_cgroup = Path("/proc/self/cgroup").read_text(encoding="ascii").splitlines()
            linhas_mountinfo = Path("/proc/self/mountinfo").read_text(encoding="ascii").splitlines()
        except (OSError, UnicodeError) as erro:
            raise RuntimeError("recursos_vps_indisponiveis") from erro

        caminhos_v1: dict[str, str] = {}
        caminho_v2: str | None = None
        for linha in linhas_cgroup:
            partes = linha.split(":", 2)
            if len(partes) != 3:
                continue
            hierarquia, controladores, caminho = partes
            if hierarquia == "0" and not controladores:
                caminho_v2 = caminho
            else:
                for controlador in controladores.split(","):
                    if controlador:
                        caminhos_v1[controlador] = caminho

        if not linhas_cgroup or (caminho_v2 is None and not caminhos_v1):
            raise RuntimeError("recursos_vps_indisponiveis")

        montagens: list[tuple[str, str, str, set[str]]] = []
        for linha in linhas_mountinfo:
            campos = linha.split()
            try:
                separador = campos.index("-")
                filesystem = campos[separador + 1]
                mount_root = decodificar_mount_path(campos[3])
                mount_point = decodificar_mount_path(campos[4])
                opcoes = set(campos[5].split(","))
                if len(campos) > separador + 3:
                    opcoes.update(campos[separador + 3].split(","))
            except (ValueError, IndexError):
                continue
            if filesystem in {"cgroup", "cgroup2"}:
                montagens.append((filesystem, mount_root, mount_point, opcoes))

        if not montagens:
            raise RuntimeError("recursos_vps_indisponiveis")

        montagens_v2 = [item for item in montagens if item[0] == "cgroup2"]
        montagens_v1 = [item for item in montagens if item[0] == "cgroup"]

        limites_memoria_mb: list[int] = []
        limites_cpus: list[float] = []
        memoria_v2_encontrada = False
        cpu_v2_encontrada = False

        # cgroup v2: examina os arquivos de cada controlador separadamente.
        if montagens_v2:
            if caminho_v2 is None:
                raise RuntimeError("recursos_vps_indisponiveis")

            # Pode haver mais de uma montagem visível da mesma hierarquia.
            # Ignore pontos que não mapeiam o cgroup do processo, mas nunca
            # trate uma hierarquia v2 inteiramente não resolvida como ilimitada.
            diretorios_v2_resolvidos: list[tuple[Path, str]] = []
            for _filesystem, mount_root, mount_point, _opcoes in montagens_v2:
                diretorio = resolver_diretorio(caminho_v2, mount_root, mount_point)
                if diretorio is not None and diretorio.is_dir():
                    diretorios_v2_resolvidos.append((diretorio, mount_point))

            if not diretorios_v2_resolvidos:
                raise RuntimeError("recursos_vps_indisponiveis")

            for diretorio, mount_point in diretorios_v2_resolvidos:
                for ancestral in ancestrais(diretorio, mount_point):
                    limite_memoria = ler(ancestral / "memory.max")
                    if limite_memoria is not None:
                        memoria_v2_encontrada = True
                        if limite_memoria != "max":
                            uso_memoria = ler(ancestral / "memory.current")
                            if uso_memoria is None:
                                raise RuntimeError("recursos_vps_indisponiveis")
                            try:
                                limite_bytes = int(limite_memoria)
                                uso_bytes = int(uso_memoria)
                                if limite_bytes < 0 or uso_bytes < 0:
                                    raise ValueError
                            except ValueError as erro:
                                raise RuntimeError("recursos_vps_indisponiveis") from erro
                            limites_memoria_mb.append(
                                max(0, limite_bytes - uso_bytes) // (1024 * 1024)
                            )

                    limite_cpu = ler(ancestral / "cpu.max")
                    if limite_cpu is not None:
                        cpu_v2_encontrada = True
                        partes_cpu = limite_cpu.split()
                        if len(partes_cpu) != 2:
                            raise RuntimeError("recursos_vps_indisponiveis")
                        if partes_cpu[0] != "max":
                            try:
                                quota, periodo = int(partes_cpu[0]), int(partes_cpu[1])
                                if quota <= 0 or periodo <= 0:
                                    raise ValueError
                            except ValueError as erro:
                                raise RuntimeError("recursos_vps_indisponiveis") from erro
                            limites_cpus.append(quota / periodo)

        # cgroup v1 pode fornecer qualquer controlador ausente no v2.
        for _filesystem, mount_root, mount_point, opcoes in montagens_v1:
            controladores = {item for item in opcoes if item}
            for controlador in ("memory", "cpu"):
                if controlador not in controladores:
                    continue
                if controlador == "memory" and memoria_v2_encontrada:
                    continue
                if controlador == "cpu" and cpu_v2_encontrada:
                    continue

                caminho = caminhos_v1.get(controlador)
                if caminho is None:
                    raise RuntimeError("recursos_vps_indisponiveis")
                diretorio = resolver_diretorio(caminho, mount_root, mount_point)
                if diretorio is None:
                    raise RuntimeError("recursos_vps_indisponiveis")

                for ancestral in ancestrais(diretorio, mount_point):
                    if controlador == "memory":
                        limite = ler(ancestral / "memory.limit_in_bytes")
                        if limite is None:
                            raise RuntimeError("recursos_vps_indisponiveis")
                        try:
                            limite_bytes = int(limite)
                            if limite_bytes <= 0:
                                raise ValueError
                        except ValueError as erro:
                            raise RuntimeError("recursos_vps_indisponiveis") from erro
                        # cgroup v1 representa "ilimitado" com valores próximos
                        # do teto inteiro; ainda assim a leitura foi confirmada.
                        if limite_bytes < (1 << 60):
                            uso = ler(ancestral / "memory.usage_in_bytes")
                            if uso is None:
                                raise RuntimeError("recursos_vps_indisponiveis")
                            try:
                                uso_bytes = int(uso)
                                if uso_bytes < 0:
                                    raise ValueError
                            except ValueError as erro:
                                raise RuntimeError("recursos_vps_indisponiveis") from erro
                            limites_memoria_mb.append(
                                max(0, limite_bytes - uso_bytes) // (1024 * 1024)
                            )
                    else:
                        quota = ler(ancestral / "cpu.cfs_quota_us")
                        periodo = ler(ancestral / "cpu.cfs_period_us")
                        if quota is None or periodo is None:
                            raise RuntimeError("recursos_vps_indisponiveis")
                        try:
                            quota_us, periodo_us = int(quota), int(periodo)
                            if periodo_us <= 0:
                                raise ValueError
                            if quota_us > 0:
                                limites_cpus.append(quota_us / periodo_us)
                            elif quota_us != -1:
                                raise ValueError
                        except ValueError as erro:
                            raise RuntimeError("recursos_vps_indisponiveis") from erro

        if limites_memoria_mb:
            memoria_mb = min(limites_memoria_mb)
        else:
            # Sem limite cgroup aplicável, use a RAM realmente disponível ao
            # host (reclaimable incluída), não uma fração da RAM física total.
            # Reservamos 20% para o sistema e para a própria operação de VPS.
            try:
                memoria_disponivel_kb: int | None = None
                for linha in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
                    if linha.startswith("MemAvailable:"):
                        partes_memoria = linha.split()
                        if len(partes_memoria) != 3 or partes_memoria[2] != "kB":
                            raise ValueError("MemAvailable inválido")
                        memoria_disponivel_kb = int(partes_memoria[1])
                        if memoria_disponivel_kb < 0:
                            raise ValueError("MemAvailable negativo")
                        break
                if memoria_disponivel_kb is None:
                    raise ValueError("MemAvailable ausente")
                memoria_mb = max(0, (memoria_disponivel_kb * 4 // 5) // 1024)
            except (OSError, UnicodeError, ValueError) as erro:
                raise RuntimeError("recursos_vps_indisponiveis") from erro

        try:
            cpus_afinidade = len(os.sched_getaffinity(0))
        except (AttributeError, OSError):
            cpus_afinidade = os.cpu_count() or 1
        if cpus_afinidade < 1:
            raise RuntimeError("recursos_vps_indisponiveis")

        cpus_efetivas = min([float(cpus_afinidade), *limites_cpus])
        max_vcpus = min(16, int(cpus_efetivas))
        if max_vcpus < 1:
            raise RuntimeError("recursos_vps_insuficientes")

        return min(32768, memoria_mb), max_vcpus

    @staticmethod
    def _validar_imagem_no_storage(image_path: str, storage_path: str | Path) -> Path:
        """Valida caminho lexical e real sem aceitar links simbólicos intermediários."""
        caminho_imagem = Path(image_path).expanduser()
        caminho_storage = Path(storage_path).expanduser()
        source_lexical = Path(os.path.abspath(os.fspath(caminho_imagem)))
        storage_lexical = Path(os.path.abspath(os.fspath(caminho_storage)))

        if storage_lexical.is_symlink():
            raise ValueError("storage_vps_link_simbolico")
        try:
            relativo = source_lexical.relative_to(storage_lexical)
        except ValueError as erro:
            raise ValueError("imagem_fora_storage_vps") from erro

        candidato = storage_lexical
        for componente in relativo.parts:
            if componente in {"", "."}:
                continue
            candidato = candidato / componente
            if candidato.is_symlink():
                raise ValueError("imagem_vps_link_simbolico")

        source = source_lexical.resolve(strict=True)
        storage_real = storage_lexical.resolve(strict=True)
        try:
            source.relative_to(storage_real)
        except ValueError as erro:
            raise ValueError("imagem_fora_storage_vps") from erro
        if not source.is_file():
            raise FileNotFoundError("imagem_vps_nao_encontrada")
        return source

    def provisionar(
        self,
        *,
        nome: str,
        image_path: str,
        memory_mb: int = 2048,
        vcpus: int = 2,
        disk_gb: int = 20,
        autostart: bool = True,
        username: str = "ubuntu",
        ssh_public_key: str | None = None,
    ) -> dict[str, Any]:
        nome = self._nome_valido(nome)
        if not isinstance(image_path, str) or not image_path.strip():
            raise ValueError("image_path_obrigatorio")
        # Rejeita bool, float e strings numéricas: conversões implícitas aqui
        # escondem payloads inválidos e podem ampliar recursos sem intenção.
        max_memoria_mb, max_vcpus = self.recursos_disponiveis()
        if (
            isinstance(memory_mb, bool)
            or not isinstance(memory_mb, int)
            or not 512 <= memory_mb <= max_memoria_mb
        ):
            raise ValueError("memoria_vps_invalida")
        if (
            isinstance(vcpus, bool)
            or not isinstance(vcpus, int)
            or not 1 <= vcpus <= max_vcpus
        ):
            raise ValueError("vcpus_vps_invalido")
        if (
            isinstance(disk_gb, bool)
            or not isinstance(disk_gb, int)
            or not 8 <= disk_gb <= 256
        ):
            raise ValueError("disco_vps_invalido")
        if not isinstance(autostart, bool):
            raise ValueError("autostart_vps_invalido")
        if not isinstance(username, str) or not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", username):
            raise ValueError("usuario_vps_invalido")
        if not isinstance(ssh_public_key, str) or not ssh_public_key.strip():
            raise ValueError("ssh_public_key_obrigatoria")
        ssh_public_key = self._validar_chave_ssh(ssh_public_key)

        source = self._validar_imagem_no_storage(image_path, self.STORAGE)

        if not self._tool("virt-install"):
            raise RuntimeError("virt_install_nao_instalado")
        if not self._tool("qemu-img"):
            raise RuntimeError("qemu_img_nao_instalado")

        storage_configurada = Path(self.STORAGE).expanduser()
        if storage_configurada.is_symlink():
            raise RuntimeError("storage_vps_link_simbolico")
        storage_configurada.mkdir(parents=True, exist_ok=True)
        if storage_configurada.is_symlink() or not storage_configurada.is_dir():
            raise RuntimeError("storage_vps_invalido")
        storage = storage_configurada.resolve()
        self.STORAGE = storage

        # Use unresolved child names for lstat-style symlink checks. Calling
        # resolve() on a dangling symlink would otherwise hide the link itself.
        disk = storage / f"{nome}.qcow2"
        seed = storage / f"{nome}-seed.img"
        user_data_path = storage / f"{nome}-user-data.yaml"
        metadata_path = storage / f"{nome}-meta-data.yaml"
        for caminho in (disk, seed, user_data_path, metadata_path):
            if caminho.is_symlink() or caminho.exists():
                raise FileExistsError("artefato_vps_ja_existe")

        seed = self._criar_cloud_init(
            nome=nome,
            username=username,
            ssh_public_key=ssh_public_key,
        )

        # Convert/resize the base image in a private staging directory so qemu-img
        # never writes through a pre-existing disk path. The final hard link is
        # created exclusively and stays on the storage filesystem.
        with tempfile.TemporaryDirectory(
            prefix=f".{nome}-disk-",
            dir=str(storage),
        ) as diretorio_temporario:
            disk_temporario = Path(diretorio_temporario) / f"{nome}.qcow2"
            convert = subprocess.run(
                [
                    self._tool("qemu-img"),
                    "convert",
                    "-p",
                    "-O",
                    "qcow2",
                    str(source),
                    str(disk_temporario),
                ],
                capture_output=True,
                text=True,
                timeout=1800,
                check=False,
            )
            if convert.returncode != 0:
                seed.unlink(missing_ok=True)
                raise RuntimeError((convert.stderr or convert.stdout).strip() or "falha_qemu_img")

            resize = subprocess.run(
                [
                    self._tool("qemu-img"),
                    "resize",
                    str(disk_temporario),
                    f"{disk_gb}G",
                ],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            if resize.returncode != 0:
                seed.unlink(missing_ok=True)
                raise RuntimeError((resize.stderr or resize.stdout).strip() or "falha_resize")

            if disk_temporario.is_symlink() or not disk_temporario.is_file():
                seed.unlink(missing_ok=True)
                raise RuntimeError("disco_temporario_invalido")
            try:
                os.link(disk_temporario, disk)
            except FileExistsError as erro:
                seed.unlink(missing_ok=True)
                raise FileExistsError("disco_vps_ja_existe") from erro
            try:
                # Preserve owner/group from the setgid storage directory but limit
                # access to its owner and service group, not every local account.
                os.chmod(disk, 0o660)
            except OSError:
                try:
                    disk.unlink()
                except OSError:
                    pass
                try:
                    seed.unlink()
                except OSError:
                    pass
                raise

        command = [
            self._tool("virt-install"),
            "--connect",
            self.URI,
            "--name",
            nome,
            "--memory",
            str(memory_mb),
            "--vcpus",
            str(vcpus),
            "--disk",
            f"path={disk},format=qcow2,bus=virtio",
            "--disk",
            f"path={seed},device=cdrom",
            "--import",
            "--network",
            "network=default,model=virtio",
            "--channel",
            "unix,target.type=virtio,target.name=org.qemu.guest_agent.0",
            "--graphics",
            "none",
            "--noautoconsole",
            "--osinfo",
            "generic",
        ]
        created = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        if created.returncode != 0:
            detalhe_falha = (created.stderr or created.stdout).strip() or "falha_virt_install"
            # virt-install pode falhar depois de registrar o domínio. Só remova
            # os discos quando uma listagem bem-sucedida confirmar que o nome
            # não existe; em estado presente/indeterminado, preserve os arquivos
            # para não deixar um domínio apontando para discos apagados.
            try:
                listagem = self._run("list", "--all", "--name", timeout=10)
            except Exception:
                listagem = None
            consulta_confiavel = (
                listagem is not None
                and getattr(listagem, "returncode", 1) == 0
            )
            dominios = (
                {linha.strip() for linha in (listagem.stdout or "").splitlines() if linha.strip()}
                if consulta_confiavel
                else set()
            )
            if consulta_confiavel and nome not in dominios:
                disk.unlink(missing_ok=True)
                seed.unlink(missing_ok=True)
                raise RuntimeError(detalhe_falha)
            raise RuntimeError(
                f"{detalhe_falha}; dominio_presente_ou_indeterminado_artefatos_preservados"
            )

        autostart_confirmado: bool | None = None
        avisos: list[str] = []
        if autostart:
            resultado_autostart = self.action(nome, "autostart")
            autostart_confirmado = (
                isinstance(resultado_autostart, dict)
                and resultado_autostart.get("sucesso") is True
            )
            if not autostart_confirmado:
                # A VM já foi criada e pode estar em execução. Não sinalize a
                # provisionação inteira como falha nem afirme que o autostart
                # foi configurado; devolva um aviso explícito e verificável.
                avisos.append("autostart_nao_confirmado")

        return {
            "sucesso": True,
            "estado": "vps_criada_com_aviso" if avisos else "vps_criada",
            "origem": self.FONTE,
            "nome": nome,
            "memory_mb": memory_mb,
            "vcpus": vcpus,
            "disk_gb": disk_gb,
            "disk": str(disk),
            "autostart": bool(autostart),
            "autostart_confirmado": autostart_confirmado,
            "avisos": avisos,
            "username": username,
            "ssh_seed": str(seed),
        }

    def contexto(self) -> dict[str, Any]:
        return {
            "sucesso": True,
            "origem": self.FONTE,
            "versao": self.VERSAO,
            "backend": "libvirt_kvm",
            "uri": self.URI,
            "storage": str(self.STORAGE),
            "acoes": [
                "start",
                "shutdown",
                "reboot",
                "destroy",
                "autostart",
                "autostart_off",
            ],
        }


__all__ = ["VpsNyxOS"]
