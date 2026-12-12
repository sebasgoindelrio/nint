"""Mete hallazgos-vivos.html en index.html de la FUENTE bilingüe, justo antes de <section id="poder">.
Si ya está, lo sustituye (se puede repetir). Uso: python3 -I insertar.py CARPETA_FUENTE_WEB"""
import re, sys
from pathlib import Path
src = Path(sys.argv[1]) / "index.html"
frag = (Path(__file__).with_name("hallazgos-vivos.html")).read_text()
h = src.read_text()
INI, FIN = "<!-- NINT-VIVOS-INICIO -->", "<!-- NINT-VIVOS-FIN -->"
bloque = f"{INI}\n{frag}\n{FIN}\n"
if INI in h:
    h = re.sub(re.escape(INI) + ".*?" + re.escape(FIN) + "\n?", lambda m: bloque, h, flags=re.S)
else:
    assert '<section id="poder">' in h, "no encuentro <section id=\"poder\">"
    h = h.replace('<section id="poder">', bloque + '<section id="poder">', 1)
src.write_text(h)
print("ok", src)
