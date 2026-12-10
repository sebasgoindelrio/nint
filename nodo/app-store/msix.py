"""Empaqueta una carpeta como .msix sin herramientas de Windows (sin firmar: la tienda firma al publicar).

Formato (OPC + mapa de bloques de AppX):
  - zip con cada fichero comprimido en bloques de 64 KiB que se pueden comprobar por separado
    (deflate con vaciado completo al final de cada bloque);
  - AppxBlockMap.xml: sha256 de cada bloque sin comprimir, tamaño comprimido del bloque y tamaño de la
    cabecera local de cada fichero;
  - [Content_Types].xml al final.
Salida determinista: orden fijo de ficheros y fecha fija.
Estructura zip igual que la del SDK oficial de MSIX (microsoft/msix-packaging, ZipObjectWriter): cabecera
local con bit 3 y tamaños a cero + descriptor de datos ZIP64 tras cada fichero, versión 45, y registros
ZIP64 de fin de directorio. El deflate de cada fichero vacía por completo tras cada bloque de 64 KiB y
termina con un Z_FINISH vacío que no cuenta en el tamaño de ningún bloque del mapa (el APPX_E_INVALID_BLOCKMAP
de la tienda con la versión anterior de este script).
Uso: python3 msix.py CARPETA SALIDA.msix
"""
import base64
import hashlib
import struct
import sys
import zlib
from pathlib import Path
from urllib.parse import quote
from xml.sax.saxutils import escape

BLOQUE = 64 * 1024
FECHA = (0 << 11) | (0 << 5) | 0, ((2026 - 1980) << 9) | (1 << 5) | 1     # 2026-01-01 00:00
SIN_COMPRIMIR = {".png", ".zip", ".gz", ".jpg", ".jpeg", ".msix", ".7z"}
TIPOS = {"xml": "application/xml", "png": "image/png", "exe": "application/x-msdownload",
         "dll": "application/x-msdownload", "pyd": "application/x-msdownload"}


def nombre_zip(rel: str) -> str:
    # Nombre de parte OPC: segmentos con caracteres no permitidos codificados en %XX.
    return "/".join(quote(s, safe="!$&'()*+,;=@-._~") for s in rel.split("/"))


def comprimir(datos: bytes, comprime: bool):
    """Devuelve (bytes guardados, [(sha256 b64, tamaño comprimido o None)])."""
    bloques = [datos[i:i + BLOQUE] for i in range(0, len(datos), BLOQUE)]
    if not comprime:
        return datos, [(base64.b64encode(hashlib.sha256(b).digest()).decode(), None) for b in bloques]
    c = zlib.compressobj(9, zlib.DEFLATED, -15, 9)
    salida, info = [], []
    for b in bloques:
        z = c.compress(b) + c.flush(zlib.Z_FULL_FLUSH)
        salida.append(z)
        info.append((base64.b64encode(hashlib.sha256(b).digest()).decode(), len(z)))
    salida.append(c.flush(zlib.Z_FINISH))    # cierre del flujo: fuera de los bloques
    return b"".join(salida), info


def empaquetar(carpeta: Path, destino: Path):
    carpeta = carpeta.resolve()
    rels = sorted(p.relative_to(carpeta).as_posix() for p in carpeta.rglob("*") if p.is_file())
    if "AppxManifest.xml" not in rels:
        sys.exit("falta AppxManifest.xml")
    for prohibido in ("AppxBlockMap.xml", "[Content_Types].xml", "AppxSignature.p7x"):
        if prohibido in rels:
            sys.exit(f"{prohibido} lo genera este script")
    # El manifiesto va al final de la carga, como hace MakeAppx.
    rels = [r for r in rels if r != "AppxManifest.xml"] + ["AppxManifest.xml"]
    central, mapa, defaults, overrides = [], [], {}, []
    with destino.open("wb") as out:
        def escribir(nombre: str, datos: bytes, comprime: bool, en_mapa: bool):
            guardado, bloques = comprimir(datos, comprime)
            metodo = 8 if comprime else 0
            n = nombre.encode("utf-8")
            crc = zlib.crc32(datos) & 0xFFFFFFFF
            ofs = out.tell()
            if ofs > 0xFFFFFFFF or len(guardado) > 0xFFFFFFFF:
                sys.exit("paquete demasiado grande para este empaquetador (haría falta ZIP64)")
            flags = 0x0008 | (0x0800 if any(ch > 127 for ch in n) else 0)
            lfh = struct.pack("<IHHHHHIIIHH", 0x04034B50, 45, flags, metodo, FECHA[0], FECHA[1], 0,
                              0, 0, len(n), 0) + n
            out.write(lfh); out.write(guardado)
            out.write(struct.pack("<IIQQ", 0x08074B50, crc, len(guardado), len(datos)))
            central.append(struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, 45, 45, flags, metodo, FECHA[0], FECHA[1],
                                       crc, len(guardado), len(datos), len(n), 0, 0, 0, 0, 0, ofs) + n)
            if en_mapa:
                mapa.append((nombre, len(datos), len(lfh), bloques))

        for rel in rels:
            p = carpeta / rel
            zn = nombre_zip(rel)
            escribir(zn, p.read_bytes(), p.suffix.lower() not in SIN_COMPRIMIR, True)
            ext = p.suffix[1:].lower()
            if rel == "AppxManifest.xml":
                overrides.append(("/AppxManifest.xml", "application/vnd.ms-appx.manifest+xml"))
            elif ext:
                defaults.setdefault(ext, TIPOS.get(ext, "application/octet-stream"))
            else:
                overrides.append(("/" + zn, "application/octet-stream"))

        bm = ['<?xml version="1.0" encoding="UTF-8" standalone="no"?>',
              '<BlockMap xmlns="http://schemas.microsoft.com/appx/2010/blockmap" '
              'HashMethod="http://www.w3.org/2001/04/xmlenc#sha256">']
        for nombre_z, tam, lfh, bloques in mapa:
            from urllib.parse import unquote
            nombre_bm = escape(unquote(nombre_z).replace("/", "\\"), {'"': "&quot;"})
            if tam == 0:
                bm.append(f'<File Name="{nombre_bm}" Size="0" LfhSize="{lfh}"/>')
                continue
            bm.append(f'<File Name="{nombre_bm}" Size="{tam}" LfhSize="{lfh}">')
            for h, s in bloques:
                bm.append(f'<Block Hash="{h}"/>' if s is None else f'<Block Hash="{h}" Size="{s}"/>')
            bm.append("</File>")
        bm.append("</BlockMap>")
        escribir("AppxBlockMap.xml", "".join(bm).encode("utf-8"), True, False)
        overrides.append(("/AppxBlockMap.xml", "application/vnd.ms-appx.blockmap+xml"))

        ct = ['<?xml version="1.0" encoding="UTF-8"?>',
              '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">']
        ct += [f'<Default Extension="{escape(e)}" ContentType="{t}"/>' for e, t in sorted(defaults.items())]
        ct += [f'<Override PartName="{escape(p)}" ContentType="{t}"/>' for p, t in overrides]
        ct.append("</Types>")
        escribir("[Content_Types].xml", "".join(ct).encode("utf-8"), True, False)

        inicio = out.tell()
        for c in central:
            out.write(c)
        tam_cd = out.tell() - inicio
        z64 = out.tell()
        out.write(struct.pack("<IQHHIIQQQQ", 0x06064B50, 44, 45, 45, 0, 0, len(central), len(central), tam_cd, inicio))
        out.write(struct.pack("<IIQI", 0x07064B50, 0, z64, 1))
        out.write(struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0))
    print(f"{destino}: {len(rels)} ficheros, {destino.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    empaquetar(Path(sys.argv[1]), Path(sys.argv[2]))
