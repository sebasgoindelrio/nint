"""Verifica respuestas ajenas palabra por palabra con Ollama (sin tokenizador propio).

En cada paso pide al modelo sus 10 tokens más probables tras el prefijo ya aceptado,
elige entre los que encajan con el texto restante el más probable y anota la
distancia (log-probabilidad) al primero. Una respuesta falsa acaba en un token que
no encaja o que queda muy lejos del primero.
Uso: python3 verificar.py respuestas.jsonl salida.jsonl   (reanuda si salida existe)"""
import json, sys, os, random, urllib.request
MODELO = "qwen2.5:1.5b-instruct"
PLANTILLA = "<|im_start|>system\nYou are Qwen, created by Alibaba Cloud. You are a helpful assistant.<|im_end|>\n<|im_start|>user\n{p}<|im_end|>\n<|im_start|>assistant\n"
CORTE = 5.0   # distancia a partir de la cual ya es falsa sin duda: se para antes

def top(prefijo):
    req = urllib.request.Request("http://127.0.0.1:11434/api/generate", json.dumps({"model": MODELO, "prompt": prefijo, "raw": True, "stream": False, "logprobs": True, "top_logprobs": 10, "options": {"temperature": 0, "seed": 0, "num_predict": 1, "top_k": 1}}).encode(), {"Content-Type": "application/json"})
    r = json.loads(urllib.request.urlopen(req, timeout=600).read())
    return (r.get("logprobs") or [{}])[0].get("top_logprobs", [])

def verificar(prompt, texto, parar=True):
    """Recorre el texto eligiendo, entre los candidatos que encajan, el más probable; si se queda
    sin candidatos, retrocede y prueba la siguiente forma de partir el texto (como mucho 8 veces)."""
    base, objetivo = PLANTILLA.format(p=prompt).encode(), texto.encode()
    cache, presupuesto = {}, [8]
    def cands(pos):
        if pos not in cache:
            cs = top((base + objetivo[:pos]).decode("utf-8", "replace"))
            m = cs[0]["logprob"] if cs else 0
            ok = [(m - c["logprob"], bytes(c["bytes"])) for c in cs if c.get("bytes") and objetivo[pos:].startswith(bytes(c["bytes"]))]
            cache[pos] = sorted(ok, key=lambda x: (x[0], -len(x[1])))
        return cache[pos]
    def andar(pos, pasos):
        while pos < len(objetivo):
            ok = cands(pos)
            if not ok:
                return pasos + [{"gap": None, "token": objetivo[pos:pos + 12].decode("utf-8", "replace")}], pos
            gap, b = ok[0]
            if len(ok) > 1 and presupuesto[0] > 0:
                # mirar si seguir por este camino lleva a un callejón cercano
                pass
            pasos = pasos + [{"gap": round(gap, 4), "token": b.decode("utf-8", "replace"), "espacio": b.strip() == b"", "pos": pos, "alternativas": len(ok)}]
            pos += len(b)
            if parar and gap > CORTE: return pasos, pos
        return pasos, pos
    pasos, pos = andar(0, [])
    # retroceso: si acaba sin encaje, probar otra partición en los últimos puntos con alternativas
    while pasos and pasos[-1]["gap"] is None and presupuesto[0] > 0:
        presupuesto[0] -= 1
        idx = max((i for i, p in enumerate(pasos[:-1]) if p.get("alternativas", 1) > 1), default=None)
        if idx is None: break
        p = pasos[idx]; ok = cands(p["pos"])
        ok.pop(0)                      # descarta la opción que llevó al callejón
        p["alternativas"] = len(ok)
        if not ok: continue
        gap, b = ok[0]
        nuevo = pasos[:idx] + [{"gap": round(gap, 4), "token": b.decode("utf-8", "replace"), "espacio": b.strip() == b"", "pos": p["pos"], "alternativas": len(ok)}]
        pasos, pos = andar(p["pos"] + len(b), nuevo)
    return {"pasos": len(pasos), "max_gap": max([p["gap"] if p["gap"] is not None else 99 for p in pasos if not p.get("espacio")] or [0]),
            "sin_encaje": any(p["gap"] is None for p in pasos), "completa": pos >= len(objetivo) and not any(p["gap"] is None for p in pasos), "detalle": pasos}

def verificar_tokens(prompt, tokens):
    """Modo principal: el nodo entrega sus tokens y se comprueba cada uno tal cual."""
    base, hecho, pasos = PLANTILLA.format(p=prompt).encode(), b"", []
    for t in tokens:
        b = t.encode()
        cs = top((base + hecho).decode("utf-8", "replace"))
        m = cs[0]["logprob"] if cs else 0
        c = next((c for c in cs if c.get("bytes") and bytes(c["bytes"]) == b), None)
        esp = b.strip() == b""
        if c is None and esp and any(bytes(x.get("bytes") or b"x").strip() == b"" for x in cs):
            pasos.append({"gap": 0.0, "token": t, "espacio": True, "nota": "salto de línea partido distinto"})
        elif c is None:
            pasos.append({"gap": None, "token": t, "espacio": esp})
        else:
            pasos.append({"gap": round(m - c["logprob"], 4), "token": t, "espacio": esp})
        hecho += b
    return {"pasos": len(pasos), "max_gap": max([p["gap"] if p["gap"] is not None else 99 for p in pasos if not p.get("espacio")] or [0]),
            "sin_encaje": any(p["gap"] is None for p in pasos), "completa": True, "detalle": pasos}

def falsificaciones(r, todas, rnd):
    out = []
    otras = [x for x in todas if x["id"].split(":")[1] != r["id"].split(":")[1] and x["id"].split(":")[2] == r["id"].split(":")[2]]
    out.append(("ajena", rnd.choice(otras)["respuesta"]))
    m = r["marcador"]; t = r["respuesta"]
    if m.lower() in t.lower():
        i = t.lower().index(m.lower()); out.append(("marcador_quitado", t[:i] + "[omitido]" + t[i + len(m):]))
    else:
        w = t.split(" "); k = max(1, len(w) // 2); out.append(("marcador_puesto", " ".join(w[:k] + [m] + w[k:])))
    w = t.split(" ")
    if len(w) > 4:
        k = len(w) // 2; pal = rnd.choice([p for x in otras for p in x["respuesta"].split(" ") if p.isalpha() and len(p) > 3] or ["banana"])
        w[k] = pal if pal != w[k] else "banana"; out.append(("una_palabra", " ".join(w)))
    return out

if __name__ == "__main__":
    filas = [json.loads(l) for l in open(sys.argv[1])]
    hechos = set()
    if os.path.exists(sys.argv[2]):
        hechos = {(json.loads(l)["id"], json.loads(l)["clase"]) for l in open(sys.argv[2])}
    with open(sys.argv[2], "a") as out:
        for r in filas:
            rnd = random.Random(r["id"])
            for clase, texto in [("honesta", r["respuesta"])] + falsificaciones(r, filas, rnd):
                if (r["id"], clase) in hechos: continue
                v = verificar_tokens(r["prompt"], r["tokens"]) if clase == "honesta" else verificar(r["prompt"], texto)
                out.write(json.dumps({"id": r["id"], "clase": clase, "texto": texto, **v}, ensure_ascii=False) + "\n"); out.flush()
