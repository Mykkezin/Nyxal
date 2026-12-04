#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from nixal_tool_use import (
    NotasLembretesNixOS, consultar_home_assistant, consultar_metar_taf,
    consultar_notam_aisweb, consultar_cartas_aisweb,
    ler_arquivo_usuario, buscar_arquivos, executar_diagnostico, _DuckDuckGoResults,
)


class TestFerramentasNyxal(unittest.TestCase):
    @staticmethod
    def _consultar_notam_com_opener(
        opener,
        localidades="SBSP",
        *,
        api_key="test-key",
        api_pass="test-pass",
    ):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {
                "NYXAL_AISWEB_API_KEY": api_key,
                "NYXAL_AISWEB_API_PASS": api_pass,
            }, clear=True), patch(
                "nixal_tool_use.DEFAULT_USER_DATA_DIR", Path(tmp),
            ), patch("nixal_tool_use.build_opener", return_value=opener):
                return consultar_notam_aisweb(localidades)

    def test_instancias_de_notas_compartilham_lock_de_gravacao(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notas.json"
            primeiro = NotasLembretesNixOS(path)
            segundo = NotasLembretesNixOS(path)
            self.assertIs(primeiro._lock, segundo._lock)

    def test_anotacao_persistida_com_permissoes_restritas(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = NotasLembretesNixOS(Path(tmp) / "notas.json")
            result = store.salvar_nota("Estudo", "Revisar navegação")
            self.assertTrue(result["sucesso"])
            self.assertEqual(Path(result["local"]).stat().st_mode & 0o777, 0o600)
            self.assertEqual(store.listar("notas")["notas"][0]["conteudo"], "Revisar navegação")

    def test_json_corrompido_nao_e_sobrescrito(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notas.json"
            original = "{json corrompido"
            path.write_text(original, encoding="utf-8")
            store = NotasLembretesNixOS(path)
            with self.assertRaises(RuntimeError):
                store.salvar_nota("Título", "Conteúdo")
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_metar_recusa_icao_invalido_sem_rede(self):
        result = consultar_metar_taf("SB")
        self.assertFalse(result["sucesso"])
        self.assertEqual(result["estado"], "icao_invalido")

    def test_notam_rejeita_icao_invalido_sem_rede(self):
        result = consultar_notam_aisweb("SBSP,!!")
        self.assertFalse(result["sucesso"])
        self.assertEqual(result["estado"], "icao_invalido")

    def test_cartas_valida_filtros_antes_de_rede(self):
        self.assertEqual(consultar_cartas_aisweb().get("estado"), "especie_obrigatoria")
        self.assertEqual(
            consultar_cartas_aisweb(especie="IFR").get("estado"),
            "tipo_obrigatorio",
        )
        self.assertEqual(
            consultar_cartas_aisweb(icao="SBSP", especie="IFR", tipo="WAC").get("estado"),
            "tipo_invalido",
        )
        self.assertEqual(
            consultar_cartas_aisweb(icao="SB").get("estado"),
            "icao_invalido",
        )

    def test_aisweb_sem_credenciais_retorna_configuracao_pendente(self):
        with patch.dict(os.environ, {
            "NYXAL_AISWEB_API_KEY": "",
            "NYXAL_AISWEB_API_PASS": "",
        }, clear=True):
            notams = consultar_notam_aisweb("SBSP")
            cartas = consultar_cartas_aisweb(icao="SBSP", especie="IFR", tipo="IAC")
        self.assertEqual(notams["estado"], "configuracao_pendente")
        self.assertEqual(cartas["estado"], "configuracao_pendente")
        serializados = json.dumps([notams, cartas], ensure_ascii=False).lower()
        self.assertNotIn("apikey=", serializados)
        self.assertNotIn("apipass=", serializados)

    def test_aisweb_xml_parseia_resultados_e_nao_devolve_credenciais(self):
        from unittest.mock import MagicMock
        from urllib.parse import parse_qs, urlsplit

        class FakeResponse:
            status = 200
            def __enter__(self):
                return self
            def __exit__(self, *_args):
                return False
            def read(self, _limit):
                return (
                    b'<?xml version="1.0" encoding="UTF-8"?>'
                    b'<root><notams>'
                    b'<notam><icaoCode>SBSP</icaoCode><id>B1234/26</id></notam>'
                    b'<notam><icaoCode>SBGR</icaoCode><id>B1235/26</id></notam>'
                    b'</notams></root>'
                )

        opener = MagicMock()
        opener.open.return_value = FakeResponse()
        result = self._consultar_notam_com_opener(opener, "SBSP,SBGR")
        self.assertTrue(result["sucesso"])
        self.assertEqual(result["atribuicao_fonte"], "Fonte: Departamento de Controle do Espaço Aéreo - DECEA")
        records = result["dados"]["notams"]["notam"]
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["icaoCode"], "SBSP")
        request = opener.open.call_args.args[0]
        params = parse_qs(urlsplit(request.full_url).query)
        self.assertEqual(params["area"], ["notam"])
        self.assertEqual(params["icaoCode"], ["SBSP,SBGR"])
        serializados = json.dumps(result, ensure_ascii=False)
        self.assertNotIn("test-key", serializados)
        self.assertNotIn("test-pass", serializados)


    def test_aisweb_sem_credenciais_nao_tenta_rede(self):
        from unittest.mock import MagicMock

        with patch.dict(os.environ, {
            "NYXAL_AISWEB_API_KEY": "",
            "NYXAL_AISWEB_API_PASS": "",
        }, clear=True), patch("nixal_tool_use.build_opener") as opener:
            result = consultar_notam_aisweb("SBSP")
        self.assertEqual(result["estado"], "configuracao_pendente")
        opener.assert_not_called()

    def test_limite_local_aisweb_bloqueia_41a_chamada_e_expira_em_60_segundos(self):
        from unittest.mock import MagicMock

        instante = 1_800_000_000.0

        class FakeResponse:
            def __enter__(self):
                return self
            def __exit__(self, *_args):
                return False
            def read(self, _limit):
                return b"<root><notams><notam><icaoCode>SBSP</icaoCode><id>B1234/26</id></notam></notams></root>"

        with tempfile.TemporaryDirectory() as tmp:
            diretorio = Path(tmp)
            opener = MagicMock()
            opener.open.return_value = FakeResponse()
            with patch.dict(os.environ, {
                "NYXAL_AISWEB_API_KEY": "chave-privada-de-teste",
                "NYXAL_AISWEB_API_PASS": "test-pass",
            }, clear=True), patch(
                "nixal_tool_use.DEFAULT_USER_DATA_DIR", diretorio,
            ), patch("nixal_tool_use.build_opener", return_value=opener), patch(
                "nixal_tool_use.time.time", return_value=instante,
            ):
                resultados = [consultar_notam_aisweb("SBSP") for _ in range(40)]
                bloqueado = consultar_notam_aisweb("SBSP")
            with patch.dict(os.environ, {
                "NYXAL_AISWEB_API_KEY": "chave-privada-de-teste",
                "NYXAL_AISWEB_API_PASS": "test-pass",
            }, clear=True), patch(
                "nixal_tool_use.DEFAULT_USER_DATA_DIR", diretorio,
            ), patch("nixal_tool_use.build_opener", return_value=opener), patch(
                "nixal_tool_use.time.time", return_value=instante + 60,
            ):
                liberado = consultar_notam_aisweb("SBSP")

            self.assertTrue(all(resultado["sucesso"] for resultado in resultados))
            self.assertEqual(bloqueado["estado"], "limite_local_de_requisicoes")
            self.assertEqual(bloqueado["retry_after_segundos"], 60)
            self.assertTrue(liberado["sucesso"])
            self.assertEqual(opener.open.call_count, 41)
            banco = diretorio / "aisweb-rate-limit" / "requisicoes.sqlite3"
            self.assertEqual(banco.stat().st_mode & 0o777, 0o600)
            self.assertNotIn(b"chave-privada-de-teste", banco.read_bytes())

    def test_limite_local_aisweb_e_atomico_sob_concorrencia(self):
        from unittest.mock import MagicMock

        instante = 1_800_000_100.0

        class FakeResponse:
            def __enter__(self):
                return self
            def __exit__(self, *_args):
                return False
            def read(self, _limit):
                return b"<root><notams><notam><icaoCode>SBSP</icaoCode><id>B1234/26</id></notam></notams></root>"

        with tempfile.TemporaryDirectory() as tmp:
            diretorio = Path(tmp)
            opener = MagicMock()
            opener.open.return_value = FakeResponse()
            with patch.dict(os.environ, {
                "NYXAL_AISWEB_API_KEY": "chave-concorrente",
                "NYXAL_AISWEB_API_PASS": "test-pass",
            }, clear=True), patch(
                "nixal_tool_use.DEFAULT_USER_DATA_DIR", diretorio,
            ), patch("nixal_tool_use.build_opener", return_value=opener), patch(
                "nixal_tool_use.time.time", return_value=instante,
            ):
                with ThreadPoolExecutor(max_workers=12) as executor:
                    resultados = list(executor.map(
                        lambda _item: consultar_notam_aisweb("SBSP"),
                        range(48),
                    ))

            self.assertEqual(sum(1 for resultado in resultados if resultado.get("sucesso")), 40)
            self.assertEqual(
                sum(1 for resultado in resultados if resultado.get("estado") == "limite_local_de_requisicoes"),
                8,
            )
            self.assertEqual(opener.open.call_count, 40)


    def test_aisweb_trata_http_429_e_retry_after(self):
        from email.message import Message
        from urllib.error import HTTPError
        from unittest.mock import MagicMock

        headers = Message()
        headers["Retry-After"] = "12"
        opener = MagicMock()
        opener.open.side_effect = HTTPError(
            "https://api.decea.mil.br/aisweb/?area=notam",
            429,
            "Too Many Requests",
            headers,
            None,
        )
        result = self._consultar_notam_com_opener(opener)
        self.assertEqual(result["estado"], "limite_de_requisicoes")
        self.assertEqual(result["status_http"], 429)
        self.assertEqual(result["retry_after_segundos"], 12)
        self.assertEqual(
            result["atribuicao_fonte"],
            "Fonte: Departamento de Controle do Espaço Aéreo - DECEA",
        )


    def test_aisweb_rejeita_declaracao_xml_de_entidade(self):
        from unittest.mock import MagicMock

        class FakeResponse:
            def __enter__(self):
                return self
            def __exit__(self, *_args):
                return False
            def read(self, _limit):
                return b"<!DOCTYPE x [<!ENTITY e SYSTEM 'file:///etc/passwd'>]><aisweb>&e;</aisweb>"

        opener = MagicMock()
        opener.open.return_value = FakeResponse()
        result = self._consultar_notam_com_opener(
            opener,
            api_key="fake-key",
            api_pass="fake-pass",
        )
        self.assertEqual(result["estado"], "xml_nao_permitido")
        self.assertNotIn("fake-key", json.dumps(result))
        self.assertNotIn("fake-pass", json.dumps(result))


    def test_aisweb_rejeita_resposta_acima_do_limite(self):
        from unittest.mock import MagicMock
        from nixal_tool_use import MAX_AISWEB_BYTES

        class FakeResponse:
            def __enter__(self):
                return self
            def __exit__(self, *_args):
                return False
            def read(self, _limit):
                return b"x" * (MAX_AISWEB_BYTES + 1)

        opener = MagicMock()
        opener.open.return_value = FakeResponse()
        result = self._consultar_notam_com_opener(
            opener,
            api_key="fake-key",
            api_pass="fake-pass",
        )
        self.assertEqual(result["estado"], "resposta_muito_grande")
        self.assertNotIn("fake-key", json.dumps(result))
        self.assertNotIn("fake-pass", json.dumps(result))


    def test_home_assistant_sem_token_nao_expoe_segredos(self):
        with patch.dict(os.environ, {"NYXAL_HOME_ASSISTANT_URL": "", "NYXAL_HOME_ASSISTANT_TOKEN": ""}):
            result = consultar_home_assistant()
        self.assertEqual(result["estado"], "configuracao_pendente")
        self.assertFalse(result["acoes_fisicas_habilitadas"])
        self.assertNotIn("token", json.dumps(result).lower())

    def test_leitura_bloqueia_traversal_e_dotenv(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "README.txt").write_text("documento", encoding="utf-8")
            (root / ".env").write_text("SECRET=test", encoding="utf-8")
            with patch("nixal_tool_use.BASE_DIR", root), patch("nixal_tool_use.HOME", root):
                good = ler_arquivo_usuario("README.txt")
                traversal = ler_arquivo_usuario("../outside.txt")
                hidden = ler_arquivo_usuario(".env")
            self.assertTrue(good["sucesso"])
            self.assertEqual(traversal["estado"], "caminho_bloqueado")
            self.assertEqual(hidden["estado"], "caminho_bloqueado")

    def test_busca_omite_dotenv(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "nyxal-tool-search-test.txt").write_text("ok", encoding="utf-8")
            (root / ".env-nyxal-tool-search-test").write_text("SECRET=not-visible", encoding="utf-8")
            with patch("nixal_tool_use.BASE_DIR", root), patch("nixal_tool_use.HOME", root):
                result = buscar_arquivos("nyxal-tool-search-test")
            names = [Path(x["caminho"]).name for x in result["resultados"]]
            self.assertIn("nyxal-tool-search-test.txt", names)
            self.assertFalse(any(name.startswith(".env") for name in names))

    def test_diagnostico_nao_aceita_comando_arbitrario(self):
        result = executar_diagnostico("rm -rf /")
        self.assertFalse(result["sucesso"])
        self.assertFalse(result["comandos_arbitrarios_habilitados"])

    def test_catalogo_privado_e_mutavel_desativado_por_padrao(self):
        from nixal_capacidades import GerenciadorCapacidades
        from nixal_tool_use import registrar_capacidades_operacionais

        manager = GerenciadorCapacidades()
        registrar_capacidades_operacionais(manager)
        nomes = set(manager.capacidades)
        self.assertIn("pesquisar_web", nomes)
        self.assertIn("consultar_metar_taf", nomes)
        self.assertIn("consultar_notam_aisweb", nomes)
        self.assertIn("consultar_cartas_aisweb", nomes)
        self.assertIn("executar_diagnostico", nomes)
        for nome in (
            "buscar_arquivos", "ler_arquivo_usuario", "consultar_emails_google",
            "ler_email_google", "consultar_agenda_google", "consultar_home_assistant",
            "listar_notas_lembretes", "salvar_nota", "criar_lembrete", "abrir_aplicativo",
        ):
            self.assertNotIn(nome, nomes)

    def test_dados_privados_exigem_opt_in_separado_de_acoes(self):
        from nixal_capacidades import GerenciadorCapacidades
        from nixal_tool_use import registrar_capacidades_operacionais

        manager = GerenciadorCapacidades()
        registrar_capacidades_operacionais(manager, incluir_dados_privados=True)
        nomes = set(manager.capacidades)
        self.assertIn("buscar_arquivos", nomes)
        self.assertIn("ler_arquivo_usuario", nomes)
        self.assertIn("consultar_emails_google", nomes)
        self.assertIn("listar_notas_lembretes", nomes)
        self.assertNotIn("salvar_nota", nomes)
        self.assertNotIn("criar_lembrete", nomes)
        self.assertNotIn("abrir_aplicativo", nomes)

    def test_acoes_so_aparecem_com_opt_in_mutavel(self):
        from nixal_capacidades import GerenciadorCapacidades
        from nixal_tool_use import registrar_capacidades_operacionais

        manager = GerenciadorCapacidades()
        registrar_capacidades_operacionais(manager, incluir_acoes=True)
        nomes = set(manager.capacidades)
        self.assertIn("salvar_nota", nomes)
        self.assertIn("criar_lembrete", nomes)
        self.assertIn("abrir_aplicativo", nomes)
        self.assertNotIn("buscar_arquivos", nomes)
        self.assertNotIn("consultar_emails_google", nomes)


    def test_parser_resultado_web(self):
        parser = _DuckDuckGoResults()
        parser.feed('<a class="result__a" href="https://example.test/doc"><span>Fonte <b>oficial</b></span></a>')
        self.assertEqual(parser.results, [{"titulo": "Fonte oficial", "url": "https://example.test/doc"}])


if __name__ == "__main__":
    unittest.main(verbosity=2)
