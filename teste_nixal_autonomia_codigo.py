#!/usr/bin/env python3
"""Testes do ciclo isolado de autodesenvolvimento da Nyxal."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.modules.setdefault("ollama", types.SimpleNamespace())

import nixal_capacidades
import nixal_tool_use
from nixal_capacidades import GerenciadorCapacidades
from nixal_dialogo_qwen import DialogoQwenNixal
from nixal_tool_use import iniciar_autonomia_codigo, registrar_capacidades_operacionais
from nixal_supervisor_desenvolvimento import SupervisorDesenvolvimentoNixal
import nixal_autonomia_codigo
from nixal_autonomia_codigo import (
    AutonomiaCodigoNixal,
    ClienteOllamaAutonomia,
    ErroAutonomiaCodigo,
)


class ClienteModeloFake:
    def __init__(self) -> None:
        self.indice = 0

    def escolher_modelo(self, preferido=None) -> str:
        return preferido or "modelo-falso"

    def chat(self, *, model, messages, tools):
        acoes = [
            {"name": "listar_arquivos", "arguments": {}},
            {"name": "ler_arquivo", "arguments": {"caminho": "app.py"}},
            {
                "name": "escrever_arquivo_candidato",
                "arguments": {"caminho": "app.py", "conteudo": "valor = 2\n"},
            },
        ]
        if self.indice < len(acoes):
            acao = acoes[self.indice]
            self.indice += 1
            return {"message": {"role": "assistant", "tool_calls": [{
                "type": "function",
                "function": {"name": acao["name"], "arguments": acao["arguments"]},
            }]}}
        return {"message": {"role": "assistant", "content": "Correção candidata preparada."}}


class TesteAutonomiaCodigo(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="nyxal-autonomia-codigo-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.estado = self.base / "state"
        self._git("init", "-b", "main")
        self._git("config", "user.name", "Teste Nyxal")
        self._git("config", "user.email", "teste@example.invalid")
        (self.repo / "app.py").write_text("valor = 1\n", encoding="utf-8")
        (self.repo / "teste_app.py").write_text(
            "from app import valor\nassert valor == 1\n", encoding="utf-8"
        )
        (self.repo / "capacidades_nixal.json").write_text(
            '{"capacidades": ["base"]}\n', encoding="utf-8"
        )
        self._git("add", "app.py", "teste_app.py", "capacidades_nixal.json")
        self._git("commit", "-m", "base de teste")

    def _git(self, *args: str) -> str:
        proc = subprocess.run(
            ["git", *args], cwd=self.repo, text=True,
            capture_output=True, check=False,
        )
        if proc.returncode:
            raise AssertionError(proc.stderr)
        return proc.stdout.strip()

    def _executor_ok(self, worktree: Path, testes: list[str]) -> dict:
        self.assertEqual(testes, ["teste_app.py"])
        # O teste executado deve ser exatamente o do commit-base, não um teste
        # eventualmente escrito ou adulterado pelo modelo.
        self.assertEqual(
            (worktree / "teste_app.py").read_text(encoding="utf-8"),
            "from app import valor\nassert valor == 1\n",
        )
        self.assertEqual((worktree / "app.py").read_text(encoding="utf-8"), "valor = 2\n")
        return {"estado": "passou", "sucesso": True, "resultados": [{"arquivo": "teste_app.py", "sucesso": True}]}

    def test_ciclo_cria_commit_candidato_sem_tocar_checkout_base(self):
        motor = AutonomiaCodigoNixal(
            repositorio=self.repo,
            diretorio_estado=self.estado,
            cliente=ClienteModeloFake(),
            executor_testes=self._executor_ok,
        )
        resultado = motor.executar("Corrigir app.py para valor = 2")
        self.assertTrue(resultado["sucesso"], resultado)
        self.assertEqual(resultado["estado"], "candidato_validado")
        self.assertTrue(resultado["branch_candidata"].startswith("nyxal/autonomia-codigo/"))
        self.assertTrue((Path(resultado["worktree_candidata"]) / "app.py").is_file())
        self.assertEqual((self.repo / "app.py").read_text(encoding="utf-8"), "valor = 1\n")
        self.assertEqual(self._git("status", "--porcelain"), "")
        self.assertFalse(resultado["merge_automatico"])
        self.assertFalse(resultado["push_automatico"])
        self.assertTrue(Path(resultado["relatorio"]).is_file())
        self.assertEqual(self._git("show", f"{resultado['branch_candidata']}:app.py"), "valor = 2")

    def test_checkout_rastreado_sujo_bloqueia_ciclo(self):
        (self.repo / "app.py").write_text("valor = 99\n", encoding="utf-8")
        motor = AutonomiaCodigoNixal(
            repositorio=self.repo, diretorio_estado=self.estado,
            cliente=ClienteModeloFake(), executor_testes=self._executor_ok,
        )
        resultado = motor.executar("corrigir")
        self.assertFalse(resultado["sucesso"])
        self.assertEqual(resultado["estado"], "falha_segura")
        self.assertIn("alterações rastreadas", resultado["motivo"])

    def test_estado_operacional_rastreado_e_ignorado_sem_modificar_checkout(self):
        estado_capacidades = '{"capacidades": ["runtime-atual"]}\n'
        (self.repo / "capacidades_nixal.json").write_text(
            estado_capacidades, encoding="utf-8"
        )
        estado_nao_rastreado = '{"estado": "operacional"}\n'
        (self.repo / "estado_nyxos_operacional.json").write_text(
            estado_nao_rastreado, encoding="utf-8"
        )
        motor = AutonomiaCodigoNixal(
            repositorio=self.repo, diretorio_estado=self.estado,
            cliente=ClienteModeloFake(), executor_testes=self._executor_ok,
        )

        branch, sha = motor._preflight()

        self.assertEqual(branch, "main")
        self.assertEqual(sha, self._git("rev-parse", "HEAD"))
        self.assertEqual(
            motor._arquivos_operacionais_ignorados, {"capacidades_nixal.json"}
        )
        self.assertEqual(
            (self.repo / "capacidades_nixal.json").read_text(encoding="utf-8"),
            estado_capacidades,
        )
        self.assertEqual(
            (self.repo / "estado_nyxos_operacional.json").read_text(encoding="utf-8"),
            estado_nao_rastreado,
        )
        # A cópia usada por uma worktree em HEAD não recebe estado runtime sujo.
        motor._criar_worktree(sha, "teste-operacional")
        self.addCleanup(motor._limpar_rejeitado)
        self.assertEqual(
            (motor._worktree / "capacidades_nixal.json").read_text(encoding="utf-8"),
            '{"capacidades": ["base"]}\n',
        )
        self.assertFalse((motor._worktree / "estado_nyxos_operacional.json").exists())

    def test_modificacao_de_codigo_continua_bloqueada_com_estado_operacional_sujo(self):
        (self.repo / "capacidades_nixal.json").write_text(
            '{"capacidades": ["runtime"]}\n', encoding="utf-8"
        )
        (self.repo / "app.py").write_text("valor = 99\n", encoding="utf-8")
        motor = AutonomiaCodigoNixal(
            repositorio=self.repo, diretorio_estado=self.estado,
            cliente=ClienteModeloFake(), executor_testes=self._executor_ok,
        )
        resultado = motor.executar("corrigir")
        self.assertFalse(resultado["sucesso"])
        self.assertEqual(resultado["estado"], "falha_segura")
        self.assertIn("alterações rastreadas fora da allowlist", resultado["motivo"])
        self.assertEqual(self._git("branch", "--list", "nyxal/autonomia-codigo/*"), "")

    def test_estado_operacional_nyxos_nao_pode_ser_alterado_pelo_modelo(self):
        with self.assertRaisesRegex(ValueError, "arquivo_sensivel_ou_operacional_bloqueado"):
            AutonomiaCodigoNixal._validar_caminho_relativo("estado_nyxos_operacional.json")

    def test_falha_de_testes_descarta_branch_e_worktree(self):
        def executor_falha(worktree, testes):
            return {"estado": "falhou", "sucesso": False, "resultados": [{"arquivo": testes[0], "sucesso": False}]}

        motor = AutonomiaCodigoNixal(
            repositorio=self.repo, diretorio_estado=self.estado,
            cliente=ClienteModeloFake(), executor_testes=executor_falha,
        )
        resultado = motor.executar("corrigir app")
        self.assertFalse(resultado["sucesso"])
        self.assertTrue(resultado["candidato_descartado"])
        self.assertEqual(self._git("branch", "--list", "nyxal/autonomia-codigo/*"), "")
        self.assertEqual((self.repo / "app.py").read_text(encoding="utf-8"), "valor = 1\n")

    def test_teste_que_tenta_modificar_o_candidato_invalida_e_descarta_o_ciclo(self):
        def executor_mutante(worktree, testes):
            (worktree / "app.py").write_text("valor = 777\n", encoding="utf-8")
            return {"estado": "passou", "sucesso": True, "resultados": [{"arquivo": testes[0], "sucesso": True}]}

        motor = AutonomiaCodigoNixal(
            repositorio=self.repo, diretorio_estado=self.estado,
            cliente=ClienteModeloFake(), executor_testes=executor_mutante,
        )
        resultado = motor.executar("corrigir app")
        self.assertFalse(resultado["sucesso"])
        self.assertEqual(resultado["estado"], "testes_alteraram_worktree")
        self.assertTrue(resultado["candidato_descartado"])
        self.assertEqual((self.repo / "app.py").read_text(encoding="utf-8"), "valor = 1\n")
        self.assertEqual(self._git("branch", "--list", "nyxal/autonomia-codigo/*"), "")

    def test_caminhos_sensiveis_sao_bloqueados(self):
        invalidos = [
            "../outside.py", ".env", "secrets/token.json", "memoria/estado.json",
            "src/api_key.py", ".github/workflows/publish.yml",
            "deploy/systemd/nyxal-api.service",
        ]
        for caminho in invalidos:
            with self.subTest(caminho=caminho):
                with self.assertRaises(ValueError):
                    motor_path = AutonomiaCodigoNixal._validar_caminho_relativo(caminho)
                    self.fail(f"Caminho deveria ser bloqueado: {motor_path}")

    def test_supervisor_historico_delega_para_motor_governado(self):
        class MotorFake:
            def executar(self, objetivo):
                return {"sucesso": True, "estado": "candidato_validado", "objetivo": objetivo}

        supervisor = SupervisorDesenvolvimentoNixal(motor=MotorFake())
        resultado = supervisor.executar_com_evidencias("corrigir módulo")
        self.assertTrue(resultado["sucesso"])
        serializado = supervisor.executar("corrigir módulo")
        self.assertIn("candidato_validado", serializado)
        self.assertNotIn("openai", Path("nixal_supervisor_desenvolvimento.py").read_text(encoding="utf-8").lower())

    def test_prazo_global_bloqueia_novas_operacoes_git(self):
        motor = AutonomiaCodigoNixal(
            repositorio=self.repo, diretorio_estado=self.estado,
            cliente=ClienteModeloFake(), executor_testes=self._executor_ok,
        )
        motor._prazo_ciclo = 0.0
        with self.assertRaisesRegex(ErroAutonomiaCodigo, "Tempo máximo"):
            motor._git("status")

    def test_runner_falha_fechado_sem_bubblewrap(self):
        motor = AutonomiaCodigoNixal(
            repositorio=self.repo, diretorio_estado=self.estado,
            cliente=ClienteModeloFake(), executor_testes=self._executor_ok,
        )
        with patch("nixal_autonomia_codigo.shutil.which", return_value=None):
            resultado = motor._executar_testes_bubblewrap(self.repo, ["teste_app.py"])
        self.assertFalse(resultado["sucesso"])
        self.assertEqual(resultado["estado"], "sandbox_indisponivel")

    def test_runner_monta_worktree_antes_de_ocultar_home(self):
        motor = AutonomiaCodigoNixal(
            repositorio=self.repo, diretorio_estado=self.estado,
            cliente=ClienteModeloFake(), executor_testes=self._executor_ok,
        )
        fake_process = types.SimpleNamespace(returncode=0, stdout="", stderr="")
        with patch("nixal_autonomia_codigo.shutil.which", return_value="/usr/bin/bwrap"), \
             patch("nixal_autonomia_codigo.subprocess.run", return_value=fake_process) as run:
            resultado = motor._executar_testes_bubblewrap(self.repo, ["teste_app.py"])
        self.assertTrue(resultado["sucesso"])
        argumentos = run.call_args.args[0]
        indice_tmpfs_tmp = argumentos.index("/tmp", argumentos.index("--tmpfs"))
        indice_dir_workspace = argumentos.index("/tmp/workspace")
        indice_bind = argumentos.index("--bind")
        indice_home = argumentos.index("/home", argumentos.index("--tmpfs", indice_tmpfs_tmp + 1))
        self.assertLess(indice_tmpfs_tmp, indice_dir_workspace)
        self.assertLess(indice_dir_workspace, indice_bind)
        self.assertLess(indice_bind, indice_home)
        self.assertIn("--unshare-all", argumentos)
        self.assertIn("/tmp/workspace", argumentos)

    def test_selecao_automatica_prioriza_modelo_com_tool_calling_de_codigo(self):
        cliente = ClienteOllamaAutonomia("127.0.0.1:11434")
        with patch.object(cliente, "_request", return_value={"models": [
            {"name": "qwen2.5vl:3b"},
            {"name": "qwen2.5-coder:3b"},
        ]}):
            self.assertEqual(cliente.escolher_modelo(), "qwen2.5-coder:3b")

    def test_cliente_ollama_recusa_host_externo(self):
        with self.assertRaises(ErroAutonomiaCodigo):
            ClienteOllamaAutonomia("https://example.com")
        with self.assertRaises(ErroAutonomiaCodigo):
            ClienteOllamaAutonomia("http://192.0.2.10:11434")
        cliente_local = ClienteOllamaAutonomia("127.0.0.1:11434")
        self.assertEqual(cliente_local.base_url, "http://127.0.0.1:11434")


class TesteIntegracaoDialogoAutonomia(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="nyxal-autonomia-dialogo-")
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.capacidades_patch = patch.object(
            nixal_capacidades, "ARQUIVO_CAPACIDADES", base / "capacidades.json"
        )
        self.log_patch = patch.object(
            nixal_capacidades, "ARQUIVO_LOG", base / "auditoria.jsonl"
        )
        self.capacidades_patch.start()
        self.log_patch.start()
        self.addCleanup(self.capacidades_patch.stop)
        self.addCleanup(self.log_patch.stop)

    def test_ferramenta_nao_e_registrada_sem_opt_in(self):
        gerenciador = GerenciadorCapacidades()
        registrar_capacidades_operacionais(gerenciador)
        self.assertNotIn("iniciar_autonomia_codigo", gerenciador.capacidades)

    def test_autonomia_tem_opt_in_independente_das_outras_acoes(self):
        gerenciador = GerenciadorCapacidades()
        registrar_capacidades_operacionais(
            gerenciador, incluir_acoes=False, incluir_autonomia_codigo=True
        )
        self.assertIn("iniciar_autonomia_codigo", gerenciador.capacidades)
        self.assertNotIn("salvar_nota", gerenciador.capacidades)
        self.assertNotIn("abrir_aplicativo", gerenciador.capacidades)

    def test_dialogo_so_anuncia_autocodificacao_com_os_dois_opt_ins(self):
        gerenciador = GerenciadorCapacidades()
        registrar_capacidades_operacionais(
            gerenciador, incluir_acoes=True, incluir_autonomia_codigo=True
        )
        dialogo = DialogoQwenNixal(cliente=types.SimpleNamespace())
        with patch.dict(os.environ, {
            "NYXAL_ENABLE_MUTABLE_TOOLS": "",
            "NYXAL_ENABLE_AUTONOMOUS_CODING": "",
        }):
            nomes = {item["function"]["name"] for item in dialogo._especificacoes_ferramentas(gerenciador)}
            self.assertNotIn("iniciar_autonomia_codigo", nomes)
        with patch.dict(os.environ, {
            "NYXAL_ENABLE_MUTABLE_TOOLS": "",
            "NYXAL_ENABLE_AUTONOMOUS_CODING": "1",
        }):
            nomes = {item["function"]["name"] for item in dialogo._especificacoes_ferramentas(gerenciador)}
            self.assertIn("iniciar_autonomia_codigo", nomes)
            self.assertNotIn("salvar_nota", nomes)

    def test_ferramenta_registrada_com_opt_in_e_dupla_confirmacao_de_ambiente(self):
        gerenciador = GerenciadorCapacidades()
        registrar_capacidades_operacionais(
            gerenciador, incluir_acoes=True, incluir_autonomia_codigo=True
        )
        self.assertIn("iniciar_autonomia_codigo", gerenciador.capacidades)
        capacidade = gerenciador.capacidades["iniciar_autonomia_codigo"]
        self.assertEqual(capacidade.politica, "acao_com_pedido_explicito")
        with patch.dict(os.environ, {
            "NYXAL_ENABLE_MUTABLE_TOOLS": "",
            "NYXAL_ENABLE_AUTONOMOUS_CODING": "",
        }):
            resultado = iniciar_autonomia_codigo("objetivo de teste")
        self.assertFalse(resultado["sucesso"])
        self.assertEqual(resultado["estado"], "autonomia_codigo_desativada")

    def test_dialogo_executa_ciclo_fake_apenas_com_ordem_e_opt_ins(self):
        gerenciador = GerenciadorCapacidades()
        registrar_capacidades_operacionais(
            gerenciador, incluir_acoes=True, incluir_autonomia_codigo=True
        )
        dialogo = DialogoQwenNixal(cliente=types.SimpleNamespace())

        class MotorFake:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

            def executar(self, objetivo):
                return {"sucesso": True, "estado": "candidato_validado", "objetivo": objetivo}

        chamada = {
            "id": "autonomia-tool-test",
            "function": {
                "name": "iniciar_autonomia_codigo",
                "arguments": {"objetivo": "corrigir modulo de teste"},
            },
        }
        comando = "Inicie um ciclo de autodesenvolvimento para corrigir o modulo de teste"
        with patch.dict(os.environ, {
            "NYXAL_ENABLE_MUTABLE_TOOLS": "",
            "NYXAL_ENABLE_AUTONOMOUS_CODING": "1",
        }), patch.object(nixal_autonomia_codigo, "AutonomiaCodigoNixal", MotorFake):
            resultado = dialogo._executar_chamada_ferramenta(
                gerenciador, chamada, comando,
            )
            negado = dialogo._executar_chamada_ferramenta(
                gerenciador, chamada, "Como a Nyxal pode corrigir o modulo?",
            )
        self.assertTrue(resultado["ok"], resultado)
        self.assertIn("candidato_validado", resultado["resultado"])
        self.assertFalse(negado["ok"])
        self.assertIn("falta pedido explícito", negado["resultado"])

    def test_dialogo_distingue_ordem_explicita_de_pergunta_ou_negacao(self):
        comando_usuario = (
            "leia tudo e ja faça a nyxal conseguir ser autonoma, com urgencia, "
            "preciso que ela consiga se codar logo e fazer os seus auto reparo "
            "avaliacao e evolucao, so pare quando tiver funcionando"
        )
        self.assertTrue(DialogoQwenNixal._pedido_explicitamente_autorizou(
            "iniciar_autonomia_codigo", comando_usuario
        ))
        self.assertTrue(DialogoQwenNixal._pedido_explicitamente_autorizou(
            "iniciar_autonomia_codigo",
            "Inicie um ciclo de autodesenvolvimento para corrigir o módulo X",
        ))
        for pedido in (
            "Como a Nyxal pode ficar autônoma?",
            "Não inicie um ciclo de autodesenvolvimento",
            "Explique como a Nyxal pode se codificar",
            "faça a Nyxal ser autônoma?",
        ):
            with self.subTest(pedido=pedido):
                self.assertFalse(DialogoQwenNixal._pedido_explicitamente_autorizou(
                    "iniciar_autonomia_codigo", pedido
                ))


if __name__ == "__main__":
    unittest.main(verbosity=2)
