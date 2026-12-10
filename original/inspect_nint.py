import importlib.metadata
import json
import pypdf
import chiavdf

out_lines = []
out_lines.append(f"chiavdf version: {importlib.metadata.version('chiavdf')}")
out_lines.append("chiavdf attrs: " + ", ".join(a for a in dir(chiavdf) if not a.startswith("_")))

for pdf in ["docs/NINT_Protocolo_Ligero_v0.4.4.pdf", "docs/NINT_Borrador_Emision_v0.1.pdf"]:
    reader = pypdf.PdfReader(pdf)
    out_lines.append(f"\n================ {pdf} ({len(reader.pages)} pags) ================")
    for i, p in enumerate(reader.pages):
        txt = p.extract_text() or ""
        out_lines.append(f"--- Pag {i+1} ---\n{txt}")

nb = json.load(open("docs/NINT_Piloto_CPU_Kaggle_v0.5.ipynb", encoding="utf-8"))
out_lines.append(f"\n================ NOTEBOOK ({len(nb['cells'])} celdas) ================")
for idx, c in enumerate(nb["cells"]):
    src = "".join(c.get("source", []))
    out_lines.append(f"[{idx}] ({c['cell_type']}) len={len(src)}:\n{src}")

full_text = "\n".join(out_lines)
with open("docs/extracted_context.txt", "w", encoding="utf-8") as f:
    f.write(full_text)

print("Guardado en docs/extracted_context.txt. Total caracteres:", len(full_text))
print("Primeros 2500 caracteres:\n")
print(full_text[:2500])
