#!/usr/bin/env python3
from __future__ import annotations
import html as html_lib, os, re, shutil, subprocess, threading, time, urllib.parse, urllib.request
from pathlib import Path
from typing import Any

HOME = Path.home()

PROGRAMAS_PC: dict[str, dict[str, Any]] = {
    "spotify": {
        "abrir": [["flatpak", "run", "com.spotify.Client"], ["spotify"]],
        "fechar_flatpak": "com.spotify.Client",
        "fechar_proc": ["spotify"],
    },
    "steam": {
        "abrir": [["steam"], ["flatpak", "run", "com.valvesoftware.Steam"]],
        "fechar_flatpak": "com.valvesoftware.Steam",
        "fechar_proc": ["steam", "steamwebhelper"],
    },
    "navegador": {
        "abrir": [["firefox"], ["chromium"], ["google-chrome"]],
        "fechar_proc": ["firefox", "firefox-bin", "chromium", "chrome"],
    },
    "firefox": {
        "abrir": [["firefox"]],
        "fechar_proc": ["firefox", "firefox-bin"],
    },
    "discord": {
        "abrir": [["flatpak", "run", "com.discordapp.Discord"], ["discord"]],
        "fechar_flatpak": "com.discordapp.Discord",
        "fechar_proc": ["Discord", "discord"],
    },
    "arquivos": {
        "abrir": [["thunar", str(HOME)], ["xdg-open", str(HOME)]],
        "fechar_proc": ["thunar", "nemo", "nautilus"],
    },
    "downloads": {
        "abrir": [["thunar", str(HOME / "Downloads")], ["xdg-open", str(HOME / "Downloads")]],
        "fechar_proc": ["thunar"],
    },
    "terminal": {
        "abrir": [["xfce4-terminal"], ["x-terminal-emulator"], ["gnome-terminal"]],
        "fechar_proc": ["xfce4-terminal"],
    },
    "calculadora": {
        "abrir": [["gnome-calculator"], ["mate-calc"], ["galculator"], ["kcalc"]],
        "fechar_proc": ["gnome-calculator", "mate-calc", "galculator", "kcalc"],
    },
    "editor": {
        "abrir": [["xed"], ["mousepad"], ["code"]],
        "fechar_proc": ["xed", "mousepad", "code"],
    },
    "configuracoes": {
        "abrir": [["xfce4-settings-manager"], ["gnome-control-center"]],
        "fechar_proc": ["xfce4-settings-manager"],
    },
    "monitor": {
        "abrir": [["xfce4-taskmanager"], ["gnome-system-monitor"]],
        "fechar_proc": ["xfce4-taskmanager", "gnome-system-monitor"],
    },
    "youtube": {
        "abrir": [["firefox", "https://youtube.com"], ["xdg-open", "https://youtube.com"]],
        "fechar_proc": [],
    },
}

def _resolver_app_sistema(nome: str) -> dict[str, Any] | None:
    chave = str(nome or "").strip().lower()
    if not chave or len(chave) > 50 or not re.match(r"^[a-z0-9áéíóúâêôãõç _.-]+$", chave):
        return None
    dirs_desktop = [
        Path("/usr/share/applications"),
        Path("/usr/local/share/applications"),
        Path("/var/lib/flatpak/exports/share/applications"),
        HOME / ".local/share/applications",
        HOME / ".local/share/flatpak/exports/share/applications",
    ]
    for pasta in dirs_desktop:
        if not pasta.is_dir():
            continue
        for arq in pasta.glob("*.desktop"):
            stem = arq.stem.lower()
            try:
                conteudo = arq.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            m_nome = re.search(r"^Name(?:\[pt_BR\])?=(.+)$", conteudo, flags=re.MULTILINE)
            nome_visivel = m_nome.group(1).strip().lower() if m_nome else stem
            if chave == stem or chave == nome_visivel or chave in nome_visivel.split() or stem.endswith("." + chave):
                m_exec = re.search(r"^Exec=(.+)$", conteudo, flags=re.MULTILINE)
                binario = ""
                if m_exec:
                    partes = m_exec.group(1).strip().split()
                    if partes:
                        binario = os.path.basename(partes[0]).strip('"')
                flatpak_id = stem if "." in stem and not stem.startswith("org.xfce") else None
                return {
                    "desktop_id": arq.name,
                    "binario": binario,
                    "flatpak_id": flatpak_id,
                    "nome_real": m_nome.group(1).strip() if m_nome else arq.stem,
                }
    if shutil.which(chave):
        return {"desktop_id": None, "binario": chave, "flatpak_id": None, "nome_real": chave}
    return None

def abrir_programa_pc(nome: str) -> dict[str, Any]:
    chave = str(nome or "").strip().lower()
    info = PROGRAMAS_PC.get(chave)
    if info:
        for cmd in info.get("abrir", []):
            exe = shutil.which(cmd[0])
            if not exe:
                continue
            try:
                subprocess.Popen(
                    [exe, *cmd[1:]],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    start_new_session=True, close_fds=True,
                )
                return {"sucesso": True, "estado": "aberto", "programa": chave}
            except OSError:
                continue
    dinamico = _resolver_app_sistema(chave)
    if dinamico:
        gtk_launch = shutil.which("gtk-launch")
        if dinamico.get("desktop_id") and gtk_launch:
            subprocess.Popen(
                [gtk_launch, dinamico["desktop_id"]],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, close_fds=True,
            )
            return {"sucesso": True, "estado": "aberto", "programa": dinamico["nome_real"]}
        if dinamico.get("binario") and shutil.which(dinamico["binario"]):
            subprocess.Popen(
                [shutil.which(dinamico["binario"])],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, close_fds=True,
            )
            return {"sucesso": True, "estado": "aberto", "programa": dinamico["nome_real"]}
    return {"sucesso": False, "estado": "programa_nao_encontrado", "programa": chave}

def fechar_programa_pc(nome: str) -> dict[str, Any]:
    chave = str(nome or "").strip().lower()
    info = PROGRAMAS_PC.get(chave)
    fechou = False
    fp_bin = shutil.which("flatpak")
    pkill_bin = shutil.which("pkill")
    if info:
        fp_id = info.get("fechar_flatpak")
        if fp_id and fp_bin:
            r = subprocess.run([fp_bin, "kill", fp_id], capture_output=True, text=True, timeout=4, check=False)
            if r.returncode == 0:
                fechou = True
        if pkill_bin:
            for proc in info.get("fechar_proc", []):
                r = subprocess.run([pkill_bin, "-f", proc], capture_output=True, text=True, timeout=4, check=False)
                if r.returncode == 0:
                    fechou = True
        return {"sucesso": True, "estado": "fechado" if fechou else "ja_estava_fechado", "programa": chave}
    dinamico = _resolver_app_sistema(chave)
    if dinamico:
        if dinamico.get("flatpak_id") and fp_bin:
            r = subprocess.run([fp_bin, "kill", dinamico["flatpak_id"]], capture_output=True, text=True, timeout=4, check=False)
            if r.returncode == 0:
                fechou = True
        if dinamico.get("binario") and pkill_bin:
            r = subprocess.run([pkill_bin, "-f", dinamico["binario"]], capture_output=True, text=True, timeout=4, check=False)
            if r.returncode == 0:
                fechou = True
        return {"sucesso": True, "estado": "fechado" if fechou else "ja_estava_fechado", "programa": dinamico["nome_real"]}
    if pkill_bin and re.match(r"^[a-z0-9_.-]+$", chave):
        r = subprocess.run([pkill_bin, "-f", chave], capture_output=True, text=True, timeout=4, check=False)
        fechou = r.returncode == 0
    return {"sucesso": True, "estado": "fechado" if fechou else "ja_estava_fechado", "programa": chave}

def _buscar_track_uri_spotify(busca: str) -> str | None:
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
def controlar_pc(acao: str, valor: int | None = None) -> dict[str, Any]:
    acao = str(acao or "").strip().lower()[:40]
    pactl = shutil.which("pactl")
    pctl = shutil.which("playerctl")
    xdotool = shutil.which("xdotool")
    cmds: dict[str, list[str]] = {}
    if pactl:
        cmds["aumentar_volume"] = [pactl, "set-sink-volume", "@DEFAULT_SINK@", "+10%"]
        cmds["diminuir_volume"] = [pactl, "set-sink-volume", "@DEFAULT_SINK@", "-10%"]
        cmds["mutar_volume"] = [pactl, "set-sink-mute", "@DEFAULT_SINK@", "toggle"]
        if valor is not None and 0 <= int(valor) <= 100:
            cmds["definir_volume"] = [pactl, "set-sink-volume", "@DEFAULT_SINK@", f"{int(valor)}%"]
    if pctl:
        cmds["pausar_midia"] = [pctl, "play-pause"]
        cmds["proxima_faixa"] = [pctl, "next"]
        cmds["faixa_anterior"] = [pctl, "previous"]
    if xdotool:
        cmds["minimizar_tudo"] = [xdotool, "key", "super+d"]
    if acao not in cmds:
        return {"sucesso": False, "estado": "acao_nao_suportada", "permitidas": sorted(cmds)}
    r = subprocess.run(cmds[acao], capture_output=True, text=True, timeout=4, check=False)
    return {"sucesso": r.returncode == 0, "estado": "acao_executada", "acao": acao}

def processar_comando_pc_ou_midia(texto_usuario: str) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
    t = str(texto_usuario or "").strip()
    low = t.lower()

    # 1. Fechar programas
    m_fechar = re.search(
        r"\b(?:fecha|feche|fechar|encerra|encerre|encerrar|mata|matar)\s+(?:o\s+|a\s+|as\s+|os\s+|aplicativo\s+|programa\s+)?([a-z0-9áéíóúâêôãõç _.-]{2,40})[?.!]*$",
        low,
    )
    if m_fechar:
        mapa = {"configurações": "configuracoes"}
        prog = mapa.get(m_fechar.group(1), m_fechar.group(1))
        r = fechar_programa_pc(prog)
        msg = f"Fechei {prog} no seu computador." if r.get("estado") == "fechado" else f"{prog.capitalize()} já estava fechado."
        return {"message": {"content": msg}}, [{"name": "fechar_programa_pc", "ok": True, "resultado": r}]

    # 2. Abrir programas
    m_abrir = re.search(
        r"\b(?:abre|abra|abrir|inicia|inicie|iniciar|executa|execute)\s+(?:o\s+|a\s+|as\s+|os\s+|pasta\s+|aplicativo\s+|programa\s+)?([a-z0-9áéíóúâêôãõç _.-]{2,40})[?.!]*$",
        low,
    )
    if m_abrir:
        mapa = {"configurações": "configuracoes"}
        prog = mapa.get(m_abrir.group(1), m_abrir.group(1))
        r = abrir_programa_pc(prog)
        return {"message": {"content": f"Abrindo {prog} no seu computador."}}, [{"name": "abrir_programa_pc", "ok": r.get("sucesso", True), "resultado": r}]

    # 3. Controles de mídia
    if re.search(r"\b(pausar|pause|para a m[uú]sica|pausa a m[uú]sica)\b", low):
        r = tocar_musica(acao="pausar")
        return {"message": {"content": "Pronto, pausei a reprodução no Spotify."}}, [{"name": "tocar_musica", "ok": r.get("sucesso", True), "resultado": r}]
    if re.search(r"\b(retomar|continuar m[uú]sica|continua a m[uú]sica|despausar|toca a m[uú]sica)\b", low):
        r = tocar_musica(acao="retomar")
        return {"message": {"content": "Retomei a reprodução no Spotify."}}, [{"name": "tocar_musica", "ok": r.get("sucesso", True), "resultado": r}]
    if re.search(r"\b(pr[oó]xima m[uú]sica|pular m[uú]sica|pr[oó]xima faixa|pula essa)\b", low):
        r = tocar_musica(acao="proxima")
        return {"message": {"content": "Pulei para a próxima faixa no Spotify."}}, [{"name": "tocar_musica", "ok": r.get("sucesso", True), "resultado": r}]
    if re.search(r"\b(m[uú]sica anterior|voltar m[uú]sica|faixa anterior|volta a m[uú]sica)\b", low):
        r = tocar_musica(acao="anterior")
        return {"message": {"content": "Voltei para a faixa anterior no Spotify."}}, [{"name": "tocar_musica", "ok": r.get("sucesso", True), "resultado": r}]

    # 4. Tocar música específica no Spotify
    m_mus = re.search(r"(?:coloca|coloque|toca|toque|ouvir|escutar|bota|bote)\s+(.+?)(?:\s+no\s+spotify|\s+na\s+aba\s+m[uú]sica)?$", t, re.IGNORECASE)
    if m_mus and ("spotify" in low or "música" in low or "musica" in low or re.search(r"^(?:coloca|coloque|toca|toque|bota|bote)\b", low)):
        busca = m_mus.group(1).strip(" .!?\"'")
        if busca and busca.lower() not in {"o spotify", "spotify", "música", "musica", "a música", "a musica", "volume", "o volume"}:
            r = tocar_musica(busca=busca, acao="tocar")
            return {"message": {"content": f"Abrindo e tocando {busca} no Spotify."}}, [{"name": "tocar_musica", "ok": r.get("sucesso", True), "resultado": r}]

    # 5. Volume e área de trabalho
    m_vol_pct = re.search(r"\b(?:volume|som)\b.*?(\d{1,3})\s*%?", low)
    if m_vol_pct:
        pct = max(0, min(100, int(m_vol_pct.group(1))))
        r = controlar_pc("definir_volume", valor=pct)
        return {"message": {"content": f"Ajustei o volume do computador para {pct}%."}}, [{"name": "controlar_pc", "ok": r.get("sucesso", True), "resultado": r}]
    if re.search(r"\b(aumenta|aumentar|sobe|subir)\b.*\b(volume|som)\b", low):
        r = controlar_pc("aumentar_volume")
        return {"message": {"content": "Aumentei o volume do computador."}}, [{"name": "controlar_pc", "ok": r.get("sucesso", True), "resultado": r}]
    if re.search(r"\b(diminui|diminuir|abaixa|abaixar|baixa|baixar)\b.*\b(volume|som)\b", low):
        r = controlar_pc("diminuir_volume")
        return {"message": {"content": "Diminuí o volume do computador."}}, [{"name": "controlar_pc", "ok": r.get("sucesso", True), "resultado": r}]
    if re.search(r"\b(muta|mutar|mudo|silenciar)\b", low):
        r = controlar_pc("mutar_volume")
        return {"message": {"content": "Alternei o modo mudo do computador."}}, [{"name": "controlar_pc", "ok": r.get("sucesso", True), "resultado": r}]
    if re.search(r"\b(minimiza|minimizar|mostrar [aá]rea de trabalho)\b", low):
        r = controlar_pc("minimizar_tudo")
        return {"message": {"content": "Minimizei as janelas para mostrar a área de trabalho."}}, [{"name": "controlar_pc", "ok": r.get("sucesso", True), "resultado": r}]

    return None
