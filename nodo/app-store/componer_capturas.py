"""Compone las capturas de la ficha de la Store: fondo de la marca, titular y la ventana real de la app."""
import sys
from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONDO = (5, 5, 7); ORO = (233, 215, 166); BLANCO = (242, 240, 234); GRIS = (156, 151, 140); BORDE = (38, 38, 46)
SERIF = "/usr/share/fonts/truetype/noto/NotoSerif-Regular.ttf"
SANS = "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"
SANSB = "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf"


def tarjetas(im):
    """Rectángulos de las tarjetas (borde #26262e en x=22)."""
    px = im.load(); filas = [y for y in range(im.height) if px[22, y][:3] == BORDE]
    grupos, ini, prev = [], None, None
    for y in filas:
        if ini is None:
            ini = y
        elif y != prev + 1:
            grupos.append((ini, prev)); ini = y
        prev = y
    if ini is not None:
        grupos.append((ini, prev))
    return grupos


def recortar(im):
    """Quita el hueco vacío entre los botones y el pie."""
    px = im.load(); w, h = im.size
    vacia = lambda y: all(px[x, y][:3] == FONDO for x in range(0, w, 3))   # noqa: E731
    pie = max(y for y in range(h) if not vacia(y))                       # última fila con algo (el pie)
    ini_pie = pie
    while ini_pie > 0 and not vacia(ini_pie):
        ini_pie -= 1
    fin_cont = ini_pie
    while fin_cont > 0 and vacia(fin_cont):
        fin_cont -= 1
    hueco = ini_pie - fin_cont
    if hueco <= 40:
        return im, 0
    nuevo = Image.new("RGB", (w, h - hueco + 30), FONDO)
    nuevo.paste(im.crop((0, 0, w, fin_cont + 15)), (0, 0))
    nuevo.paste(im.crop((0, ini_pie - 15, w, h)), (0, fin_cont + 15))
    return nuevo, 0


def componer(ventana_png, titular, sub, salida, resaltar=None):
    W, H = 1920, 1080
    lienzo = Image.new("RGB", (W, H), FONDO)
    brillo = Image.new("RGB", (W, H), FONDO); d = ImageDraw.Draw(brillo)
    d.ellipse((W / 2 - 700, 260, W / 2 + 700, 1300), fill=(40, 34, 22))
    lienzo = Image.blend(lienzo, brillo.filter(ImageFilter.GaussianBlur(220)), 1.0)
    d = ImageDraw.Draw(lienzo)
    ft = ImageFont.truetype(SERIF, 58); fs = ImageFont.truetype(SANS, 26)
    d.text((W / 2, 92), titular, font=ft, fill=BLANCO, anchor="mm")
    d.text((W / 2, 158), sub, font=fs, fill=GRIS, anchor="mm")
    ven = Image.open(ventana_png).convert("RGB")
    cards = tarjetas(ven)
    ven, _ = recortar(ven)
    # Barra de título sencilla (como una ventana de Windows en modo oscuro).
    barra = 34
    marco = Image.new("RGB", (ven.width, ven.height + barra), (24, 24, 28))
    marco.paste(ven, (0, barra))
    dm = ImageDraw.Draw(marco)
    dm.text((14, barra / 2), "NINT", font=ImageFont.truetype(SANS, 13), fill=BLANCO, anchor="lm")
    cx = ven.width - 128
    dm.line((cx - 6, barra / 2, cx + 6, barra / 2), fill=GRIS, width=1)
    cx += 46; dm.rectangle((cx - 5, barra / 2 - 5, cx + 5, barra / 2 + 5), outline=GRIS)
    cx += 46; dm.line((cx - 5, barra / 2 - 5, cx + 5, barra / 2 + 5), fill=GRIS); dm.line((cx - 5, barra / 2 + 5, cx + 5, barra / 2 - 5), fill=GRIS)
    if resaltar is not None:
        # resaltar = índice de tarjeta grande (0 = hallazgo, 1 = invitación) entre las que no son los 4 números
        grandes = [g for g in cards if g[1] - g[0] > 40]
        a, b = grandes[resaltar]
        partes = [g for g in cards]
        dm.rounded_rectangle((18, a + barra - 4, ven.width - 18, b + barra + 4), radius=6, outline=ORO, width=3)
    alto_max = H - 205 - 25
    esc = alto_max / marco.height
    marco = marco.resize((int(marco.width * esc), int(marco.height * esc)), Image.LANCZOS)
    x, y = (W - marco.width) // 2, 205
    sombra = Image.new("L", (W, H), 0); ImageDraw.Draw(sombra).rectangle((x, y + 12, x + marco.width, y + marco.height + 12), fill=170)
    lienzo.paste(Image.new("RGB", (W, H), (0, 0, 0)), (0, 0), sombra.filter(ImageFilter.GaussianBlur(28)))
    lienzo.paste(marco, (x, y))
    ImageDraw.Draw(lienzo).rectangle((x - 1, y - 1, x + marco.width, y + marco.height), outline=(60, 58, 54))
    lienzo.save(salida)


if __name__ == "__main__":
    componer(*sys.argv[1:5], resaltar=int(sys.argv[5]) if len(sys.argv) > 5 else None)
