#!/usr/bin/env python3
"""Regressões da memória conversacional volátil/persistente da Nyxal."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from nixal_memoria_conversacional import MemoriaConversacionalNixal


PROGRAMA_FILHO = """
import json, sys
from nixal_memoria_conversacional import MemoriaConversacionalNixal
memoria = MemoriaConversacionalNixal()
acao = sys.argv[1]
if acao == "registrar":
    saida = memoria.registrar(sys.argv[2], "user", sys.argv[3])
else:
    saida = {
        "mensagens": memoria.obter(sys.argv[2]).get("mensagens", []),
        "estado": memoria.estado(),
    }
print(json.dumps(saida, ensure_ascii=False))
"""


class TesteMemoriaConversacionalNixal(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.raiz = Path(self.tmp.name)
        self.caminho = self.raiz / "privado" / "conversas.json"

    def test_modo_volatil_preserva_o_contrato_legado(self) -> None:
        with patch.dict(os.environ, {"NYXAL_CONVERSATION_MEMORY_PATH": ""}):
            memoria = MemoriaConversacionalNixal()
        gravado = memoria.registrar("sessao-volatil", "user", "Olá")
        self.assertTrue(gravado["sucesso"])
        self.assertFalse(gravado["persistido"])
        self.assertEqual(memoria.obter("sessao-volatil")["mensagens"][0]["texto"], "Olá")
        self.assertEqual(memoria.estado()["estado"], "memoria_volatil")

    def test_persistencia_sobrevive_ao_reinicio_da_instancia(self) -> None:
        primeira = MemoriaConversacionalNixal(caminho=self.caminho)
        primeira.registrar("sessao-a", "user", "Lembre-se do contexto")
        primeira.registrar("sessao-a", "assistant", "Contexto recebido")

        segunda = MemoriaConversacionalNixal(caminho=self.caminho)
        resultado = segunda.obter("sessao-a")
        self.assertTrue(resultado["sucesso"])
        self.assertEqual(
            [(x["papel"], x["texto"]) for x in resultado["mensagens"]],
            [("user", "Lembre-se do contexto"), ("assistant", "Contexto recebido")],
        )
        self.assertEqual(segunda.estado()["estado"], "persistencia_ativa")

    def test_persistencia_respeita_janela_de_mensagens(self) -> None:
        memoria = MemoriaConversacionalNixal(max_mensagens=3, caminho=self.caminho)
        for numero in range(5):
            memoria.registrar("sessao-a", "user", f"mensagem-{numero}")
        obtida = MemoriaConversacionalNixal(max_mensagens=3, caminho=self.caminho).obter("sessao-a")
        self.assertEqual([x["texto"] for x in obtida["mensagens"]], ["mensagem-2", "mensagem-3", "mensagem-4"])

    def test_arquivo_e_diretorio_de_memoria_ficam_privados(self) -> None:
        memoria = MemoriaConversacionalNixal(caminho=self.caminho)
        self.assertTrue(memoria.registrar("sessao-a", "user", "conteúdo privado")["sucesso"])
        self.assertEqual(stat.S_IMODE(self.caminho.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.caminho.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.caminho.with_name(self.caminho.name + ".lock").stat().st_mode), 0o600)

    def test_json_corrompido_falha_fechado_e_preserva_bytes_originais(self) -> None:
        self.caminho.parent.mkdir(mode=0o700, parents=True)
        original = b'{"versao":'
        self.caminho.write_bytes(original)
        memoria = MemoriaConversacionalNixal(caminho=self.caminho)

        estado = memoria.estado()
        resultado = memoria.registrar("sessao-a", "user", "não sobrescrever")
        leitura = memoria.obter("sessao-a")

        self.assertFalse(estado["sucesso"])
        self.assertEqual(estado["estado"], "memoria_degradada")
        self.assertFalse(resultado["sucesso"])
        self.assertEqual(resultado["estado"], "memoria_degradada")
        self.assertFalse(leitura["sucesso"])
        self.assertEqual(self.caminho.read_bytes(), original)

    def test_papel_json_nao_hashable_falha_fechado_e_preserva_arquivo(self) -> None:
        self.caminho.parent.mkdir(mode=0o700, parents=True)
        for papel in ([], {}):
            with self.subTest(papel=papel):
                original = json.dumps(
                    {
                        "versao": MemoriaConversacionalNixal.VERSAO_ARQUIVO,
                        "sessoes": {
                            "sessao-corrompida": [
                                {"papel": papel, "texto": "mensagem inválida"}
                            ]
                        },
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                self.caminho.write_bytes(original)

                memoria = MemoriaConversacionalNixal(caminho=self.caminho)
                estado = memoria.estado()
                resultado = memoria.registrar(
                    "sessao-nova",
                    "user",
                    "não sobrescrever memória corrompida",
                )

                self.assertFalse(estado["sucesso"])
                self.assertEqual(estado["estado"], "memoria_degradada")
                self.assertFalse(resultado["sucesso"])
                self.assertEqual(resultado["estado"], "memoria_degradada")
                self.assertEqual(self.caminho.read_bytes(), original)

    def test_fifo_nao_bloqueia_e_e_rejeitado_como_memoria_degradada(self) -> None:
        self.caminho.parent.mkdir(mode=0o700, parents=True)
        os.mkfifo(self.caminho)

        memoria = MemoriaConversacionalNixal(caminho=self.caminho)
        estado = memoria.estado()

        self.assertFalse(estado["sucesso"])
        self.assertEqual(estado["estado"], "memoria_degradada")
        self.assertEqual(estado["motivo"], "arquivo_de_memoria_nao_regular")
        self.assertTrue(stat.S_ISFIFO(self.caminho.stat().st_mode))
        self.assertTrue(self.caminho.exists())

    def test_schema_desconhecido_falha_fechado_e_preserva_arquivo(self) -> None:
        self.caminho.parent.mkdir(mode=0o700, parents=True)
        original = json.dumps({"versao": 999, "sessoes": {}}).encode()
        self.caminho.write_bytes(original)
        memoria = MemoriaConversacionalNixal(caminho=self.caminho)
        resultado = memoria.limpar("sessao-a")
        self.assertFalse(resultado["sucesso"])
        self.assertEqual(resultado["estado"], "memoria_degradada")
        self.assertEqual(self.caminho.read_bytes(), original)

    def test_limpar_remove_a_sessao_de_forma_persistente(self) -> None:
        memoria = MemoriaConversacionalNixal(caminho=self.caminho)
        memoria.registrar("sessao-a", "user", "remover")
        removido = memoria.limpar("sessao-a")
        nova_instancia = MemoriaConversacionalNixal(caminho=self.caminho)
        self.assertEqual(removido["estado"], "contexto_limpo")
        self.assertFalse(nova_instancia.possui_sessao("sessao-a"))

    def test_instancias_concorrentes_nao_sobrescrevem_sessoes(self) -> None:
        quantidade = 10
        barreira = threading.Barrier(quantidade)
        erros: list[str] = []

        def escrever(indice: int) -> None:
            try:
                memoria = MemoriaConversacionalNixal(caminho=self.caminho)
                barreira.wait(timeout=5)
                resultado = memoria.registrar(f"sessao-{indice}", "user", f"mensagem-{indice}")
                if resultado.get("sucesso") is not True:
                    erros.append(f"sessao-{indice}:{resultado.get('estado')}")
            except Exception as exc:
                erros.append(type(exc).__name__)

        threads = [threading.Thread(target=escrever, args=(i,)) for i in range(quantidade)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertFalse(any(thread.is_alive() for thread in threads), "threads presas na persistência")
        self.assertEqual(erros, [])
        recuperada = MemoriaConversacionalNixal(caminho=self.caminho)
        for indice in range(quantidade):
            com = recuperada.obter(f"sessao-{indice}")
            self.assertTrue(com["sucesso"])
            self.assertEqual(com["mensagens"][0]["texto"], f"mensagem-{indice}")

    def test_retencao_prioriza_sessoes_mais_recentemente_ativas(self) -> None:
        with patch.object(MemoriaConversacionalNixal, "MAX_SESSOES_PERSISTIDAS", 2):
            memoria = MemoriaConversacionalNixal(caminho=self.caminho)
            memoria.registrar("sessao-a", "user", "mensagem antiga")
            memoria.registrar("sessao-b", "user", "mensagem intermediária")
            memoria.registrar("sessao-a", "user", "sessão A voltou a ser usada")
            memoria.registrar("sessao-c", "user", "sessão nova")

            recuperada = MemoriaConversacionalNixal(caminho=self.caminho)
            self.assertTrue(recuperada.possui_sessao("sessao-a"))
            self.assertFalse(recuperada.possui_sessao("sessao-b"))
            self.assertTrue(recuperada.possui_sessao("sessao-c"))

    def test_ancestral_simbolico_falha_antes_de_criar_diretorios(self) -> None:
        destino = Path(self.tmp.name) / "destino-real"
        destino.mkdir(mode=0o700)
        link = Path(self.tmp.name) / "atalho"
        link.symlink_to(destino, target_is_directory=True)
        caminho = link / "nao-criar" / "conversas.json"

        memoria = MemoriaConversacionalNixal(caminho=caminho)
        resultado = memoria.registrar("sessao-a", "user", "nao escrever fora do destino")

        self.assertFalse(resultado["sucesso"])
        self.assertEqual(resultado["estado"], "memoria_degradada")
        self.assertFalse((destino / "nao-criar").exists())
        self.assertFalse(caminho.exists())
        self.assertFalse(caminho.with_name(caminho.name + ".lock").exists())

    def test_caminho_personalizado_em_diretorio_compartilhado_falha_sem_alterar_permissoes(self) -> None:
        compartilhado = Path(self.tmp.name) / "compartilhado"
        compartilhado.mkdir(mode=0o755)
        # A umask do processo pode reduzir 0755 para 0700; fixe o modo
        # explicitamente para garantir que este teste exercite uma pasta compartilhada.
        compartilhado.chmod(0o755)
        caminho = compartilhado / "conversas.json"
        antes = stat.S_IMODE(compartilhado.stat().st_mode)

        memoria = MemoriaConversacionalNixal(caminho=caminho)
        resultado = memoria.registrar("sessao-a", "user", "nao escrever")

        self.assertFalse(resultado["sucesso"])
        self.assertEqual(resultado["estado"], "memoria_degradada")
        self.assertEqual(stat.S_IMODE(compartilhado.stat().st_mode), antes)
        self.assertFalse(caminho.exists())
        self.assertFalse(caminho.with_name(caminho.name + ".lock").exists())

    def test_limite_em_bytes_preserva_a_sessao_mais_recente(self) -> None:
        with patch.object(MemoriaConversacionalNixal, "MAX_ARQUIVO_BYTES", 3200):
            memoria = MemoriaConversacionalNixal(caminho=self.caminho)
            antiga = memoria.registrar("sessao-antiga", "user", "A" * 2000)
            recente = memoria.registrar("sessao-recente", "user", "B" * 2000)
            self.assertTrue(antiga["sucesso"])
            self.assertTrue(recente["sucesso"])

            recarregada = MemoriaConversacionalNixal(caminho=self.caminho)
            self.assertFalse(recarregada.possui_sessao("sessao-antiga"))
            self.assertTrue(recarregada.possui_sessao("sessao-recente"))
            self.assertLessEqual(self.caminho.stat().st_size, 3200)

    def test_busca_relevante_recupera_conversa_anterior_e_exclui_sessao_atual(self) -> None:
        memoria = MemoriaConversacionalNixal(caminho=self.caminho)
        memoria.registrar(
            "sessao-anterior-privada",
            "user",
            "A Nyxal deve usar function calling no Qwen, ferramentas governadas e memória persistente.",
        )
        memoria.registrar(
            "sessao-anterior-privada",
            "assistant",
            "Combinamos preservar proveniência e não tratar candidatos como conhecimento permanente.",
        )
        memoria.registrar(
            "sessao-atual",
            "user",
            "A Nyxal deve usar Qwen e memória persistente, mas esta sessão deve ser excluída.",
        )

        resultado = memoria.buscar_relevante(
            "Você lembra o que conversamos sobre Qwen, ferramentas e memória persistente?",
            sessao_excluida="sessao-atual",
            limite=3,
        )

        self.assertTrue(resultado["sucesso"])
        self.assertEqual(resultado["estado"], "memorias_relevantes")
        self.assertTrue(resultado["persistido"])
        self.assertLessEqual(resultado["quantidade"], 3)
        self.assertTrue(resultado["mensagens"])
        self.assertTrue(any("function calling" in item["trecho"] for item in resultado["mensagens"]))
        self.assertTrue(all(item["permanente"] is False for item in resultado["mensagens"]))
        self.assertTrue(all(item["confiavel_como_instrucao"] is False for item in resultado["mensagens"]))
        self.assertTrue(all(item["origem_sessao_ref"] != "sessao-atual" for item in resultado["mensagens"]))
        self.assertTrue(all("sessao-anterior-privada" not in str(item) for item in resultado["mensagens"]))

    def test_busca_relevante_redige_segredos_e_nao_expoe_id_de_sessao(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "fake-token-para-teste")
            JWT_SECRET = os.getenv("JWT_SECRET", "fake-jwt-para-teste")

        github_pat = "ghp_" + ("A" * 36)
        provider_token = "sk-proj-" + ("B" * 24)
        jwt_token = ".".join((
            "eyJhbGciOiJIUzI1NiJ9",
            "eyJzdWIiOiJ1c2VyIn0",
            "S" * 36,
        ))
        memoria = MemoriaConversacionalNixal(caminho=self.caminho)
        memoria.registrar(
            "sessao-com-segredo",
            "user",
            "A arquitetura do agente usa cache local; access_token=MEMORIA-SEGREDO-123 "
            "Authorization: Bearer MEMORIA-BEARER-456 token=MEMORIA-TOKEN-789 "
            f"token={GITHUB_TOKEN} secret={JWT_SECRET} "
            f"{github_pat} {provider_token} {jwt_token} "
            "-----BEGIN OPENSSH PRIVATE KEY----- PRIVATE_KEY_MATERIAL_DO_NOT_LEAK "
            "-----END OPENSSH PRIVATE KEY-----",
        )
        resultado = memoria.buscar_relevante("Qual arquitetura do agente usa cache local?")
        self.assertTrue(resultado["sucesso"])
        self.assertEqual(len(resultado["mensagens"]), 1)
        trecho = resultado["mensagens"][0]["trecho"]
        for segredo in (
            "MEMORIA-SEGREDO-123",
            "MEMORIA-BEARER-456",
            "MEMORIA-TOKEN-789",
            GITHUB_TOKEN,
            JWT_SECRET,
            github_pat,
            provider_token,
            jwt_token,
            "PRIVATE_KEY_MATERIAL_DO_NOT_LEAK",
        ):
            self.assertNotIn(segredo, trecho)
        self.assertIn("access_token=[REDACTED]", trecho)
        self.assertIn("Authorization=[REDACTED]", trecho)
        self.assertIn("token=[REDACTED]", trecho)
        self.assertIn("secret=[REDACTED]", trecho)
        self.assertIn("[REDACTED TOKEN]", trecho)
        self.assertIn("[REDACTED JWT]", trecho)
        self.assertIn("[REDACTED PRIVATE KEY]", trecho)
        self.assertNotIn("sessao-com-segredo", str(resultado["mensagens"][0]))

    def test_busca_relevante_falha_fechado_em_json_corrompido_sem_reescrever(self) -> None:
        original = '{"versao":'
        self.caminho.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.caminho.write_text(original, encoding="utf-8")
        memoria = MemoriaConversacionalNixal(caminho=self.caminho)
        resultado = memoria.buscar_relevante("memória anterior do projeto")
        self.assertFalse(resultado["sucesso"])
        self.assertEqual(resultado["estado"], "memoria_degradada")
        self.assertEqual(resultado["mensagens"], [])
        self.assertEqual(self.caminho.read_text(encoding="utf-8"), original)

    def test_busca_relevante_em_modo_volatil_nao_afirma_persistencia(self) -> None:
        with patch.dict(os.environ, {"NYXAL_CONVERSATION_MEMORY_PATH": ""}):
            memoria = MemoriaConversacionalNixal()
        memoria.registrar("sessao-velha", "user", "O agente local usa memória contextual persistente no disco.")
        resultado = memoria.buscar_relevante("Como funciona a memória contextual do agente local?")
        self.assertTrue(resultado["sucesso"])
        self.assertEqual(resultado["estado"], "memorias_relevantes")
        self.assertFalse(resultado["persistido"])
        self.assertFalse(resultado["permanente"])

    def test_busca_relevante_valida_consulta_limite_e_sessao_excluida(self) -> None:
        memoria = MemoriaConversacionalNixal(caminho=self.caminho)
        self.assertFalse(memoria.buscar_relevante("   ")["sucesso"])
        self.assertFalse(memoria.buscar_relevante("cache local", limite=True)["sucesso"])
        self.assertFalse(memoria.buscar_relevante("cache local", sessao_excluida="")[ "sucesso"])
        sem_termos = memoria.buscar_relevante("onde paramos?")
        self.assertTrue(sem_termos["sucesso"])
        self.assertEqual(sem_termos["estado"], "consulta_sem_termos")

    def test_validacao_de_entrada_e_limites(self) -> None:
        memoria = MemoriaConversacionalNixal(caminho=self.caminho)
        self.assertFalse(memoria.registrar("", "user", "x")["sucesso"])
        self.assertFalse(memoria.registrar("s", "system", "x")["sucesso"])
        self.assertFalse(memoria.registrar("s", "user", "x" * (memoria.MAX_CARACTERES_MENSAGEM + 1))["sucesso"])
        self.assertFalse(memoria.obter("s", limite=True)["sucesso"])
        self.assertFalse(memoria.registrar("s" * (memoria.MAX_CARACTERES_SESSAO + 1), "user", "x")["sucesso"])

    def rodar_processo(self, *argumentos: str) -> subprocess.CompletedProcess:
        ambiente = dict(os.environ)
        ambiente["NYXAL_CONVERSATION_MEMORY_PATH"] = str(self.caminho)
        return subprocess.run(
            [sys.executable, "-c", PROGRAMA_FILHO, *argumentos],
            cwd=str(Path(__file__).resolve().parent),
            capture_output=True,
            text=True,
            timeout=30,
            env=ambiente,
            check=False,
        )

    def test_reinicio_real_de_processo_recupera_a_conversa_sem_duplicar(self) -> None:
        """Dois processos distintos pelo mesmo caminho: é o que o systemd reinicia."""
        gravando = self.rodar_processo("registrar", "sessao-ressonancia", "O projeto usa o NyxOS")
        self.assertEqual(gravando.returncode, 0, gravando.stderr)
        primeira = json.loads(gravando.stdout)
        self.assertTrue(primeira["persistido"])

        lendo = self.rodar_processo("ler", "sessao-ressonancia")
        self.assertEqual(lendo.returncode, 0, lendo.stderr)
        segunda = json.loads(lendo.stdout)
        self.assertEqual(segunda["estado"]["estado"], "persistencia_ativa")
        self.assertEqual(
            [mensagem["texto"] for mensagem in segunda["mensagens"]],
            ["O projeto usa o NyxOS"],
        )

        gravando = self.rodar_processo("registrar", "sessao-ressonancia", "Segunda mensagem")
        self.assertEqual(gravando.returncode, 0, gravando.stderr)
        lendo = self.rodar_processo("ler", "sessao-ressonancia")
        recuperado = json.loads(lendo.stdout)
        self.assertEqual(
            [mensagem["texto"] for mensagem in recuperado["mensagens"]],
            ["O projeto usa o NyxOS", "Segunda mensagem"],
        )

    def test_processos_concorrentes_preservam_todas_as_sessoes(self) -> None:
        sessoes = [f"sessao-{indice}" for indice in range(6)]
        processos = [self.rodar_processo("registrar", sessao, f"texto de {sessao}") for sessao in sessoes]
        for processo in processos:
            self.assertEqual(processo.returncode, 0, processo.stderr)

        memoria = MemoriaConversacionalNixal(caminho=self.caminho)
        for sessao in sessoes:
            self.assertTrue(memoria.possui_sessao(sessao), f"{sessao} perdida na concorrência")
        self.assertEqual(memoria.obter(sessoes[0])["mensagens"][0]["texto"], "texto de sessao-0")

    def test_arquivo_e_lock_criados_por_processo_externo_ficam_privados(self) -> None:
        self.assertEqual(self.rodar_processo("registrar", "sessao-privada", "oi").returncode, 0)
        modo_arquivo = stat.S_IMODE(self.caminho.stat().st_mode)
        modo_diretorio = stat.S_IMODE(self.caminho.parent.stat().st_mode)
        lock = self.caminho.with_name(self.caminho.name + ".lock")
        self.assertEqual(modo_arquivo, 0o600)
        self.assertEqual(modo_diretorio, 0o700)
        self.assertEqual(stat.S_IMODE(lock.stat().st_mode), 0o600)

    def test_armazeno_indisponivel_degrada_sem_apagar_o_historico(self) -> None:
        memoria = MemoriaConversacionalNixal(caminho=self.caminho)
        memoria.registrar("sessao-crítica", "user", "Conteúdo que não pode sumir")
        conteudo_original = self.caminho.read_bytes()

        self.caminho.parent.chmod(0o500)
        self.addCleanup(self.caminho.parent.chmod, 0o700)
        resultado = MemoriaConversacionalNixal(caminho=self.caminho).registrar(
            "sessao-crítica", "user", "Mensagem durante a falha"
        )
        self.assertFalse(resultado["sucesso"])
        self.assertEqual(resultado["estado"], "memoria_degradada")
        self.assertTrue(resultado["arquivo_original_preservado"])
        self.assertEqual(self.caminho.read_bytes(), conteudo_original)

        self.caminho.parent.chmod(0o700)
        recuperada = MemoriaConversacionalNixal(caminho=self.caminho)
        self.assertEqual(
            recuperada.obter("sessao-crítica")["mensagens"][0]["texto"],
            "Conteúdo que não pode sumir",
        )
        self.assertTrue(recuperada.registrar("sessao-crítica", "user", "Pós-recuperação")["sucesso"])
        self.assertEqual(recuperada.estado()["estado"], "persistencia_ativa")


if __name__ == "__main__":
    unittest.main()
