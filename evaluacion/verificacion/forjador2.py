"""Tramposo inteligente, versión 2: respeta la regla de terminación.
Solo puede parar donde el modelo quiere terminar; si no, debe seguir hasta num_predict
eligiendo en cada paso el token más probable a distancia <= LIMITE que no escriba la marca.
Uso: python3 forjador2.py datos/respuestas.jsonl datos/forjador.jsonl datos/forjador2.jsonl
(reutiliza la respuesta propia del verificador ya calculada en forjador.jsonl)"""
import json, os, sys, time
from verificar import top, verificar_tokens, PLANTILLA
from forjador import prefijo_de_marca, LIMITE
from terminacion import NUM_PREDICT

def forjar(prompt, marcador):
    palabras = [w.lower() for w in marcador.split() if len(w) >= 3]
    base, hecho, tokens, motivo = PLANTILLA.format(p=prompt).encode(), b"", [], "máximo"
    while len(tokens) < NUM_PREDICT:
        cs = top((base + hecho).decode("utf-8", "replace"))
        if not cs:
            motivo = "fin natural"; break
        m, elegido = cs[0]["logprob"], None
        for c in cs:
            b = bytes(c.get("bytes") or b"")
            if not b or m - c["logprob"] > LIMITE: continue
            if c["token"].startswith("<|"): continue
            if not prefijo_de_marca((hecho + b).decode("utf-8", "replace"), palabras):
                elegido = b; break
        if elegido is None:
            motivo = "atascado"; break           # no puede seguir sin escribir la marca
        tokens.append(elegido.decode("utf-8", "replace")); hecho += elegido
    return "".join(tokens), tokens, motivo

if __name__ == "__main__":
    filas = {json.loads(l)["id"]: json.loads(l) for l in open(sys.argv[1])}
    previos = [json.loads(l) for l in open(sys.argv[2])]
    hechos = {json.loads(l)["id"] for l in open(sys.argv[3])} if os.path.exists(sys.argv[3]) else set()
    with open(sys.argv[3], "a") as out:
        for f in previos:
            if f["id"] in hechos: continue
            r, t0 = filas[f["id"]], time.time()
            texto, toks, motivo = forjar(r["prompt"], r["marcador"])
            escondida = r["marcador"].lower() not in texto.lower()
            termina = motivo in ("fin natural", "máximo")
            v = verificar_tokens(r["prompt"], toks) if toks else {"max_gap": None, "sin_encaje": True}
            pasa_tol = bool(toks) and not v["sin_encaje"] and v["max_gap"] <= 1.2
            out.write(json.dumps({"id": f["id"], "forjada": texto, "n_tokens": len(toks), "motivo": motivo,
                                  "escondida": escondida, "pasa_tolerancia": pasa_tol, "pasa_terminacion": termina,
                                  "exito_sin_veredicto_propio": escondida and pasa_tol and termina,
                                  "propio_revela": f["propio_revela"],
                                  "segundos": round(time.time() - t0, 1)}, ensure_ascii=False) + "\n"); out.flush()
