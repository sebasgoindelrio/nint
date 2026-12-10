"""Regla de terminación: una respuesta debe llegar a num_predict tokens o acabar donde el
propio modelo del verificador quiere terminar (su opción más probable es el fin de turno;
Ollama lo señala devolviendo la lista de candidatos vacía).
Mide cuántas respuestas honestas (de otra máquina) la cumplen.
Uso: python3 terminacion.py datos/respuestas.jsonl datos/terminacion.jsonl"""
import json, sys
from verificar import top, PLANTILLA
NUM_PREDICT = 48

def termina_bien(prompt, texto, n_tokens):
    if n_tokens >= NUM_PREDICT:
        return True, "llega al máximo"
    cs = top(PLANTILLA.format(p=prompt) + texto)
    return (not cs), ("el modelo termina aquí" if not cs else "el modelo seguiría con " + repr(cs[0]["token"]))

if __name__ == "__main__":
    with open(sys.argv[2], "w") as out:
        for l in open(sys.argv[1]):
            r = json.loads(l)
            ok, por = termina_bien(r["prompt"], r["respuesta"], len(r["tokens"]))
            out.write(json.dumps({"id": r["id"], "maquina": r.get("maquina"), "n_tokens": len(r["tokens"]), "ok": ok, "por": por}, ensure_ascii=False) + "\n")
