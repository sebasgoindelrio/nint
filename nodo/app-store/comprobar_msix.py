"""Comprueba un .msix por su cuenta: zip legible, mapa de bloques coherente con cada fichero (tamaños,
cabeceras locales, sha256 de cada bloque) y cada bloque comprimido descomprimible por separado.
Uso: python3 comprobar_msix.py PAQUETE.msix"""
import base64
import hashlib
import struct
import sys
import xml.etree.ElementTree as ET
import zipfile
import zlib
from urllib.parse import quote

NS = "{http://schemas.microsoft.com/appx/2010/blockmap}"


def main(ruta):
    z = zipfile.ZipFile(ruta)
    assert z.testzip() is None, "crc incorrecto"
    nombres = z.namelist()
    assert nombres[-2:] == ["AppxBlockMap.xml", "[Content_Types].xml"], nombres[-2:]
    bm = ET.fromstring(z.read("AppxBlockMap.xml"))
    ct = ET.fromstring(z.read("[Content_Types].xml"))
    defaults = {e.get("Extension").lower() for e in ct if e.tag.endswith("Default")}
    overrides = {e.get("PartName") for e in ct if e.tag.endswith("Override")}
    raw = open(ruta, "rb").read()
    vistos = set()
    for f in bm.findall(NS + "File"):
        nombre = f.get("Name").replace("\\", "/")
        zn = "/".join(quote(s, safe="!$&'()*+,;=@-._~") for s in nombre.split("/"))
        info = z.getinfo(zn); vistos.add(zn)
        datos = z.read(zn)
        assert int(f.get("Size")) == len(datos) == info.file_size, nombre
        n_nombre, n_extra = struct.unpack("<HH", raw[info.header_offset + 26:info.header_offset + 30])
        assert int(f.get("LfhSize")) == 30 + n_nombre + n_extra, nombre
        bloques = f.findall(NS + "Block")
        assert len(bloques) == (len(datos) + 65535) // 65536, nombre
        inicio = info.header_offset + 30 + n_nombre + n_extra
        guardado = raw[inicio:inicio + info.compress_size]
        pos = 0
        for i, b in enumerate(bloques):
            trozo = datos[i * 65536:(i + 1) * 65536]
            assert base64.b64decode(b.get("Hash")) == hashlib.sha256(trozo).digest(), (nombre, i)
            if info.compress_type == zipfile.ZIP_DEFLATED:
                s = int(b.get("Size")); seg = guardado[pos:pos + s]; pos += s
                d = zlib.decompressobj(-15)
                assert d.decompress(seg) == trozo, ("bloque no independiente", nombre, i)
            else:
                assert b.get("Size") is None, nombre
        if info.compress_type == zipfile.ZIP_DEFLATED:   # tras los bloques solo queda el cierre del flujo
            cola = guardado[pos:]
            assert len(cola) <= 8 and zlib.decompressobj(-15).decompress(cola) == b"", ("suma de bloques", nombre)
        flags, = struct.unpack("<H", raw[info.header_offset + 6:info.header_offset + 8])
        assert flags & 8, ("sin descriptor de datos, como el SDK", nombre)
        ext = nombre.rsplit("/", 1)[-1]
        ext = ext.rsplit(".", 1)[1].lower() if "." in ext else ""
        assert ext in defaults or "/" + zn in overrides, ("sin tipo", nombre)
    faltan = set(nombres) - vistos - {"AppxBlockMap.xml", "[Content_Types].xml"}
    assert not faltan, faltan
    assert "AppxManifest.xml" in vistos
    ET.fromstring(z.read("AppxManifest.xml"))
    fin = raw[-22:]
    assert fin[:4] == b"PK\x05\x06" and raw[-42:-38] == b"PK\x06\x07", "faltan los registros ZIP64 de fin"
    print(f"OK: {len(vistos)} ficheros en el mapa de bloques, todos los bloques comprobados")


if __name__ == "__main__":
    main(sys.argv[1])
