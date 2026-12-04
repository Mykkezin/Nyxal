#!/usr/bin/env python3
"""Regressões da barreira de impacto real sobre VMs na API local.

Cobre a topologia realmente instalada: loopback direto, sem proxy reverso e
sem Bearer. Nesse arranjo a confiança de loopback é suficiente para ligar ou
desligar a máquina, mas não pode autorizar uma ação irreversível.

O teste usa porta efêmera, sem tocar na API residente nem em estado operacional.
"""

from __future__ import annotations

import http.client
import socket
import json
import sys
import threading
import types
import unittest
from unittest.mock import patch

# A barreira é de autenticação, não de modelo: o teste não consulta ollama.
ollama_fake = types.ModuleType("ollama")
ollama_fake.chat = lambda **_kwargs: {"message": {"content": "resposta simulada"}}
sys.modules.setdefault("ollama", ollama_fake)

import nyxal_web_api as api  # noqa: E402


class TesteBarreiraVpsIrreversivel(unittest.TestCase):
    def setUp(self) -> None:
        self.proxy_original = api.PROXY_MODE
        self.token_original = api.API_TOKEN
        self.cors_original = api.CORS_ORIGINS
        self.habilitado_original = api.VPS_ACOES_PROTEGIDAS_HABILITADAS
        api.PROXY_MODE = False
        api.API_TOKEN = "segredo-de-teste"
        api.CORS_ORIGINS = api.parse_allowed_origins("")
        self.server = api.NyxalThreadingHTTPServer(("127.0.0.1", 0), api.NyxalAPIHandler)
        self.server.request_slots = api.BoundedSemaphore(api.MAX_CONCURRENT_HTTP_REQUESTS)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.host, self.port = self.server.server_address
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

        def restaurar() -> None:
            api.PROXY_MODE = self.proxy_original
            api.API_TOKEN = self.token_original
            api.CORS_ORIGINS = self.cors_original
            api.VPS_ACOES_PROTEGIDAS_HABILITADAS = self.habilitado_original

        self.addCleanup(restaurar)

    def pos(
        self,
        corpo: dict,
        *,
        token: str | None = None,
        path: str = "/api/vps/action",
    ) -> tuple[int, dict]:
        bruto = json.dumps(corpo).encode("utf-8")
        cabecalhos = {"Content-Type": "application/json", "Content-Length": str(len(bruto))}
        if token is not None:
            cabecalhos["Authorization"] = f"Bearer {token}"
        conexao = http.client.HTTPConnection(self.host, self.port, timeout=3)
        try:
            conexao.request("POST", path, body=bruto, headers=cabecalhos)
            resposta = conexao.getresponse()
            texto = resposta.read().decode("utf-8", errors="replace")
            try:
                return resposta.status, json.loads(texto)
            except json.JSONDecodeError:
                return resposta.status, {"_bruto": texto}
        finally:
            conexao.close()

    def pos_bruto(
        self,
        corpo: bytes,
        content_length: int,
        *,
        token: str | None = None,
        path: str = "/api/vps/action",
    ) -> tuple[int, dict]:
        cabecalhos = [
            f"POST {path} HTTP/1.1",
            f"Host: {self.host}:{self.port}",
            "Content-Type: application/json",
            f"Content-Length: {content_length}",
            "Connection: close",
        ]
        if token is not None:
            cabecalhos.append(f"Authorization: Bearer {token}")
        requisicao = ("\r\n".join(cabecalhos) + "\r\n\r\n").encode("ascii") + corpo
        with socket.create_connection((self.host, self.port), timeout=3) as conexao:
            conexao.sendall(requisicao)
            conexao.shutdown(socket.SHUT_WR)
            partes = []
            while True:
                bloco = conexao.recv(4096)
                if not bloco:
                    break
                partes.append(bloco)
        resposta = b"".join(partes).decode("utf-8", errors="replace")
        cabecalho, _, texto = resposta.partition("\r\n\r\n")
        try:
            status = int(cabecalho.split("\r\n", 1)[0].split()[1])
        except (IndexError, ValueError) as exc:
            raise AssertionError(f"Resposta HTTP inválida: {resposta!r}") from exc
        try:
            payload = json.loads(texto)
        except json.JSONDecodeError:
            payload = {"_bruto": texto}
        return status, payload

    def test_acao_vps_rejeita_corpo_truncado_antes_do_executor(self) -> None:
        corpo = b'{"nome":"delta","acao":"start"}'
        with patch.object(
            api.VPS_NYXOS, "action",
            return_value={"sucesso": True, "estado": "acao_executada"},
        ) as action:
            status, resposta = self.pos_bruto(
                corpo,
                len(corpo) + 24,
                path="/api/vps/action",
            )
        self.assertEqual(status, 400)
        self.assertEqual(resposta.get("motivo"), "Corpo HTTP incompleto.")
        action.assert_not_called()

    def test_provisionamento_rejeita_json_ambiguo_antes_do_executor(self) -> None:
        corpos = (
            b'{"nome":"delta","nome":"delta-alt","image_path":"/tmp/base.img","ssh_public_key":"ssh-ed25519 chave"}',
            b'{"nome":"delta","image_path":"/tmp/base.img","ssh_public_key":"ssh-ed25519 chave","memory_mb":NaN}',
            b'{"nome":"delta","image_path":"/tmp/base.img","ssh_public_key":"ssh-ed25519 chave","disk_gb":Infinity}',
        )
        for corpo in corpos:
            with self.subTest(corpo=corpo):
                with patch.object(api.VPS_NYXOS, "provisionar") as provisionar:
                    status, resposta = self.pos_bruto(
                        corpo,
                        len(corpo),
                        token="segredo-de-teste",
                        path="/api/vps/provisionar",
                    )
                self.assertEqual(status, 400, resposta)
                self.assertIn(resposta.get("estado"), {"json_invalido", "entrada_invalida"})
                provisionar.assert_not_called()

    def test_acao_irreversivel_negada_por_padrao_sem_habilitacao(self) -> None:
        api.VPS_ACOES_PROTEGIDAS_HABILITADAS = False
        with patch.object(api.VPS_NYXOS, "action") as action:
            status, corpo = self.pos({"nome": "delta", "acao": "destroy"})
        self.assertEqual(status, 423)
        self.assertEqual(corpo.get("estado"), "acao_nao_habilitada")
        action.assert_not_called()

    def test_acao_irreversivel_habilitada_exige_bearer_mesmo_em_loopback(self) -> None:
        api.VPS_ACOES_PROTEGIDAS_HABILITADAS = True
        with patch.object(api.VPS_NYXOS, "action") as action:
            status, corpo = self.pos({"nome": "delta", "acao": "destroy"})
        self.assertIn(status, (401, 403))
        action.assert_not_called()
        self.assertNotIn("segredo-de-teste", json.dumps(corpo))

    def test_acao_irreversivel_executa_com_bearer_correto(self) -> None:
        api.VPS_ACOES_PROTEGIDAS_HABILITADAS = True
        with patch.object(
            api.VPS_NYXOS, "action", return_value={"sucesso": True, "estado": "acao_executada"}
        ) as action:
            status, corpo = self.pos(
                {"nome": "delta", "acao": "destroy"}, token="segredo-de-teste"
            )
        action.assert_called_once_with(nome="delta", acao="destroy")
        self.assertEqual(status, 200)
        self.assertEqual(corpo.get("estado"), "acao_executada")

    def test_provisionamento_exige_bearer_mesmo_em_loopback(self) -> None:
        with patch.object(api.VPS_NYXOS, "provisionar") as provisionar:
            status, corpo = self.pos({
                "nome": "delta",
                "image_path": "/tmp/base.img",
                "ssh_public_key": "ssh-ed25519 chave",
            }, path="/api/vps/provisionar")
        self.assertEqual(status, 401)
        self.assertEqual(corpo.get("estado"), "nao_autorizado")
        provisionar.assert_not_called()

    def test_provisionamento_com_bearer_valido_chega_ao_executor(self) -> None:
        with patch.object(
            api.VPS_NYXOS, "provisionar",
            return_value={"sucesso": True, "estado": "vps_criada"},
        ) as provisionar:
            status, corpo = self.pos({
                "nome": "delta",
                "image_path": "/tmp/base.img",
                "ssh_public_key": "ssh-ed25519 chave",
            }, token="segredo-de-teste", path="/api/vps/provisionar")
        self.assertEqual(status, 200)
        self.assertEqual(corpo.get("estado"), "vps_criada")
        provisionar.assert_called_once()

    def test_ciclo_reversivel_do_painel_continua_sem_token(self) -> None:
        """ON/OFF/REBOOT do painel local dependem da confiança de loopback."""
        api.VPS_ACOES_PROTEGIDAS_HABILITADAS = False
        for acao in ("start", "shutdown", "reboot"):
            with self.subTest(acao=acao):
                with patch.object(
                    api.VPS_NYXOS, "action", return_value={"sucesso": True, "estado": "acao_executada"}
                ) as action:
                    status, _corpo = self.pos({"nome": "delta", "acao": acao})
                action.assert_called_once_with(nome="delta", acao=acao)
                self.assertEqual(status, 200)

    def test_autostart_on_permanece_bloqueado_por_padrao(self) -> None:
        api.VPS_ACOES_PROTEGIDAS_HABILITADAS = False
        with patch.object(api.VPS_NYXOS, "action") as action:
            status, corpo = self.pos({"nome": "delta", "acao": "autostart"})
        self.assertEqual(status, 423)
        self.assertEqual(corpo.get("estado"), "acao_nao_habilitada")
        action.assert_not_called()

    def test_autostart_on_habilitado_exige_bearer_mesmo_em_loopback(self) -> None:
        api.VPS_ACOES_PROTEGIDAS_HABILITADAS = True
        with patch.object(api.VPS_NYXOS, "action") as action:
            status, corpo = self.pos({"nome": "delta", "acao": "autostart"})
        self.assertIn(status, (401, 403))
        action.assert_not_called()
        self.assertNotIn("segredo-de-teste", json.dumps(corpo))

    def test_autostart_on_habilitado_executa_com_bearer_correto(self) -> None:
        api.VPS_ACOES_PROTEGIDAS_HABILITADAS = True
        with patch.object(
            api.VPS_NYXOS, "action", return_value={"sucesso": True, "estado": "acao_executada"}
        ) as action:
            status, corpo = self.pos(
                {"nome": "delta", "acao": "autostart"}, token="segredo-de-teste"
            )
        action.assert_called_once_with(nome="delta", acao="autostart")
        self.assertEqual(status, 200)
        self.assertEqual(corpo.get("estado"), "acao_executada")

    def test_autostart_off_permanece_protegido_por_padrao(self) -> None:
        api.VPS_ACOES_PROTEGIDAS_HABILITADAS = False
        with patch.object(api.VPS_NYXOS, "action") as action:
            status, _corpo = self.pos({"nome": "delta", "acao": "autostart_off"})
        self.assertEqual(status, 423)
        action.assert_not_called()


if __name__ == "__main__":
    unittest.main()
