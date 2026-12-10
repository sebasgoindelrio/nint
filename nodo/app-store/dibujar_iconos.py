"""Dibuja los logotipos dorados del paquete (anillo abierto con punto, como nint.ch/icono.png).
Se ejecuta una vez (necesita Pillow); los PNG resultantes van en app-store/assets/."""
import math, sys
from pathlib import Path
from PIL import Image, ImageDraw

FONDO = (5, 5, 7); ORO = (233, 215, 166); SS = 8


def logo(w, h, rel_r, rel_trazo, min_trazo):
    W, H = w * SS, h * SS
    im = Image.new("RGB", (W, H), FONDO); d = ImageDraw.Draw(im)
    s = min(w, h); cx, cy = W / 2, H / 2
    r = rel_r * s * SS; t = max(rel_trazo * s, min_trazo) * SS
    # Anillo con un hueco arriba a la izquierda (de 226° a 270°, en grados de Pillow) y puntas redondas.
    ro = r + t / 2
    d.arc((cx - ro, cy - ro, cx + ro, cy + ro), 270, 586, fill=ORO, width=int(t))
    for a in (270, 226):
        x, y = cx + r * math.cos(math.radians(a)), cy + r * math.sin(math.radians(a))
        d.ellipse((x - t / 2, y - t / 2, x + t / 2, y + t / 2), fill=ORO)
    p = r * 0.19
    d.ellipse((cx - p, cy - p, cx + p, cy + p), fill=ORO)
    return im.resize((w, h), Image.LANCZOS)


def main(dest: Path):
    dest.mkdir(parents=True, exist_ok=True)
    logo(44, 44, 0.36, 0.085, 3.2).save(dest / "Square44x44Logo.png")
    logo(50, 50, 0.34, 0.08, 3.2).save(dest / "StoreLogo.png")
    logo(150, 150, 0.27, 0.028, 3).save(dest / "Square150x150Logo.png")
    logo(310, 150, 0.27, 0.028, 3).save(dest / "Wide310x150Logo.png")
    logo(256, 256, 0.30, 0.03, 3).save(dest / "icono-ventana.png")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
