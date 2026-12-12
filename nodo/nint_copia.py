"""Copia y traspaso del nodo NINT: seguir siendo el mismo nodo en otro equipo, sin Keplr.

El nodo es su llave (datos/clave.pem): con ella van su saldo, sus invitados y su número de fundador.
Esa llave solo firma el trabajo del nodo; no es un monedero (los NINT se cobran en la cuenta que se
elige con el código de reclamo), así que la app sigue sin guardar llaves de dinero.

Dos maneras, las dos con el equipo viejo todavía funcionando:

  Copia del nodo     un archivo .nint cifrado con una contraseña que elige la persona (scrypt + AES-GCM).
                     Se puede guardar en iCloud, Drive o en el correo: sin la contraseña no sirve.
  Pasar a otro equipo el equipo viejo enseña un código de un solo uso (20 letras, 100 bits); la copia,
                     cifrada con ese código, espera en el buzón como mucho 1 hora y se borra al recogerla.
                     El buzón no puede abrirla: solo guarda la copia cifrada y un resumen del código.

Al recuperar, el equipo nuevo se presenta a la red con un «traslado» firmado por la llave (clave, equipo,
hora). Desde ahí el buzón solo acepta trabajo de ese equipo; el viejo lo ve en su siguiente ciclo, deja
una marca (datos/trasladado.json) y deja de trabajar. Así nunca hay dos equipos con la misma llave.

Uso (pruebas; las apps usan las funciones):
  nint_copia.py --config nodo.json guardar --archivo copia.nint          (contraseña por la entrada estándar)
  nint_copia.py --config nodo.json --url https://nint.ch recuperar --archivo copia.nint
  nint_copia.py --config nodo.json --url https://nint.ch enviar          imprime el código
  nint_copia.py --config nodo.json --url https://nint.ch recibir         (código por la entrada estándar)
  nint_copia.py --config nodo.json --url https://nint.ch anunciar | comprobar
"""
import argparse
import base64
import datetime as dt
import hashlib
import json
import os
import secrets
import ssl
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))

from cryptography.hazmat.primitives import serialization                     # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from cryptography.hazmat.primitives.ciphers.aead import AESGCM                # noqa: E402
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt                  # noqa: E402

FORMATO = "nint-copia-nodo"
N_CONTRASENA = 2 ** 17          # ~128 MB y ~0,5 s: adivinar contraseñas sale muy caro
N_CODIGO = 2 ** 14              # el código ya tiene 100 bits al azar
MIN_CONTRASENA = 8
ALFABETO = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # sin I, O, 0 ni 1 (se confunden al copiarlo)
LARGO_CODIGO = 20
MARCA, EQUIPO = "trasladado.json", "equipo.id"
GUARDAR_ANTES = ("propios", "verificaciones", "estado.json", "enlace.json", "ciclos.jsonl", "pares.json")


class ErrorCopia(Exception):
    """Error con un código corto que la ventana traduce: contrasena, archivo, codigo, caducado, red."""
    def __init__(self, codigo: str, detalle: str = ""):
        super().__init__(f"{codigo}: {detalle}" if detalle else codigo)
        self.codigo = codigo


def canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def ahora() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def publica(clave: Ed25519PrivateKey) -> str:
    return clave.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def _de64(s) -> bytes:
    return base64.b64decode(str(s), validate=True)


# ---------------------------------------------------------------- cifrado

def _llave(secreto: str, sal: bytes, n: int) -> bytes:
    return Scrypt(salt=sal, length=32, n=n, r=8, p=1).derive(secreto.encode("utf-8"))


def cifrar(pem: bytes, secreto: str, n: int = N_CONTRASENA, extra: dict | None = None) -> dict:
    clave = serialization.load_pem_private_key(pem, None)
    cab = {"formato": FORMATO, "v": 1, "clave_publica": publica(clave), "creada": ahora(),
           "kdf": {"tipo": "scrypt", "n": n, "r": 8, "p": 1, "sal": _b64(secrets.token_bytes(16))},
           "nonce": _b64(secrets.token_bytes(12)), **(extra or {})}
    k = _llave(secreto, _de64(cab["kdf"]["sal"]), n)
    return dict(cab, cifrado=_b64(AESGCM(k).encrypt(_de64(cab["nonce"]), pem, canon(cab))))


def descifrar(copia: dict, secreto: str) -> bytes:
    """Devuelve el PEM de la llave. La cabecera va autenticada: si alguien la toca, no abre."""
    try:
        if copia.get("formato") != FORMATO or copia.get("v") != 1:
            raise ErrorCopia("archivo", "no es una copia de un nodo NINT")
        kdf = copia["kdf"]
        n = int(kdf["n"])
        if kdf.get("tipo") != "scrypt" or n not in (N_CODIGO, N_CONTRASENA) or kdf.get("r") != 8 or kdf.get("p") != 1:
            raise ErrorCopia("archivo", "parámetros desconocidos")
        cab = {k: v for k, v in copia.items() if k != "cifrado"}
        k = _llave(secreto, _de64(kdf["sal"]), n)
    except (KeyError, TypeError, ValueError) as exc:
        raise ErrorCopia("archivo", str(exc))
    try:
        pem = AESGCM(k).decrypt(_de64(copia["nonce"]), _de64(copia["cifrado"]), canon(cab))
    except Exception:
        raise ErrorCopia("contrasena")
    if publica(serialization.load_pem_private_key(pem, None)) != copia.get("clave_publica"):
        raise ErrorCopia("archivo", "la llave no es la que dice la copia")
    return pem


# ---------------------------------------------------------------- equipo y marca de traslado

def carpeta(config: Path) -> Path:
    cfg = json.loads(Path(config).read_text(encoding="utf-8"))
    return (Path(config).parent / cfg.get("dir", "datos")).resolve()


def equipo(d: Path) -> str:
    """Identificador al azar de esta instalación (no dice nada del equipo). Se crea la primera vez."""
    f = Path(d) / EQUIPO
    try:
        e = f.read_text().strip()
        if len(e) == 32 and all(c in "0123456789abcdef" for c in e):
            return e
    except OSError:
        pass
    e = secrets.token_hex(16)
    Path(d).mkdir(parents=True, exist_ok=True)
    f.write_text(e)
    return e


def trasladado(d: Path) -> dict | None:
    """Si la red dice que este nodo ahora funciona en otro equipo: {"hora": …}. Si no, None."""
    try:
        return json.loads((Path(d) / MARCA).read_text())
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- red

def _ctx():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def pedir(url: str, datos: dict | None = None, timeout=60) -> dict:
    cuerpo = json.dumps(datos).encode() if datos is not None else None
    req = urllib.request.Request(url, cuerpo, {"Content-Type": "application/json"} if cuerpo else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ctx() if url.startswith("https") else None) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        if e.code in (404, 410):
            raise ErrorCopia("caducado", e.read().decode(errors="replace")[:200])
        raise ErrorCopia("red", f"HTTP {e.code}: {e.read().decode(errors='replace')[:200]}")
    except (OSError, ValueError) as exc:
        raise ErrorCopia("red", str(exc))


def anunciar(config: Path, url: str) -> dict:
    """«Este nodo funciona ahora en este equipo», firmado por la llave del nodo."""
    d = carpeta(config)
    clave = serialization.load_pem_private_key((d / "clave.pem").read_bytes(), None)
    fila = {"tipo": "traslado", "clave_publica": publica(clave), "equipo": equipo(d), "hora": ahora()}
    fila["firma"] = clave.sign(canon(fila)).hex()
    return pedir(url.rstrip("/") + "/v1/traslado", fila)


def comprobar(config: Path, url: str) -> bool:
    """¿Se ha llevado alguien este nodo a otro equipo? Si sí, deja la marca y devuelve True."""
    d = carpeta(config)
    clave = serialization.load_pem_private_key((d / "clave.pem").read_bytes(), None)
    r = pedir(url.rstrip("/") + f"/v1/traslado/{publica(clave)}")
    if r.get("equipo") and r["equipo"] != equipo(d):
        (d / MARCA).write_text(json.dumps({"hora": r.get("hora"), "visto": ahora()}))
        return True
    return False


# ---------------------------------------------------------------- copia en archivo

def comprobar_contrasena(contrasena: str):
    if len(contrasena or "") < MIN_CONTRASENA:
        raise ErrorCopia("corta")


def guardar(config: Path, archivo: Path, contrasena: str) -> str:
    comprobar_contrasena(contrasena)
    d = carpeta(config)
    copia = cifrar((d / "clave.pem").read_bytes(), contrasena)
    archivo = Path(archivo)
    tmp = archivo.with_name(archivo.name + ".tmp")
    tmp.write_text(json.dumps(copia, indent=1))
    tmp.replace(archivo)
    return copia["clave_publica"]


def instalar(config: Path, pem: bytes) -> str:
    """Pone esta llave como la del nodo. La llave que hubiera y su trabajo local se apartan (no se borran)."""
    config = Path(config)
    d = carpeta(config)
    pub = publica(serialization.load_pem_private_key(pem, None))
    actual = d / "clave.pem"
    sello = time.strftime("%Y%m%d-%H%M%S")
    if actual.exists():
        vieja = publica(serialization.load_pem_private_key(actual.read_bytes(), None))
        if vieja != pub:
            actual.replace(d / f"clave-anterior-{sello}.pem")
            aparte = d / f"antes-de-recuperar-{sello}"
            for nombre in GUARDAR_ANTES:          # trabajo firmado con la otra llave: que no se mezcle
                if (d / nombre).exists():
                    aparte.mkdir(exist_ok=True)
                    (d / nombre).replace(aparte / nombre)
    else:
        vieja = None
        d.mkdir(parents=True, exist_ok=True)
    if vieja != pub:
        tmp = d / "clave.pem.tmp"
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
            f.write(pem)
        tmp.replace(actual)
    (d / EQUIPO).write_text(secrets.token_hex(16))   # instalación nueva para la red (también en el mismo equipo)
    (d / MARCA).unlink(missing_ok=True)
    cfg = json.loads(config.read_text(encoding="utf-8"))
    if cfg.get("nodo") in ("nuevo", (vieja or "")[:16]) or not cfg.get("nodo"):
        cfg["nodo"] = pub[:16]
        config.write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    return pub


def _instalar_y_anunciar(config: Path, url: str | None, pem: bytes) -> dict:
    pub = instalar(config, pem)
    anuncio = None
    if url:
        try:
            anuncio = anunciar(config, url)
        except ErrorCopia as exc:          # sin red: se repite en el ciclo (nint_enlace lo anuncia si falta)
            anuncio = {"error": str(exc)}
            (carpeta(config) / "traslado-pendiente").write_text(ahora())
    return {"clave": pub, "anuncio": anuncio}


def recuperar(config: Path, archivo: Path, contrasena: str, url: str | None) -> dict:
    try:
        copia = json.loads(Path(archivo).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ErrorCopia("archivo", str(exc))
    return _instalar_y_anunciar(config, url, descifrar(copia, contrasena))


# ---------------------------------------------------------------- traspaso con código

def normalizar(codigo: str) -> str:
    c = "".join(ch for ch in (codigo or "").upper() if ch.isalnum())
    if len(c) != LARGO_CODIGO or any(ch not in ALFABETO for ch in c):
        raise ErrorCopia("codigo")
    return c


def bonito(codigo: str) -> str:
    return "-".join(codigo[i:i + 4] for i in range(0, len(codigo), 4))


def id_traspaso(codigo: str) -> str:
    return hashlib.sha256(b"nint-traspaso\0" + codigo.encode()).hexdigest()[:32]


def enviar(config: Path, url: str) -> dict:
    d = carpeta(config)
    codigo = "".join(secrets.choice(ALFABETO) for _ in range(LARGO_CODIGO))
    copia = cifrar((d / "clave.pem").read_bytes(), codigo, N_CODIGO)
    r = pedir(url.rstrip("/") + "/v1/traspaso", {"id": id_traspaso(codigo), "copia": copia})
    return {"codigo": bonito(codigo), "caduca": r.get("caduca")}


def recibir(config: Path, url: str, codigo: str) -> dict:
    c = normalizar(codigo)
    r = pedir(url.rstrip("/") + f"/v1/traspaso/{id_traspaso(c)}")
    copia = r.get("copia") if isinstance(r, dict) else None
    if not isinstance(copia, dict):
        raise ErrorCopia("caducado")
    try:
        pem = descifrar(copia, c)
    except ErrorCopia as exc:
        raise ErrorCopia("codigo" if exc.codigo == "contrasena" else exc.codigo)
    return _instalar_y_anunciar(config, url, pem)


# ---------------------------------------------------------------- ventana (común a Mac y Windows)

TEXTOS = {
    "es": {
        "title": "Copia y traspaso del nodo",
        "intro": "Tu nodo es su llave: con ella van tus NINT, tus invitados y tu número de fundador. "
                 "Guárdala ahora, mientras este equipo funciona.",
        "backup_h": "Copia del nodo",
        "backup_note": "Un archivo protegido con una contraseña que eliges tú. Puedes guardarlo en iCloud, "
                       "Google Drive o mandártelo por correo: sin la contraseña no sirve para nada. "
                       "Si pierdes la contraseña, nadie puede recuperarla.",
        "backup_save": "Guardar copia del nodo…", "backup_load": "Recuperar desde una copia…",
        "move_h": "Pasar a otro equipo",
        "move_note": "Instala NINT en el equipo nuevo y escribe allí el código que sale aquí. "
                     "El código vale una sola vez y caduca en 1 hora.",
        "move_send": "Mostrar código para el equipo nuevo", "move_recv": "Tengo un código",
        "pw": "Contraseña (mínimo 8 caracteres)", "pw2": "Repite la contraseña", "pw_open": "Contraseña de la copia",
        "ok": "Aceptar", "cancel": "Cancelar", "working": "Un momento…",
        "saved": "Copia guardada. Guárdala junto con tu contraseña en un sitio seguro.",
        "code_title": "Código para el equipo nuevo",
        "code_note": "Escríbelo en la app NINT del equipo nuevo (Detalles → Copia y traspaso → Tengo un código). "
                     "Caduca a las {h}. Cuando el equipo nuevo lo use, este equipo dejará de trabajar para este nodo.",
        "code_ask": "Código que salió en el otro equipo",
        "confirm": "Este equipo pasará a ser el nodo {c}. La llave que tiene ahora se aparta (no se borra) "
                   "y el otro equipo dejará de trabajar para ese nodo. ¿Seguir?",
        "done": "Listo: este equipo ya es el nodo {c}. Sigue con su saldo, sus invitados y su número de fundador.",
        "done_later": "Listo: este equipo ya es el nodo {c}. Avisará a la red en cuanto tenga conexión.",
        "e_corta": "La contraseña tiene que tener al menos 8 caracteres.",
        "e_distintas": "Las dos contraseñas no coinciden.",
        "e_contrasena": "Esa contraseña no abre esta copia.",
        "e_archivo": "Ese archivo no es una copia de un nodo NINT, o está dañado.",
        "e_codigo": "Ese código no es válido. Revisa las letras.",
        "e_caducado": "Ese código ya se usó o caducó. Pide uno nuevo en el otro equipo.",
        "e_red": "Ahora no se puede hablar con la red. Prueba en unos minutos.",
        "file_kind": "Copia de nodo NINT",
    },
    "en": {
        "title": "Node backup and transfer",
        "intro": "Your node is its key: your NINT, your invitations and your founder number go with it. "
                 "Save it now, while this computer works.",
        "backup_h": "Node backup",
        "backup_note": "A file protected with a password you choose. You can keep it in iCloud, Google Drive "
                       "or email it to yourself: without the password it is useless. "
                       "If you lose the password, nobody can recover it.",
        "backup_save": "Save node backup…", "backup_load": "Restore from a backup…",
        "move_h": "Move to another computer",
        "move_note": "Install NINT on the new computer and type there the code shown here. "
                     "The code works once and expires in 1 hour.",
        "move_send": "Show code for the new computer", "move_recv": "I have a code",
        "pw": "Password (at least 8 characters)", "pw2": "Repeat the password", "pw_open": "Backup password",
        "ok": "OK", "cancel": "Cancel", "working": "One moment…",
        "saved": "Backup saved. Keep it, and your password, somewhere safe.",
        "code_title": "Code for the new computer",
        "code_note": "Type it in the NINT app on the new computer (Details → Backup and transfer → I have a code). "
                     "It expires at {h}. When the new computer uses it, this computer stops working for this node.",
        "code_ask": "Code shown on the other computer",
        "confirm": "This computer will become node {c}. Its current key is set aside (not deleted) "
                   "and the other computer will stop working for that node. Continue?",
        "done": "Done: this computer is now node {c}, with its balance, invitations and founder number.",
        "done_later": "Done: this computer is now node {c}. It will tell the network as soon as it is online.",
        "e_corta": "The password needs at least 8 characters.",
        "e_distintas": "The two passwords don't match.",
        "e_contrasena": "That password doesn't open this backup.",
        "e_archivo": "That file isn't a NINT node backup, or it is damaged.",
        "e_codigo": "That code isn't valid. Check the letters.",
        "e_caducado": "That code was already used or has expired. Get a new one on the other computer.",
        "e_red": "Can't reach the network right now. Try again in a few minutes.",
        "file_kind": "NINT node backup",
    },
}

MOVIDO = {
    "es": ("Este nodo funciona ahora en otro equipo",
           "Este equipo ya no trabaja para él. Puedes desinstalar NINT aquí, o volver a traerlo con "
           "Detalles → Copia y traspaso."),
    "en": ("This node now runs on another computer",
           "This computer no longer works for it. You can uninstall NINT here, or bring it back with "
           "Details → Backup and transfer."),
}


def dialogo(tk, padre, idioma: str, config: Path, url: str, ui: dict, al_cambiar=None, log=None):
    """Ventana «Copia y traspaso». ui: {"etiqueta", "boton", "colores": {NEGRO, PANEL, GRIS, ORO, BLANCO, ROJO,
    VERDE}, "F": fuente(tam, peso)}. al_cambiar(pub) se llama (en el hilo de Tk) si este equipo pasa a ser otro nodo."""
    import threading
    from tkinter import filedialog, messagebox
    T = lambda k: TEXTOS.get(idioma, TEXTOS["en"]).get(k, TEXTOS["en"].get(k, k))   # noqa: E731
    c, etiqueta, boton, F = ui["colores"], ui["etiqueta"], ui["boton"], ui["F"]
    NEGRO, PANEL, GRIS, BLANCO = c["NEGRO"], c["PANEL"], c["GRIS"], c["BLANCO"]
    ORO, ROJO, VERDE = c["ORO"], c["ROJO"], c.get("VERDE", "#9fd3a5")
    v = tk.Toplevel(padre, bg=NEGRO, padx=20, pady=16)
    v.title("NINT · " + T("title")); v.resizable(False, False)
    etiqueta(v, T("intro"), 10, BLANCO, wraplength=540, justify="left").pack(anchor="w")
    aviso = etiqueta(v, "", 9, GRIS, wraplength=540, justify="left")

    def decir(texto, color=GRIS):
        v.after(0, lambda: aviso.config(text=texto, fg=color))

    def en_hilo(trabajo, despues):
        decir(T("working"))

        def correr():
            try:
                res = trabajo()
            except ErrorCopia as exc:
                decir(T("e_" + exc.codigo), ROJO); return
            except Exception as exc:                       # la ventana no se cae
                if log:
                    log(f"copia del nodo: {type(exc).__name__}: {exc}")
                decir(T("e_archivo"), ROJO); return
            v.after(0, lambda: despues(res))
        threading.Thread(target=correr, daemon=True).start()

    def pedir_texto(titulo_k, campos, oculto=True):
        """Pequeña ventana con 1-2 campos. Devuelve la lista de textos o None."""
        q = tk.Toplevel(v, bg=NEGRO, padx=18, pady=14); q.title("NINT"); q.resizable(False, False)
        q.transient(v); q.grab_set()
        entradas, res = [], {"v": None}
        etiqueta(q, T(titulo_k), 10, BLANCO).pack(anchor="w")
        for k in campos:
            if k != titulo_k:
                etiqueta(q, T(k), 9, GRIS).pack(anchor="w", pady=(8, 0))
            e = tk.Entry(q, width=36, bg=PANEL, fg=BLANCO, insertbackground=BLANCO, relief="flat",
                         font=F(11), show="•" if oculto else "")
            e.pack(anchor="w", ipady=4, pady=(4, 0)); entradas.append(e)
        entradas[0].focus_set()
        fb = tk.Frame(q, bg=NEGRO); fb.pack(anchor="w", pady=(12, 0))

        def ok(*_):
            res["v"] = [e.get() for e in entradas]; q.destroy()
        boton(fb, T("ok"), ok, primario=True).pack(side="left")
        boton(fb, T("cancel"), q.destroy).pack(side="left", padx=(8, 0))
        q.bind("<Return>", ok); q.bind("<Escape>", lambda *_: q.destroy())
        q.wait_window()
        return res["v"]

    def terminado(res):
        pub = res.get("clave", "")
        tarde = isinstance(res.get("anuncio"), dict) and res["anuncio"].get("error")
        decir(T("done_later" if tarde else "done").format(c=pub[:8]), VERDE)
        if al_cambiar:
            al_cambiar(pub)

    def guardar_copia():
        r = pedir_texto("pw", ["pw", "pw2"])
        if not r:
            return
        if len(r[0]) < MIN_CONTRASENA:
            return decir(T("e_corta"), ROJO)
        if r[0] != r[1]:
            return decir(T("e_distintas"), ROJO)
        try:
            pub = publica(serialization.load_pem_private_key((carpeta(config) / "clave.pem").read_bytes(), None))
        except Exception:
            pub = "nodo"
        f = filedialog.asksaveasfilename(parent=v, defaultextension=".nint", initialfile=f"NINT-nodo-{pub[:8]}.nint",
                                         filetypes=[(T("file_kind"), "*.nint")])
        if f:
            en_hilo(lambda: guardar(config, Path(f), r[0]), lambda _p: decir(T("saved"), VERDE))

    def confirmar(pub_nuevo=None) -> bool:
        return messagebox.askokcancel("NINT", T("confirm").format(c=(pub_nuevo or "")[:8] or "…"), parent=v, icon="warning")

    def recuperar_copia():
        f = filedialog.askopenfilename(parent=v, filetypes=[(T("file_kind"), "*.nint"), ("*", "*")])
        if not f:
            return
        try:
            pub_nuevo = json.loads(Path(f).read_text(encoding="utf-8")).get("clave_publica", "")
        except (OSError, ValueError):
            return decir(T("e_archivo"), ROJO)
        r = pedir_texto("pw_open", ["pw_open"])
        if r and confirmar(pub_nuevo):
            en_hilo(lambda: recuperar(config, Path(f), r[0], url), terminado)

    def mostrar_codigo(res):
        decir("")
        q = tk.Toplevel(v, bg=NEGRO, padx=20, pady=16); q.title("NINT · " + T("code_title")); q.resizable(False, False)
        etiqueta(q, T("code_title"), 10, GRIS).pack(anchor="w")
        cod = tk.Entry(q, width=len(res["codigo"]) + 2, bg=PANEL, fg=ORO, relief="flat", font=F(18, "bold"),
                       readonlybackground=PANEL, justify="center")
        cod.insert(0, res["codigo"]); cod.config(state="readonly"); cod.pack(anchor="w", ipady=6, pady=(6, 0))
        h = "…"
        try:
            h = dt.datetime.strptime(res.get("caduca") or "", "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=dt.timezone.utc).astimezone().strftime("%H:%M")
        except ValueError:
            pass
        etiqueta(q, T("code_note").format(h=h), 9, GRIS, wraplength=480, justify="left").pack(anchor="w", pady=(10, 0))
        boton(q, T("ok"), q.destroy, primario=True).pack(anchor="w", pady=(12, 0))

    def recibir_codigo():
        r = pedir_texto("code_ask", ["code_ask"], oculto=False)
        if not r:
            return
        try:
            normalizar(r[0])
        except ErrorCopia:
            return decir(T("e_codigo"), ROJO)
        if confirmar():
            en_hilo(lambda: recibir(config, url, r[0]), terminado)

    for h, nota, botones in (("backup_h", "backup_note", (("backup_save", guardar_copia, True), ("backup_load", recuperar_copia, False))),
                             ("move_h", "move_note", (("move_send", lambda: en_hilo(lambda: enviar(config, url), mostrar_codigo), True),
                                                      ("move_recv", recibir_codigo, False)))):
        etiqueta(v, T(h), 11, ORO, "bold").pack(anchor="w", pady=(16, 0))
        etiqueta(v, T(nota), 9, GRIS, wraplength=540, justify="left").pack(anchor="w", pady=(4, 0))
        fb = tk.Frame(v, bg=NEGRO); fb.pack(anchor="w", pady=(8, 0))
        for i, (k, orden, prim) in enumerate(botones):
            boton(fb, T(k), orden, primario=prim).pack(side="left", padx=(0 if i == 0 else 8, 0))
    aviso.pack(anchor="w", pady=(14, 0))
    return v


# ---------------------------------------------------------------- línea de órdenes (pruebas)

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, required=True)
    ap.add_argument("--url", default=None)
    ap.add_argument("orden", choices=("guardar", "recuperar", "enviar", "recibir", "anunciar", "comprobar"))
    ap.add_argument("--archivo", type=Path)
    a = ap.parse_args()
    leer = lambda: sys.stdin.readline().rstrip("\r\n")   # noqa: E731  (nunca en la línea de órdenes)
    try:
        if a.orden == "guardar":
            out = {"clave": guardar(a.config, a.archivo, leer())}
        elif a.orden == "recuperar":
            out = recuperar(a.config, a.archivo, leer(), a.url)
        elif a.orden == "enviar":
            out = enviar(a.config, a.url)
        elif a.orden == "recibir":
            out = recibir(a.config, a.url, leer())
        elif a.orden == "anunciar":
            out = anunciar(a.config, a.url)
        else:
            out = {"trasladado": comprobar(a.config, a.url)}
    except ErrorCopia as exc:
        print(json.dumps({"error": exc.codigo, "detalle": str(exc)}, ensure_ascii=False)); sys.exit(2)
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
