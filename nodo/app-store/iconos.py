"""Dibuja los logotipos del paquete (PNG sin bibliotecas): una N blanca sobre fondo azul oscuro.
Uso: python3 iconos.py CARPETA"""
import struct
import sys
import zlib
from pathlib import Path

FONDO = (16, 32, 72)
TINTA = (255, 255, 255)


def png(ancho: int, alto: int, pixel) -> bytes:
    filas = b"".join(b"\x00" + bytes(c for x in range(ancho) for c in pixel(x, alto - 1 - y if False else y))
                     for y in range(alto))

    def trozo(tipo, datos):
        return struct.pack(">I", len(datos)) + tipo + datos + struct.pack(">I", zlib.crc32(tipo + datos) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + trozo(b"IHDR", struct.pack(">IIBBBBB", ancho, alto, 8, 2, 0, 0, 0))
            + trozo(b"IDAT", zlib.compress(filas, 9)) + trozo(b"IEND", b""))


def letra_n(ancho: int, alto: int, lado: int):
    """Píxel de una N centrada que ocupa `lado` x `lado`, con suavizado 4x4."""
    x0, y0 = (ancho - lado) / 2, (alto - lado) / 2
    grosor = lado * 0.17
    m = lado * 0.16                                   # margen interior

    def dentro(px, py):
        u, v = px - x0, py - y0
        if not (m <= u <= lado - m and m <= v <= lado - m):
            return False
        if u <= m + grosor or u >= lado - m - grosor:   # palos
            return True
        # diagonal de arriba-izquierda a abajo-derecha
        t = (u - m) / (lado - 2 * m)
        centro = m + t * (lado - 2 * m)
        return abs(v - centro) <= grosor * 0.75

    def pixel(x, y):
        n = sum(dentro(x + (i + 0.5) / 4, y + (j + 0.5) / 4) for i in range(4) for j in range(4)) / 16
        return tuple(round(f * (1 - n) + t * n) for f, t in zip(FONDO, TINTA))
    return pixel


def main(carpeta: Path):
    carpeta.mkdir(parents=True, exist_ok=True)
    for nombre, (a, h) in {"Square44x44Logo.png": (44, 44), "Square150x150Logo.png": (150, 150),
                           "StoreLogo.png": (50, 50), "Wide310x150Logo.png": (310, 150)}.items():
        lado = min(a, h) * (0.8 if a == h else 0.7)
        (carpeta / nombre).write_bytes(png(a, h, letra_n(a, h, lado)))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
