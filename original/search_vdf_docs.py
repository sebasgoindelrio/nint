import re

with open("docs/extracted_context.txt", encoding="utf-8") as f:
    text = f.read()

keywords = ["vdf", "faro", "wesolowski", "chiavdf", "1000", "beacon", "discriminant", "nodo", "nint_vdf"]
for kw in keywords:
    matches = [m.start() for m in re.finditer(re.escape(kw), text, re.IGNORECASE)]
    print(f"Keyword '{kw}': {len(matches)} coincidencias")
    for pos in matches[:3]:
        snippet = text[max(0, pos - 180):min(len(text), pos + 260)].replace("\n", " ")
        print(f"   -> ...{snippet}...")
