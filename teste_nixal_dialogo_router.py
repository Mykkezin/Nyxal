#!/usr/bin/env python3
"""Regressions for routing the primary chat through configured model providers."""
from __future__ import annotations

import os
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

# This suite injects a fake client; importing the dialogue must not require Ollama.
sys.modules.setdefault("ollama", types.SimpleNamespace())

from nixal_agent_hub import NyxalAgentHub
from nixal_dialogo_qwen import DialogoQwenNixal


class FakeLocalChat:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def chat(self, **kwargs):
        self.calls.append(kwargs)
        return {"message": {"content": "Resposta local Qwen."}}


class TestNyxalPrimaryDialogueRouter(unittest.TestCase):
    def test_chat_keeps_using_local_nyxal_even_if_remote_provider_is_configured(self):
        client = FakeLocalChat()
        hub = Mock()
        hub.provider_configured.side_effect = lambda name: True
        dialog = DialogoQwenNixal(cliente=client)
        dialog.agent_hub = hub
        previous = [
            {"papel": "user", "texto": "Qual é a ideia central?"},
            {"papel": "assistant", "texto": "A ideia central é preservar contexto."},
        ]

        with patch.dict(os.environ, {
            "NYXAL_AGENT_PROVIDER": "gemini",
            "NYXAL_GEMINI_API_KEY": "configured-test-key",
        }, clear=True):
            answer = dialog.responder("Explique com um exemplo.", historico=previous, sessao="sessao-teste")

        self.assertTrue(answer["sucesso"])
        self.assertEqual(answer["origem"], DialogoQwenNixal.FONTE)
        self.assertEqual(answer["resposta"], "Resposta local Qwen.")
        self.assertEqual(len(client.calls), 1)
        hub.responder.assert_not_called()

    def test_primary_dialogue_keeps_local_qwen_when_no_remote_is_configured(self):
        client = FakeLocalChat()
        hub = Mock()
        hub.provider_configured.return_value = False
        dialog = DialogoQwenNixal(cliente=client)
        dialog.agent_hub = hub

        with patch.dict(os.environ, {"NYXAL_AGENT_PROVIDER": "auto"}, clear=True):
            answer = dialog.responder("Vamos conversar.")

        self.assertTrue(answer["sucesso"])
        self.assertEqual(answer["resposta"], "Resposta local Qwen.")
        self.assertEqual(answer["origem"], DialogoQwenNixal.FONTE)
        self.assertEqual(len(client.calls), 1)
        hub.responder.assert_not_called()

    def test_primary_dialogue_never_calls_external_hub(self):
        client = FakeLocalChat()
        hub = Mock()
        hub.provider_configured.return_value = True
        hub.responder.side_effect = RuntimeError("remote providers should stay disabled")
        dialog = DialogoQwenNixal(cliente=client)
        dialog.agent_hub = hub

        with patch.dict(os.environ, {"NYXAL_AGENT_PROVIDER": "auto"}, clear=True):
            answer = dialog.responder("Continue a conversa.", sessao="s-2")

        self.assertTrue(answer["sucesso"])
        self.assertEqual(answer["resposta"], "Resposta local Qwen.")
        self.assertEqual(len(client.calls), 1)
        hub.responder.assert_not_called()

    def test_dialogue_ignores_old_gemini_setting_and_uses_local_qwen(self):
        shared = NyxalAgentHub()
        shared.responder = Mock(side_effect=RuntimeError("External provider must not be used"))
        client = FakeLocalChat()
        dialog = DialogoQwenNixal(cliente=client)
        dialog.agent_hub = shared

        with patch.dict(os.environ, {
            "NYXAL_AGENT_PROVIDER": "gemini",
            "NYXAL_GEMINI_API_KEY": "configured-test-key",
        }, clear=True):
            answer = dialog.responder("Continue a conversa.", sessao="sessao-local")

        self.assertTrue(answer["sucesso"])
        self.assertEqual(answer["origem"], DialogoQwenNixal.FONTE)
        self.assertEqual(answer["resposta"], "Resposta local Qwen.")
        shared.responder.assert_not_called()
        self.assertEqual(len(client.calls), 1)

    def test_local_qwen_receives_reverse_engineering_specialist_guidance(self):
        client = FakeLocalChat()
        hub = Mock()
        hub.provider_configured.return_value = False
        dialog = DialogoQwenNixal(cliente=client)
        dialog.agent_hub = hub

        with patch.dict(os.environ, {"NYXAL_AGENT_PROVIDER": "auto"}, clear=True):
            answer = dialog.responder("Faça engenharia reversa autorizada deste repositório")

        self.assertTrue(answer["sucesso"])
        self.assertEqual(answer["origem"], DialogoQwenNixal.FONTE)
        system_prompt = client.calls[0]["messages"][0]["content"]
        self.assertIn("permissão para examinar", system_prompt)
        self.assertIn("Estilo conversacional", system_prompt)
        self.assertIn("Playbook da habilidade versionado no projeto", system_prompt)
        hub.responder.assert_not_called()

    def test_local_dialogue_keeps_history_and_scene_style_on_qwen(self):
        client = FakeLocalChat()
        hub = Mock()
        hub.responder.side_effect = RuntimeError("remote providers must remain disabled")
        dialog = DialogoQwenNixal(cliente=client)
        dialog.agent_hub = hub
        history = [
            {"papel": "user", "texto": "Mensagem antiga"},
            {"papel": "assistant", "texto": "Resposta antiga"},
        ]

        with patch.dict(os.environ, {"NYXAL_AGENT_PROVIDER": "auto"}, clear=True):
            result = dialog.responder(
                "Mensagem atual",
                historico=history,
                sessao="sessao-local",
                perfil_resposta="cena",
            )

        self.assertTrue(result["sucesso"])
        self.assertEqual(result["origem"], DialogoQwenNixal.FONTE)
        self.assertEqual(result["resposta"], "Resposta local Qwen.")
        self.assertEqual(len(client.calls), 1)
        messages = client.calls[0]["messages"]
        self.assertIn(dialog.PROMPT_MODO_CENA, messages[0]["content"])
        self.assertEqual(
            messages[1:],
            [
                {"role": "user", "content": "Mensagem antiga"},
                {"role": "assistant", "content": "Resposta antiga"},
                {"role": "user", "content": "Mensagem atual"},
            ],
        )
        hub.responder.assert_not_called()

    def test_primary_api_injects_router_and_core_passes_session(self):
        root = Path(__file__).resolve().parent
        api_source = (root / "nyxal_web_api.py").read_text(encoding="utf-8")
        core_source = (root / "nixal_nucleo_conversacional.py").read_text(encoding="utf-8")
        self.assertIn("NUCLEO_CONVERSACIONAL.dialogo.agent_hub = AGENTE_NYXAL", api_source)
        # O Core monta argumentos comuns em um dicionário para manter
        # compatibilidade com adaptadores legados e só injeta metadados quando aceitos.
        self.assertIn('"historico": historico', core_source)
        self.assertIn('"sessao": sessao', core_source)
        self.assertIn('inspect.signature(self.dialogo.responder).parameters', core_source)
        self.assertIn('argumentos_responder["estado_runtime_nyxal"]', core_source)


    def test_explicit_local_provider_overrides_auto_environment(self):
        client = FakeLocalChat()
        hub = Mock()
        hub.provider_configured.return_value = True
        dialog = DialogoQwenNixal(cliente=client)
        dialog.agent_hub = hub

        with patch.dict(os.environ, {"NYXAL_AGENT_PROVIDER": "auto"}, clear=True):
            answer = dialog.responder("Vamos conversar localmente.", provedor="nyxal")

        self.assertTrue(answer["sucesso"])
        self.assertEqual(answer["origem"], DialogoQwenNixal.FONTE)
        self.assertEqual(answer["resposta"], "Resposta local Qwen.")
        hub.responder.assert_not_called()
        self.assertEqual(len(client.calls), 1)

    def test_explicit_gemini_selection_is_ignored_and_system_context_stays_local(self):
        client = FakeLocalChat()
        hub = Mock()
        dialog = DialogoQwenNixal(cliente=client)
        dialog.agent_hub = hub
        contexto = {"observabilidade": {"cpu_percent": 23.0}}

        with patch.dict(os.environ, {"NYXAL_AGENT_PROVIDER": "gemini"}, clear=True):
            answer = dialog.responder(
                "Resuma o estado atual.",
                historico=[{"papel": "user", "texto": "Contexto anterior"}],
                sessao="sessao-contextual",
                provedor="gemini",
                contexto_sistema=contexto,
            )

        self.assertTrue(answer["sucesso"])
        self.assertEqual(answer["origem"], DialogoQwenNixal.FONTE)
        self.assertEqual(answer["resposta"], "Resposta local Qwen.")
        system_prompt = client.calls[0]["messages"][0]["content"]
        self.assertIn("observabilidade", system_prompt)
        self.assertIn("23.0", system_prompt)
        hub.responder.assert_not_called()

    def test_explicit_remote_provider_selection_still_uses_local_nyxal(self):
        client = FakeLocalChat()
        hub = Mock()
        dialog = DialogoQwenNixal(cliente=client)
        dialog.agent_hub = hub
        environment = {
            "NYXAL_AGENT_PROVIDER": "auto",
            "NYXAL_OPENAI_API_KEY": "test-openai-key",
            "NYXAL_OPENAI_MODEL": "test-model",
            "NYXAL_GROK_API_KEY": "test-grok-key",
            "NYXAL_GROK_MODEL": "test-model",
        }

        with patch.dict(os.environ, environment, clear=True):
            for provider in ("gemini", "openai", "grok"):
                with self.subTest(provider=provider):
                    answer = dialog.responder(
                        "Continue.",
                        sessao="sessao-local",
                        provedor=provider,
                    )
                    self.assertTrue(answer["sucesso"])
                    self.assertEqual(answer["origem"], DialogoQwenNixal.FONTE)
                    self.assertEqual(answer["resposta"], "Resposta local Qwen.")
            self.assertEqual(len(client.calls), 3)
            hub.responder.assert_not_called()

if __name__ == "__main__":
    unittest.main()
