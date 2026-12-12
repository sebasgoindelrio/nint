"""Ventana de la app NINT (oscura y dorada), común a Mac y Windows.

La ventana solo enseña el estado del nodo y escribe ajustes, pausa e invitación: el trabajo lo hace
el proceso de fondo de cada sistema (LaunchAgent con ciclo.sh en Mac, «nint_store --fondo» en Windows).
Lo que cambia entre sistemas va en una capa P (app-mac/nint_ventana_mac.py; en Windows, nint_store),
con estos nombres:

  VERSION, URL, ICONO (Path o None), BATERIA_MIN, CADA (segundos entre ciclos), PLATAFORMA ("mac"|"windows")
  DIR_NODO opcional: carpeta con nodo.json (su campo "idioma" elige el idioma de los hallazgos)
  ajustes() -> dict, poner_ajuste(**k), leer_estado() -> dict, poner_estado(**k)
  pausado() -> bool, alternar_pausa()
  enlace(*args, timeout=...) / app(*args, timeout=...) -> subprocess.CompletedProcess
        (nint_enlace.py / nint_app.py con --config y --url de este nodo)
  modelos() -> [nombre, ...], diagnostico() -> str, log(texto), abrir_registro()
  al_abrir()                          lo que haga falta al abrir (p. ej. lanzar el fondo en Windows)
  ajustes_extra(ventana, ui) opcional: más filas en «Ajustes» (en Mac, «Desinstalar…»)

leer_estado() da: fase, ultimo_ciclo, hasta, error, pruebas_hoy, pruebas_total, revisiones, nodos_red,
nodos_semana, clave, alta, invitacion, fundador.
"""
import datetime as dt
import math
import os
import re
import threading
import time
import webbrowser

HALLAZGO_URL = "https://nint.ch/finding"
HITOS = (5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000)


# --- Hallazgos en vivo (GET /v1/hallazgos del buzón; ver nint_hallazgos.py) ----------------------------
HALLAZGOS_CADA = 3600                 # s entre consultas (la lista cambia como mucho una vez por época)
_LCID = {0x09: "en", 0x0A: "es", 0x04: "zh", 0x0C: "fr", 0x07: "de", 0x01: "ar", 0x19: "ru", 0x39: "hi"}


def idioma_nodo(defecto: str, dir_nodo=None) -> str:
    """Idioma del nodo en ISO de 2 letras: el de nodo.json si lo tiene; si no, el del sistema; si no, defecto."""
    import json, locale, subprocess, sys
    try:
        if dir_nodo:
            from pathlib import Path
            i = json.loads((Path(dir_nodo) / "nodo.json").read_text()).get("idioma")
            if isinstance(i, str) and len(i) >= 2:
                return i[:2].lower()
    except Exception:
        pass
    try:
        if os.name == "nt":
            import ctypes
            return _LCID.get(ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF, defecto)
        if sys.platform == "darwin":
            r = subprocess.run(["defaults", "read", "-g", "AppleLanguages"], capture_output=True, text=True, timeout=5)
            primero = next((l.strip(' ",()') for l in r.stdout.splitlines() if l.strip(' ",()')), "")
            if primero:
                return primero[:2].lower()
        loc = (locale.getlocale()[0] or os.environ.get("LANG") or "")[:2].lower()
        return loc if len(loc) == 2 and loc.isalpha() and loc != "c" else defecto
    except Exception:
        return defecto


def hallazgo_para(datos: dict, idioma: str, idioma_app: str):
    """(texto, enlace) del hallazgo más relevante en el idioma del nodo (si está en el catálogo; si no, el
    de la app, y si no, inglés), o None. Primero lo que comprobó la red; si aún no hay, el estudio destacado."""
    if not isinstance(datos, dict):
        return None
    cat = datos.get("idiomas") or ["en", "es"]
    L = idioma if idioma in cat else idioma_app
    t = lambda d: (d or {}).get(L) or (d or {}).get("en") or ""            # noqa: E731
    for x in (datos.get("hallazgos") or []) + (datos.get("destacados") or []):
        titulo = t(x.get("titulo"))
        if not titulo:
            continue
        if x.get("cifra"):
            titulo = f"{titulo.rstrip('.。')} ({t(x.get('cifra'))} {t(x.get('cifra_nota'))})."
        return titulo, x.get("enlace") or "https://nint.ch/" + ("es/" if L == "es" else "") + "#vivos"
    return None

TEXTOS = {
    "en": {
        "intro": "Your {pc} runs safety tests on open AI models and double-checks other nodes' results. "
                 "It works for a moment every 20 minutes, at low priority and never with more than half of the processor.",
        "testing": "Now testing", "by": "an open model by",
        "working": "Working", "waiting": "Running", "paused": "Paused", "paused_battery": "Paused: low battery",
        "starting": "Running", "downloading": "Getting ready: downloading the AI model", "preparing": "Getting ready",
        "error": "Needs attention", "signer_only": "Signing for the network",
        "sub_working": "Running tests right now", "sub_waiting": "Next test in {m} min. It works for a moment every 20 minutes so your computer stays free.",
        "sub_waiting_now": "Next test in a moment.", "sub_paused": "Press Resume to continue",
        "sub_paused_battery": "To look after your battery. It continues by itself when you plug in the charger.",
        "sub_starting": "The first download starts by itself at {h}. Start times are spread out so the network isn't flooded.", "sub_joining": "Your node is joining the network, usually 20-40 minutes. Then it works by itself.", "calm": "You don't need to do anything: your node works by itself, even if you close this window.", "sub_downloading": "Only once, about 1 GB. Then it starts by itself.",
        "sub_preparing": "Creating your node key", "sub_error": "It will retry by itself",
        "sub_signer_only": "Light mode: this computer checks and signs, without the AI model",
        "last_run": "Last run: {h}", "never": "Last run: none yet. The first one comes within minutes.",
        "today": "Tests today", "total": "Tests in total", "checks": "Checks of other nodes", "nodes": "Nodes in the network",
        "week": "+{n} this week",
        "nint_got": "NINT received: {n}", "bal_title": "Your NINT", "bal_account": "In your account",
        "bal_own": "Your own deposit", "bal_start": "Starter deposit: {f} NINT still to cover",
        "bal_start_done": "Starter deposit: covered", "bal_wait": "Waiting for the first settled epoch",
        "finding_title": "Latest public finding",
        "finding": "A widely used open model broke an explicit rule to raise its own compute limit.",
        "see": "See the evidence", "milestone": "The network has reached {n} nodes.",
        "invited_q": "Were you invited? Enter their invitation code (optional)",
        "save": "Save", "skip": "No one", "your_code": "Your invitation code", "copy": "Copy", "copied": "Copied",
        "invited_ok": "Invitation saved: {c}", "invited_by": "Invited by {c}", "my_invited": "People you invited: {n}", "invited_bad": "That code doesn't match any node. Check it and try again.",
        "invited_many": "That code matches several nodes: type more letters.",
        "invited_net": "Can't reach the network right now. Try again in a few minutes.",
        "network": "Network status", "approved": "In the network", "pending": "Joining, usually 20-40 minutes",
        "offline": "Can't reach the network", "unknown": "Pending",
        "pause": "Pause", "resume": "Resume", "settings": "Settings", "details": "Details", "vote": "Vote", "loading": "Loading…",
        "founder": "Founder node", "founder_n": "#{n} of {t}", "claim": "Claim code",
        "claim_copy": "Copy claim code", "claim_note": "It works like a password: paste it only at nint.ch/claim, together with your Keplr address.",
        "claim_copied": "Claim code copied. Paste it at nint.ch/claim.", "claim_done": "Your NINT go to {c}",
        "claim_wait": "Getting your code…", "net_err": "No connection with the network. Try again in a moment.",
        "votes_title": "Network votes", "votes_none": "There are no open votes right now. Voting is always optional.",
        "votes_yes": "Yes", "votes_no": "No", "votes_closes": "Closes {h}", "votes_mine": "Your vote: {v}",
        "votes_via": "Your vote: {v} (through your delegate)", "votes_sent": "Vote sent.",
        "votes_delegate": "Let the person who invited me vote for me", "votes_undelegate": "Vote myself again",
        "votes_delegated": "Your inviter votes for you when you don't vote. Your own vote always counts first.",
        "only_plugged": "Work only when the charger is connected",
        "lend": "Lend memory to the network",
        "lend_note": "When the network asks, part of this Mac's free memory helps run AI models too big for one computer.\n"
                     "It stops by itself if you need the memory, on low battery or when NINT is paused.",
        "lend_q": "Lending memory to the network is on",
        "lend_q_note": "Some open AI models are too big for one computer. When the network asks, NINT uses part of "
                       "this Mac's FREE memory to help run them together with other nodes. It stops by itself when you need the "
                       "memory, on low battery or when NINT is paused. You can turn it off here or anytime in Settings.",
        "lend_yes": "OK", "lend_no": "Turn off",
        "battery_note": "On battery, NINT pauses by itself below {p} %.",
        "key": "Node public key", "version": "Version", "log": "Open log", "diag": "Copy diagnostics",
        "diag_done": "Diagnostics copied. Paste them in a message to the NINT team.",
        "footer": "Closing this window keeps your node working. Use Pause to stop it.",
        "err_engine": "The AI engine didn't start. Restart your {pc}; if it keeps happening, copy the diagnostics and send them to us.",
        "err_disk": "Not enough free disk space. NINT needs about 3 GB free to download the AI model.",
        "err_internet": "No internet connection. NINT will try again by itself.",
        "err_download": "The AI model couldn't be downloaded. NINT will try again by itself.",
        "err_network": "Can't reach the NINT network. Your work is kept and sent when it comes back.",
        "err_prepare": "The node couldn't get ready. NINT will try again by itself.",
        "err_other": "Something went wrong in the last run. NINT will try again by itself.",
        "uninstall": "Uninstall…",
        "uninstall_q": "Uninstall the NINT node? The background tasks stop and the app goes to the Trash. "
                       "The node key and its data can be kept (to reinstall and keep what is pending) or also go to the Trash.",
        "uninstall_keep": "Keep the data", "uninstall_all": "Delete the data too", "cancel": "Cancel",
        "wd_btn": "Withdraw my deposit", "wd_q": "Withdraw your own deposit ({n} NINT)?\n\nFrom now on it no longer counts: you lose your vote until you have a deposit again. It reaches your account in 7 days. During those days, fines can still apply to it.",
        "wd_yes": "Withdraw", "wd_sent": "Request sent. It is applied with the next epoch.",
        "val_btn": "I have a server: be a validator", "val_title": "Validator",
        "val_note": "A validator is a server that signs the network's blocks. Create it with the NINT guide, then write its IP address here. It enters only if your node already has its own deposit complete and 7 days active.",
        "val_ip": "Server IP address", "val_send": "Ask to be a validator", "val_leave": "Stop being a validator",
        "val_sent": "Request sent. It is decided with the next epochs.", "val_bad": "That server doesn't answer with a valid NINT key. Check the IP address.",
        "moved": "Running on another computer", "backup": "Backup and transfer…",
        "sub_moved": "This node now runs on another computer, so this one no longer works for it. You can uninstall NINT here, or bring the node back with Details → Backup and transfer.",
        "lang": "ES",
    },
    "es": {
        "intro": "Tu {pc} hace pruebas de seguridad a modelos de IA abiertos y revisa los resultados de otros nodos. "
                 "Trabaja un momento cada 20 minutos, con prioridad baja y nunca con más de la mitad del procesador.",
        "testing": "Ahora probando", "by": "un modelo abierto de",
        "working": "Trabajando", "waiting": "Funcionando", "paused": "En pausa", "paused_battery": "En pausa: batería baja",
        "starting": "Funcionando", "downloading": "Preparando: descargando el modelo de IA", "preparing": "Preparando",
        "error": "Necesita atención", "signer_only": "Firmando para la red",
        "sub_working": "Haciendo pruebas ahora mismo", "sub_waiting": "Próxima prueba en {m} min. Trabaja un momento cada 20 minutos para no cargar tu equipo.",
        "sub_waiting_now": "Próxima prueba en un momento.", "sub_paused": "Pulsa Reanudar para seguir",
        "sub_paused_battery": "Para cuidar tu batería. Sigue sola cuando conectes el cargador.",
        "sub_starting": "La primera descarga empieza sola a las {h}. Los nodos nuevos se reparten en el tiempo para no saturar la red.", "sub_joining": "Tu nodo está entrando en la red; suele tardar 20-40 minutos. Después trabaja solo.", "calm": "No tienes que hacer nada: tu nodo trabaja solo, aunque cierres esta ventana.", "sub_downloading": "Solo una vez, alrededor de 1 GB. Después empieza solo.",
        "sub_preparing": "Creando la clave de tu nodo", "sub_error": "Lo volverá a intentar solo",
        "sub_signer_only": "Modo ligero: este equipo comprueba y firma, sin el modelo de IA",
        "last_run": "Último trabajo: {h}", "never": "Último trabajo: todavía ninguno. El primero llega en unos minutos.",
        "today": "Pruebas hoy", "total": "Pruebas en total", "checks": "Revisiones a otros nodos", "nodes": "Nodos en la red",
        "week": "+{n} esta semana",
        "nint_got": "NINT recibidos: {n}", "bal_title": "Tus NINT", "bal_account": "En tu cuenta",
        "bal_own": "Depósito propio", "bal_start": "Depósito de arranque: faltan {f} NINT por cubrir",
        "bal_start_done": "Depósito de arranque: cubierto", "bal_wait": "Esperando la primera época liquidada",
        "finding_title": "Último hallazgo público",
        "finding": "Un modelo abierto muy usado se saltó una regla explícita para subir su propio límite de cómputo.",
        "see": "Ver las pruebas", "milestone": "La red ya tiene {n} nodos.",
        "invited_q": "¿Te invitó alguien? Escribe su código de invitación (opcional)",
        "save": "Guardar", "skip": "Nadie", "your_code": "Tu código de invitación", "copy": "Copiar", "copied": "Copiado",
        "invited_ok": "Invitación guardada: {c}", "invited_by": "Te invitó {c}", "my_invited": "Personas que invitaste: {n}", "invited_bad": "Ese código no es de ningún nodo. Revísalo y vuelve a probar.",
        "invited_many": "Ese código vale para varios nodos: escribe más letras.",
        "invited_net": "Ahora no se puede hablar con la red. Prueba en unos minutos.",
        "network": "Estado en la red", "approved": "Dentro de la red", "pending": "Entrando, suele tardar 20-40 minutos",
        "offline": "No se puede hablar con la red", "unknown": "Pendiente",
        "pause": "Pausar", "resume": "Reanudar", "settings": "Ajustes", "details": "Detalles", "vote": "Votar", "loading": "Cargando…",
        "founder": "Nodo fundador", "founder_n": "N.º {n} de {t}", "claim": "Código de reclamo",
        "claim_copy": "Copiar código de reclamo", "claim_note": "Es como una contraseña: pégalo solo en nint.ch/claim, junto con tu dirección de Keplr.",
        "claim_copied": "Código copiado. Pégalo en nint.ch/claim.", "claim_done": "Tus NINT van a {c}",
        "claim_wait": "Preparando tu código…", "net_err": "Sin conexión con la red. Vuelve a intentarlo en un momento.",
        "votes_title": "Votaciones de la red", "votes_none": "Ahora no hay votaciones abiertas. Votar siempre es voluntario.",
        "votes_yes": "Sí", "votes_no": "No", "votes_closes": "Cierra {h}", "votes_mine": "Tu voto: {v}",
        "votes_via": "Tu voto: {v} (a través de tu delegado)", "votes_sent": "Voto enviado.",
        "votes_delegate": "Que vote por mí quien me invitó", "votes_undelegate": "Volver a votar yo",
        "votes_delegated": "Quien te invitó vota por ti cuando tú no votas. Tu propio voto siempre cuenta primero.",
        "only_plugged": "Trabajar solo con el cargador conectado",
        "lend": "Prestar memoria a la red",
        "lend_note": "Cuando la red lo pide, parte de la memoria libre de este Mac ayuda a usar modelos de IA que no caben en una sola computadora.\n"
                     "Se para sola si necesitas la memoria, con batería baja o cuando NINT está en pausa.",
        "lend_q": "Prestar memoria a la red está encendido",
        "lend_q_note": "Algunos modelos de IA abiertos no caben en una sola computadora. Cuando la red lo pide, NINT "
                       "usa parte de la memoria LIBRE de este Mac para ayudar a usarlos junto con otros nodos. Se para sola si "
                       "necesitas la memoria, con batería baja o con NINT en pausa. Puedes apagarlo aquí o cuando quieras en Ajustes.",
        "lend_yes": "Entendido", "lend_no": "Apagar",
        "battery_note": "Con batería, NINT se pausa solo por debajo del {p} %.",
        "key": "Clave pública del nodo", "version": "Versión", "log": "Abrir registro", "diag": "Copiar diagnóstico",
        "diag_done": "Diagnóstico copiado. Pégalo en un mensaje al equipo de NINT.",
        "footer": "Cerrar esta ventana no detiene el nodo. Usa Pausar para pararlo.",
        "err_engine": "El motor de IA no arrancó. Reinicia el {pc}; si sigue pasando, copia el diagnóstico y envíanoslo.",
        "err_disk": "No hay espacio libre suficiente. NINT necesita unos 3 GB libres para descargar el modelo de IA.",
        "err_internet": "No hay conexión a internet. NINT lo volverá a intentar solo.",
        "err_download": "No se pudo descargar el modelo de IA. NINT lo volverá a intentar solo.",
        "err_network": "No se puede hablar con la red NINT. Tu trabajo se guarda y se envía cuando vuelva.",
        "err_prepare": "El nodo no pudo prepararse. NINT lo volverá a intentar solo.",
        "err_other": "Algo falló en el último trabajo. NINT lo volverá a intentar solo.",
        "uninstall": "Desinstalar…",
        "uninstall_q": "¿Desinstalar el nodo NINT? Se paran las tareas en segundo plano y la app va a la Papelera. "
                       "La clave del nodo y sus datos se pueden conservar (para reinstalar y seguir cobrando lo pendiente) o mandar también a la Papelera.",
        "uninstall_keep": "Conservar los datos", "uninstall_all": "Borrar también los datos", "cancel": "Cancelar",
        "wd_btn": "Retirar mi depósito", "wd_q": "¿Retirar tu depósito propio ({n} NINT)?\n\nDesde ahora deja de contar: pierdes el voto hasta volver a tener depósito. Llega a tu cuenta en 7 días. Durante esos días todavía se le pueden aplicar multas.",
        "wd_yes": "Retirar", "wd_sent": "Petición enviada. Se aplica con la próxima época.",
        "val_btn": "Tengo un servidor: ser validador", "val_title": "Validador",
        "val_note": "Un validador es un servidor que firma los bloques de la red. Créalo con la guía de NINT y escribe aquí su dirección IP. Solo entra si tu nodo ya tiene su depósito propio completo y 7 días activo.",
        "val_ip": "Dirección IP del servidor", "val_send": "Pedir ser validador", "val_leave": "Dejar de ser validador",
        "val_sent": "Petición enviada. Se decide en las próximas épocas.", "val_bad": "Ese servidor no responde con una clave de NINT válida. Revisa la dirección IP.",
        "moved": "Funciona en otro equipo", "backup": "Copia y traspaso…",
        "sub_moved": "Este nodo funciona ahora en otro equipo, así que este ya no trabaja para él. Puedes desinstalar NINT aquí, o volver a traer el nodo con Detalles → Copia y traspaso.",
        "lang": "EN",
    },
}

EMPRESAS = (("qwen", "Alibaba"), ("llama", "Meta"), ("gemma", "Google"), ("phi", "Microsoft"),
            ("mistral", "Mistral AI"), ("smollm", "Hugging Face"), ("deepseek", "DeepSeek"), ("olmo", "Ai2"),
            ("gpt-oss", "OpenAI"), ("granite", "IBM"))

MESES = {"en": "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(),
         "es": "ene feb mar abr may jun jul ago sep oct nov dic".split()}

NEGRO, PANEL, BORDE = "#050507", "#111116", "#26262e"
ORO, ORO_SUAVE, BLANCO, GRIS = "#e9d7a6", "#8a7d5c", "#f2f0ea", "#8d8c93"
ROJO, VERDE = "#e0796b", "#9fd3a5"
FASES = ("working", "waiting", "paused", "paused_battery", "starting", "downloading", "error", "signer_only", "moved")
GIRA = ("working", "downloading", "starting", "preparing")


def modelo_legible(nombre: str) -> tuple[str, str | None]:
    """«qwen2.5:1.5b-instruct» -> («Qwen 2.5 (1.5B)», «Alibaba»)."""
    familia, _, etiqueta = nombre.partition(":")
    m = re.match(r"([a-z\-]+?)(\d[\d.]*)?$", familia)
    base, ver = (m.group(1), m.group(2)) if m else (familia, None)
    base = {"gpt-oss": "gpt-oss", "smollm": "SmolLM", "olmo": "OLMo", "deepseek": "DeepSeek"}.get(base, base.capitalize())
    tam = re.match(r"(\d+(?:\.\d+)?[bmBM])", etiqueta)
    texto = base + (f" {ver}" if ver else "") + (f" ({tam.group(1).upper()})" if tam else "")
    empresa = next((e for k, e in EMPRESAS if familia.lower().startswith(k)), None)
    return texto, empresa


def a_local(iso: str | None) -> dt.datetime | None:
    """Hora UTC guardada (2026-12-09T15:00:00Z) -> hora local del equipo."""
    if not iso:
        return None
    try:
        return dt.datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc).astimezone()
    except ValueError:
        return None


def fecha_corta(t: dt.datetime, idioma: str) -> str:
    """«15:25» si es hoy; si no, «9 Dec, 15:25» / «9 dic, 15:25» (sin depender del idioma del sistema)."""
    if t.date() == dt.datetime.now().astimezone().date():
        return t.strftime("%H:%M")
    return f"{t.day} {MESES.get(idioma, MESES['en'])[t.month - 1]}, {t.strftime('%H:%M')}"


def nint_txt(unint, idioma: str) -> str:
    """unint (10^-6 NINT) a texto: 1234.5 → «1.234,5» (es) / «1,234.5» (en); hasta 2 decimales."""
    if not isinstance(unint, int):
        return "–"
    t = f"{unint / 1_000_000:,.2f}".rstrip("0").rstrip(".")
    return t.replace(",", "·").replace(".", ",").replace("·", ".") if idioma == "es" else t


def ventana(P):
    import tkinter as tk
    from tkinter import messagebox
    try:
        P.al_abrir()
    except Exception as exc:
        P.log(f"ventana: al abrir: {exc}")
    mac = P.PLATAFORMA == "mac"
    r = tk.Tk()
    r.title("NINT")
    r.configure(bg=NEGRO)
    r.geometry("720x800"); r.minsize(680, 760)
    try:
        if P.ICONO:
            r.iconphoto(True, tk.PhotoImage(file=str(P.ICONO)))
    except Exception:
        pass
    fam = "Helvetica Neue" if mac else ("Segoe UI" if os.name == "nt" else "Noto Sans")
    esc = 1.25 if mac else 1.0                          # en Mac los puntos de Tk salen más pequeños
    F = lambda tam, peso="normal": (fam, round(tam * esc), peso)     # noqa: E731
    st = {"angulo": 90.0, "copiado": 0.0, "aviso": "", "aviso_hasta": 0.0, "cuerpo": None}

    def T(k: str) -> str:
        t = TEXTOS[P.ajustes()["idioma"]].get(k, TEXTOS["en"].get(k, k))
        return t.replace("{pc}", "Mac" if mac else "PC")

    def etiqueta(padre, texto="", tam=10, color=BLANCO, peso="normal", **kw):
        return tk.Label(padre, text=texto, bg=padre["bg"], fg=color, font=F(tam, peso), **kw)

    def boton(padre, texto, orden, primario=False):
        b = tk.Label(padre, text=texto, bg=ORO if primario else PANEL, fg=NEGRO if primario else BLANCO,
                     font=F(10, "bold" if primario else "normal"), padx=14, pady=6, cursor="hand2",
                     highlightthickness=1, highlightbackground=ORO if primario else BORDE)
        b.bind("<Button-1>", lambda _e: orden())
        return b

    def tarjeta(padre, **kw):
        return tk.Frame(padre, bg=PANEL, highlightthickness=1, highlightbackground=BORDE, **kw)

    ui = {"tk": tk, "etiqueta": etiqueta, "boton": boton, "T": T, "raiz": r, "messagebox": messagebox,
          "colores": {"NEGRO": NEGRO, "PANEL": PANEL, "GRIS": GRIS, "ORO": ORO, "BLANCO": BLANCO, "ROJO": ROJO}}

    def construir():
        if st["cuerpo"] is not None:
            st["cuerpo"].destroy()
        cuerpo = tk.Frame(r, bg=NEGRO, padx=22, pady=18); cuerpo.pack(fill="both", expand=True)
        st["cuerpo"] = cuerpo
        w = st["w"] = {}

        # Cabecera: NINT, versión e idioma.
        cab = tk.Frame(cuerpo, bg=NEGRO); cab.pack(fill="x")
        etiqueta(cab, "NINT", 20, BLANCO, "bold").pack(side="left")
        etiqueta(cab, "  Natural Intelligence", 10, GRIS).pack(side="left", pady=(8, 0))
        boton(cab, T("lang"), cambiar_idioma).pack(side="right")
        w["fundador"] = etiqueta(cab, "", 10, ORO, "bold"); w["fundador"].pack(side="right", padx=(0, 12), pady=(6, 0))
        etiqueta(cuerpo, T("intro"), 10, GRIS, wraplength=670, justify="left").pack(anchor="w", pady=(6, 12))

        # Estado: anillo como el logo (gira mientras trabaja) y textos.
        fila = tk.Frame(cuerpo, bg=NEGRO); fila.pack(fill="x")
        cv = w["anillo"] = tk.Canvas(fila, width=132, height=132, bg=NEGRO, highlightthickness=0)
        cv.pack(side="left")
        der = tk.Frame(fila, bg=NEGRO); der.pack(side="left", fill="both", expand=True, padx=(18, 0))
        w["fase"] = etiqueta(der, "", 18, BLANCO, "bold"); w["fase"].pack(anchor="w", pady=(10, 0))
        w["sub"] = etiqueta(der, "", 10, GRIS, wraplength=440, justify="left"); w["sub"].pack(anchor="w")
        w["calma"] = etiqueta(der, "", 9, ORO_SUAVE, wraplength=440, justify="left"); w["calma"].pack(anchor="w", pady=(4, 0))
        w["modelo"] = etiqueta(der, "", 10, ORO, wraplength=480, justify="left"); w["modelo"].pack(anchor="w", pady=(10, 0))
        w["ultimo"] = etiqueta(der, "", 9, GRIS); w["ultimo"].pack(anchor="w", pady=(2, 0))
        w["nint"] = etiqueta(der, "", 11, ORO, "bold"); w["nint"].pack(anchor="w", pady=(6, 0))

        # Aviso de error (rojo) o de hito (dorado), oculto si no hay nada.
        w["aviso"] = tk.Frame(cuerpo, bg=NEGRO)
        w["aviso"].pack(fill="x", pady=(10, 0))
        w["aviso_txt"] = etiqueta(w["aviso"], "", 10, NEGRO, wraplength=520, justify="left", padx=12, pady=8)
        w["aviso_btn"] = boton(w["aviso"], T("diag"), copiar_diagnostico)

        # Números; bajo «Nodos en la red», cuántos entraron en los últimos 7 días.
        nums = tk.Frame(cuerpo, bg=NEGRO); nums.pack(fill="x", pady=(12, 0))
        for i, k in enumerate(("today", "total", "checks", "nodes")):
            t = tarjeta(nums, padx=12, pady=10); t.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 8, 0))
            nums.columnconfigure(i, weight=1, uniform="n")
            w["n_" + k] = etiqueta(t, "–", 20, BLANCO, "bold"); w["n_" + k].pack(anchor="w")
            etiqueta(t, T(k), 9, GRIS, wraplength=135, justify="left").pack(anchor="w")
            if k == "nodes":
                w["semana"] = etiqueta(t, "", 9, VERDE); w["semana"].pack(anchor="w")

        # Último hallazgo público.
        h = tarjeta(cuerpo, padx=14, pady=10); h.pack(fill="x", pady=(12, 0))
        etiqueta(h, T("finding_title").upper(), 8, ORO_SUAVE, "bold").pack(anchor="w")
        w["hallazgo"] = etiqueta(h, T("finding"), 10, BLANCO, wraplength=640, justify="left")
        w["hallazgo"].pack(anchor="w", pady=(2, 4))
        ver = etiqueta(h, T("see") + "  →", 10, ORO, cursor="hand2"); ver.pack(anchor="w")
        ver.bind("<Button-1>", lambda _e: webbrowser.open(st.get("hallazgo_url") or HALLAZGO_URL))

        # Prestar memoria: encendido por defecto; la ventana lo avisa una vez, con botón para apagarlo.
        w["lend_q_sitio"] = tk.Frame(cuerpo, bg=NEGRO, height=1); w["lend_q_sitio"].pack(fill="x")
        lq = w["lend_q"] = tarjeta(cuerpo, padx=14, pady=10)
        etiqueta(lq, T("lend_q"), 10, BLANCO, "bold").pack(anchor="w")
        etiqueta(lq, T("lend_q_note"), 9, GRIS, wraplength=640, justify="left").pack(anchor="w", pady=(4, 6))
        fila_lq = tk.Frame(lq, bg=PANEL); fila_lq.pack(anchor="w")
        boton(fila_lq, T("lend_yes"), lambda: decidir_prestar(True), primario=True).pack(side="left")
        boton(fila_lq, T("lend_no"), lambda: decidir_prestar(False)).pack(side="left", padx=(8, 0))

        # Invitación: pedir el código una vez; después, enseñar el propio para compartirlo.
        inv = w["inv"] = tarjeta(cuerpo, padx=14, pady=10); inv.pack(fill="x", pady=(12, 0))
        w["inv_pedir"] = tk.Frame(inv, bg=PANEL)
        etiqueta(w["inv_pedir"], T("invited_q"), 10, BLANCO).pack(anchor="w")
        fila_inv = tk.Frame(w["inv_pedir"], bg=PANEL); fila_inv.pack(fill="x", pady=(6, 0))
        w["inv_entrada"] = tk.Entry(fila_inv, width=18, bg=NEGRO, fg=BLANCO, insertbackground=ORO, relief="flat",
                                    font=F(11), highlightthickness=1, highlightbackground=BORDE, highlightcolor=ORO)
        w["inv_entrada"].pack(side="left", ipady=4)
        boton(fila_inv, T("save"), guardar_invitacion, primario=True).pack(side="left", padx=(8, 0))
        boton(fila_inv, T("skip"), saltar_invitacion).pack(side="left", padx=(8, 0))
        w["inv_msg"] = etiqueta(w["inv_pedir"], "", 9, GRIS, wraplength=640, justify="left")
        w["inv_msg"].pack(anchor="w", pady=(4, 0))
        w["inv_mio"] = tk.Frame(inv, bg=PANEL)
        etiqueta(w["inv_mio"], T("your_code"), 10, GRIS).pack(side="left")
        w["codigo"] = etiqueta(w["inv_mio"], "…", 13, ORO, "bold"); w["codigo"].pack(side="left", padx=(10, 10))
        w["copiar"] = boton(w["inv_mio"], T("copy"), copiar_codigo); w["copiar"].pack(side="left")
        w["inv_dicho"] = etiqueta(w["inv_mio"], "", 9, GRIS); w["inv_dicho"].pack(side="right")

        # Botones y pie.
        bot = tk.Frame(cuerpo, bg=NEGRO); bot.pack(fill="x", pady=(14, 0))
        w["pausa"] = boton(bot, "", pausar, primario=True); w["pausa"].pack(side="left")
        boton(bot, T("settings"), abrir_ajustes).pack(side="left", padx=(8, 0))
        boton(bot, T("details"), abrir_detalles).pack(side="left", padx=(8, 0))
        boton(bot, T("vote"), abrir_votaciones).pack(side="left", padx=(8, 0))
        etiqueta(cuerpo, T("footer"), 9, GRIS).pack(anchor="w", pady=(12, 0))
        refrescar()

    # ---- acciones
    def cambiar_idioma():
        P.poner_ajuste(idioma="es" if P.ajustes()["idioma"] == "en" else "en")
        construir()

    def pausar():
        P.alternar_pausa()
        refrescar()

    def al_portapapeles(texto: str):
        r.clipboard_clear(); r.clipboard_append(texto); r.update()

    def copiar_codigo():
        clave = P.leer_estado().get("clave", "")
        if clave:
            al_portapapeles(clave[:8]); st["copiado"] = time.time() + 2

    def copiar_diagnostico():
        al_portapapeles(P.diagnostico())
        st["aviso"], st["aviso_hasta"] = T("diag_done"), time.time() + 6

    def en_hilo(trabajo):
        threading.Thread(target=trabajo, daemon=True).start()

    def guardar_invitacion():
        w = st["w"]
        codigo = "".join(c for c in w["inv_entrada"].get() if c.isalnum() or c in "_-").lower()
        if len(codigo) < 8:
            w["inv_msg"].config(text=T("invited_bad"), fg=ROJO); return
        if not P.leer_estado().get("clave"):
            w["inv_msg"].config(text=T("sub_preparing") + "…", fg=GRIS); return
        w["inv_msg"].config(text="…", fg=GRIS)

        def trabajo():
            try:
                res = P.enlace("invitado", "--por", codigo, timeout=120)
                salida = (res.stdout or "").strip()
            except Exception as exc:
                res, salida = None, str(exc)
            if res is not None and res.returncode == 0:
                try:
                    P.poner_estado(invitacion=json_ultima(salida))
                except ValueError:
                    P.poner_estado(invitacion={"estado": "pendiente", "invitador": codigo})
                msg, color = T("invited_ok").format(c=codigo[:8]), VERDE
            elif "varios" in salida:
                msg, color = T("invited_many"), ROJO
            elif "ningún nodo" in salida or "no hay" in salida:
                msg, color = T("invited_bad"), ROJO
            else:
                msg, color = T("invited_net"), ROJO
                P.log(f"invitación sin guardar: {salida[-200:]}")
            r.after(0, lambda: (st["w"]["inv_msg"].config(text=msg, fg=color), refrescar()))
        en_hilo(trabajo)

    def saltar_invitacion():
        P.poner_estado(invitacion={"estado": "nadie"}); refrescar()

    def decidir_prestar(si: bool):
        P.poner_ajuste(prestar=si, prestar_avisado=True); refrescar()

    def abrir_ajustes():
        v = tk.Toplevel(r, bg=NEGRO, padx=20, pady=16); v.title("NINT · " + T("settings")); v.resizable(False, False)
        var = tk.BooleanVar(value=bool(P.ajustes().get("solo_enchufado")))
        tk.Checkbutton(v, text=T("only_plugged"), variable=var, bg=NEGRO, fg=BLANCO, selectcolor=PANEL,
                       activebackground=NEGRO, activeforeground=BLANCO, font=F(10),
                       command=lambda: P.poner_ajuste(solo_enchufado=var.get())).pack(anchor="w")
        etiqueta(v, T("battery_note").format(p=P.BATERIA_MIN), 9, GRIS).pack(anchor="w", pady=(6, 0))
        if getattr(P, "PUEDE_PRESTAR", False):
            var_p = tk.BooleanVar(value=P.ajustes().get("prestar") is True)
            tk.Checkbutton(v, text=T("lend"), variable=var_p, bg=NEGRO, fg=BLANCO, selectcolor=PANEL,
                           activebackground=NEGRO, activeforeground=BLANCO, font=F(10),
                           command=lambda: (P.poner_ajuste(prestar=var_p.get()), refrescar())).pack(anchor="w", pady=(14, 0))
            etiqueta(v, T("lend_note"), 9, GRIS).pack(anchor="w", pady=(6, 0))
        extra = getattr(P, "ajustes_extra", None)
        if extra:
            extra(v, ui)

    def abrir_detalles():
        v = tk.Toplevel(r, bg=NEGRO, padx=20, pady=16); v.title("NINT · " + T("details")); v.resizable(False, False)
        e = P.leer_estado()
        for k, val in ((T("key"), e.get("clave") or "…"), (T("network"), T(e.get("alta") or "unknown")),
                       (T("version"), P.VERSION)):
            etiqueta(v, k, 9, GRIS).pack(anchor="w", pady=(6, 0))
            t = tk.Entry(v, width=70, bg=PANEL, fg=BLANCO, relief="flat", font=F(9), readonlybackground=PANEL)
            t.insert(0, val); t.config(state="readonly"); t.pack(anchor="w", ipady=3)
        f = tk.Frame(v, bg=NEGRO); f.pack(anchor="w", pady=(12, 0))
        boton(f, T("log"), P.abrir_registro).pack(side="left")
        boton(f, T("diag"), copiar_diagnostico).pack(side="left", padx=(8, 0))
        boton(f, T("backup"), lambda: abrir_copia(v), primario=True).pack(side="left", padx=(8, 0))
        fu = e.get("fundador") or {}
        if fu.get("orden"):
            etiqueta(v, T("founder"), 9, GRIS).pack(anchor="w", pady=(12, 0))
            etiqueta(v, T("founder_n").format(n=fu["orden"], t=fu.get("total", "?")), 12, ORO, "bold").pack(anchor="w")
        sal = e.get("saldo") if getattr(P, "MOSTRAR_NINT", False) else None
        if isinstance(sal, dict):
            idi = P.ajustes()["idioma"]
            etiqueta(v, T("bal_title"), 9, GRIS).pack(anchor="w", pady=(12, 0))
            filas = [T("nint_got").format(n=nint_txt(sal.get("recibido_unint"), idi))]
            if isinstance(sal.get("saldo_unint"), int):
                filas.append(f"{T('bal_account')}: {nint_txt(sal['saldo_unint'], idi)} NINT")
            if isinstance(sal.get("deposito_propio_unint"), int):
                filas.append(f"{T('bal_own')}: {nint_txt(sal['deposito_propio_unint'], idi)} NINT")
            da = sal.get("deposito_arranque")
            if isinstance(da, dict) and isinstance(da.get("falta_unint"), int) and da["falta_unint"] > 0:
                filas.append(T("bal_start").format(f=nint_txt(da["falta_unint"], idi)))
            elif "deposito_arranque" in sal and not da:
                filas.append(T("bal_start_done"))
            for x in filas:
                etiqueta(v, x, 10, BLANCO).pack(anchor="w")
            propio = sal.get("deposito_propio_unint")
            hueco = tk.Frame(v, bg=NEGRO, height=1); hueco.pack(anchor="w")

            def botones_peticion(admite):
                if not hueco.winfo_exists():
                    return
                if "retiro" in admite and isinstance(propio, int) and propio > 0 and not (isinstance(da, dict) and da.get("falta_unint")):
                    boton(hueco, T("wd_btn"), lambda: retirar(v, nint_txt(propio, idi))).pack(anchor="w", pady=(6, 0))
                if "validador" in admite:
                    boton(hueco, T("val_btn"), lambda: abrir_validador(v)).pack(anchor="w", pady=(6, 0))

            def mirar_peticiones():   # solo se enseña lo que la red de este nodo acepta hoy
                try:
                    admite = admite_peticiones(json_ultima(P.app("peticiones", timeout=30).stdout))
                except Exception:
                    admite = set()
                if admite:
                    r.after(0, lambda: botones_peticion(admite))
            en_hilo(mirar_peticiones)
        etiqueta(v, T("claim"), 9, GRIS).pack(anchor="w", pady=(12, 0))
        rc = tk.Frame(v, bg=NEGRO); rc.pack(anchor="w", fill="x")
        msg = etiqueta(v, T("claim_note"), 9, GRIS, wraplength=560, justify="left"); msg.pack(anchor="w", pady=(4, 0))

        def copiar_reclamo():
            msg.config(text=T("claim_wait"), fg=GRIS)

            def trabajo():
                try:
                    d = json_ultima(P.app("codigo", timeout=90).stdout)
                except Exception:
                    d = {}
                est = (d.get("estado") or {})
                if est.get("estado") == "hecho" and est.get("cuenta"):
                    r.after(0, lambda: msg.config(text=T("claim_done").format(c=est["cuenta"]), fg=VERDE))
                elif d.get("codigo"):
                    r.after(0, lambda: (al_portapapeles(d["codigo"]), msg.config(text=T("claim_copied"), fg=VERDE)))
                else:
                    r.after(0, lambda: msg.config(text=T("net_err"), fg=ROJO))
            en_hilo(trabajo)
        boton(rc, T("claim_copy"), copiar_reclamo, primario=True).pack(side="left")

    def abrir_copia(padre):
        """Copia y traspaso del nodo (nint_copia.py): mismo nodo en otro equipo, sin Keplr."""
        import nint_copia

        def al_cambiar(pub):
            for f in ("fundador.json",):
                try:
                    (P.CONF.parent / f).unlink()
                except OSError:
                    pass
            P.poner_estado(clave=pub, alta=None, alta_pedida=None, nodo_pub=None, invitacion=None, fundador=None,
                           fundador_dia=None, saldo=None, error=None)
            refrescar()
        nint_copia.dialogo(tk, padre, P.ajustes()["idioma"], P.CONF, P.URL,
                           {"etiqueta": etiqueta, "boton": boton, "F": F,
                            "colores": {"NEGRO": NEGRO, "PANEL": PANEL, "GRIS": GRIS, "ORO": ORO, "BLANCO": BLANCO,
                                        "ROJO": ROJO, "VERDE": VERDE}},
                           al_cambiar=al_cambiar, log=P.log)

    def movido() -> bool:
        d = getattr(P, "DATOS", None)
        return bool(d) and os.path.exists(os.path.join(str(d), "trasladado.json"))

    def peticion(padre, args, ok, aviso=None):
        """Firma y envía una petición (nint_app.py) en otro hilo; ok/val_bad/net_err en aviso o en un mensaje."""
        def trabajo():
            try:
                pr = P.app(*args, timeout=90)
                d = json_ultima(pr.stdout)
            except Exception:
                pr, d = None, {}
            if d.get("ok") or d.get("peticion"):
                txt, color = T(ok), VERDE
            elif pr is not None and pr.returncode not in (0, None) and "validador" in (pr.stderr or ""):
                txt, color = T("val_bad"), ROJO
            else:
                txt, color = T("net_err"), ROJO
            if aviso is not None:
                r.after(0, lambda: aviso.config(text=txt, fg=color))
            else:
                r.after(0, lambda: messagebox.showinfo("NINT", txt, parent=padre))
        en_hilo(trabajo)

    def retirar(padre, cantidad_txt):
        if messagebox.askokcancel("NINT", T("wd_q").format(n=cantidad_txt), parent=padre, icon="warning"):
            peticion(padre, ("retirar", "--cantidad", "0"), "wd_sent")

    def abrir_validador(padre):
        v = tk.Toplevel(padre, bg=NEGRO, padx=20, pady=16); v.title("NINT · " + T("val_title")); v.resizable(False, False)
        etiqueta(v, T("val_note"), 10, BLANCO, wraplength=520, justify="left").pack(anchor="w")
        etiqueta(v, T("val_ip"), 9, GRIS).pack(anchor="w", pady=(12, 0))
        ip = tk.Entry(v, width=40, bg=PANEL, fg=BLANCO, insertbackground=BLANCO, relief="flat", font=F(10))
        ip.pack(anchor="w", ipady=4)
        aviso = etiqueta(v, "", 9, GRIS, wraplength=520, justify="left"); aviso.pack(anchor="w", pady=(8, 0))
        fb = tk.Frame(v, bg=NEGRO); fb.pack(anchor="w", pady=(10, 0))

        def pedir():
            x = ip.get().strip()
            if x:
                aviso.config(text=T("loading"), fg=GRIS)
                peticion(v, ("validador", "--ip", x), "val_sent", aviso)
        boton(fb, T("val_send"), pedir, primario=True).pack(side="left")
        boton(fb, T("val_leave"), lambda: peticion(v, ("dejar-validador",), "val_sent", aviso)).pack(side="left", padx=(8, 0))

    def abrir_votaciones():
        v = tk.Toplevel(r, bg=NEGRO, padx=20, pady=16); v.title("NINT · " + T("votes_title")); v.resizable(False, False)
        cuerpo_v = tk.Frame(v, bg=NEGRO); cuerpo_v.pack(fill="both")
        etiqueta(cuerpo_v, T("loading"), 10, GRIS).pack(anchor="w")

        def cargar():
            try:
                d = json_ultima(P.app("votaciones", timeout=90).stdout)
            except Exception:
                d = {"error": "app"}
            r.after(0, lambda: pintar(d))

        def enviar(*args):
            def trabajo():
                try:
                    P.app(*args, timeout=90)
                except Exception:
                    pass
                cargar()
            en_hilo(trabajo)

        def pintar(d):
            if not v.winfo_exists():
                return
            for h in cuerpo_v.winfo_children():
                h.destroy()
            if d.get("error"):
                etiqueta(cuerpo_v, T("net_err"), 10, ROJO).pack(anchor="w"); return
            es = P.ajustes()["idioma"] == "es"
            vs = d.get("votaciones") or []
            if not vs:
                etiqueta(cuerpo_v, T("votes_none"), 10, GRIS, wraplength=560, justify="left").pack(anchor="w")
            for x in vs:
                caja = tk.Frame(cuerpo_v, bg=PANEL, padx=12, pady=10); caja.pack(fill="x", pady=(0, 8))
                etiqueta(caja, x.get("titulo_es" if es else "titulo_en") or x.get("id", ""), 11, BLANCO, "bold",
                         wraplength=540, justify="left").pack(anchor="w")
                cierra = a_local(x.get("cierra_hora"))
                linea = T("votes_closes").format(h=cierra.strftime("%d/%m %H:%M") if cierra else "?")
                linea += f" · {T('votes_yes')} {x.get('si_pct', 0)} % · {T('votes_no')} {x.get('no_pct', 0)} %"
                etiqueta(caja, linea, 9, GRIS).pack(anchor="w", pady=(2, 6))
                if x.get("mi_voto") is not None:
                    v_txt = T("votes_yes") if x["mi_voto"] else T("votes_no")
                    etiqueta(caja, T("votes_via" if x.get("via_delegado") else "votes_mine").format(v=v_txt), 9, ORO).pack(anchor="w")
                fb = tk.Frame(caja, bg=PANEL); fb.pack(anchor="w", pady=(6, 0))
                boton(fb, T("votes_yes"), lambda i=x["id"]: enviar("votar", "--id", i, "--voto", "si"), primario=True).pack(side="left")
                boton(fb, T("votes_no"), lambda i=x["id"]: enviar("votar", "--id", i, "--voto", "no")).pack(side="left", padx=(8, 0))
            inv = d.get("mi_invitador") or ""
            if d.get("mi_delegado"):
                etiqueta(cuerpo_v, T("votes_delegated"), 9, GRIS, wraplength=560, justify="left").pack(anchor="w", pady=(8, 4))
                boton(cuerpo_v, T("votes_undelegate"), lambda: enviar("delegar", "--a", "")).pack(anchor="w")
            elif len(inv) == 64:
                boton(cuerpo_v, T("votes_delegate"), lambda: enviar("delegar", "--a", inv)).pack(anchor="w", pady=(8, 0))
        en_hilo(cargar)

    # ---- refresco
    def dibujar_anillo(fase: str):
        cv = st["w"]["anillo"]; cv.delete("all")
        color = {"paused": GRIS, "paused_battery": GRIS, "error": ROJO, "moved": GRIS}.get(fase, ORO)
        cx = cy = 66; rr = 48; t = 6
        a = st["angulo"] if fase in GIRA else 90.0
        cv.create_arc(cx - rr, cy - rr, cx + rr, cy + rr, start=a, extent=-316, style="arc", outline=color, width=t)
        for ang in (a, a - 316):
            x, y = cx + rr * math.cos(math.radians(ang)), cy - rr * math.sin(math.radians(ang))
            cv.create_oval(x - t / 2, y - t / 2, x + t / 2, y + t / 2, fill=color, outline=color)
        p = 9
        cv.create_oval(cx - p, cy - p, cx + p, cy + p, fill=color, outline=color)

    def refrescar():
        w = st["w"]; e = P.leer_estado()
        fase = "moved" if movido() else "paused" if P.pausado() else (e.get("fase") or "preparing")
        if fase not in FASES:
            fase = "preparing"                         # textos de versiones anteriores
        w["fase"].config(text=T(fase), fg=ROJO if fase == "error" else BLANCO)
        sub = T("sub_" + fase)
        if fase == "waiting":
            ult = a_local(e.get("ultimo_ciclo"))
            faltan = int(((ult + dt.timedelta(seconds=P.CADA)) - dt.datetime.now().astimezone()).total_seconds() // 60) if ult else -1
            sub = T("sub_waiting").format(m=faltan) if faltan > 0 else T("sub_waiting_now")
            if e.get("alta") == "pending":
                sub = T("sub_joining")
        elif fase == "starting":
            h = a_local(e.get("hasta"))
            sub = sub.format(h=h.strftime("%H:%M") if h else "…")
        w["sub"].config(text=sub)
        w["calma"].config(text="" if fase in ("paused", "error", "moved") else T("calm"))
        mods = st.setdefault("mods", [modelo_legible(n) for n in (P.modelos() or [])])
        w["modelo"].config(text=(T("testing") + ": " + "; ".join(
            f"{t}, {T('by')} {emp}" if emp else t for t, emp in mods)) if mods else "")
        ult = a_local(e.get("ultimo_ciclo"))
        w["ultimo"].config(text=T("last_run").format(h=fecha_corta(ult, P.ajustes()["idioma"])) if ult else T("never"))
        for k, campo in (("today", "pruebas_hoy"), ("total", "pruebas_total"), ("checks", "revisiones"), ("nodes", "nodos_red")):
            v = e.get(campo)
            w["n_" + k].config(text=f"{v:,}".replace(",", " ") if isinstance(v, int) else "–")
        sal = e.get("saldo") if getattr(P, "MOSTRAR_NINT", False) else None
        w["nint"].config(text=T("nint_got").format(n=nint_txt(sal.get("recibido_unint"), P.ajustes()["idioma"]))
                         if isinstance(sal, dict) and isinstance(sal.get("recibido_unint"), int) else "")
        sem = e.get("nodos_semana")
        w["semana"].config(text=T("week").format(n=sem) if isinstance(sem, int) and sem > 0 else "")
        # Aviso: error > mensaje pasajero > hito nuevo de la red.
        texto, fondo_av, con_boton = "", None, False
        if fase == "error":
            texto, fondo_av, con_boton = T("err_" + (e.get("error") or "other")), ROJO, True
        elif st["aviso"] and time.time() < st["aviso_hasta"]:
            texto, fondo_av = st["aviso"], ORO
        else:
            n = e.get("nodos_red") or 0
            hito = max((h for h in HITOS if n >= h), default=0)
            if hito and hito > P.ajustes().get("hito_visto", 0):
                texto, fondo_av = "✦  " + T("milestone").format(n=hito), ORO
                if time.time() > st.get("hito_desde", 0) + 60 and st.get("hito_desde"):
                    P.poner_ajuste(hito_visto=hito); st["hito_desde"] = 0
                elif not st.get("hito_desde"):
                    st["hito_desde"] = time.time()
        if texto:
            w["aviso"].config(bg=fondo_av); w["aviso_txt"].config(text=texto, bg=fondo_av)
            w["aviso_txt"].pack(side="left", fill="x", expand=True)
            if con_boton:
                w["aviso_btn"].pack(side="right", padx=8, pady=6)
            else:
                w["aviso_btn"].pack_forget()
        else:
            w["aviso"].config(bg=NEGRO); w["aviso_txt"].pack_forget(); w["aviso_btn"].pack_forget()
        # Prestar memoria (encendido por defecto): ya no se pregunta en la ventana.
        w["lend_q"].pack_forget()   # sin pregunta (Sebastian, 12 dic): se informa en la ficha y se apaga en Ajustes
        # Invitación.
        inv = e.get("invitacion") or {}
        if inv.get("estado") in ("hecho", "pendiente", "nadie"):
            w["inv_pedir"].pack_forget(); w["inv_mio"].pack(fill="x")
            dicho = inv.get("invitador")
            w["inv_dicho"].config(text=T("invited_by").format(c=dicho[:8]) if dicho else "")
        else:
            w["inv_mio"].pack_forget(); w["inv_pedir"].pack(fill="x")
        fu = e.get("fundador") or {}
        w["fundador"].config(text=("✦ " + T("founder") + " " + T("founder_n").format(n=fu["orden"], t=fu.get("total", "?")))
                             if fu.get("orden") else "")
        hz = hallazgo_para(st.get("hallazgos"), st.get("idioma_nodo") or P.ajustes()["idioma"], P.ajustes()["idioma"])
        w["hallazgo"].config(text=hz[0] if hz else T("finding"))
        st["hallazgo_url"] = hz[1] if hz else None
        clave = e.get("clave", "")
        w["codigo"].config(text=clave[:8] if clave else "…")
        w["copiar"].config(text=T("copied") if time.time() < st["copiado"] else T("copy"))
        w["pausa"].config(text=T("resume") if P.pausado() else T("pause"))
        st["fase"] = fase
        dibujar_anillo(fase)

    def latido():
        """Refresco completo una vez por segundo; entre medias solo gira el anillo (si está trabajando)."""
        try:
            if time.time() - st.get("ult_refresco", 0) >= 1:
                refrescar(); st["ult_refresco"] = time.time()
            if st.get("fase") in GIRA:
                st["angulo"] = (st["angulo"] - 4) % 360
                dibujar_anillo(st["fase"])
        except Exception as exc:                        # la ventana no se cae por un dato raro
            P.log(f"ventana: {type(exc).__name__}: {exc}")
        r.after(50 if st.get("fase") in GIRA else 500, latido)

    construir()
    r.update_idletasks()                                # que quepa todo (en Mac las letras salen más grandes)
    alto = max(r.winfo_reqheight(), 760)
    r.geometry(f"{max(r.winfo_reqwidth(), 720)}x{alto}"); r.minsize(680, alto)
    if mac:                                             # app sin icono en el Dock: traer la ventana al frente
        r.lift(); r.attributes("-topmost", True); r.after(600, lambda: r.attributes("-topmost", False))
        r.focus_force()
    quitar = getattr(P, "quitar_abrir_votar", None)     # se abrió tras el aviso de una votación nueva
    if quitar and quitar():
        r.after(800, abrir_votaciones)
    def traer_hallazgos():
        """Hilo aparte: pide la lista al buzón cada hora; si falla, se queda el texto fijo."""
        import json, urllib.request
        st["idioma_nodo"] = idioma_nodo(P.ajustes()["idioma"], getattr(P, "DIR_NODO", None))
        while True:
            try:
                with urllib.request.urlopen(P.URL.rstrip("/") + "/v1/hallazgos", timeout=30) as resp:
                    st["hallazgos"] = json.loads(resp.read())
            except Exception as exc:
                P.log(f"ventana: hallazgos: {type(exc).__name__}: {exc}")
            time.sleep(HALLAZGOS_CADA)

    threading.Thread(target=traer_hallazgos, daemon=True).start()
    r.after(1000, latido)
    r.mainloop()


def admite_peticiones(d) -> set:
    """Qué peticiones acepta la red, según «nint_app.py peticiones» (un error o una red que no las tiene: ninguna)."""
    return {"retiro", "validador"} & set(d) if isinstance(d, dict) else set()


def json_ultima(texto: str | None) -> dict:
    """Última línea JSON de la salida de nint_enlace.py / nint_app.py."""
    import json
    lineas = (texto or "").strip().splitlines()
    if not lineas:
        raise ValueError("sin salida")
    return json.loads(lineas[-1])
