#!/usr/bin/env python3

import json
import mimetypes
import os
from collections import deque
from datetime import datetime, timezone
import socket
import subprocess
import sys
import tempfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from secrets import compare_digest, token_urlsafe
from threading import BoundedSemaphore, Lock

VOICE_MODULE_DIR = Path(__file__).resolve().parent / "deploy" / "voice"
if str(VOICE_MODULE_DIR) not in sys.path:
    sys.path.insert(0, str(VOICE_MODULE_DIR))

from nyxal_voice_prosody import choose_speech_profile, prepare_spoken_reply

from nixal_nucleo_conversacional import (
    NucleoConversacionalNixal,
)
from nixal_transporte_conversacional import (
    TransporteConversacionalNixal,
)
from nixal_integracao_sessao_transporte import (
    IntegracaoSessaoTransporteNixal,
)
from nixal_habitat import HabitatNixOS
from nixal_persistencia_operacional import PersistenciaOperacionalNixOS
from nixal_delta import RegistroDeltaNixOS
from nixal_defesa_autonoma import DefesaAutonoma
from nixal_executor_defesa_governada import ExecutorDefesaGovernada
from nixal_auditoria_defesa import RegistroAuditoriaDefesaNixOS
from nixal_aprovacao_defesa import DiarioAprovacaoDefesa
from nixal_recursos_habitat import RecursosHabitatNixOS
from nixal_presenca_maquina import PresencaMaquinaNixOS
from nixal_estado_presenca import compor_presenca_efetiva
from nixal_descoberta_continua_ae5 import DescobertaContinuaGovernadaAE5
from nixal_coletor_dataset_dual_ae5 import ColetorDatasetDualAE5
from nixal_vps import VpsNyxOS
from nixal_amd_developer_cloud import AmdDeveloperCloud
from nixal_agent_hub import NyxalAgentHub
from nixal_observabilidade_sistema import ObservabilidadeSistemaNixOS
from nixal_integracao_gmail import IntegracaoGmailNixOS
from nixal_capacidade_visual import CapacidadeVisualGeminiNixOS
from urllib.parse import parse_qs, urlsplit

from nixal_seguranca_http import (
    host_loopback,
    normalize_origin,
    origin_host_loopback,
    origin_permitida,
    parse_allowed_origins as _parse_allowed_origins,
)
from nixal_trilha_http import RegistroTrilhaHTTP


BASE_DIR = Path(__file__).resolve().parent
STATE_DIR = Path(
    os.environ.get("NYXAL_STATE_DIR", str(BASE_DIR))
).expanduser()
if not STATE_DIR.is_absolute():
    STATE_DIR = BASE_DIR / STATE_DIR
STATE_DIR = STATE_DIR.resolve()
# A memória conversacional persistente usa o diretório privado do usuário por
# padrão. Testes/ambientes isolados continuam podendo definir este caminho.
os.environ.setdefault(
    "NYXAL_CONVERSATION_MEMORY_PATH",
    str(
        STATE_DIR / "conversas.json"
        if os.environ.get("NYXAL_STATE_DIR")
        else Path.home() / ".local" / "share" / "nyxal" / "conversas.json"
    ),
)
TRILHA_HTTP = RegistroTrilhaHTTP.do_ambiente()
HOST = os.environ.get("NYXAL_API_HOST", "127.0.0.1")
PORT = int(os.environ.get("NYXAL_API_PORT", "8010"))
MAX_CONCURRENT_HTTP_REQUESTS = 8
HTTP_REQUEST_TIMEOUT_SECONDS = 30
API_TOKEN = os.environ.get("NYXAL_API_TOKEN", "")
PROXY_MODE = os.environ.get("NYXAL_API_BEHIND_PROXY", "").strip().lower() in {"1", "true", "yes", "on"}
DEFAULT_BROWSER_ORIGINS = frozenset(
    f"http://{host}:{port}"
    for host in ("127.0.0.1", "localhost", "[::1]")
    for port in {PORT, 3000, 5173, 8010}
)


def parse_allowed_origins(configured: str | None = None) -> frozenset[str]:
    """Compatibilidade para os testes e a configuração da API."""
    return _parse_allowed_origins(configured, default_origins=DEFAULT_BROWSER_ORIGINS)


CORS_ORIGINS = parse_allowed_origins(
    os.environ.get(
        "NYXAL_API_CORS_ORIGINS",
        os.environ.get("NYXAL_API_CORS_ORIGIN"),
    ),
)
NUCLEO_CONVERSACIONAL = NucleoConversacionalNixal()
INTEGRACAO_CONVERSACIONAL = IntegracaoSessaoTransporteNixal(
    transporte=TransporteConversacionalNixal(),
)
HABITAT_NYXOS = HabitatNixOS()
PERSISTENCIA_OPERACIONAL = PersistenciaOperacionalNixOS(
    STATE_DIR / "estado_nyxos_operacional.json"
)
DELTA_NYXOS = RegistroDeltaNixOS(
    STATE_DIR / "eventos_delta_nyxos.json"
)
RECURSOS_HABITAT = RecursosHabitatNixOS(BASE_DIR)
PRESENCA_MAQUINA = PresencaMaquinaNixOS(
    arquivo=STATE_DIR / "presenca_maquina_nyxos.json"
)
DESCOBERTA_CONTINUA_AE5 = DescobertaContinuaGovernadaAE5(
    repositorio=BASE_DIR,
    habilitada=False,
)
COLETOR_DATASET_DUAL_AE5 = ColetorDatasetDualAE5(
    repositorio=BASE_DIR,
    habilitada=False,
)
VPS_NYXOS = VpsNyxOS()
# A interface local confia no loopback e não envia Bearer. Isso basta para
# ligar/desligar a máquina, mas não pode autorizar ações destrutivas ou persistentes.
# Autostart altera a política persistente de inicialização da VM; proteja os dois
# sentidos da alteração, além da destruição do domínio.
ACOES_VPS_PROTEGIDAS = frozenset({"destroy", "autostart", "autostart_off"})
VPS_ACOES_PROTEGIDAS_HABILITADAS = os.environ.get(
    "NYXAL_VPS_ACACOES_IRREVERSIVEIS", ""
).strip().lower() in {"1", "true", "yes", "on"}
AMD_DEVELOPER_CLOUD = AmdDeveloperCloud()
AGENTE_NYXAL = NyxalAgentHub()
# O chat principal usa o mesmo roteador quando há provedores remotos configurados.
# O núcleo conversacional continua responsável por memória, contexto histórico e contrato.
NUCLEO_CONVERSACIONAL.dialogo.agent_hub = AGENTE_NYXAL
OBSERVABILIDADE_NYXOS = ObservabilidadeSistemaNixOS()
GMAIL_NYXOS = IntegracaoGmailNixOS()
CAPACIDADE_VISUAL_NYXOS = CapacidadeVisualGeminiNixOS()

# A fila de ordens é criada sob demanda: importar a API não deve migrar nem
# tocar no armazenamento privado da fila até que um endpoint de ordens seja usado.
_EXECUTOR_ORDENS_NYXAL = None
_EXECUTOR_ORDENS_LOCK = Lock()
MAX_BYTES_ORDEM_API = 16 * 1024
MAX_CHARS_ORDEM_API = 2000


def _obter_executor_ordens_nyxal():
    """Reutiliza o catálogo governado do núcleo e o armazenamento privado da fila."""
    global _EXECUTOR_ORDENS_NYXAL
    if _EXECUTOR_ORDENS_NYXAL is not None:
        return _EXECUTOR_ORDENS_NYXAL
    with _EXECUTOR_ORDENS_LOCK:
        if _EXECUTOR_ORDENS_NYXAL is not None:
            return _EXECUTOR_ORDENS_NYXAL
        from nixal_executor_ordens import ExecutorOrdensNixal
        from nixal_fila_tarefas import FilaTarefasNixal

        agente = NUCLEO_CONVERSACIONAL.agente
        fila = FilaTarefasNixal(capacidades=agente.capacidades)
        _EXECUTOR_ORDENS_NYXAL = ExecutorOrdensNixal(agente=agente, fila=fila)
        return _EXECUTOR_ORDENS_NYXAL


def _json_objeto_sem_chaves_duplicadas(pares):
    objeto = {}
    for chave, valor in pares:
        if chave in objeto:
            raise ValueError("chaves_json_duplicadas")
        objeto[chave] = valor
    return objeto


def _json_constante_invalida(_valor):
    raise ValueError("constante_json_nao_finita")


def _ler_payload_ordem(handler, *, max_bytes=MAX_BYTES_ORDEM_API, permitir_vazio=False):
    """Lê um objeto JSON limitado sem aceitar chaves duplicadas ou constantes não finitas."""
    try:
        comprimento = int(handler.headers.get("Content-Length", "0"))
    except (TypeError, ValueError):
        handler._send_json(400, {"estado": "entrada_invalida", "motivo": "Content-Length inválido."})
        return None
    if comprimento == 0 and permitir_vazio:
        return {}
    if comprimento <= 0:
        handler._send_json(400, {"estado": "entrada_invalida", "motivo": "O corpo JSON é obrigatório."})
        return None
    if comprimento > max_bytes:
        handler._send_json(413, {"estado": "payload_muito_grande", "motivo": "A ordem excede o limite permitido."})
        return None
    bruto = handler.rfile.read(comprimento)
    if len(bruto) != comprimento:
        handler._send_json(400, {"estado": "entrada_invalida", "motivo": "Corpo HTTP incompleto."})
        return None
    try:
        payload = json.loads(
            bruto.decode("utf-8"),
            object_pairs_hook=_json_objeto_sem_chaves_duplicadas,
            parse_constant=_json_constante_invalida,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
        handler._send_json(400, {"estado": "json_invalido", "motivo": "O corpo precisa ser um objeto JSON UTF-8 válido."})
        return None
    if not isinstance(payload, dict):
        handler._send_json(400, {"estado": "entrada_invalida", "motivo": "O corpo precisa ser um objeto JSON."})
        return None
    return payload


def _resumir_tarefa_ordem_api(tarefa, *, incluir_resultado=False):
    """Retorna somente metadados de tarefa; nunca argumentos ou conteúdo bruto da ordem."""
    if not isinstance(tarefa, dict):
        return None
    resumo = {}
    for campo in ("id", "capacidade", "estado"):
        valor = tarefa.get(campo)
        if isinstance(valor, str):
            resumo[campo] = valor[:160]
    criado = tarefa.get("criado_em")
    if isinstance(criado, (int, float)) and not isinstance(criado, bool) and criado == criado and abs(criado) != float("inf"):
        resumo["criado_em"] = criado
    if incluir_resultado:
        resultado = tarefa.get("resultado")
        if isinstance(resultado, dict):
            resultado_seguro = {
                "sucesso": resultado.get("sucesso") is True,
                "capacidade": resultado.get("capacidade")[:160]
                if isinstance(resultado.get("capacidade"), str) else resumo.get("capacidade", ""),
            }
            if "resultado" in resultado:
                resultado_seguro["resultado"] = resultado["resultado"]
            for campo in ("timestamp", "duracao_ms"):
                valor = resultado.get(campo)
                if isinstance(valor, (int, float)) and not isinstance(valor, bool) and valor == valor and abs(valor) != float("inf"):
                    resultado_seguro[campo] = valor
            resumo["resultado"] = resultado_seguro
        # Erro bruto pode conter caminhos ou detalhes locais; o estado terminal já
        # distingue falha sem refletir esse conteúdo para o cliente HTTP.
    return resumo


def _resumir_ordem_api(resultado):
    """Sanitiza a resposta do executor para o contrato HTTP, sem expor argumentos selecionados."""
    if not isinstance(resultado, dict):
        return {
            "sucesso": False,
            "estado": "resultado_invalido",
            "origem": "api_ordens_governadas",
            "valor": {},
        }
    valor = resultado.get("valor")
    if not isinstance(valor, dict):
        valor = {}
    execucao = valor.get("execucao")
    if not isinstance(execucao, dict) and isinstance(valor.get("id"), str):
        execucao = resultado
    if not isinstance(execucao, dict):
        execucao = {}
    valor_execucao = execucao.get("valor")
    tarefa_final = (
        valor_execucao
        if isinstance(valor_execucao, dict)
        and isinstance(valor_execucao.get("id"), str)
        and isinstance(valor_execucao.get("capacidade"), str)
        else None
    )
    tarefa_recebida = valor.get("tarefa")
    tarefa_meta = (
        valor_execucao
        if isinstance(valor_execucao, dict) and isinstance(valor_execucao.get("id"), str)
        else None
    )
    tarefa = tarefa_final or (
        tarefa_recebida if isinstance(tarefa_recebida, dict) else tarefa_meta
    )
    estado = resultado.get("estado")
    if not isinstance(estado, str):
        estado = execucao.get("estado") if isinstance(execucao.get("estado"), str) else "estado_indisponivel"
    executada = valor.get("executada")
    if not isinstance(executada, bool):
        executada = estado in {"concluida", "falhou", "negada"}
    resumo = _resumir_tarefa_ordem_api(
        tarefa,
        incluir_resultado=executada or estado == "tarefa_ja_existente",
    ) or {}
    return {
        "sucesso": resultado.get("sucesso") is True,
        "estado": estado[:100],
        "origem": "api_ordens_governadas",
        "valor": {
            "tarefa": resumo,
            "executada": executada,
            "idempotente": valor.get("idempotente") is True,
            "conhecimento_permanente": False,
            "arquitetura_modificada": False,
        },
    }


def _resumir_fila_ordens_api(fila):
    tarefas = fila.listar()
    resumo = [
        _resumir_tarefa_ordem_api(tarefa)
        for tarefa in tarefas[-50:]
        if isinstance(tarefa, dict)
    ]
    resumo = [item for item in resumo if item is not None]
    return {
        "sucesso": True,
        "estado": "fila_disponivel",
        "origem": "api_ordens_governadas",
        "valor": {
            "quantidade": len(tarefas),
            "pendentes": sum(1 for tarefa in tarefas if isinstance(tarefa, dict) and tarefa.get("estado") == "pendente"),
            "executando": sum(1 for tarefa in tarefas if isinstance(tarefa, dict) and tarefa.get("estado") == "executando"),
            "indeterminadas": sum(1 for tarefa in tarefas if isinstance(tarefa, dict) and tarefa.get("estado") == "resultado_indeterminado"),
            "tarefas_recentes": resumo,
            "somente_leitura": True,
        },
    }


# Observação e preparação governada: eventos/planos em memória, sem efeitos físicos.
DEFESA_AUTONOMA_NYXAL = DefesaAutonoma()
# A aprovação deixa de ser um campo do pedido: só vale se estiver registrada no
# diário durável por um principal autenticado. O gate continua sem execução —
# verificar uma aprovação muda o estado do plano simulado e nada mais.
DEFESA_DIARIO_APROVACOES = DiarioAprovacaoDefesa.do_ambiente()
DEFESA_EXECUTOR_GOVERNADO = ExecutorDefesaGovernada(
    verificador_aprovacao=DEFESA_DIARIO_APROVACOES.para_executor(),
)
DEFESA_AUDITORIA_DURAVEL = RegistroAuditoriaDefesaNixOS.do_ambiente()
DEFESA_EVENTOS_RECIENTES = deque(maxlen=256)
DEFESA_EVENTOS_LOCK = Lock()


def preparar_planos_defesa_dry_run(recomendacoes):
    """Encaminha recomendações válidas ao gate existente, sempre em modo dry-run."""
    if not isinstance(recomendacoes, list):
        return []

    planos = []
    for recomendacao in recomendacoes[:8]:
        if not isinstance(recomendacao, dict):
            continue
        try:
            resultado = DEFESA_EXECUTOR_GOVERNADO.preparar(recomendacao)
        except Exception:
            # A preparação é observabilidade não crítica: nunca derruba o gate HTTP.
            resultado = {
                "sucesso": False,
                "estado": "preparacao_indisponivel",
                "executor_ativo": False,
                "executor_autorizado": False,
                "efeito_executado": False,
            }
        if not isinstance(resultado, dict):
            resultado = {"sucesso": False, "estado": "preparacao_indisponivel"}

        plano = resultado.get("plano")
        plano = plano if isinstance(plano, dict) else {}
        tipo = str(recomendacao.get("tipo", ""))[:80]
        plano_id = resultado.get("plano_id") or plano.get("plano_id")
        exige_aprovacao = (
            True
            if tipo != "alertar_operador"
            else bool(plano.get("exige_aprovacao_humana", recomendacao.get("exige_aprovacao_humana", False)))
        )
        planos.append({
            "tipo": tipo,
            "estado": str(resultado.get("estado", "recomendacao_rejeitada"))[:48],
            "plano_id": str(plano_id)[:64] if plano_id else None,
            "expira_em": str(plano.get("expira_em", ""))[:64] or None,
            "modo": str(plano.get("modo", "dry_run" if resultado.get("sucesso") else "nao_preparado"))[:24],
            "exige_aprovacao_humana": exige_aprovacao,
            "aprovacao_verificada": bool(plano.get("aprovacao_verificada", False)),
            "executor_ativo": False,
            "executor_autorizado": False,
            "efeito_executado": False,
        })
    return planos
PIPER_BIN = Path(sys.executable).parent / "piper"
KOKORO_VOICE = os.environ.get("NYXAL_KOKORO_VOICE", "pf_dora")

try:
    KOKORO_SPEED = min(
        1.15,
        max(
            0.90,
            float(
                os.environ.get(
                    "NYXAL_KOKORO_SPEED",
                    "1.0",
                )
            ),
        ),
    )
except ValueError:
    KOKORO_SPEED = 1.0

WHISPER_MODEL_NAME = os.environ.get(
    "NYXAL_WHISPER_MODEL",
    "base",
)
WHISPER_MODEL = None
KOKORO_PIPELINE = None
TTS_MODEL = Path(
    os.environ.get(
        "NYXAL_TTS_MODEL",
        str(BASE_DIR / "voices/dii_pt-BR/dii_pt-BR.onnx"),
    )
)


def _precisa_contexto_sistema(mensagem: str) -> bool:
    texto = mensagem.lower()
    termos = (
        "sistema", "pc", "cpu", "ram", "memória", "memoria", "processo",
        "serviço", "servico", "serviços", "servicos", "recursos", "ocorrendo",
        "acontecendo", "computador", "máquina", "maquina", "notebook", "rodando",
        "funcionando", "travando", "lento", "temperatura", "disco", "armazenamento",
        "hardware", "saúde", "saude", "status do", "estado do", "residência",
        "residencia", "uso da", "uso do", "presença", "presenca", "nyxos",
    )
    return any(termo in texto for termo in termos)


def _precisa_contexto_email(mensagem: str) -> bool:
    texto = mensagem.lower()
    return any(termo in texto for termo in (
        "email", "e-mail", "gmail", "caixa de entrada", "inbox",
        "correio eletrônico", "correio eletronico", "meus e-mails",
        "meus emails", "mensagens do email", "mensagem do email",
    ))


def _precisa_contexto_agenda(mensagem: str) -> bool:
    texto = mensagem.lower()
    return any(termo in texto for termo in (
        "agenda", "calendário", "calendario", "compromisso", "compromissos",
        "reunião", "reuniao", "evento", "eventos", "horário de hoje",
        "horario de hoje", "o que tenho hoje", "próxima reunião",
        "proxima reuniao",
    ))


def _precisa_contexto_contatos(mensagem: str) -> bool:
    texto = mensagem.lower()
    return any(termo in texto for termo in (
        "contato", "contatos", "telefone de", "email de", "e-mail de",
        "endereço de e-mail", "endereco de email", "número de", "numero de",
    ))


def _precisa_contexto_drive(mensagem: str) -> bool:
    texto = mensagem.lower()
    return any(termo in texto for termo in (
        "google drive", "drive", "arquivo no google", "arquivos do drive",
        "documento no drive", "documentos no drive", "meus documentos",
    ))


def json_bytes(payload: dict) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")


def read_local_json(nome_arquivo: str) -> dict:
    caminho = BASE_DIR / nome_arquivo
    if not caminho.exists():
        return {}
    try:
        valor = json.loads(caminho.read_text(encoding="utf-8"))
        return valor if isinstance(valor, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def read_machine_presence() -> dict:
    """Lê a presença residente do arquivo atualizado pelo próprio ciclo."""
    try:
        return PresencaMaquinaNixOS(
            arquivo=STATE_DIR / "presenca_maquina_nyxos.json"
        ).contexto()
    except Exception as erro:
        return {
            "sucesso": False,
            "estado": "presenca_maquina_indisponivel",
            "origem": "presenca_maquina_nyxos",
            "motivo": f"{type(erro).__name__}: {erro}",
        }


def read_nyxos_contexto() -> dict:
    return {
        "sucesso": True,
        "estado": "nyxos_contexto_disponivel",
        "origem": "nyxos_contexto_residente",
        "corpo": read_local_json("estado_corpo_nixal.json"),
        "fisiologia": read_local_json("fisiologia_operacional_nyxos.json"),
        "plano_central_controle": read_local_json("plano_central_controle_nyxos.json"),
        "gateway_atuacao": read_local_json("gateway_atuacao_nyxos.json"),
        "runtime": read_local_json("estado_nyxal_runtime.json"),
        "governanca": {
            "execucao_fisica_habilitada": False,
            "autorizacao_explicita": False,
            "integracao_executada": False,
            "arquitetura_modificada": False,
            "conhecimento_permanente": False,
        },
    }


def caminho_interface(relativo: str) -> Path | None:
    raiz = (BASE_DIR / "interface").resolve()
    candidato = (raiz / relativo).resolve()
    try:
        candidato.relative_to(raiz)
    except ValueError:
        return None
    return candidato if candidato.is_file() else None


def get_whisper_model():
    global WHISPER_MODEL

    if WHISPER_MODEL is None:
        from faster_whisper import WhisperModel

        WHISPER_MODEL = WhisperModel(
            WHISPER_MODEL_NAME,
            device="cpu",
            compute_type="int8",
        )

    return WHISPER_MODEL


def transcribe_audio(audio_path: str) -> str:
    model = get_whisper_model()

    segments, _ = model.transcribe(
        audio_path,
        language="pt",
        vad_filter=True,
        condition_on_previous_text=False,
        temperature=0.0,
    )

    texto = " ".join(
        segmento.text.strip()
        for segmento in segments
        if segmento.text.strip()
    ).strip()

    return normalizar_texto_stt(texto)


def texto_para_fala(texto: str) -> str:
    """
    Converte os nomes escritos da Nyxal para a pronúncia desejada
    no TTS, sem alterar o texto visual retornado pela API.
    """
    substituicoes = {
        "Myqueyas": "Mayqueas",
        "Myke": "Mayque",
        "MYKE": "MAYQUE",
        "Nyxal": "Niquischáu",
        "NYXAL": "NIQUISCHÁU",
    }

    resultado = texto
    for escrito, falado in substituicoes.items():
        resultado = resultado.replace(escrito, falado)

    return resultado


def normalizar_texto_stt(texto: str) -> str:
    """
    Converte aproximações fonéticas do reconhecimento de voz
    para a grafia oficial usada pela Nyxal.
    """
    import re

    resultado = texto

    substituicoes = (
        (
            r"\bsenhora\s+myke\b",
            "senhor Myke",
        ),
        (
            r"\bsenhora\s+(?:myque|mike|mayque|maique|maike|myk)\b",
            "senhor Myke",
        ),
        (
            r"\b(?:myque|myke|mike|mayque|maique|maike|myk)\b",
            "Myke",
        ),
        (
            r"\b(?:nixal|aniksao|anixao|niquischau|niquichau|niquis hau|niquischáu)\b",
            "Nyxal",
        ),
        (
            r"\beu\s+sou\s+(?:a\s+)?nyxal\b",
            "eu sou a Nyxal",
        ),
        (
            r"\be\s+eu\s+sou\s+(?:a\s+)?nyxal\b",
            "e eu sou a Nyxal",
        ),
    )

    for padrao, substituto in substituicoes:
        resultado = re.sub(
            padrao,
            substituto,
            resultado,
            flags=re.IGNORECASE,
        )

    return resultado


def suavizar_audio_kokoro(
    chunks,
    sample_rate: int = 24000,
):
    """
    Junta segmentos do Kokoro com micro-fades/crossfade para reduzir
    pequenos cliques ou cortes perceptíveis entre trechos.
    """
    import numpy as np

    segmentos = [
        np.asarray(chunk, dtype=np.float32).reshape(-1)
        for chunk in chunks
        if np.asarray(chunk).size
    ]

    if not segmentos:
        raise RuntimeError(
            "O Kokoro não gerou nenhum segmento de áudio."
        )

    if len(segmentos) == 1:
        audio = segmentos[0].copy()
    else:
        audio = segmentos[0].copy()

        for segmento in segmentos[1:]:
            sobreposicao = min(
                int(sample_rate * 0.008),
                len(audio),
                len(segmento),
            )

            if sobreposicao <= 1:
                audio = np.concatenate(
                    (audio, segmento)
                )
                continue

            rampa = np.linspace(
                0.0,
                1.0,
                sobreposicao,
                dtype=np.float32,
            )

            trecho_final = audio[-sobreposicao:]
            trecho_inicial = segmento[:sobreposicao]

            audio[-sobreposicao:] = (
                trecho_final * (1.0 - rampa)
                + trecho_inicial * rampa
            )

            audio = np.concatenate(
                (audio, segmento[sobreposicao:])
            )

    fade = min(
        int(sample_rate * 0.005),
        len(audio) // 2,
    )

    if fade > 1:
        rampa_entrada = np.linspace(
            0.0,
            1.0,
            fade,
            dtype=np.float32,
        )
        rampa_saida = np.linspace(
            1.0,
            0.0,
            fade,
            dtype=np.float32,
        )

        audio[:fade] *= rampa_entrada
        audio[-fade:] *= rampa_saida

    pico = float(np.max(np.abs(audio)))

    if pico > 0.98:
        audio = audio * (0.98 / pico)

    return audio


def generate_kokoro_audio(texto: str, speed: float | None = None) -> bytes:
    global KOKORO_PIPELINE
    velocidade = KOKORO_SPEED if speed is None else min(1.15, max(0.90, float(speed)))

    if KOKORO_PIPELINE is None:
        from kokoro import KPipeline

        KOKORO_PIPELINE = KPipeline(
            lang_code="p",
        )

    import numpy as np
    import soundfile as sf

    chunks = []

    for _, _, audio in KOKORO_PIPELINE(
        texto_para_fala(texto),
        voice=KOKORO_VOICE,
        speed=velocidade,
    ):
        chunks.append(audio)

    audio = suavizar_audio_kokoro(
        chunks
    )

    with tempfile.NamedTemporaryFile(
        suffix=".wav",
        dir="/tmp",
    ) as arquivo_audio:
        sf.write(
            arquivo_audio.name,
            audio,
            24000,
        )
        arquivo_audio.seek(0)
        return arquivo_audio.read()

def format_chat_response(resultado: dict) -> str:
    if not resultado.get("sucesso"):
        return str(
            resultado.get(
                "motivo",
                "Não foi possível concluir a ordem.",
            )
        )

    execucao = (
        resultado.get("valor", {})
        .get("execucao", {})
    )
    pacote = execucao.get("valor", {})
    capacidade = pacote.get("capacidade")
    valor = pacote.get("resultado")

    # A execução da capacidade pode encapsular o valor em outro
    # objeto de resultado. Desembrulhamos somente esse nível.
    if (
        isinstance(valor, dict)
        and "resultado" in valor
        and valor.get("capacidade") == capacidade
    ):
        valor = valor.get("resultado")

    if capacidade == "obter_hora" and isinstance(valor, dict):
        hora = valor.get("hora")
        minuto = valor.get("minuto")
        segundo = valor.get("segundo")

        if (
            isinstance(hora, int)
            and not isinstance(hora, bool)
            and 0 <= hora <= 23
            and isinstance(minuto, int)
            and not isinstance(minuto, bool)
            and 0 <= minuto <= 59
            and isinstance(segundo, int)
            and not isinstance(segundo, bool)
            and 0 <= segundo <= 59
        ):
            periodo = (
                "da madrugada"
                if hora < 6
                else "da manhã"
                if hora < 12
                else "da tarde"
                if hora < 18
                else "da noite"
            )
            return (
                f"Agora são {hora:02d}:{minuto:02d}:{segundo:02d}, "
                f"{periodo}, senhor Myke."
            )

    if capacidade == "listar_arquivos" and isinstance(valor, list):
        quantidade = len(valor)
        if quantidade == 0:
            return "A pasta atual não contém arquivos listados."
        return f"Encontrei {quantidade} arquivos na pasta atual."

    if isinstance(valor, str):
        return valor

    return "Ordem executada com sucesso pela Nyxal."


def read_status() -> dict:
    estado_path = BASE_DIR / "estado_nixal.json"

    if not estado_path.exists():
        return {
            "estado": "arquivo_de_estado_nao_encontrado",
            "identidade": {
                "nome": "Nixal",
            },
        }

    try:
        estado = json.loads(
            estado_path.read_text(
                encoding="utf-8",
            )
        )

        if not isinstance(estado, dict):
            raise ValueError("estado da Nyxal não é um objeto JSON")

        return estado

    except (
        OSError,
        json.JSONDecodeError,
        ValueError,
    ) as erro:
        return {
            "estado": "erro_ao_ler_estado",
            "erro": str(erro),
        }



RESIDENCIA_UNIDADES = (
    "nyxos.target",
    "nyxal-api.service",
    "nyxos-residente.service",
    "nyxos-interface.service",
)

def residencia_snapshot() -> dict:
    unidades = []
    for nome in RESIDENCIA_UNIDADES:
        try:
            resultado = subprocess.run(
                ["systemctl", "--user", "show", nome, "--property=ActiveState,SubState,LoadState,MainPID,MemoryCurrent,CPUUsageNSec,UnitFileState,Description"],
                capture_output=True, text=True, timeout=3, check=False,
            )
            valores = {}
            for linha in resultado.stdout.splitlines():
                chave, separador, valor = linha.partition('=')
                if separador:
                    valores[chave] = valor
            active = valores.get("ActiveState", "unknown")
            substate = valores.get("SubState", "unknown")
            pid = int(valores.get("MainPID", "0") or 0)
            memory_bytes = int(valores.get("MemoryCurrent", "0") or 0)
            unidades.append({
                "name": nome,
                "description": valores.get("Description", nome),
                "status": active,
                "subState": substate,
                "loadState": valores.get("LoadState", "unknown"),
                "pid": pid or None,
                "memoryUsageMb": round(memory_bytes / 1024 / 1024, 2) if memory_bytes else 0,
                "cpuUsagePct": None,
                "enabled": valores.get("UnitFileState") in {"enabled", "static", "alias", "linked"},
            })
        except (OSError, ValueError, subprocess.TimeoutExpired) as erro:
            unidades.append({"name": nome, "description": nome, "status": "unknown", "subState": "unavailable", "loadState": "unknown", "pid": None, "memoryUsageMb": 0, "cpuUsagePct": None, "enabled": False, "erro": str(erro)})
    return {
        "sucesso": True,
        "estado": "residencia_observada",
        "origem": "systemd_user",
        "target": "nyxos.target",
        "unidades": unidades,
        "modo": "somente_leitura",
    }
class NyxalAPIHandler(BaseHTTPRequestHandler):
    server_version = "NyxalAPI"
    sys_version = ""

    def handle_one_request(self) -> None:
        """Correlaciona uma requisição sem registrar payloads, cabeçalhos ou query strings."""
        inicio = time.perf_counter()
        # O handler pode ser reutilizado em conexões keep-alive.
        self.command = None
        self.path = ""
        self._nyxal_request_id = token_urlsafe(12)
        self._nyxal_status_code = None
        erro_tipo = None
        try:
            super().handle_one_request()
        except Exception as erro:
            erro_tipo = type(erro).__name__
            raise
        finally:
            metodo = getattr(self, "command", None)
            caminho = getattr(self, "path", "")
            if metodo and caminho:
                # A instrumentação nunca deve derrubar a API se a trilha estiver indisponível.
                try:
                    TRILHA_HTTP.registrar(
                        request_id=self._nyxal_request_id,
                        method=metodo,
                        path=caminho,
                        status_code=self._nyxal_status_code,
                        duration_ms=(time.perf_counter() - inicio) * 1000.0,
                        error_type=erro_tipo,
                    )
                except Exception:
                    pass

    def parse_request(self) -> bool:
        """Recusa enquadramento HTTP ambíguo antes de qualquer rota."""
        if not super().parse_request():
            return False

        transfer_encoding = self.headers.get_all("Transfer-Encoding", [])
        content_lengths = self.headers.get_all("Content-Length", [])
        content_length_invalido = any(
            not valor.strip().isascii() or not valor.strip().isdigit()
            for valor in content_lengths
        )
        if transfer_encoding or len(content_lengths) > 1 or content_length_invalido:
            self.close_connection = True
            self._send_json(
                400,
                {
                    "estado": "enquadramento_http_invalido",
                    "motivo": (
                        "Transfer-Encoding e Content-Length duplicado ou inválido "
                        "não são aceitos por este servidor."
                    ),
                },
            )
            return False
        return True

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(HTTP_REQUEST_TIMEOUT_SECONDS)

    def send_response(self, code: int, message: str | None = None) -> None:
        self._nyxal_status_code = code
        super().send_response(code, message)

    def end_headers(self) -> None:
        request_id = getattr(self, "_nyxal_request_id", None)
        if request_id:
            self.send_header("X-Request-ID", request_id)
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    def _conexao_loopback_direta(self) -> bool:
        endereco = self.client_address[0] if self.client_address else ""
        cabecalhos_proxy = any(
            nome in self.headers
            for nome in ("Forwarded", "X-Forwarded-For", "X-Real-IP")
        )
        return (
            host_loopback(HOST)
            and endereco in {"127.0.0.1", "::1"}
            and not PROXY_MODE
            and not cabecalhos_proxy
        )

    def _host_loopback_autorizado(self) -> bool:
        host_header = self.headers.get("Host", "").strip()
        if not host_header or any(char.isspace() for char in host_header):
            return False
        try:
            parsed_host = urlsplit(f"//{host_header}")
            hostname = parsed_host.hostname
            port = parsed_host.port
        except ValueError:
            return False
        try:
            listener_port = int(self.server.server_address[1])
        except (AttributeError, IndexError, TypeError, ValueError):
            listener_port = PORT
        return (
            host_loopback(hostname or "")
            and port == listener_port
            and parsed_host.username is None
            and parsed_host.password is None
            and parsed_host.path == ""
            and not parsed_host.query
            and not parsed_host.fragment
            and parsed_host.netloc.lower() == host_header.lower()
            and "?" not in host_header
            and "#" not in host_header
        )

    def _send_security_headers(self) -> None:
        """Emite cabeçalhos defensivos e CORS apenas para origens permitidas."""
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        origin = self.headers.get("Origin")
        normalized = normalize_origin(origin) if origin is not None else None
        if normalized is not None and normalized in CORS_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", normalized)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

    def _origem_api_permitida(self) -> bool:
        """Valida Host em loopback direto e qualquer Origin fornecida."""
        if self._conexao_loopback_direta() and not self._host_loopback_autorizado():
            self._send_json(403, {
                "estado": "origem_nao_permitida",
                "motivo": "Host local inválido; requisição rejeitada antes da rota.",
            })
            return False
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        normalized = normalize_origin(origin)
        if normalized is not None and normalized in CORS_ORIGINS:
            return True
        self._send_json(403, {
            "estado": "origem_nao_permitida",
            "motivo": "A origem web não está na lista de origens autorizadas.",
        })
        return False

    def _send_json(
        self,
        status_code: int,
        payload: dict,
    ) -> None:
        body = json_bytes(payload)

        self.send_response(status_code)
        self.send_header(
            "Content-Type",
            "application/json; charset=utf-8",
        )
        self.send_header(
            "Content-Length",
            str(len(body)),
        )
        self._send_security_headers()
        self.end_headers()

        self.wfile.write(body)

    def _send_bytes(
        self,
        status_code: int,
        body: bytes,
        content_type: str,
    ) -> None:
        self.send_response(status_code)
        self.send_header(
            "Content-Type",
            content_type,
        )
        self.send_header(
            "Content-Length",
            str(len(body)),
        )
        self._send_security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _registrar_falha_autenticacao(self) -> None:
        """Registra apenas metadados da falha; nunca captura token, corpo ou cabeçalhos."""
        try:
            endereco = self.client_address[0] if self.client_address else ""
            decisao = DEFESA_AUTONOMA_NYXAL.avaliar({
                "tipo": "falha_autenticacao",
                "fonte_sinal": "api-auth",
                "origem_ip": endereco,
            })
            if decisao.get("estado") != "avaliado":
                return

            evento = decisao.get("evento")
            evento = evento if isinstance(evento, dict) else {}
            severidade = decisao.get("severidade")
            if severidade not in {"informativa", "baixa", "media", "alta", "critica"}:
                severidade = "informativa"
            motivos = decisao.get("motivos")
            motivos = motivos if isinstance(motivos, list) else []
            recomendacoes = decisao.get("recomendacoes")
            recomendacoes = recomendacoes if isinstance(recomendacoes, list) else []
            # Cada recomendação é preparada exatamente uma vez para evitar
            # criar duplicação idempotente durante a construção do mesmo evento.
            planos_dry_run = preparar_planos_defesa_dry_run(recomendacoes)
            resumo_recomendacoes = []
            indice_plano = 0
            for recomendacao in recomendacoes[:8]:
                if not isinstance(recomendacao, dict):
                    continue
                resumo_plano = (
                    planos_dry_run[indice_plano]
                    if indice_plano < len(planos_dry_run)
                    else {}
                )
                indice_plano += 1
                resumo_recomendacoes.append({
                    "tipo": str(recomendacao.get("tipo", ""))[:80],
                    "escopo": str(recomendacao.get("escopo", ""))[:128],
                    "motivo": str(recomendacao.get("motivo", ""))[:160],
                    "exige_aprovacao_humana": bool(
                        resumo_plano.get("exige_aprovacao_humana", True)
                    ),
                    "executor_autorizado": False,
                    "efeito_executado": False,
                })

            registro = {
                "id": token_urlsafe(12),
                "observado_em": datetime.now(timezone.utc).isoformat(),
                "tipo": "falha_autenticacao",
                "fonte_sinal": "api-auth",
                "origem_ip": evento.get("origem_ip"),
                "estado": "avaliado",
                "severidade": severidade,
                "motivos": [str(motivo)[:80] for motivo in motivos[:8]],
                "recomendacoes": resumo_recomendacoes,
                "planos_dry_run": planos_dry_run,
                "executor_autorizado": False,
                "efeito_executado": False,
            }
            with DEFESA_EVENTOS_LOCK:
                DEFESA_EVENTOS_RECIENTES.append(registro)
            resultado_auditoria = DEFESA_AUDITORIA_DURAVEL.registrar(registro)
            if not resultado_auditoria.get("sucesso"):
                print(
                    "[NYXAL_DEFESA] persistencia_auditoria_indisponivel",
                    file=sys.stderr,
                )
        except Exception as erro:
            # A telemetria não pode derrubar a barreira de autenticação.
            print(
                f"[NYXAL_DEFESA] falha_observacao={type(erro).__name__}",
                file=sys.stderr,
            )

    def _authorized(self) -> bool:
        if not API_TOKEN:
            self._send_json(
                503,
                {
                    "estado": "api_nao_configurada",
                    "erro": "NYXAL_API_TOKEN não configurado",
                },
            )
            return False

        authorization = self.headers.get(
            "Authorization",
            "",
        )

        if not authorization.startswith("Bearer "):
            self._registrar_falha_autenticacao()
            self._send_json(
                401,
                {
                    "estado": "nao_autorizado",
                },
            )
            return False

        token = authorization.removeprefix("Bearer ").strip()

        if not compare_digest(token.encode("utf-8"), API_TOKEN.encode("utf-8")):
            self._registrar_falha_autenticacao()
            self._send_json(
                403,
                {
                    "estado": "acesso_negado",
                },
            )
            return False

        return True

    def _local_ou_autorizado(self) -> bool:
        # Proxy reverso é uma fronteira de autenticação: até pedidos feitos
        # diretamente por loopback precisam de Bearer quando esse modo está ativo.
        if PROXY_MODE:
            return self._authorized()

        # Fora do modo proxy, uma origem web não-local exige Bearer mesmo se
        # a conexão chegar por loopback; Origin não autentica o usuário.
        origem = self.headers.get("Origin")
        if origem is not None and not origin_host_loopback(origem):
            return self._authorized()
        if self._conexao_loopback_direta():
            return True
        return self._authorized()

    def do_OPTIONS(self) -> None:
        if not self._origem_api_permitida():
            return
        self.send_response(204)
        self._send_security_headers()
        self.end_headers()

    def do_POST(self) -> None:
        if not self._origem_api_permitida():
            return
        parsed_path = urlsplit(self.path).path
        # Em modo proxy, toda mutação exige Bearer; todos os POST /api/* também passam pelo gate.
        if (
            (PROXY_MODE or parsed_path.startswith("/api/"))
            and not self._local_ou_autorizado()
        ):
            return

        if parsed_path == "/api/agent/orders":
            payload = _ler_payload_ordem(self)
            if payload is None:
                return
            if not {"ordem"}.issubset(payload) or set(payload) - {"ordem", "chave_idempotencia"}:
                self._send_json(400, {
                    "estado": "entrada_invalida",
                    "motivo": "Envie 'ordem' e, opcionalmente, 'chave_idempotencia'.",
                })
                return
            ordem = payload.get("ordem")
            if not isinstance(ordem, str) or not ordem.strip() or len(ordem) > MAX_CHARS_ORDEM_API:
                self._send_json(400, {
                    "estado": "ordem_invalida",
                    "motivo": f"A ordem precisa conter de 1 a {MAX_CHARS_ORDEM_API} caracteres.",
                })
                return
            chave_idempotencia = payload.get("chave_idempotencia")
            if chave_idempotencia is not None and (
                not isinstance(chave_idempotencia, str)
                or not chave_idempotencia.strip()
                or len(chave_idempotencia) > 160
            ):
                self._send_json(400, {
                    "estado": "chave_idempotencia_invalida",
                    "motivo": "A chave de idempotência precisa ter de 1 a 160 caracteres.",
                })
                return
            try:
                executor = _obter_executor_ordens_nyxal()
                if chave_idempotencia is None:
                    resultado_ordem = executor.atender(ordem.strip())
                else:
                    resultado_ordem = executor.atender(
                        ordem.strip(),
                        chave_idempotencia=chave_idempotencia,
                    )
                resposta_ordem = _resumir_ordem_api(resultado_ordem)
            except Exception:
                # Não refletir caminhos, prompts, argumentos ou detalhes internos do executor.
                self._send_json(503, {
                    "estado": "executor_indisponivel",
                    "motivo": "A ordem não pôde ser processada pelo executor governado.",
                })
                return
            estado_ordem = resposta_ordem.get("estado")
            if estado_ordem in {
                "tarefa_enfileirada_aguardando_ordem",
                "tarefa_enfileirada_aguardando_execucao_anterior",
            }:
                status_ordem = 202
            else:
                status_ordem = 200 if resposta_ordem.get("sucesso") is True else 422
            self._send_json(status_ordem, resposta_ordem)
            return

        if parsed_path == "/api/agent/orders/next":
            payload = _ler_payload_ordem(self, permitir_vazio=True, max_bytes=4096)
            if payload is None:
                return
            if payload:
                self._send_json(400, {
                    "estado": "entrada_invalida",
                    "motivo": "Esta rota não aceita campos; use um objeto vazio ou corpo vazio.",
                })
                return
            try:
                executor = _obter_executor_ordens_nyxal()
                execucao = executor.fila.executar_proxima()
                resposta_execucao = _resumir_ordem_api({
                    "sucesso": execucao.get("sucesso") is True,
                    "estado": execucao.get("estado", "estado_indisponivel"),
                    "valor": {"execucao": execucao},
                })
            except Exception:
                self._send_json(503, {
                    "estado": "fila_indisponivel",
                    "motivo": "A fila governada não pôde executar a próxima tarefa.",
                })
                return
            estado_execucao = resposta_execucao.get("estado")
            if estado_execucao == "tarefa_em_execucao":
                status_execucao = 409
            elif estado_execucao in {"fila_vazia", "concluida"}:
                status_execucao = 200
            else:
                status_execucao = 200 if resposta_execucao.get("sucesso") is True else 422
            self._send_json(status_execucao, resposta_execucao)
            return

        if self.path == "/api/agent/image":
            if not self._local_ou_autorizado():
                return
            try:
                content_length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json(400, {"estado": "entrada_invalida", "motivo": "Content-Length inválido."})
                return
            if content_length <= 0 or content_length > 12 * 1024 * 1024:
                self._send_json(400 if content_length <= 0 else 413, {
                    "estado": "entrada_visual_invalida",
                    "motivo": "O pedido deve conter JSON e não pode exceder 12 MiB.",
                })
                return
            try:
                bruto = self.rfile.read(content_length)
                if len(bruto) != content_length:
                    self._send_json(400, {
                        "estado": "entrada_visual_invalida",
                        "motivo": "Corpo HTTP incompleto.",
                    })
                    return
                payload = json.loads(
                    bruto.decode("utf-8"),
                    object_pairs_hook=_json_objeto_sem_chaves_duplicadas,
                    parse_constant=_json_constante_invalida,
                )
            except (
                UnicodeDecodeError,
                json.JSONDecodeError,
                ValueError,
                RecursionError,
            ):
                self._send_json(
                    400,
                    {
                        "estado": "entrada_visual_invalida",
                        "motivo": "O corpo precisa ser JSON UTF-8 válido, sem chaves duplicadas ou números não finitos.",
                    },
                )
                return
            if not isinstance(payload, dict):
                self._send_json(400, {"estado": "entrada_visual_invalida", "motivo": "O corpo precisa ser um objeto JSON."})
                return
            try:
                result = CAPACIDADE_VISUAL_NYXOS.gerar_ou_editar(
                    prompt=payload.get("prompt", ""),
                    imagem_base64=payload.get("imagem_base64"),
                    mime_type=payload.get("mime_type"),
                    imagens_referencia=payload.get("imagens_referencia"),
                )
                self._send_json(200, result)
            except ValueError as erro:
                self._send_json(400, {"estado": "entrada_visual_invalida", "motivo": str(erro)})
            except RuntimeError as erro:
                self._send_json(503, {"estado": "capacidade_visual_indisponivel", "motivo": str(erro)})
            except Exception as erro:
                self._send_json(502, {"estado": "falha_visual", "motivo": f"{type(erro).__name__}: operação visual indisponível."})
            return

        if self.path == "/api/amd-cloud/check":
            if not self._authorized():
                return
            resultado = AMD_DEVELOPER_CLOUD.verificar_conexao()
            self._send_json(200 if resultado.get("sucesso") else 503, resultado)
            return

        if self.path in {"/api/vps/action", "/api/vps/provisionar"}:
            # Provisionar VM grava discos, injeta chave SSH e registra domínio
            # no hypervisor. Diferente de ligar/desligar no painel local, essa
            # operação exige identidade explícita mesmo em loopback.
            if self.path == "/api/vps/provisionar" and not self._authorized():
                return
            try:
                content_length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json(400, {"estado": "entrada_invalida", "motivo": "Content-Length inválido."})
                return

            if content_length <= 0 or content_length > 32 * 1024:
                self._send_json(400 if content_length <= 0 else 413, {
                    "estado": "entrada_invalida",
                    "motivo": "Payload VPS inválido.",
                })
                return

            try:
                payload = json.loads(self.rfile.read(content_length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(400, {"estado": "entrada_invalida", "motivo": "JSON VPS inválido."})
                return

            if not isinstance(payload, dict):
                self._send_json(400, {"estado": "entrada_invalida", "motivo": "Payload VPS precisa ser objeto."})
                return

            try:
                if self.path == "/api/vps/action":
                    acao = payload.get("acao")
                    if acao in ACOES_VPS_PROTEGIDAS:
                        if not VPS_ACOES_PROTEGIDAS_HABILITADAS:
                            self._send_json(423, {
                                "estado": "acao_nao_habilitada",
                                "motivo": "Ações administrativas protegidas de VM estão desativadas por padrão.",
                            })
                            return
                        # Loopback não é autorização: exige Bearer mesmo no painel local.
                        if not self._authorized():
                            return
                    resultado = VPS_NYXOS.action(
                        nome=payload.get("nome"),
                        acao=acao,
                    )
                else:
                    resultado = VPS_NYXOS.provisionar(
                        nome=payload.get("nome"),
                        image_path=payload.get("image_path"),
                        memory_mb=payload.get("memory_mb", 2048),
                        vcpus=payload.get("vcpus", 2),
                        disk_gb=payload.get("disk_gb", 20),
                        autostart=payload.get("autostart", True),
                        username=payload.get("username", "ubuntu"),
                        ssh_public_key=payload.get("ssh_public_key"),
                    )
                self._send_json(200 if resultado.get("sucesso") else 422, resultado)
            except (TypeError, ValueError, FileNotFoundError, FileExistsError) as erro:
                self._send_json(400, {"estado": "entrada_vps_invalida", "motivo": "A solicitação VPS é inválida."})
            except Exception as erro:
                self._send_json(500, {"estado": "erro_vps", "motivo": "A operação de VPS não pôde ser concluída."})
            return

        if self.path == "/api/stt":
            try:
                content_length = int(
                    self.headers.get("Content-Length", "0")
                )
            except ValueError:
                self._send_json(
                    400,
                    {
                        "estado": "entrada_invalida",
                        "motivo": "Content-Length inválido.",
                    },
                )
                return

            if content_length <= 0:
                self._send_json(
                    400,
                    {
                        "estado": "entrada_invalida",
                        "motivo": "O áudio é obrigatório.",
                    },
                )
                return

            if content_length > 15 * 1024 * 1024:
                self._send_json(
                    413,
                    {
                        "estado": "audio_muito_grande",
                        "motivo": "O áudio excede 15 MiB.",
                    },
                )
                return

            audio_data = self.rfile.read(content_length)
            content_type = (
                self.headers.get(
                    "Content-Type",
                    "application/octet-stream",
                )
                .split(";")[0]
                .strip()
                .lower()
            )

            extensoes = {
                "audio/webm": ".webm",
                "audio/ogg": ".ogg",
                "audio/wav": ".wav",
                "audio/x-wav": ".wav",
                "audio/mpeg": ".mp3",
                "audio/mp4": ".mp4",
                "audio/aac": ".aac",
            }
            suffix = extensoes.get(content_type, ".audio")

            try:
                with tempfile.NamedTemporaryFile(
                    suffix=suffix,
                    dir="/tmp",
                ) as arquivo_audio:
                    arquivo_audio.write(audio_data)
                    arquivo_audio.flush()

                    texto = transcribe_audio(
                        arquivo_audio.name
                    )

                self._send_json(
                    200,
                    {
                        "sucesso": True,
                        "estado": (
                            "transcricao_concluida"
                            if texto
                            else "audio_sem_fala"
                        ),
                        "texto": texto,
                        "modelo": WHISPER_MODEL_NAME,
                    },
                )
            except Exception as erro:
                self._send_json(
                    500,
                    {
                        "estado": "erro_ao_transcrever",
                        "motivo": "A transcrição do áudio não pôde ser concluída.",
                    },
                )
            return

        if self.path == "/api/tts":
            try:
                content_length = int(
                    self.headers.get("Content-Length", "0")
                )
            except ValueError:
                self._send_json(
                    400,
                    {
                        "estado": "entrada_invalida",
                        "motivo": "Content-Length inválido.",
                    },
                )
                return

            if content_length <= 0 or content_length > 16 * 1024:
                self._send_json(
                    400 if content_length <= 0 else 413,
                    {
                        "estado": (
                            "entrada_invalida"
                            if content_length <= 0
                            else "entrada_muito_grande"
                        ),
                        "motivo": (
                            "O corpo da requisição é obrigatório."
                            if content_length <= 0
                            else "O corpo da requisição excede 16 KiB."
                        ),
                    },
                )
                return

            try:
                payload = json.loads(
                    self.rfile.read(content_length).decode("utf-8")
                )
            except (
                UnicodeDecodeError,
                json.JSONDecodeError,
            ):
                self._send_json(
                    400,
                    {
                        "estado": "entrada_invalida",
                        "motivo": "O corpo precisa ser um JSON UTF-8 válido.",
                    },
                )
                return

            texto = (
                payload.get("texto")
                if isinstance(payload, dict)
                else None
            )

            if not isinstance(texto, str) or not texto.strip():
                self._send_json(
                    400,
                    {
                        "estado": "entrada_invalida",
                        "motivo": "O campo 'texto' precisa ser um texto não vazio.",
                    },
                )
                return

            contexto_usuario = (
                payload.get("contexto_usuario", "")
                if isinstance(payload, dict)
                else ""
            )
            if not isinstance(contexto_usuario, str):
                self._send_json(
                    400,
                    {
                        "estado": "entrada_invalida",
                        "motivo": "O campo 'contexto_usuario' precisa ser um texto.",
                    },
                )
                return
            perfil_voz = payload.get("perfil_voz", "padrao")
            if not isinstance(perfil_voz, str) or perfil_voz not in {"padrao", "cena"}:
                self._send_json(
                    400,
                    {
                        "estado": "perfil_voz_invalido",
                        "motivo": "O perfil de voz precisa ser 'padrao' ou 'cena'.",
                    },
                )
                return

            contexto_usuario = contexto_usuario[:4000]
            perfil_fala = choose_speech_profile(
                contexto_usuario,
                texto,
                KOKORO_SPEED,
                mode=perfil_voz,
            )
            texto_falado = prepare_spoken_reply(
                texto,
                contexto_usuario,
                perfil_fala,
            ) or texto.strip()
            # The Piper CLI's length scale is inverse to the relative speech rate.
            velocidade_relativa = perfil_fala.speed / max(0.90, KOKORO_SPEED)
            velocidade_relativa = min(1.10, max(0.90, velocidade_relativa))
            piper_length_scale = 1.0 / velocidade_relativa
            audio = None

            try:
                audio = generate_kokoro_audio(texto_falado, speed=perfil_fala.speed)

                self._send_bytes(
                    200,
                    audio,
                    "audio/wav",
                )
            except Exception as kokoro_erro:
                print("[Nyxal-API] Kokoro falhou; tentando o fallback Piper.")

                if not PIPER_BIN.exists() or not TTS_MODEL.exists():
                    self._send_json(
                        503,
                        {
                            "estado": "tts_nao_configurado",
                            "motivo": "Kokoro e Piper não estão disponíveis.",
                        },
                    )
                    return

                try:
                    with tempfile.NamedTemporaryFile(
                        suffix=".wav",
                        dir="/tmp",
                    ) as arquivo_audio:
                        processo = subprocess.run(
                            [
                                str(PIPER_BIN),
                                "--model",
                                str(TTS_MODEL),
                                "--output_file",
                                arquivo_audio.name,
                                "--length_scale",
                                f"{piper_length_scale:.3f}",
                            ],
                            input=texto_falado.strip() + "\n",
                            text=True,
                            capture_output=True,
                            timeout=30,
                            check=False,
                        )

                        if processo.returncode != 0:
                            self._send_json(
                                500,
                                {
                                    "estado": "erro_ao_gerar_audio",
                                    "motivo": "O Piper não conseguiu gerar o áudio.",
                                },
                            )
                            return

                        arquivo_audio.seek(0)
                        audio = arquivo_audio.read()

                    self._send_bytes(
                        200,
                        audio,
                        "audio/wav",
                    )
                except subprocess.TimeoutExpired:
                    self._send_json(
                        504,
                        {
                            "estado": "tts_timeout",
                            "motivo": "A geração do áudio excedeu 30 segundos.",
                        },
                    )
                except OSError as erro:
                    self._send_json(
                        500,
                        {
                            "estado": "erro_ao_gerar_audio",
                            "motivo": "O mecanismo de áudio local não pôde ser iniciado.",
                        },
                    )
            return

        if self.path not in {"/api/chat", "/api/agent/chat"}:
            self._send_json(
                404,
                {
                    "estado": "rota_nao_encontrada",
                },
            )
            return

        try:
            content_length = int(
                self.headers.get("Content-Length", "0")
            )
        except ValueError:
            self._send_json(
                400,
                {
                    "estado": "entrada_invalida",
                    "motivo": "Content-Length inválido.",
                },
            )
            return

        if content_length <= 0:
            self._send_json(
                400,
                {
                    "estado": "entrada_invalida",
                    "motivo": "O corpo da requisição é obrigatório.",
                },
            )
            return

        if content_length > 64 * 1024:
            self._send_json(
                413,
                {
                    "estado": "entrada_muito_grande",
                    "motivo": "O corpo da requisição excede 64 KiB.",
                },
            )
            return

        try:
            payload = json.loads(
                self.rfile.read(content_length).decode("utf-8")
            )
        except (
            UnicodeDecodeError,
            json.JSONDecodeError,
        ):
            self._send_json(
                400,
                {
                    "estado": "entrada_invalida",
                    "motivo": "O corpo precisa ser um JSON UTF-8 válido.",
                },
            )
            return

        if not isinstance(payload, dict):
            self._send_json(
                400,
                {
                    "estado": "entrada_invalida",
                    "motivo": "O corpo precisa ser um objeto JSON.",
                },
            )
            return

        mensagem = payload.get("mensagem")
        sessao_id = payload.get("sessao")
        perfil_resposta = payload.get("perfil_resposta")
        if perfil_resposta is not None and (
            not isinstance(perfil_resposta, str)
            or perfil_resposta not in {"padrao", "cena"}
        ):
            self._send_json(
                400,
                {
                    "estado": "perfil_resposta_invalido",
                    "motivo": "O perfil de resposta precisa ser 'padrao' ou 'cena'.",
                },
            )
            return

        if not isinstance(mensagem, str) or not mensagem.strip():
            self._send_json(
                400,
                {
                    "estado": "entrada_invalida",
                    "motivo": "O campo 'mensagem' precisa ser um texto não vazio.",
                },
            )
            return

        if sessao_id is not None and (
            not isinstance(sessao_id, str)
            or not sessao_id.strip()
        ):
            self._send_json(
                400,
                {
                    "estado": "entrada_invalida",
                    "motivo": "O campo 'sessao' precisa ser uma string não vazia.",
                },
            )
            return

        provedor_conversa: str | None = None
        contexto_sistema_conversa: dict[str, Any] | None = None
        if self.path == "/api/agent/chat" or payload.get("provedor") is not None:
            provedor_solicitado = payload.get("provedor", "nyxal")
            if provedor_solicitado is not None and not isinstance(provedor_solicitado, str):
                self._send_json(400, {"estado": "provedor_invalido", "motivo": "O campo provedor precisa ser texto."})
                return
            provedor = provedor_solicitado.strip().lower()
            try:
                provedor_resolvido = AGENTE_NYXAL.resolve_provider(provedor)
                provedor_conversa = provedor_resolvido
                contexto_sistema_conversa = {}
                if provedor_resolvido == "nyxal" and _precisa_contexto_sistema(mensagem):
                    contexto_sistema_conversa["observabilidade"] = OBSERVABILIDADE_NYXOS.snapshot()
                    contexto_sistema_conversa["residencia"] = residencia_snapshot()
                if provedor_resolvido == "nyxal" and _precisa_contexto_email(mensagem):
                    try:
                        status_google = GMAIL_NYXOS.status()
                        contexto_sistema_conversa["gmail"] = (
                            GMAIL_NYXOS.listar_mensagens(query="is:unread newer_than:7d", limite=10)
                            if status_google.get("servicos_disponiveis", {}).get("gmail")
                            and status_google.get("estado") == "configurado"
                            else status_google
                        )
                    except Exception:
                        contexto_sistema_conversa["gmail"] = {
                            "estado": "gmail_indisponivel",
                            "somente_leitura": True,
                            "motivo": "Não foi possível consultar o Gmail nesta solicitação.",
                        }
                if provedor_resolvido == "nyxal" and _precisa_contexto_agenda(mensagem):
                    try:
                        contexto_sistema_conversa["agenda"] = GMAIL_NYXOS.listar_eventos(limite=12, dias=14)
                    except Exception:
                        contexto_sistema_conversa["agenda"] = {
                            "estado": "agenda_indisponivel", "somente_leitura": True,
                        }
                if provedor_resolvido == "nyxal" and _precisa_contexto_contatos(mensagem):
                    try:
                        contexto_sistema_conversa["contatos"] = GMAIL_NYXOS.listar_contatos(limite=25)
                    except Exception:
                        contexto_sistema_conversa["contatos"] = {
                            "estado": "contatos_indisponiveis", "somente_leitura": True,
                        }
                if provedor_resolvido == "nyxal" and _precisa_contexto_drive(mensagem):
                    try:
                        contexto_sistema_conversa["google_drive"] = GMAIL_NYXOS.listar_arquivos_drive(limite=25)
                    except Exception:
                        contexto_sistema_conversa["google_drive"] = {
                            "estado": "drive_indisponivel", "somente_leitura": True,
                        }
            except ValueError as erro:
                self._send_json(400, {"estado": "provedor_invalido", "motivo": str(erro)})
                return
            except RuntimeError:
                self._send_json(503, {
                    "estado": "provedor_indisponivel",
                    "motivo": "A conversa local não está disponível.",
                })
                return
            except Exception as erro:
                self._send_json(502, {
                    "estado": "falha_no_agente",
                    "motivo": f"{type(erro).__name__}: integração indisponível.",
                })
                return

        try:
            argumentos_conversa = {
                "texto": mensagem,
                "nucleo": NUCLEO_CONVERSACIONAL,
                "sessao_id": sessao_id,
            }
            if provedor_conversa is not None:
                argumentos_conversa["provedor"] = provedor_conversa
                argumentos_conversa["contexto_sistema"] = contexto_sistema_conversa
            if perfil_resposta is not None:
                argumentos_conversa["perfil_resposta"] = perfil_resposta
            resultado = INTEGRACAO_CONVERSACIONAL.processar_mensagem(
                **argumentos_conversa,
            )
        except Exception as erro:
            self._send_json(
                500,
                {
                    "estado": "erro_ao_processar_conversa",
                    "motivo": "Não foi possível processar a conversa.",
                },
            )
            return

        transporte = (
            resultado.get("valor", {})
            if isinstance(resultado.get("valor"), dict)
            else {}
        ).get("transporte", {})

        resposta_estruturada = (
            transporte.get("resposta")
            if isinstance(transporte, dict)
            else None
        )

        if provedor_conversa is not None and isinstance(resposta_estruturada, dict):
            dados_resposta = resposta_estruturada.get("valor")
            if (
                isinstance(dados_resposta, dict)
                and dados_resposta.get("modo") == "dialogo_indisponivel"
            ):
                self._send_json(503, {
                    "estado": "provedor_indisponivel",
                    "motivo": "O provedor selecionado não está disponível.",
                    "sessao": resultado.get("sessao"),
                })
                return

        resposta_textual = (
            resposta_estruturada.get("resposta")
            if isinstance(resposta_estruturada, dict)
            else None
        )

        resposta = dict(resultado)
        resposta["resposta"] = (
            resposta_textual
            if isinstance(resposta_textual, str)
            else (
                resultado.get("erro")
                or "A Nyxal não conseguiu processar a mensagem."
            )
        )

        resposta["sessao"] = resultado.get("sessao")
        if isinstance(resposta_estruturada, dict):
            valor_resposta = resposta_estruturada.get("valor")
            if isinstance(valor_resposta, dict):
                for campo in ("modelo", "provedor", "mensagens_consideradas"):
                    valor = valor_resposta.get(campo)
                    if isinstance(valor, (str, int)):
                        resposta[campo] = valor

        self._send_json(
            200 if resultado.get("sucesso") else 422,
            resposta,
        )

    def do_GET(self) -> None:
        parsed_path = urlsplit(self.path).path
        if not self._origem_api_permitida():
            return
        # /health permanece público; em modo proxy todo o restante exige Bearer,
        # inclusive rotas futuras e os assets do shell.
        if PROXY_MODE and parsed_path != "/health":
            if not self._authorized():
                return
        elif parsed_path.startswith("/api/") and not self._local_ou_autorizado():
            return
        is_agent_or_workspace = (
            parsed_path in {"/api/agent/status", "/api/agent/contexto", "/api/agent/defesa", "/api/integracoes/google/status", "/api/integracoes/gmail/status"}
            or parsed_path.startswith("/api/integracoes/google/")
            or parsed_path.startswith("/api/integracoes/gmail/")
        )
        if is_agent_or_workspace and not self._local_ou_autorizado():
            return

        if parsed_path == "/api/agent/orders":
            try:
                executor = _obter_executor_ordens_nyxal()
                resposta_fila = _resumir_fila_ordens_api(executor.fila)
            except Exception:
                self._send_json(503, {
                    "estado": "fila_indisponivel",
                    "motivo": "A fila governada não está disponível.",
                })
                return
            self._send_json(200, resposta_fila)
            return

        if parsed_path == "/":
            # Uma única interface: o modo ?modo=voz é apresentado pelo próprio HTML.
            # Não permita que um bundle Display antigo sobrescreva o dashboard principal.
            caminho = caminho_interface("index.html")
            if caminho is None:
                self._send_json(404, {"estado": "interface_indisponivel"})
                return
            corpo = caminho.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(corpo)))
            self._send_security_headers()
            self.end_headers()
            self.wfile.write(corpo)
            return

        if parsed_path == "/display" or parsed_path.startswith("/display/"):
            self.send_response(308)
            self.send_header("Location", "/")
            self.send_header("Content-Length", "0")
            self._send_security_headers()
            self.end_headers()
            return

        if parsed_path in {
            "/interface/index-legacy.html",
            "/interface/nyxos-panel.html",
            "/interface/startup.html",
        }:
            self.send_response(308)
            self.send_header("Location", "/")
            self.send_header("Content-Length", "0")
            self._send_security_headers()
            self.end_headers()
            return

        if self.path.startswith("/interface/"):
            relativo = self.path.removeprefix("/interface/")
            caminho = caminho_interface(relativo)
            if caminho is None:
                self._send_json(404, {"estado": "arquivo_interface_nao_encontrado"})
                return
            corpo = caminho.read_bytes()
            tipo = mimetypes.guess_type(str(caminho))[0] or "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", tipo)
            self.send_header("Content-Length", str(len(corpo)))
            self._send_security_headers()
            self.end_headers()
            self.wfile.write(corpo)
            return

        if parsed_path == "/api/agent/status":
            status_agente = AGENTE_NYXAL.contexto()
            status_agente["criacao_visual"] = CAPACIDADE_VISUAL_NYXOS.status()
            self._send_json(200, status_agente)
            return

        if parsed_path == "/api/agent/contexto":
            self._send_json(200, {
                "sucesso": True,
                "estado": "contexto_observado",
                "origem": "nyxal_agent_context",
                "observabilidade": OBSERVABILIDADE_NYXOS.snapshot(),
                "residencia": residencia_snapshot(),
            })
            return

        if parsed_path == "/api/agent/defesa":
            with DEFESA_EVENTOS_LOCK:
                eventos = [dict(item) for item in list(DEFESA_EVENTOS_RECIENTES)[-50:]]
            contexto_auditoria = DEFESA_AUDITORIA_DURAVEL.contexto()
            eventos_auditoria = DEFESA_AUDITORIA_DURAVEL.listar(limite=50)
            self._send_json(200, {
                "sucesso": True,
                "estado": "defesa_governada_observacao",
                "eventos": eventos,
                "limite": 50,
                "eventos_em_memoria_maximo": 256,
                "eventos_auditoria_duravel": eventos_auditoria,
                "auditoria_duravel": contexto_auditoria,
                "planos_dry_run": DEFESA_EXECUTOR_GOVERNADO.listar_registros(limite=50),
                "executor_dry_run": DEFESA_EXECUTOR_GOVERNADO.contexto(),
                "aprovacoes": DEFESA_DIARIO_APROVACOES.contexto(),
                # Compatibilidade: planos e executor continuam não persistidos;
                # a trilha allowlisted de eventos tem seu estado separado acima.
                "persistencia": False,
                "executor_ativo": False,
                "executor_autorizado": False,
                "efeito_executado": False,
            })
            return

        if parsed_path == "/api/integracoes/google/status":
            self._send_json(200, GMAIL_NYXOS.status())
            return

        if parsed_path == "/api/integracoes/google/agenda":
            query = parse_qs(urlsplit(self.path).query)
            try:
                self._send_json(200, GMAIL_NYXOS.listar_eventos(
                    limite=int(query.get("limit", ["20"])[0]),
                    dias=int(query.get("days", ["14"])[0]),
                ))
            except ValueError as erro:
                self._send_json(400, {"estado": "entrada_google_invalida", "motivo": "Os parâmetros da consulta Google são inválidos."})
            except RuntimeError as erro:
                self._send_json(503, {"estado": "google_workspace_indisponivel", "motivo": "O serviço Google Workspace não está disponível."})
            except Exception as erro:
                self._send_json(502, {"estado": "google_workspace_falhou", "motivo": f"{type(erro).__name__}: consulta indisponível."})
            return

        if parsed_path == "/api/integracoes/google/contatos":
            query = parse_qs(urlsplit(self.path).query)
            try:
                self._send_json(200, GMAIL_NYXOS.listar_contatos(
                    limite=int(query.get("limit", ["25"])[0]),
                ))
            except ValueError as erro:
                self._send_json(400, {"estado": "entrada_google_invalida", "motivo": "Os parâmetros da consulta Google são inválidos."})
            except RuntimeError as erro:
                self._send_json(503, {"estado": "google_workspace_indisponivel", "motivo": "O serviço Google Workspace não está disponível."})
            except Exception as erro:
                self._send_json(502, {"estado": "google_workspace_falhou", "motivo": f"{type(erro).__name__}: consulta indisponível."})
            return

        if parsed_path == "/api/integracoes/google/drive":
            query = parse_qs(urlsplit(self.path).query)
            try:
                self._send_json(200, GMAIL_NYXOS.listar_arquivos_drive(
                    limite=int(query.get("limit", ["25"])[0]),
                ))
            except ValueError as erro:
                self._send_json(400, {"estado": "entrada_google_invalida", "motivo": "Os parâmetros da consulta Google são inválidos."})
            except RuntimeError as erro:
                self._send_json(503, {"estado": "google_workspace_indisponivel", "motivo": "O serviço Google Workspace não está disponível."})
            except Exception as erro:
                self._send_json(502, {"estado": "google_workspace_falhou", "motivo": f"{type(erro).__name__}: consulta indisponível."})
            return

        if parsed_path == "/api/integracoes/gmail/status":
            self._send_json(200, GMAIL_NYXOS.status())
            return

        if parsed_path == "/api/integracoes/gmail/mensagens":
            query = parse_qs(urlsplit(self.path).query)
            try:
                self._send_json(200, GMAIL_NYXOS.listar_mensagens(
                    query=query.get("q", ["is:unread newer_than:7d"])[0],
                    limite=int(query.get("limit", ["10"])[0]),
                ))
            except ValueError as erro:
                self._send_json(400, {"estado": "entrada_gmail_invalida", "motivo": "Os parâmetros da consulta Gmail são inválidos."})
            except RuntimeError as erro:
                self._send_json(503, {"estado": "gmail_indisponivel", "motivo": "O serviço Gmail não está disponível."})
            except Exception as erro:
                self._send_json(502, {"estado": "falha_gmail", "motivo": f"{type(erro).__name__}: consulta indisponível."})
            return

        if parsed_path == "/api/integracoes/gmail/mensagem":
            query = parse_qs(urlsplit(self.path).query)
            try:
                self._send_json(200, GMAIL_NYXOS.obter_mensagem(query.get("id", [""])[0]))
            except ValueError as erro:
                self._send_json(400, {"estado": "entrada_gmail_invalida", "motivo": "Os parâmetros da consulta Gmail são inválidos."})
            except RuntimeError as erro:
                self._send_json(503, {"estado": "gmail_indisponivel", "motivo": "O serviço Gmail não está disponível."})
            except Exception as erro:
                self._send_json(502, {"estado": "falha_gmail", "motivo": f"{type(erro).__name__}: consulta indisponível."})
            return

        if self.path == "/api/amd-cloud/status":
            self._send_json(200, AMD_DEVELOPER_CLOUD.status())
            return

        if self.path == "/api/vps/status":
            self._send_json(200, VPS_NYXOS.status())
            return

        if self.path == "/api/vps/instances":
            self._send_json(200, VPS_NYXOS.instances())
            return

        if self.path == "/api/vps/contexto":
            self._send_json(200, VPS_NYXOS.contexto())
            return

        if self.path == "/api/public/nyxos/contexto":
            self._send_json(200, read_nyxos_contexto())
            return

        if self.path == "/api/public/residencia":
            self._send_json(200, residencia_snapshot())
            return

        if self.path == "/api/public/delta":
            self._send_json(200, {"sucesso": True, "estado": "delta_disponivel", "eventos": DELTA_NYXOS.listar(100), "quantidade": DELTA_NYXOS.quantidade()})
            return

        if self.path == "/api/public/dataset":
            self._send_json(200, COLETOR_DATASET_DUAL_AE5.contexto())
            return

        if self.path == "/api/public/presenca":
            self._send_json(200, read_machine_presence())
            return

        if self.path == "/api/public/recursos":
            self._send_json(200, RECURSOS_HABITAT.snapshot())
            return

        if self.path == "/api/public/operacional":
            self._send_json(200, PERSISTENCIA_OPERACIONAL.contexto())
            return

        if self.path == "/api/public/gateway":
            contexto = read_nyxos_contexto()
            self._send_json(200, {"sucesso": True, "estado": "gateway_contexto_disponivel", "gateway": contexto.get("gateway_atuacao", {}), "plano_central_controle": contexto.get("plano_central_controle", {}), "governanca": contexto.get("governanca", {})})
            return

        if self.path == "/api/public/ae5":
            self._send_json(200, {"descoberta": DESCOBERTA_CONTINUA_AE5.contexto(), "datasets": COLETOR_DATASET_DUAL_AE5.contexto()})
            return

        if self.path == "/health":
            self._send_json(
                200,
                {
                    "servico": "nyxal-api",
                    "estado": "ativo",
                },
            )
            return

        if self.path == "/api/public/status":
            estado = read_status()

            try:
                habitat = HABITAT_NYXOS.snapshot()
            except Exception as erro:
                habitat = {
                    "sucesso": False,
                    "estado": "habitat_indisponivel",
                    "origem": HABITAT_NYXOS.FONTE,
                    "versao": HABITAT_NYXOS.VERSAO,
                    "motivo": str(erro),
                }

            identidade = estado.get("identidade", {})
            presenca = estado.get("presenca", {})
            estado_operacional = estado.get("estado", {})

            presenca_maquina = read_machine_presence()

            try:
                # A API é independente do processo residente; recarrega o
                # snapshot para não publicar um estado em memória antigo.
                persistencia_operacional = PERSISTENCIA_OPERACIONAL.recarregar()
            except Exception as erro:
                persistencia_operacional = {
                    "sucesso": False,
                    "estado": "persistencia_operacional_indisponivel",
                    "origem": PERSISTENCIA_OPERACIONAL.FONTE,
                    "versao": PERSISTENCIA_OPERACIONAL.VERSAO,
                    "motivo": str(erro),
                }

            presenca_efetiva = compor_presenca_efetiva(
                presenca_legada=presenca,
                estado_legado=estado_operacional,
                presenca_maquina=presenca_maquina,
                persistencia_operacional=persistencia_operacional,
            )

            if presenca_efetiva.get("ativa"):
                estado_publicado = {
                    "modo": (
                        "residente"
                        if presenca_efetiva.get("origem") == "presenca_maquina_nyxos"
                        else estado_operacional.get("modo")
                    ),
                    "status": "ativa",
                }
            else:
                status_legado = str(
                    estado_operacional.get("status") or ""
                ).strip().lower()
                legado_ja_encerrado = status_legado in {
                    "encerrada",
                    "encerrado",
                    "inativa",
                    "inativo",
                    "erro",
                    "falhou",
                }
                estado_publicado = {
                    "modo": (
                        estado_operacional.get("modo")
                        if legado_ja_encerrado
                        else "sem_sinal_recente"
                    ),
                    "status": (
                        estado_operacional.get("status")
                        if legado_ja_encerrado
                        else "inativa"
                    ),
                }

            try:
                delta = DELTA_NYXOS.contexto()
            except Exception as erro:
                delta = {
                    "sucesso": False,
                    "estado": "delta_indisponivel",
                    "origem": DELTA_NYXOS.FONTE,
                    "versao": DELTA_NYXOS.VERSAO,
                    "motivo": str(erro),
                }

            try:
                recursos_habitat = RECURSOS_HABITAT.snapshot()
            except Exception as erro:
                recursos_habitat = {
                    "sucesso": False,
                    "estado": "recursos_habitat_indisponiveis",
                    "origem": RECURSOS_HABITAT.FONTE,
                    "versao": RECURSOS_HABITAT.VERSAO,
                    "motivo": str(erro),
                }

            self._send_json(
                200,
                {
                    "identidade": {
                        "nome": identidade.get("nome"),
                        "versao": identidade.get("versao"),
                    },
                    "presenca": presenca_efetiva,
                    "presenca_legada": {
                        "ativa": presenca.get("ativa"),
                        "ultimo_ciclo": presenca.get("ultimo_ciclo"),
                        "ciclos": presenca.get("ciclos"),
                    },
                    "presenca_maquina": presenca_maquina,
                    "estado": estado_publicado,
                    "estado_legado": {
                        "modo": estado_operacional.get("modo"),
                        "status": estado_operacional.get("status"),
                    },
                    "habitat": habitat,
                    "persistencia_operacional": persistencia_operacional,
                    "delta": delta,
                    "recursos_habitat": recursos_habitat,
                    "descoberta_continua_ae5": {
                        "versao": DESCOBERTA_CONTINUA_AE5.VERSAO,
                        "habilitada": False,
                        "linhas_economicas_ativas": DESCOBERTA_CONTINUA_AE5.contexto().get(
                            "linhas_economicas_ativas",
                            0,
                        ),
                        "linhas_maduras": DESCOBERTA_CONTINUA_AE5.contexto().get(
                            "linhas_maduras",
                            0,
                        ),
                    },
                    "datasets_ae5": {
                        "versao": COLETOR_DATASET_DUAL_AE5.VERSAO,
                        "qwen_registros": COLETOR_DATASET_DUAL_AE5.contexto()["datasets"]["qwen"]["registros"],
                        "kernel_registros": COLETOR_DATASET_DUAL_AE5.contexto()["datasets"]["kernel"]["registros"],
                        "treinamento_automatico": False,
                    },
                },
            )
            return

        if self.path == "/api/ae5/valor":
            if not self._authorized():
                return
            try:
                contexto_ae5 = DESCOBERTA_CONTINUA_AE5.contexto()
            except Exception as erro:
                contexto_ae5 = {
                    "sucesso": False,
                    "estado": "ae5_indisponivel",
                    "origem": DESCOBERTA_CONTINUA_AE5.FONTE,
                    "versao": DESCOBERTA_CONTINUA_AE5.VERSAO,
                    "motivo": str(erro),
                    "autorizacao_explicita": False,
                    "integracao_executada": False,
                    "stable_modificada": False,
                    "arquitetura_modificada": False,
                    "conhecimento_permanente": False,
                }
            self._send_json(200, contexto_ae5)
            return

        if self.path == "/api/ae5/datasets":
            if not self._authorized():
                return
            try:
                contexto_datasets = COLETOR_DATASET_DUAL_AE5.contexto()
            except Exception as erro:
                contexto_datasets = {
                    "sucesso": False,
                    "estado": "coletor_dual_ae5_indisponivel",
                    "origem": COLETOR_DATASET_DUAL_AE5.FONTE,
                    "versao": COLETOR_DATASET_DUAL_AE5.VERSAO,
                    "motivo": str(erro),
                    "treinamento_automatico": False,
                    "implantacao_automatica": False,
                    "invariantes": {
                        "autorizacao_explicita": False,
                        "integracao_executada": False,
                        "stable_modificada": False,
                        "arquitetura_modificada": False,
                        "conhecimento_permanente": False,
                    },
                }
            self._send_json(200, contexto_datasets)
            return

        if self.path == "/api/status":
            if not self._authorized():
                return

            self._send_json(
                200,
                read_status(),
            )
            return

        self._send_json(
            404,
            {
                "estado": "rota_nao_encontrada",
            },
        )

    # noinspection PyShadowingBuiltins
    # O nome `format` precisa coincidir com BaseHTTPRequestHandler.log_message.
    def log_message(self, format, *args):
        # A assinatura reproduz BaseHTTPRequestHandler.log_message.
        # Os argumentos não são registrados para evitar vazamento de dados.
        del format, args
        # Não imprime caminho, query string, IDs de mensagens ou possíveis segredos.
        metodo = getattr(self, "command", None) or "HTTP"
        codigo = getattr(self, "_nyxal_status_code", None)
        print(f"[Nyxal-API] {metodo} status={codigo if codigo is not None else 'unknown'}")


class NyxalThreadingHTTPServer(ThreadingHTTPServer):
    """Servidor HTTP local com timeout e limite de clientes concorrentes."""

    address_family = socket.AF_INET6 if ":" in HOST else socket.AF_INET
    daemon_threads = True
    block_on_close = False
    request_slots = BoundedSemaphore(MAX_CONCURRENT_HTTP_REQUESTS)

    def process_request(self, request, client_address) -> None:
        if not self.request_slots.acquire(blocking=False):
            response = (
                b"HTTP/1.1 503 Service Unavailable\r\n"
                b"Content-Length: 0\r\n"
                b"Connection: close\r\n"
                b"Retry-After: 1\r\n"
                b"Cache-Control: no-store\r\n\r\n"
            )
            try:
                request.sendall(response)
            except OSError:
                pass
            self.shutdown_request(request)
            return

        try:
            super().process_request(request, client_address)
        except Exception:
            self.request_slots.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.request_slots.release()


def main() -> None:
    if PROXY_MODE and not API_TOKEN:
        raise SystemExit(
            "Inicialização recusada: configure NYXAL_API_TOKEN ao habilitar NYXAL_API_BEHIND_PROXY."
        )
    if not host_loopback(HOST):
        raise SystemExit(
            "A API HTTP da Nyxal só pode escutar em loopback. "
            "Para acesso remoto, mantenha NYXAL_API_HOST=127.0.0.1 e "
            "use uma VPN ou proxy reverso com TLS e autenticação na borda."
        )

    server = NyxalThreadingHTTPServer(
        (HOST, PORT),
        NyxalAPIHandler,
    )
    # O serviço de lembretes só é iniciado quando a API realmente sobe,
    # nunca como efeito colateral de importar este módulo.
    from nixal_tool_use import ServicoLembretesNixOS
    servico_lembretes = ServicoLembretesNixOS()

    print(
        f"[Nyxal-API] escutando em "
        f"http://{HOST}:{PORT}"
    )
    print(
        "[Nyxal-API] endpoint protegido: "
        "GET /api/status"
    )
    print(
        "[Nyxal-API] endpoint publico: "
        "GET /api/public/status"
    )
    print(
        "[Nyxal-API] endpoint de chat: "
        "POST /api/chat"
    )
    print(
        "[Nyxal-API] endpoint de voz: "
        "POST /api/tts"
    )
    print(
        "[Nyxal-API] TTS principal: "
        f"Kokoro {KOKORO_VOICE}"
    )
    print(
        "[Nyxal-API] endpoint de voz: "
        "POST /api/stt"
    )

    mcp_http_process = None
    encerrar_mcp_http = None
    lembretes_iniciados = False
    try:
        # MCP HTTP opcional: processo separado, ligado ao ciclo de vida desta API.
        from nixal_mcp_runtime import iniciar_mcp_http, encerrar_mcp_http
        mcp_http_process = iniciar_mcp_http(BASE_DIR, api_port=PORT)
        if mcp_http_process is not None:
            mcp_host = os.environ.get("NYXAL_MCP_HTTP_HOST", "127.0.0.1")
            mcp_port = int(os.environ.get("NYXAL_MCP_HTTP_PORT", "8765"))
            mcp_host_url = f"[{mcp_host}]" if ":" in mcp_host else mcp_host
            print(f"[Nyxal-API] MCP HTTP local autenticado ativo em http://{mcp_host_url}:{mcp_port}/mcp")
        servico_lembretes.iniciar()
        lembretes_iniciados = True
        server.serve_forever()
    except KeyboardInterrupt:
        print()
        print("[Nyxal-API] encerrando...")
    finally:
        if mcp_http_process is not None and encerrar_mcp_http is not None:
            encerrar_mcp_http(mcp_http_process)
        if lembretes_iniciados:
            servico_lembretes.parar()
        server.server_close()


if __name__ == "__main__":
    main()
