#!/usr/bin/env python3
"""Fachada compatível para o ciclo governado de autodesenvolvimento da Nyxal.

O supervisor histórico escrevia diretamente no checkout ativo e executava
scripts de teste com as permissões do processo. Essa implementação foi
substituída por uma fachada para `nixal_autonomia_codigo`, que só produz
commits candidatos em Git worktrees descartáveis e valida testes em sandbox.
"""
from __future__ import annotations

import json
from typing import Any

from nixal_autonomia_codigo import AutonomiaCodigoNixal


class SupervisorDesenvolvimentoNixal:
    """Compatibilidade com o ponto de entrada histórico, sem escrita no checkout."""

    def __init__(self, motor: Any | None = None) -> None:
        self.motor = motor or AutonomiaCodigoNixal()

    def executar_com_evidencias(self, objetivo: str) -> dict[str, Any]:
        return self.motor.executar(objetivo)

    def executar(self, objetivo: str) -> str:
        """Executa um único ciclo e retorna o relatório serializado em JSON."""
        resultado = self.executar_com_evidencias(objetivo)
        return json.dumps(resultado, ensure_ascii=False, indent=2, default=str)


def main() -> int:
    print("=" * 60)
    print("NYXAL — SUPERVISOR DE DESENVOLVIMENTO GOVERNADO")
    print("=" * 60)
    objetivo = input("\nObjetivo verificável: ").strip()
    if not objetivo:
        print("Nenhum objetivo informado.")
        return 2
    resultado = SupervisorDesenvolvimentoNixal().executar_com_evidencias(objetivo)
    print(json.dumps(resultado, ensure_ascii=False, indent=2, default=str))
    return 0 if resultado.get("sucesso") is True else 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["SupervisorDesenvolvimentoNixal", "main"]
