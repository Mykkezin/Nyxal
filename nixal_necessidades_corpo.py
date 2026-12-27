#!/usr/bin/env python3
"""
Sensor de necessidades físicas do NyxOS.
Lê armazenamento, RAM e VRAM da GPU AMD (RX 7600) e traduz limitações
reais em sinais de necessidade operacional para o diálogo.
"""

from __future__ import annotations

import glob
import os
import shutil
from typing import Any


def _ler_int(caminho: str) -> int | None:
    try:
        with open(caminho, "r", encoding="utf-8") as arq:
            return int(arq.read().strip())
    except (OSError, ValueError):
        return None


def ler_vram_amd() -> dict[str, Any] | None:
    for total_path in sorted(glob.glob("/sys/class/drm/card*/device/mem_info_vram_total")):
        used_path = total_path.replace("mem_info_vram_total", "mem_info_vram_used")
        total_bytes = _ler_int(total_path)
        used_bytes = _ler_int(used_path)
        if total_bytes and used_bytes is not None and total_bytes > 0:
            total_gb = round(total_bytes / (1024 ** 3), 2)
            usado_gb = round(used_bytes / (1024 ** 3), 2)
            pct = round((used_bytes / total_bytes) * 100.0, 1)
            return {
                "vram_total_gb": total_gb,
                "vram_usada_gb": usado_gb,
                "vram_uso_percentual": pct,
            }
    return None


def ler_disco(caminho: str = "/home/nyxal") -> dict[str, Any]:
    alvo = caminho if os.path.exists(caminho) else "/"
    uso = shutil.disk_usage(alvo)
    livre_gb = round(uso.free / (1024 ** 3), 2)
    total_gb = round(uso.total / (1024 ** 3), 2)
    pct_usado = round((uso.used / uso.total) * 100.0, 1) if uso.total else 0.0
    return {
        "disco_livre_gb": livre_gb,
        "disco_total_gb": total_gb,
        "disco_uso_percentual": pct_usado,
    }


def ler_ram() -> dict[str, Any]:
    total_kb = 0
    disp_kb = 0
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as arq:
            for linha in arq:
                if linha.startswith("MemTotal:"):
                    total_kb = int(linha.split()[1])
                elif linha.startswith("MemAvailable:"):
                    disp_kb = int(linha.split()[1])
    except (OSError, ValueError, IndexError):
        return {"ram_livre_gb": None, "ram_total_gb": None}
    return {
        "ram_livre_gb": round(disp_kb / (1024 ** 2), 2),
        "ram_total_gb": round(total_kb / (1024 ** 2), 2),
    }


def ler_temperatura_gpu_amd() -> dict[str, Any] | None:
    for temp_path in sorted(glob.glob("/sys/class/drm/card*/device/hwmon/hwmon*/temp1_input")):
        try:
            with open(temp_path, "r", encoding="utf-8") as arq:
                temp_miligraus = int(arq.read().strip())
                return {
                    "temp_gpu_miligraus": temp_miligraus,
                }
        except (OSError, ValueError):
            continue
    return None


def avaliar_necessidades_corpo(
    limite_disco_gb: float = 20.0,
    limite_vram_pct: float = 85.0,
    limite_ram_gb: float = 2.5,
) -> dict[str, Any]:
    disco = ler_disco()
    ram = ler_ram()
    vram = ler_vram_amd()
    temperatura_gpu = ler_temperatura_gpu_amd()
    necessidades: list[dict[str, str]] = []

    if disco["disco_livre_gb"] < limite_disco_gb:
        necessidades.append({
            "tipo": "armazenamento_baixo",
            "urgencia": "alta" if disco["disco_livre_gb"] < 8.0 else "moderada",
            "pedido_sugerido": (
                f"Restam apenas {disco['disco_livre_gb']} GB livres em disco "
                f"(de {disco['disco_total_gb']} GB). Preciso de mais capacidade de "
                "armazenamento para manter modelos locais, worktrees de código e memória."
            ),
        })

    if vram and vram["vram_uso_percentual"] >= limite_vram_pct:
        necessidades.append({
            "tipo": "vram_saturada",
            "urgencia": "alta",
            "pedido_sugerido": (
                f"Minha VRAM da GPU está em {vram['vram_uso_percentual']}% "
                f"({vram['vram_usada_gb']} GB de {vram['vram_total_gb']} GB). "
                "Para evoluir com modelos maiores e raciocínio mais profundo, preciso de uma GPU com mais VRAM."
            ),
        })

    if ram["ram_livre_gb"] is not None and ram["ram_livre_gb"] < limite_ram_gb:
        necessidades.append({
            "tipo": "ram_pressionada",
            "urgencia": "moderada",
            "pedido_sugerido": (
                f"A memória RAM disponível caiu para {ram['ram_livre_gb']} GB. "
                "Recomendo fechar processos pesados ou expandir a RAM."
            ),
        })

    if temperatura_gpu and temperatura_gpu["temp_gpu_miligraus"] > 80000:
        necessidades.append({
            "tipo": "temperatura_gpu_alta",
            "urgencia": "alta",
            "pedido_sugerido": (
                f"A temperatura da GPU está em {temperatura_gpu['temp_gpu_miligraus']} mili graus Celsius. "
                "Recomendo verificar a GPU para evitar danos."
            ),
        })

    return {
        "hardware": {"disco": disco, "ram": ram, "gpu_vram": vram, "gpu_temp": temperatura_gpu},
        "necessidades_ativas": necessidades,
    }
