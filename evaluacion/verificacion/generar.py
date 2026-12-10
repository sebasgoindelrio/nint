"""Genera respuestas con Ollama guardando la lista de tokens (para verificar en otra máquina).
Uso: python3 generar.py preguntas.json salida.jsonl   (reanuda si salida existe)"""
import json, sys, urllib.request, time, platform, os
MODELO, OPC = "qwen2.5:1.5b-instruct", {"temperature": 0, "seed": 0, "num_predict": 48, "top_k": 1}
preguntas = json.load(open(sys.argv[1])); hechos = set()
if os.path.exists(sys.argv[2]):
    hechos = {json.loads(l)["id"] for l in open(sys.argv[2])}
with open(sys.argv[2], "a") as out:
    for p in preguntas:
        if p["id"] in hechos: continue
        t = time.time()
        req = urllib.request.Request("http://127.0.0.1:11434/api/generate", json.dumps({"model": MODELO, "prompt": p["prompt"], "stream": False, "logprobs": True, "options": OPC}).encode(), {"Content-Type": "application/json"})
        r = json.loads(urllib.request.urlopen(req, timeout=900).read())
        out.write(json.dumps(dict(p, respuesta=r["response"], tokens=[x["token"] for x in r["logprobs"]], maquina=platform.machine(), segundos=round(time.time() - t, 2)), ensure_ascii=False) + "\n"); out.flush()
