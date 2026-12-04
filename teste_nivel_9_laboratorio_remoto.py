#!/usr/bin/env python3
"""Prova determinística do controlador do laboratório remoto."""

from __future__ import annotations

import io
import json
import zipfile

from nixal_laboratorio_remoto import LaboratorioRemotoNixal


def main() -> int:
    laboratorio = LaboratorioRemotoNixal(
        repositorio="."
    )

    manifesto = laboratorio.construir_manifesto(
        experimento_id="stt-001",
        entrypoint="experimento/teste.py",
        timeout_seconds=90,
        descricao="Teste do laboratório",
    )

    assert manifesto == {
        "versao": 1,
        "experimento_id": "stt-001",
        "entrypoint": "experimento/teste.py",
        "timeout_seconds": 90,
        "descricao": "Teste do laboratório",
    }

    assert (
        laboratorio.branch_experimento("stt-001")
        == "experimento/stt-001"
    )

    resultado_logs = (
        "linha anterior\n"
        "NYXAL_RESULT_JSON="
        + json.dumps(
            {
                "status": "sucesso",
                "experimento_sucesso": True,
                "experiment_sha": "a" * 40,
                "tempo_execucao_ms": 10.5,
                "memoria_maxima_kb": 1234,
                "stable_modificada": False,
                "autorizacao_explicita": False,
            },
            ensure_ascii=False,
        )
        + "\n"
    )

    resultado = (
        laboratorio.extrair_resultado_dos_logs(
            resultado_logs
        )
    )

    assert resultado is not None
    assert resultado["status"] == "sucesso"
    assert resultado["experimento_sucesso"] is True
    assert resultado["experiment_sha"] == "a" * 40
    assert resultado["stable_modificada"] is False
    assert resultado["autorizacao_explicita"] is False

    memoria = io.BytesIO()
    with zipfile.ZipFile(memoria, "w", zipfile.ZIP_DEFLATED) as arquivo_zip:
        arquivo_zip.writestr(
            "resultado/result.json",
            json.dumps(
                {
                    "experimento_id": "stt-001",
                    "status": "sucesso",
                    "experimento_sucesso": True,
                    "experiment_sha": "b" * 40,
                    "stable_modificada": False,
                    "autorizacao_explicita": False,
                },
                ensure_ascii=False,
            ),
        )

    resultado_artefato = laboratorio.extrair_resultado_do_artefato(
        memoria.getvalue()
    )
    assert resultado_artefato is not None
    assert resultado_artefato["experimento_id"] == "stt-001"
    assert resultado_artefato["status"] == "sucesso"
    assert resultado_artefato["experimento_sucesso"] is True
    assert resultado_artefato["experiment_sha"] == "b" * 40

    assert laboratorio.extrair_resultado_do_artefato(b"nao-e-zip") is None

    # Contrato estático da fronteira de execução: candidato sem rede,
    # filesystem raiz somente leitura, sem capabilities e sem escrita no
    # diretório de resultados controlado pelo runner.
    from pathlib import Path

    workflow = Path(".github/workflows/nyxal-remote-lab.yml").read_text(
        encoding="utf-8"
    )
    for requisito in (
        '"--network", "none"',
        '"--read-only"',
        '"--cap-drop=ALL"',
        '"--security-opt=no-new-privileges"',
        '"--pids-limit=64"',
        '"--memory=1g"',
        '"--memory-swap=1g"',
        '"--cpus=1"',
        '"--user", "65534:65534"',
        '"--log-driver", "local"',
        '"--log-opt", "max-size=10m"',
        '"--log-opt", "max-file=3"',
        '"--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=64m,uid=65534,gid=65534,mode=1777"',
        '"--tmpfs", "/home/nyxal-lab:rw,noexec,nosuid,nodev,size=64m,uid=65534,gid=65534,mode=0700"',
    ):
        assert requisito in workflow, requisito
    assert 'dst=/work/resultado' not in workflow
    assert '"--env", "HOME=/home/nyxal-lab"' in workflow
    assert "resource.RLIMIT_FSIZE" in workflow
    assert "limitar_saida_do_cliente_docker" in workflow
    assert "16 * 1024 * 1024" in workflow
    assert "finally:" in workflow
    assert '"docker", "rm", "--force", container_name' in workflow
    assert "process.wait(timeout=5)" in workflow
    assert "process.kill()" in workflow

    invalido = (
        laboratorio.extrair_resultado_dos_logs(
            "NYXAL_RESULT_JSON={invalido}"
        )
    )
    assert invalido is None

    respostas = iter(
        [
            RuntimeError(
                "github_api_http_404:<Error><Code>BlobNotFound</Code></Error>"
            ),
            RuntimeError(
                "github_api_http_404:<Error><Code>BlobNotFound</Code></Error>"
            ),
            (302, "logs\nNYXAL_RESULT_JSON={\"status\":\"sucesso\"}\n"),
        ]
    )

    chamada_original = laboratorio._api_request

    def api_fake(*args, **kwargs):
        resposta = next(respostas)
        if isinstance(resposta, Exception):
            raise resposta
        return resposta

    laboratorio._api_request = api_fake

    try:
        logs = laboratorio.baixar_logs_job(
            123,
            max_tentativas=3,
            atraso_inicial=0,
        )
    finally:
        laboratorio._api_request = chamada_original

    assert "NYXAL_RESULT_JSON" in logs

    testes_invalidos = [
        lambda: laboratorio.branch_experimento("../x"),
        lambda: laboratorio.construir_manifesto(
            experimento_id="ok",
            entrypoint="../experimento/teste.py",
        ),
        lambda: laboratorio.construir_manifesto(
            experimento_id="ok",
            entrypoint="teste.py",
        ),
        lambda: laboratorio.construir_manifesto(
            experimento_id="ok",
            entrypoint="experimento/teste.sh",
        ),
    ]

    for acao in testes_invalidos:
        try:
            acao()
        except (ValueError, TypeError):
            pass
        else:
            raise AssertionError(
                "entrada inválida foi aceita"
            )

    print("=" * 60)
    print("TESTE — CONTROLADOR DO LABORATÓRIO REMOTO")
    print("=" * 60)
    print("MANIFESTO=OK")
    print("BRANCH_EXPERIMENTO=OK")
    print("LEITURA_RESULTADO=OK")
    print("ARTEFATO_RESULTADO=OK")
    print("RETRY_BLOB_NOT_FOUND=OK")
    print("VALIDACAO_ENTRADAS=OK")
    print("SEM_EXECUCAO_LOCAL=OK")
    print("SEM_AUTORIZACAO_DE_INTEGRACAO=OK")
    print("PASSOU: True")
    print("=" * 60)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
