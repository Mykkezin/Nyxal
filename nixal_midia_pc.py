#!/usr/bin/env python3
from __future__ import annotations
import html as html_lib, re, shutil, subprocess, threading, time, urllib.parse, urllib.request
from typing import Any

def _buscar_track_uri_spotify(busca: str) -> str | None:
    """Busca o link público https://spotify.com cujo título corresponda à busca."""
    q = urllib.parse.quote_plus(f'site:https://spotify.com "{busca}"')
    url = f"https://duckduckgo.com{q}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/122.0 Safari/537.36"},
    )
    palavras = [p for p in re.findall(r"[a-z0-9áéíóúâêôãõç]+", busca.lower()) if len(p) > 2]
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            pagina = html_lib.unescape(resp.read(300_000).decode("utf-8", errors="ignore"))
        candidatos = re.findall(
            r'href="[^"]*open\.spotify\.com(?:/intl-[a-z]{2})?/track/([A-Za-z0-9]{22})[^"]*"[^>]*>(.*?)</a>',
            pagina,
            flags=re.IGNORECASE | re.DOTALL,
        )
        melhor_id = None
        melhor_score = -1
        for track_id, titulo_html in candidatos:
            titulo_limpo = re.sub(r"<[^>]+>", " ", titulo_html).lower()
            score = sum(1 for p in palavras if p in titulo_limpo)
            if score > melhor_score:
                melhor_score = score
                melhor_id = track_id
        if melhor_id and melhor_score > 0:
            return f"spotify:track:{melhor_id}"
        m = re.search(r"open\.spotify\.com(?:/intl-[a-z]{2})?/track/([A-Za-z0-9]{22})", pagina)
        if m:
            return f"spotify:track:{m.group(1)}"
    except Exception:
        pass
    return None

def _abrir_e_tocar_uri_spotify(uri: str, is_track: bool) -> None:
    pctl = shutil.which("playerctl")
    flatpak = shutil.which("flatpak")
    spotify_bin = shutil.which("spotify")

    # Se o Spotify já estiver aberto, playerctl open inicia a faixa exata direto via MPRIS
    if pctl and is_track:
        r = subprocess.run([pctl, "-p", "spotify", "open", uri], capture_output=True, text=True, timeout=3, check=False)
        if r.returncode == 0:
            time.sleep(1.0)
            subprocess.run([pctl, "-p", "spotify", "play"], capture_output=True, timeout=2, check=False)
            return

    cmd = [flatpak, "run", "com.spotify.Client", uri] if flatpak else ([spotify_bin, uri] if spotify_bin else None)
    if cmd:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    if pctl:
        for atraso in (2.5, 2.5, 3.0):
            time.sleep(atraso)
            if is_track:
                subprocess.run([pctl, "-p", "spotify", "open", uri], capture_output=True, timeout=2, check=False)
            subprocess.run([pctl, "-p", "spotify", "play"], capture_output=True, timeout=2, check=False)
            st = subprocess.run([pctl, "-p", "spotify", "status"], capture_output=True, text=True, timeout=2, check=False)
            if st.stdout.strip().lower() == "playing":
                return

def estado_spotify_atual() -> dict[str, Any]:
    pctl = shutil.which("playerctl")
    if not pctl:
        return {"sucesso": False, "estado": "PARADO", "titulo": "Sem Reprodução", "artista": "--"}
    try:
        st = subprocess.run([pctl, "-p", "spotify", "status"], capture_output=True, text=True, timeout=3, check=False)
        txt = st.stdout.strip()
        if st.returncode != 0 or not txt:
            return {"sucesso": True, "estado": "PARADO", "titulo": "Sem Reprodução", "artista": "--"}
        mt = subprocess.run([pctl, "-p", "spotify", "metadata", "--format", "{{title}}|||{{artist}}"], capture_output=True, text=True, timeout=3, check=False)
        p = mt.stdout.strip().split("|||")
        return {
            "sucesso": True,
            "estado": "TOCANDO" if txt.lower() == "playing" else "PAUSADO",
            "titulo": p[0].strip() if p and p[0].strip() else "Spotify Ativo",
            "artista": p[1].strip() if len(p) > 1 and p[1].strip() else "Spotify",
        }
    except Exception:
        return {"sucesso": False, "estado": "ERRO", "titulo": "Sem Reprodução", "artista": "--"}

def tocar_musica(busca: str = "", acao: str = "tocar") -> dict[str, Any]:
    busca_limpa = re.sub(r"\s*[-–—]+\s*", " ", str(busca or "")).strip()[:120]
    acao_limpa = str(acao or "tocar").strip().lower()[:30]
    pctl = shutil.which("playerctl")

    if acao_limpa in {"pausar", "pause", "parar"}:
        if pctl:
            subprocess.run([pctl, "-p", "spotify", "pause"], capture_output=True, timeout=3, check=False)
        return {"sucesso": True, "acao": "pausar", **estado_spotify_atual()}

    if acao_limpa in {"retomar", "continuar", "play"} and not busca_limpa:
        if pctl:
            r = subprocess.run([pctl, "-p", "spotify", "play"], capture_output=True, timeout=3, check=False)
            if r.returncode == 0:
                return {"sucesso": True, "acao": "retomar", **estado_spotify_atual()}
        acao_limpa = "tocar"

    if acao_limpa in {"proxima", "avancar", "pular", "next"}:
        if pctl:
            subprocess.run([pctl, "-p", "spotify", "next"], capture_output=True, timeout=3, check=False)
        return {"sucesso": True, "acao": "proxima", **estado_spotify_atual()}

    if acao_limpa in {"anterior", "voltar", "previous"}:
        if pctl:
            subprocess.run([pctl, "-p", "spotify", "previous"], capture_output=True, timeout=3, check=False)
        return {"sucesso": True, "acao": "anterior", **estado_spotify_atual()}

    if acao_limpa == "status":
        return estado_spotify_atual()

    uri = "spotify:"
    is_track = False
    if busca_limpa:
        track_uri = _buscar_track_uri_spotify(busca_limpa)
        if track_uri:
            uri = track_uri
            is_track = True
        else:
            uri = f"spotify:search:{urllib.parse.quote(busca_limpa)}"

    threading.Thread(target=_abrir_e_tocar_uri_spotify, args=(uri, is_track), daemon=True).start()
    return {"sucesso": True, "estado": "TOCANDO", "acao": "tocar", "busca": busca_limpa, "uri": uri, "titulo": busca_limpa or "Spotify", "artista": "Spotify (App Local)"}

def controlar_pc(acao: str) -> dict[str, Any]:
    acao = str(acao or "").strip().lower()[:40]
    pactl = shutil.which("pactl")
    pctl = shutil.which("playerctl")
    cmds = {}
    if pactl:
        cmds["aumentar_volume"] = [pactl, "set-sink-volume", "@DEFAULT_SINK@", "+10%"]
        cmds["diminuir_volume"] = [pactl, "set-sink-volume", "@DEFAULT_SINK@", "-10%"]
        cmds["mutar_volume"] = [pactl, "set-sink-mute", "@DEFAULT_SINK@", "toggle"]
    if pctl:
        cmds["pausar_midia"] = [pctl, "play-pause"]
        cmds["proxima_faixa"] = [pctl, "next"]
        cmds["faixa_anterior"] = [pctl, "previous"]
    if acao not in cmds:
        return {"sucesso": False, "estado": "acao_nao_suportada", "permitidas": sorted(cmds)}
    r = subprocess.run(cmds[acao], capture_output=True, text=True, timeout=4, check=False)
    return {"sucesso": r.returncode == 0, "estado": "acao_executada", "acao": acao}
