# === CELDA 1: PARAMETROS (editar aqui; cada clave se puede forzar con la variable NINT_<CLAVE>) ===
NB_OUTNAME = "nint_v072_gpu"
CONFIG = {
    "MODEL_ID": "EleutherAI/pythia-2.8b",    # modelo declarado (mismos pesos que v0.5, se comprueba la huella)
    "MODEL_DIR": "",
    "MODEL_REVISION": "main",
    "EXPECT_MODEL_SHA256": "56bbcab5897fab309371c0e160b3ca013de223733d175d9343ab4a0004da0144",
    "EXPECT_FORMAT_SHA16": "59e72814632a065c",   # huella de formato medida en las CPU de Kaggle (v0.7.1)
    "ANCHOR_MODEL_ID": "EleutherAI/pythia-70m",   # ancla: digest calculado en la CPU del box (celda 2); se compara con CPU y GPU de esta sesion
    "ANCHOR_MODEL_DIR": "",
    "MAKE_ANCHOR": False,
    "DEVICE": "auto",                         # auto | cuda | cpu (cpu = solo prueba local de la ruta de reserva)
    "REQUIRE_CUDA": True,                     # en Kaggle: si no hay GPU, falla (poner 0 solo en la prueba local)
    "ANCHOR_REPEATS": 5,                      # repeticiones del digest del ancla en el dispositivo (la GEMM entera de una CPU de prueba dio fallos esporadicos)
    "KERNEL_QUICK": False,                    # True: pruebas de nucleos reducidas (solo prueba local)
    "BACKEND_GPU": "auto",                    # auto | i32 | f32x (ambos exactos; auto = el mas rapido medido entre los que pasan la prueba)
    "REF_MODE": "auto",                       # auto = salidas de v0.7.1 si estan adjuntas y completas, si no regenerar en CPU | cpu | ext
    "REF_DIR": "",                            # carpeta extra donde buscar claims_gen.json de v0.7.1
    "CPU_TIME_ITEMS": "mem-0000,mem-0001,long-0000",   # items que se verifican tambien en la CPU de esta sesion (tiempo y hash CPU vs GPU)
    "N_MEM": 150, "N_LONG": 40,
    "MEM_P": 32, "MEM_G": 32, "LONG_P": 128, "LONG_G": 128,
    "SEED": 1234,
    "NUM_THREADS": 4,
    "PROFILE": "auto",
    "REPLACE_FRACS": "0.10,0.25",
    "SAMPLE_TEMPS": "0.7,1.0",
    "TF_CHUNK": 16,
    "GEN_BATCH_MEM": 16, "GEN_BATCH_LONG": 4,          # items por lote de generacion en GPU (3 filas por item)
    "CPU_GEN_BATCH_MEM": 16, "CPU_GEN_BATCH_LONG": 8,  # items por lote de la regeneracion en CPU (1 fila por item)
    "REGEN_CHECK_ITEMS": "mem-0001,long-0001",   # regeneracion en GPU sin lote (B=1): igual a la CPU
    "XCHECK_ITEMS": "mem-0003,long-0002",        # otro backend de GEMM y otra atencion entera en GPU: mismo hash de logits
    "XCHECK_TOKENS": 6,
    "CPU_REF_S_MEM": 12.6, "CPU_REF_S_LONG": 38.8,   # s por item verificado en la CPU de Kaggle (v0.7.1, 9 a 10 conjuntos por item; referencia fija)
    "GUARD_HOURS": 11.0,
    "RUN_MAX_HOURS": 9.0,
    "CKPT_EVERY": 1,                          # checkpoint atomico tras cada item o lote
    "OUT_DIR": "",
    "CONTINUE_ON_MISMATCH": False,            # True: si el ancla GPU difiere de la CPU, sigue (diagnostico); False: aborta
    "ALLOW_MODEL_MISMATCH": False,            # SOLO prueba local con otro modelo: los numeros no valen para el protocolo
    "ALLOW_MIX_VERSIONS": False,
    "TEST_INTERRUPT_AFTER": 0,
}


import os, sys, time, json, hashlib, platform, atexit, signal, traceback, shutil, glob, gc, warnings, datetime, math, zlib, base64

T0 = time.monotonic()
os.environ.setdefault("CUBLAS_WORKSPACE_CONFIG", ":4096:8")
VERSION = "0.7.2"

def _cast_env(key, default):
    v = os.environ.get("NINT_" + key)
    if v is None:
        return default
    if isinstance(default, bool):
        return v.strip().lower() in ("1", "true", "yes", "y")
    if isinstance(default, int):
        return int(v)
    if isinstance(default, float):
        return float(v)
    return v

for _k in list(CONFIG):
    CONFIG[_k] = _cast_env(_k, CONFIG[_k])

def _flist(s, f=float):
    return [f(x) for x in str(s).split(",") if x.strip()]

for _e in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[_e] = str(CONFIG["NUM_THREADS"])
os.environ.setdefault("PYTHONHASHSEED", "0")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
warnings.filterwarnings("ignore")

IN_KAGGLE = os.path.isdir("/kaggle/working")
PROFILE = CONFIG["PROFILE"] if CONFIG["PROFILE"] != "auto" else ("kaggle" if IN_KAGGLE else "local")
OUTNAME = NB_OUTNAME + ("_" + CONFIG["MODE"] if "MODE" in CONFIG else "") + ("_" + CONFIG["SHARD"] if CONFIG.get("SHARD", "all") != "all" else "")
OUT = CONFIG["OUT_DIR"] or (("/kaggle/working/" + OUTNAME) if IN_KAGGLE else os.path.abspath("./" + OUTNAME))
OUTNAME = os.path.basename(OUT.rstrip("/"))

class StageAbort(Exception):
    pass

class Interrupted(BaseException):
    pass

class TimeGuardStop(Exception):
    pass

def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def elapsed_h():
    return (time.monotonic() - T0) / 3600.0

def atomic_write(path, data):
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    mode = "wb" if isinstance(data, bytes) else "w"
    with open(tmp, mode, **({} if mode == "wb" else {"encoding": "utf-8"})) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)

def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()

def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(16 * 1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()

def jdump(o, indent=None):
    return json.dumps(o, ensure_ascii=True, sort_keys=True, indent=indent, separators=(",", ":") if indent is None else None)

# ------------------------------------------------------------------ estado y persistencia
class State:
    def __init__(self):
        self.dir = OUT
        if os.path.isfile(os.path.join(OUT, "manifest.json")):
            moved = OUT.rstrip("/") + "_prev_" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S")
            os.rename(OUT, moved)
        os.makedirs(self.dir, exist_ok=True)
        self.manifest = {"version": VERSION, "run_id": now_iso() + "-" + sha256_bytes(os.urandom(8))[:8], "stage": "START",
                         "status": "RUNNING", "last_item": None, "versions": {}, "config": dict(CONFIG), "fingerprint": None,
                         "model_sha256": None, "cumulative_compute_s": 0.0, "sessions": [], "created": now_iso(),
                         "updated": now_iso(), "resumed_from": None, "tasks_total": 0}
        self.checks = []
        self.results = {}   # "set|item" -> metricas por posicion
        self.gen = {}       # claims generados (trampas c y e): "set|item" -> ids
        self.analysis = None
        self.logf = open(os.path.join(self.dir, "log.txt"), "a", encoding="utf-8")
        self.last_flush = time.monotonic()
        self.printed_report = False
        self.finalized = False

    def log(self, msg):
        line = "[%s +%.2fh] %s" % (now_iso(), elapsed_h(), msg)
        print(line, flush=True)
        try:
            self.logf.write(line + "\n")
            self.logf.flush()
        except Exception:
            pass

    def check(self, cid, stage, status, detail=""):
        rec = {"id": cid, "stage": stage, "status": status, "detail": str(detail)[:300], "t": now_iso()}
        self.checks = [c for c in self.checks if c["id"] != cid] + [rec]
        self.log("CHECK %s %s %s %s" % (cid, status, "" if not detail else "-", str(detail)[:200]))
        if status == "FAIL":
            self.flush("check_fail_" + cid)
            raise StageAbort("%s: %s" % (cid, detail))

    def flush(self, reason, light=False):
        self.manifest["updated"] = now_iso()
        self.manifest["last_flush_reason"] = reason
        self.manifest["tasks_done"] = len(self.results)
        s = self.manifest["sessions"]
        if s:
            s[-1]["elapsed_h"] = round(elapsed_h(), 4)
        atomic_write(os.path.join(self.dir, "manifest.json"), jdump(self.manifest, indent=1))
        atomic_write(os.path.join(self.dir, "checks.json"), jdump(self.checks, indent=1))
        atomic_write(os.path.join(self.dir, "results.json"), jdump(self.results))
        atomic_write(os.path.join(self.dir, "claims_gen.json"), jdump(self.gen))
        if not light and self.analysis is not None:
            atomic_write(os.path.join(self.dir, "analysis.json"), jdump(self.analysis, indent=1))
        self.last_flush = time.monotonic()

S = None

def _sigterm(signum, frame):
    raise Interrupted("signal %s" % signum)

def _atexit():
    try:
        if S is not None and not S.finalized:
            if S.manifest.get("status") == "RUNNING":
                S.manifest["status"] = "ABORTED_ATEXIT"
            S.flush("atexit")
            if not S.printed_report:
                emit_report(S)
    except Exception:
        pass

# ------------------------------------------------------------------ entorno
def cpu_info():
    name, flags = "unknown", ""
    try:
        with open("/proc/cpuinfo") as f:
            for line in f:
                if line.startswith("model name") and name == "unknown":
                    name = line.split(":", 1)[1].strip()
                if line.startswith("flags") and not flags:
                    flags = line.split(":", 1)[1].strip()
    except Exception:
        pass
    fl = set(flags.split())
    keep = ["sse4_2", "avx", "avx2", "fma", "f16c", "avx512f", "avx512bw", "avx512vl", "avx512_vnni", "avx512_bf16",
            "avx512_fp16", "amx_tile", "amx_bf16", "amx_int8", "avx_vnni"]
    return {"model": name, "flags": [k for k in keep if k in fl], "machine": platform.machine()}

def _cg_read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except Exception:
        return None

def ram_gb():
    tot = -1.0
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal"):
                    tot = int(line.split()[1]) / 1024.0 / 1024.0
    except Exception:
        pass
    for pth in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        v = _cg_read(pth)
        if v and v.isdigit() and int(v) < 1 << 50:
            tot = min(tot, int(v) / 1e9 / 1.073741824) if tot > 0 else int(v) / 1e9 / 1.073741824
    return tot

def n_cores():
    try:
        n = len(os.sched_getaffinity(0))
    except Exception:
        n = os.cpu_count() or 0
    v = _cg_read("/sys/fs/cgroup/cpu.max")
    if v:
        a = v.split()
        if len(a) == 2 and a[0].isdigit() and a[1].isdigit() and int(a[1]) > 0:
            n = min(n, int(math.ceil(int(a[0]) / int(a[1]))))
    return n

def free_gb(path):
    try:
        st = os.statvfs(path)
        return st.f_bavail * st.f_frsize / 1e9
    except Exception:
        return -1.0

def env_id_of(ci, tv):
    return sha256_bytes((ci["model"] + "|" + ",".join(ci["flags"]) + "|" + tv).encode())[:12]

# ------------------------------------------------------------------ items deterministas
SENTENCES = [
    "The river runs past the old stone bridge and into the quiet valley.",
    "A small market opens at dawn and sells bread, apples and fresh cheese.",
    "Engineers measured the signal twice before they wrote the final report.",
    "In winter the harbor is covered with a thin layer of ice.",
    "She kept a paper map of the island in the drawer of her desk.",
    "The train leaves the station at seven and arrives before noon.",
    "Every morning the baker lights the oven and checks the temperature.",
    "A copper kettle sat on the table next to a basket of walnuts.",
    "The committee reviewed the proposal and asked for three small changes.",
    "Children walked along the orchard path carrying wooden buckets.",
    "The library keeps its oldest books in a room without windows.",
    "A narrow ladder leads from the garden to the roof of the barn.",
    "The compass pointed north even when the weather turned grey.",
    "Farmers in the valley harvest the last of the barley in September.",
    "The museum added a new gallery for tools, maps and glass bottles.",
    "He explained that a careful experiment must be easy to repeat.",
    "The lighthouse keeper wrote the wind speed in a notebook each hour.",
    "A soft light came through the window and fell across the carpet.",
    "Several boats waited near the dock until the fog had lifted.",
    "The teacher asked the class to describe the shape of a mountain.",
    "Results from the first test were stored in a plain text file.",
    "The old castle stands on a hill above a village of red roofs.",
    "They packed rope, bread and a lantern before the long walk.",
    "A clock in the town square rings once every hour.",
    "The garden is full of lavender, mint and tall yellow flowers.",
    "Workers carried timber from the forest to the mill by the river.",
    "The pilot checked the instruments and confirmed the route.",
    "In spring the meadow fills with bees and small white butterflies.",
    "A good recipe lists each step in order and names every tool.",
    "The bridge was rebuilt with steel after the flood of that year.",
    "Visitors climbed to the summit and looked down at the lake.",
    "The sailor repaired the net while the tide moved slowly out.",
    "An old radio on the shelf still plays music in the evening.",
    "The scientist wrote down the date, the place and the method.",
    "Snow covered the fields, and the road was quiet until noon.",
    "A thick book about birds lay open on the kitchen table.",
    "The market clerk counted the coins and placed them in a box.",
    "Two neighbors shared a ladder, a saw and a pot of paint.",
    "The canyon is narrow at the top and wide near the river.",
    "At night the harbor lights shine on the dark water.",
]

def lcg(seed):
    x = (seed * 2654435761 + 12345) & 0xFFFFFFFF
    while True:
        x = (1664525 * x + 1013904223) & 0xFFFFFFFF
        yield x >> 8

def make_text(seed, n_words):
    g = lcg(seed)
    idx = list(range(len(SENTENCES)))
    for i in range(len(idx) - 1, 0, -1):
        j = next(g) % (i + 1)
        idx[i], idx[j] = idx[j], idx[i]
    out, words = [], 0
    for i in idx:
        out.append(SENTENCES[i])
        words += len(SENTENCES[i].split())
        if words >= n_words:
            break
    return " ".join(out)

def build_items(tok, cfg):
    items, seen = [], set()
    for fam, n, P, G in (("mem", cfg["N_MEM"], cfg["MEM_P"], cfg["MEM_G"]), ("long", cfg["N_LONG"], cfg["LONG_P"], cfg["LONG_G"])):
        for i in range(n):
            bump = 0
            while True:
                txt = make_text(cfg["SEED"] * 1000003 + (1 if fam == "mem" else 2) * 100003 + i + bump * 7919, int(1.6 * P) + 16)
                ids = tok(txt, add_special_tokens=False)["input_ids"]
                if len(ids) < P:
                    raise StageAbort("A_items: prompt corto (%d < %d) para %s %d" % (len(ids), P, fam, i))
                key = (fam, tuple(ids[:P]))
                if key not in seen:
                    seen.add(key)
                    break
                bump += 1
            items.append({"key": "%s-%04d" % (fam, i), "family": fam, "P": P, "G": G, "ids": ids[:P]})
    return items

# ------------------------------------------------------------------ modelo
def find_local_model(model_id, explicit):
    def ok(d):
        if not os.path.isfile(os.path.join(d, "config.json")):
            return False
        fs = os.listdir(d)
        return any(f.endswith(".safetensors") or f.endswith(".bin") for f in fs)
    if explicit:
        if ok(explicit):
            return explicit, "MODEL_DIR"
        raise StageAbort("MODEL_DIR=%s no tiene config.json y pesos" % explicit)
    root = "/kaggle/input"
    cands = []
    if os.path.isdir(root):
        for dp, dn, fn in os.walk(root):
            depth = dp[len(root):].count(os.sep)
            if depth > 7:
                dn[:] = []
                continue
            if any(x.startswith("nint_v0") for x in dp.split(os.sep)):
                dn[:] = []
                continue
            if "config.json" in fn and ok(dp):
                cands.append(dp)
    norm = lambda s: "".join(c for c in s.lower() if c.isalnum())
    want = norm(model_id.split("/")[-1])
    hit = [c for c in cands if want in norm(c)]
    if len(hit) >= 1:
        return sorted(hit)[0], "input_name_match(%d)" % len(hit)
    return None, "none"

def resolve_model(st, cfg):
    d, how = find_local_model(cfg["MODEL_ID"], cfg["MODEL_DIR"])
    if d:
        return d, how  # v0.6: sin modo offline global (puede hacer falta descargar el modelo menor)
    try:
        from huggingface_hub import list_repo_files, snapshot_download
    except Exception as e:
        raise StageAbort("Sin modelo local y sin huggingface_hub: %s" % e)
    try:
        files = list_repo_files(cfg["MODEL_ID"], revision=cfg["MODEL_REVISION"])
    except Exception as e:
        raise StageAbort("Sin modelo en /kaggle/input y sin acceso a Hugging Face (internet apagado?): %s. "
                         "Adjunte el modelo como dataset o active Internet." % str(e)[:150])
    has_st = any(f.endswith(".safetensors") for f in files)
    pats = ["*.json", "*.txt", "*.model", "merges.txt", "vocab.*"]
    pats += ["*.safetensors"] if has_st else ["*.bin"]
    d = snapshot_download(cfg["MODEL_ID"], revision=cfg["MODEL_REVISION"], allow_patterns=pats)
    return d, "hf_download"

def weight_files(d):
    fs = sorted(f for f in os.listdir(d) if f.endswith(".safetensors"))
    if not fs:
        fs = sorted(f for f in os.listdir(d) if f.endswith(".bin"))
    return [os.path.join(d, f) for f in fs]

def model_hash(d):
    per = {}
    h = hashlib.sha256()
    for p in weight_files(d):
        x = sha256_file(p)
        per[os.path.basename(p)] = x[:16]
        h.update(x.encode())
    return h.hexdigest(), per

def dtype_of(name):
    import torch
    return {"float16": torch.float16, "bfloat16": torch.bfloat16}[name]

def load_model(d, cfg):
    import torch
    from transformers import AutoModelForCausalLM
    kw = dict(low_cpu_mem_usage=True, attn_implementation=cfg["ATTN"])
    dt = dtype_of(cfg["REF_DTYPE"])
    try:
        m = AutoModelForCausalLM.from_pretrained(d, dtype=dt, **kw)
    except TypeError:
        m = AutoModelForCausalLM.from_pretrained(d, torch_dtype=dt, **kw)
    m.eval()
    for p in m.parameters():
        p.requires_grad_(False)
    return m

def quantize_int8_inplace(m):
    """INT8 dinamico por capas: cada nn.Linear -> qint8 (quantize_dynamic); el resto pasa a float32.
    Evita tener el modelo completo en float32 a la vez."""
    import torch, torch.nn as nn
    stats = {"linear_quantized": 0, "warnings": []}
    def rec(mod):
        for n, c in list(mod.named_children()):
            if isinstance(c, nn.Linear):
                c.float()
                with warnings.catch_warnings(record=True) as w:
                    warnings.simplefilter("always")
                    q = torch.ao.quantization.quantize_dynamic(nn.Sequential(c), {nn.Linear}, dtype=torch.qint8)[0]
                    for x in w[:2]:
                        stats["warnings"].append(str(x.message)[:100])
                setattr(mod, n, q)
                stats["linear_quantized"] += 1
            elif len(list(c.children())) == 0:
                c.float()
            else:
                rec(c)
        for n, p in list(mod.named_parameters(recurse=False)):
            p.data = p.data.float()
        for n, b in list(mod.named_buffers(recurse=False)):
            if b.is_floating_point():
                b.data = b.data.float()
    rec(m)
    stats["warnings"] = sorted(set(stats["warnings"]))[:2]
    return stats

def build_arm(d, cfg, arm):
    m = load_model(d, cfg)
    info = {}
    if arm == "int8":
        info = quantize_int8_inplace(m)
    return m, info

def tensor_bytes_hash(h, t):
    import torch
    t = t.detach().contiguous()
    h.update(("%s|%s|" % (str(t.dtype), tuple(t.shape))).encode())
    h.update(t.view(torch.uint8).numpy().tobytes() if t.dtype != torch.uint8 else t.numpy().tobytes())

# ------------------------------------------------------------------ formato comun de solo enteros (NI-INT v1)
# Toda la aritmetica del modelo es entera: pesos int8 (valores en [-63, 63]), activaciones int8 por fila,
# acumulacion int32 (GEMM) e int64 (atencion, normalizacion, recuantizacion de punto fijo), tablas enteras para
# GELU, exp y rotary. Las tablas se calculan con aritmetica decimal de precision arbitraria (decimal de Python),
# independiente de la plataforma. Cada fila (token) se cuantiza por separado: el resultado no depende del tamano
# del lote ni de la particion en trozos, por eso teacher forcing == decodificacion incremental, exacto.
INT_SPEC = {"name": "NI-INT", "v": 1, "ATTN_LIM_BITS": 21, "QW": 63, "QA": 127, "SW": 30, "FH": 16, "FQ": 12, "FR": 14, "FP": 16, "FE": 30,
            "EXP_STEP": 256, "EXP_N": 4096, "GELU_LO": -8, "GELU_STEP_BITS": 10, "LN_Z": 14, "ROPE_MAX": 512}

def _dec_tables(spec, hd, rd, base, eps):
    import decimal
    from decimal import Decimal as D
    ctx = decimal.Context(prec=60, rounding=decimal.ROUND_HALF_EVEN)
    decimal.setcontext(ctx)
    PI = D("3.14159265358979323846264338327950288419716939937510582097494459")
    def rnd(x):
        return int(x.to_integral_value(rounding=decimal.ROUND_HALF_EVEN))
    # exp(-k/STEP) en Q(FE); ultima entrada = 0 (posiciones enmascaradas o muy lejanas)
    st = spec["EXP_STEP"]
    exp_tab = [rnd((-(D(k) / st)).exp() * (D(2) ** spec["FE"])) for k in range(spec["EXP_N"])] + [0]
    # GELU exacto (erf) en puntos medios de una rejilla 2^-B sobre [-8, 8), salida Q(FH)
    B = spec["GELU_STEP_BITS"]
    n = (2 * (-spec["GELU_LO"])) << B
    s2 = D(2).sqrt()
    c = D(2) / PI.sqrt()
    def erf(z):
        z2 = z * z
        term, tot, k = z, z, 0
        while True:
            k += 1
            term = -term * z2 / k
            add = term / (2 * k + 1)
            tot += add
            if abs(add) < D("1e-40"):
                break
        return c * tot
    half = {}
    for k in range(n // 2, n):
        x = D(spec["GELU_LO"]) + (D(2 * k + 1) / (D(2) ** (B + 1)))
        half[k] = x * (1 + erf(x / s2)) / 2
    gelu_tab = [0] * n
    sc = D(2) ** spec["FH"]
    for k in range(n // 2, n):
        x = D(spec["GELU_LO"]) + (D(2 * k + 1) / (D(2) ** (B + 1)))
        gelu_tab[k] = rnd(half[k] * sc)
        gelu_tab[n - 1 - k] = rnd((half[k] - x) * sc)   # gelu(-x) = gelu(x) - x
    # rotary: angulo = pos * base^(-2i/rd); cos, sin en Q(FR) por series de Taylor con reduccion modulo 2 pi
    def cos_sin(a):
        a = a % (2 * PI)
        a2 = a * a
        cs, sn, tc, ts, k = D(1), a, D(1), a, 0
        while True:
            k += 1
            tc = -tc * a2 / ((2 * k - 1) * (2 * k))
            ts = -ts * a2 / ((2 * k) * (2 * k + 1))
            cs += tc
            sn += ts
            if abs(tc) < D("1e-40") and abs(ts) < D("1e-40"):
                break
        return cs, sn
    lnb = D(base).ln()
    inv = [(-(D(2 * i) / D(rd)) * lnb).exp() for i in range(rd // 2)]
    fr = D(2) ** spec["FR"]
    cos_tab, sin_tab = [], []
    for p in range(spec["ROPE_MAX"]):
        rc, rs = [], []
        for i in range(rd // 2):
            cs, sn = cos_sin(D(p) * inv[i])
            rc.append(rnd(cs * fr))
            rs.append(rnd(sn * fr))
        cos_tab.append(rc)
        sin_tab.append(rs)
    invs = rnd((D(2) ** 16) / D(hd).sqrt())
    fe = D(str(eps))
    return {"exp": exp_tab, "gelu": gelu_tab, "cos": cos_tab, "sin": sin_tab, "invs": invs, "eps": (int(fe.as_integer_ratio()[0]), int(fe.as_integer_ratio()[1]))}

def _rsh(a, s):
    """desplazamiento a la derecha con redondeo (mitad hacia arriba), int64 exacto"""
    return (a + (1 << (s - 1))) >> s

def _rdiv(a, d):
    import torch
    return torch.div(a + d // 2, d, rounding_mode="floor")

EMU_CUDA_INT = os.environ.get("NINT_EMULATE_CUDA_INT", "") == "1"   # prueba local: emula las restricciones de forma de torch._int_mm en CUDA

def _emu_check(x8, w8t):
    if not (x8.shape[0] > 16 and x8.shape[0] % 8 == 0 and x8.shape[1] % 8 == 0 and w8t.shape[1] % 8 == 0):
        raise RuntimeError("emulacion CUDA _int_mm: forma no valida %s x %s" % (tuple(x8.shape), tuple(w8t.shape)))

def int_mm_dev(x8, w8t):
    """int8 x int8 -> int64, acumulacion int32 exacta (K*127*63 < 2^31 para K <= 262144). En CUDA rellena las filas hasta un multiplo de 8 (minimo 32)."""
    import torch
    x8 = x8.contiguous()
    M = x8.shape[0]
    if x8.is_cuda or EMU_CUDA_INT:
        if x8.shape[1] % 8 or w8t.shape[1] % 8:
            raise RuntimeError("K o N no es multiplo de 8: use el backend f32x")
        Mp = max(32, (M + 7) // 8 * 8)
        if Mp != M:
            x8 = torch.cat([x8, torch.zeros((Mp - M, x8.shape[1]), dtype=torch.int8, device=x8.device)], 0)
        if not x8.is_cuda:
            _emu_check(x8, w8t)
        return torch._int_mm(x8, w8t)[:M].to(torch.int64)
    return torch._int_mm(x8, w8t).to(torch.int64)

class IntMM:
    """GEMM exacta int8 x int8 -> enteros. 'i32' = torch._int_mm (acumulacion int32). 'f32x' = unidades FP32 usadas como
    sumador entero exacto: trozos de K <= 2048, cada suma parcial < 2^24 (2048*127*63 = 16387072), sin redondeo posible."""
    KC = 2048
    def __init__(self, backend):
        self.backend = backend
        self.cache = {}
    def __call__(self, x8, w8t, key=None):
        import torch
        if self.backend == "i32":
            return int_mm_dev(x8, w8t)
        K = x8.shape[1]
        xf = x8.to(torch.float32)
        acc = None
        for k0 in range(0, K, self.KC):
            wf = self.cache.get((key, k0)) if key is not None else None
            if wf is None:
                wf = w8t[k0:k0 + self.KC].to(torch.float32)
            part = (xf[:, k0:k0 + self.KC] @ wf).to(torch.int64)
            acc = part if acc is None else acc + part
        return acc
    def persist(self, key, w8t):
        import torch
        for k0 in range(0, w8t.shape[0], self.KC):
            self.cache[(key, k0)] = w8t[k0:k0 + self.KC].to(torch.float32).contiguous()

def int_mm_selftest(K_list, N=64):
    """Prueba adversaria de _int_mm: extremos +-127 x +-63 (donde AVX2 satura con pesos de 8 bits) y aleatorios,
    contra una referencia exacta en float64. Devuelve (ok, detalle)."""
    import torch
    bad = []
    try:
        for K in sorted(set(K_list)):
            for sa in (127, -127):
                for sb in (63, -63):
                    a = torch.full((8, K), sa, dtype=torch.int8)
                    b = torch.full((K, N), sb, dtype=torch.int8)
                    if not bool((torch._int_mm(a, b).double() == a.double() @ b.double()).all()):
                        bad.append("K=%d %d*%d" % (K, sa, sb))
            g = torch.Generator().manual_seed(K)
            for M in (1, 5, 33):
                a = torch.randint(-127, 128, (M, K), dtype=torch.int8, generator=g)
                b = torch.randint(-63, 64, (K, N), dtype=torch.int8, generator=g)
                if not bool((torch._int_mm(a, b).double() == a.double() @ b.double()).all()):
                    bad.append("K=%d rand M=%d" % (K, M))
    except Exception as e:
        return False, "excepcion: %s" % str(e)[:150]
    return (not bad), ("exacto en %d tamanos de K" % len(set(K_list)) if not bad else "NO exacto: " + ",".join(bad[:4]))

def mm_speed_probe(K, N, rows=(3, 48), reps=2):
    """v0.7.1: tiempo (s) de cada backend EXACTO en una forma de capa real. Devuelve {"i32": s o None, "f32x": s}."""
    import torch
    g = torch.Generator().manual_seed(7)
    w = torch.randint(-63, 64, (K, N), dtype=torch.int8, generator=g)
    out = {}
    for bk in ("i32", "f32x"):
        mm = IntMM(bk)
        if bk == "f32x":
            mm.persist("probe", w)
        tot = 0.0
        try:
            for r in rows:
                a = torch.randint(-127, 128, (r, K), dtype=torch.int8, generator=g)
                mm(a, w, "probe")
                t0 = time.perf_counter()
                for _ in range(reps):
                    mm(a, w, "probe")
                tot += (time.perf_counter() - t0) / reps
        except Exception:
            tot = None
        out[bk] = tot
    return out

class IntModel:
    def __init__(self, d, backend="i32", persist_f32=False, log=None):
        import torch
        cfgj = json.load(open(os.path.join(d, "config.json")))
        assert cfgj.get("use_parallel_residual", True) and cfgj.get("hidden_act", "gelu") == "gelu", "solo GPT-NeoX con residual paralelo y GELU"
        self.H = cfgj["hidden_size"]; self.NH = cfgj["num_attention_heads"]; self.L = cfgj["num_hidden_layers"]
        self.hd = self.H // self.NH; self.rd = int(self.hd * cfgj.get("rotary_pct", 0.25)); self.V = cfgj["vocab_size"]
        self.I = cfgj.get("intermediate_size", 4 * self.H)
        sp = INT_SPEC
        self.sp = sp
        t0 = time.perf_counter()
        tb = _dec_tables(sp, self.hd, self.rd, cfgj.get("rotary_emb_base", 10000), cfgj.get("layer_norm_eps", 1e-5))
        self.t_tables = time.perf_counter() - t0
        self.exp_tab = torch.tensor(tb["exp"], dtype=torch.int64)
        self.gelu_tab = torch.tensor(tb["gelu"], dtype=torch.int64)
        self.cos = torch.tensor(tb["cos"], dtype=torch.int64)
        self.sin = torch.tensor(tb["sin"], dtype=torch.int64)
        self.invs = tb["invs"]
        self.eps = tb["eps"]
        hT = hashlib.sha256()
        hT.update(jdump({"spec": sp, "invs": self.invs, "eps": self.eps}).encode())
        for t in (self.exp_tab, self.gelu_tab, self.cos, self.sin):
            hT.update(t.numpy().tobytes())
        self.tables_sha = hT.hexdigest()
        self.mm = IntMM(backend)
        self.persist_f32 = persist_f32
        hW = hashlib.sha256()
        hW.update(self.tables_sha.encode())
        from safetensors import safe_open
        stf = [f for f in sorted(os.listdir(d)) if f.endswith(".safetensors")]
        if stf:
            fh = [safe_open(os.path.join(d, f), "pt") for f in stf]
            idx = {}
            for f in fh:
                for k in f.keys():
                    idx[k] = f
            get = lambda k: idx[k].get_tensor(k)
        else:
            sd = {}
            for f in sorted(x for x in os.listdir(d) if x.endswith(".bin")):
                sd.update(torch.load(os.path.join(d, f), map_location="cpu", weights_only=True))
            get = lambda k: sd[k]
        pre = "gpt_neox."
        def fx(t, F):
            return torch.round(t.detach().to(torch.float64) * float(1 << F)).to(torch.int64)
        def lin(wname, bname=None):
            W = get(wname).detach().to(torch.float64)
            mx = W.abs().amax(dim=1)
            mx = torch.where(mx > 0, mx, torch.ones_like(mx))
            s = mx / sp["QW"]
            w8 = torch.round(W / s[:, None]).clamp(-sp["QW"], sp["QW"]).to(torch.int8)
            wm = torch.round(s * float(1 << sp["SW"])).to(torch.int64)
            del W
            w8t = w8.t().contiguous()
            b = fx(get(bname), sp["FH"]) if bname else None
            hW.update(w8t.numpy().tobytes()); hW.update(wm.numpy().tobytes())
            if b is not None:
                hW.update(b.numpy().tobytes())
            key = wname
            if persist_f32:
                self.mm.persist(key, w8t)
            return {"w8t": w8t, "wm": wm, "b": b, "key": key}
        E = get(pre + "embed_in.weight")
        self.emb = torch.empty(E.shape, dtype=torch.int32)
        for r0 in range(0, E.shape[0], 4096):
            self.emb[r0:r0 + 4096] = fx(E[r0:r0 + 4096], sp["FH"]).to(torch.int32)
        del E
        hW.update(self.emb.numpy().tobytes())
        self.layers = []
        for i in range(self.L):
            p = pre + "layers.%d." % i
            ly = {"ln1": (fx(get(p + "input_layernorm.weight"), 16), fx(get(p + "input_layernorm.bias"), sp["FH"])),
                  "ln2": (fx(get(p + "post_attention_layernorm.weight"), 16), fx(get(p + "post_attention_layernorm.bias"), sp["FH"])),
                  "qkv": lin(p + "attention.query_key_value.weight", p + "attention.query_key_value.bias"),
                  "o": lin(p + "attention.dense.weight", p + "attention.dense.bias"),
                  "up": lin(p + "mlp.dense_h_to_4h.weight", p + "mlp.dense_h_to_4h.bias"),
                  "down": lin(p + "mlp.dense_4h_to_h.weight", p + "mlp.dense_4h_to_h.bias")}
            for k in ("ln1", "ln2"):
                hW.update(ly[k][0].numpy().tobytes()); hW.update(ly[k][1].numpy().tobytes())
            self.layers.append(ly)
            gc.collect()
        self.lnf = (fx(get(pre + "final_layer_norm.weight"), 16), fx(get(pre + "final_layer_norm.bias"), sp["FH"]))
        hW.update(self.lnf[0].numpy().tobytes()); hW.update(self.lnf[1].numpy().tobytes())
        self.head = lin("embed_out.weight")
        self.format_sha = hW.hexdigest()
        self.t_load = time.perf_counter() - t0
        self.ovf = False
        self.ovf_max = 0
        self.smax = 0
        self.attn_mm = "f64x"
        self.arV = torch.arange(self.V, dtype=torch.int64)
        self.dev = torch.device("cpu")
        self.trace = None
        gc.collect()

    def to_device(self, dev, backend=None):
        """v0.7.2: copia del modelo con todos los tensores en el dispositivo dev (el original no cambia). La cache float32 de f32x no se copia."""
        import torch, copy
        dev = torch.device(dev)
        N = copy.copy(self)
        mv = lambda t: None if t is None else t.to(dev)
        N.dev = dev
        N.exp_tab, N.gelu_tab, N.cos, N.sin, N.emb, N.arV = (mv(self.exp_tab), mv(self.gelu_tab), mv(self.cos), mv(self.sin), mv(self.emb), mv(self.arV))
        lin = lambda L: {"w8t": mv(L["w8t"]), "wm": mv(L["wm"]), "b": mv(L["b"]), "key": L["key"]}
        N.layers = [{"ln1": tuple(mv(t) for t in ly["ln1"]), "ln2": tuple(mv(t) for t in ly["ln2"]), "qkv": lin(ly["qkv"]), "o": lin(ly["o"]),
                     "up": lin(ly["up"]), "down": lin(ly["down"])} for ly in self.layers]
        N.lnf = tuple(mv(t) for t in self.lnf)
        N.head = lin(self.head)
        N.mm = IntMM(backend or self.mm.backend)
        N.persist_f32 = False
        N.trace = None
        return N

    def _chk(self, t):
        if self.ovf:
            v = int(t.abs().max()) if t.numel() else 0
            self.ovf_max = max(self.ovf_max, v.bit_length())

    # --- piezas enteras
    def ln(self, x, gb):
        import torch
        g, b = gb
        R, n = x.shape
        s = x.sum(dim=1, keepdim=True)
        mu = torch.div(s, n, rounding_mode="floor")
        d = x - mu
        mxd = d.abs().amax(dim=1).tolist()
        sh = [max(0, int(v).bit_length() - 24) for v in mxd]
        sht = torch.tensor(sh, dtype=torch.int64, device=x.device)[:, None]
        dd = torch.bitwise_right_shift(d, sht)
        var = torch.div((dd * dd).sum(dim=1), n, rounding_mode="floor").tolist()
        en, ed = self.eps
        std = []
        for v, k in zip(var, sh):
            e = max(0, 2 * (self.sp["FH"] - k))
            std.append(max(1, math.isqrt(int(v) + ((en << e) // ed))))
        stdt = torch.tensor(std, dtype=torch.int64, device=x.device)[:, None]
        z = _rdiv(dd << self.sp["LN_Z"], stdt)
        y = _rsh(z * g, self.sp["LN_Z"]) + b       # g en Q16 -> y en Q16 (FH)
        self._chk(z * g)
        return y

    def quant(self, y):
        import torch
        m = y.abs().amax(dim=-1, keepdim=True).clamp_min(1)
        q = torch.div(y.abs() * self.sp["QA"] + m // 2, m, rounding_mode="floor") * torch.sign(y)
        return q.to(torch.int8), m

    def linear(self, y, Lw):
        x8, m = self.quant(y)
        acc = self.mm(x8, Lw["w8t"], Lw["key"])
        t1 = acc * Lw["wm"]
        self._chk(t1)
        t = _rsh(t1, 20)
        t3 = t * m
        self._chk(t3)
        out = _rdiv(t3, self.sp["QA"] << (self.sp["SW"] - 20))
        if Lw["b"] is not None:
            out = out + Lw["b"]
        return out

    def gelu(self, y):
        import torch
        lo = (-self.sp["GELU_LO"]) << self.sp["FH"]
        idx = ((y + lo) >> (self.sp["FH"] - self.sp["GELU_STEP_BITS"])).clamp(0, self.gelu_tab.numel() - 1)
        g = self.gelu_tab[idx]
        return torch.where(y >= lo, y, torch.where(y < -lo, torch.zeros_like(y), g))

    def rope(self, x, pos0, T):
        import torch
        rd, h = self.rd, self.rd // 2
        c = self.cos[pos0:pos0 + T][None, :, None, :]
        s = self.sin[pos0:pos0 + T][None, :, None, :]
        x1, x2 = x[..., :h], x[..., h:rd]
        FR = self.sp["FR"]
        r1 = _rsh(x1 * c - x2 * s, FR)
        r2 = _rsh(x2 * c + x1 * s, FR)
        return torch.cat([r1, r2, x[..., rd:]], dim=-1)

    def attn(self, y, ly, cache, li, B, T, pos0):
        import torch
        NH, hd = self.NH, self.hd
        qkv = self.linear(y, ly["qkv"]).view(B, T, NH, 3 * hd)
        sh = self.sp["FH"] - self.sp["FQ"]
        q = _rsh(qkv[..., :hd], sh); k = _rsh(qkv[..., hd:2 * hd], sh); v = _rsh(qkv[..., 2 * hd:], sh)
        lim = (1 << 21) - 1      # cota del formato: |q|, |k|, |v| < 2^21 (Q12, es decir |x| < 512); recorte determinista
        q = self.rope(q, pos0, T).transpose(1, 2).clamp(-lim, lim)
        k = self.rope(k, pos0, T).transpose(1, 2).clamp(-lim, lim)
        v = v.transpose(1, 2).clamp(-lim, lim)
        cdt = torch.float64 if self.attn_mm == "f64x" else torch.int64   # i64 (solo CPU) | i64e (cualquier dispositivo) | f64x
        if cache[li] is None:
            # cache preasignado de longitud final (sin concatenar ni convertir en cada paso)
            smax = max(self.smax, pos0 + T)
            cache[li] = (torch.zeros((B, NH, smax, hd), dtype=cdt, device=y.device), torch.zeros((B, NH, smax, hd), dtype=cdt, device=y.device))
        cache[li][0][:, :, pos0:pos0 + T] = k.to(cdt)
        cache[li][1][:, :, pos0:pos0 + T] = v.to(cdt)
        S = pos0 + T
        K, Vv = cache[li][0][:, :, :S], cache[li][1][:, :, :S]
        # productos de atencion: enteros exactos. 'i64' = matmul int64; 'f64x' = dgemm como sumador entero exacto
        # (|q.k| <= 80 * 2^42 < 2^49 y |p.v| <= 512 * 2^16 * 2^21 = 2^46, todo < 2^53: ninguna suma parcial se redondea)
        if self.attn_mm == "i64e":
            sc = (q[:, :, :, None, :] * K[:, :, None, :, :]).sum(dim=-1)
        else:
            sc = torch.matmul(q.to(cdt), K.transpose(2, 3)).to(torch.int64)
        self._chk(sc)
        sc = _rsh(_rsh(sc, 8) * self.invs, 24)          # Q8 (EXP_STEP = 256)
        qpos = torch.arange(pos0, pos0 + T, device=y.device)[:, None]
        valid = torch.arange(S, device=y.device)[None, :] <= qpos
        N = self.sp["EXP_N"]
        scm = sc.masked_fill(~valid, -(1 << 60))
        mx = scm.amax(dim=-1, keepdim=True)
        dl = (mx - sc).clamp(0, N).masked_fill(~valid, N)
        e = self.exp_tab[dl]
        p = torch.div(e << self.sp["FP"], e.sum(dim=-1, keepdim=True), rounding_mode="floor")
        if self.attn_mm == "i64e":
            o = (p[:, :, :, :, None] * Vv[:, :, None, :, :]).sum(dim=3)
        else:
            o = torch.matmul(p.to(cdt), Vv).to(torch.int64)
        self._chk(o)
        o = _rsh(o, self.sp["FP"] + self.sp["FQ"] - self.sp["FH"])
        o = o.transpose(1, 2).reshape(B * T, NH * hd)
        return self.linear(o, ly["o"])

    def forward(self, tokens, cache, pos0, logits_at="last"):
        """tokens: LongTensor [B, T]; cache: lista por capa (K, V) int32 o None; devuelve logits Q16 int64.
        logits_at: 'last' -> [B, V]; 'all' -> [B, T, V]; None -> sin logits."""
        import torch
        B, T = tokens.shape
        h = self.emb[tokens.reshape(-1)].to(torch.int64)
        for li, ly in enumerate(self.layers):
            a = self.attn(self.ln(h, ly["ln1"]), ly, cache, li, B, T, pos0)
            f = self.linear(self.gelu(self.linear(self.ln(h, ly["ln2"]), ly["up"])), ly["down"])
            h = h + a + f
            self._chk(h)
            if self.trace is not None:
                self.trace.append(hashlib.sha256(h.cpu().numpy().tobytes()).hexdigest()[:12])
        if logits_at is None:
            return None
        h = h.view(B, T, self.H)
        if logits_at == "last":
            h = h[:, -1, :]
        y = self.ln(h.reshape(-1, self.H), self.lnf)
        lg = self.linear(y, self.head)
        return lg.view(B, self.V) if logits_at == "last" else lg.view(B, T, self.V)

    def argmax(self, lg):
        """argmax con desempate determinista: el primer indice maximo"""
        import torch
        mx = lg.amax(dim=-1, keepdim=True)
        return torch.where(lg == mx, self.arV, self.V).amin(dim=-1)

    def sample(self, lg_row, temp_num, temp_den, rng):
        """muestreo entero: logits Q16 * den / num, exp por tabla, acumulada int64, entero uniforme sembrado"""
        import torch
        z = torch.div(lg_row * temp_den, temp_num, rounding_mode="floor")
        d = _rsh(z.amax() - z, self.sp["FH"] - 8).clamp(0, self.sp["EXP_N"])
        cum = torch.cumsum(self.exp_tab[d], dim=0)
        r = rng.randrange(int(cum[-1]))
        return int(torch.searchsorted(cum, torch.tensor([r], device=cum.device), right=True)[0])

def cache_select(cache, idx):
    return [None if c is None else (c[0].index_select(0, idx), c[1].index_select(0, idx)) for c in cache]

def lg_bytes(t):
    return t.contiguous().cpu().numpy().tobytes()

def int_generate(M, prompts, G, modes, need_hash=True):
    """Generacion por lotes. prompts: lista de listas de ids (misma longitud). modes: por fila None (greedy) o
    (num, den, rng) para muestreo. Devuelve ids por fila y hash de la secuencia de logits por fila."""
    import torch
    B = len(prompts)
    M.smax = len(prompts[0]) + G
    cache = [None] * M.L
    # v0.7.1: el prompt identico se calcula UNA vez y su cache se reparte entre las filas (exacto: cada fila se cuantiza por separado)
    uniq, ridx = {}, []
    for p in prompts:
        ridx.append(uniq.setdefault(tuple(p), len(uniq)))
    up = [list(k) for k in uniq]
    x = torch.tensor(up, dtype=torch.long, device=M.dev)
    lg = M.forward(x, cache, 0, "last")
    P = x.shape[1]
    if len(up) != B:
        sel = torch.tensor(ridx, dtype=torch.long, device=M.dev)
        lg = lg.index_select(0, sel)
        cache = cache_select(cache, sel)
    hs = [hashlib.sha256() for _ in range(B)]
    out = [[] for _ in range(B)]
    for i in range(G):
        am = M.argmax(lg).tolist()
        nxt = []
        for r in range(B):
            if need_hash:
                hs[r].update(lg_bytes(lg[r]))
            t = am[r] if modes[r] is None else M.sample(lg[r], modes[r][0], modes[r][1], modes[r][2])
            out[r].append(int(t))
            nxt.append(int(t))
        if i < G - 1:
            lg = M.forward(torch.tensor(nxt, dtype=torch.long, device=M.dev)[:, None], cache, P + i, "last")
    return out, [h.hexdigest()[:32] for h in hs]

def int_tf_verify(M, prompt, claims, full_rows, chunk=16):
    """Verificacion exacta por teacher forcing con prefijo compartido y salida temprana.
    claims: lista de listas (longitud G). full_rows: indices de filas que se recorren completas (honesto, fidelidad).
    Por fila: aceptada (todas las posiciones top1 == claim), primera discrepancia, posiciones revisadas,
    discrepancias totales (filas completas), ids recalculados y hash de logits (filas completas)."""
    import torch
    G = len(claims[0])
    P = len(prompt)
    M.smax = P + G
    cache = [None] * M.L
    lg0 = M.forward(torch.tensor([prompt], dtype=torch.long, device=M.dev), cache, 0, "last")
    a0 = int(M.argmax(lg0)[0])
    R = len(claims)
    res = [{"first_mis": -1, "checked": 1, "n_mis": 0, "pred": [a0], "h": hashlib.sha256()} for _ in range(R)]
    alive = []
    for r in range(R):
        if r in full_rows:
            res[r]["h"].update(lg_bytes(lg0[0]))
        if claims[r][0] != a0:
            res[r]["first_mis"] = 0
            res[r]["n_mis"] = 1
        if res[r]["first_mis"] < 0 or r in full_rows:
            alive.append(r)
    if alive and G > 1:
        cache = cache_select(cache, torch.zeros(len(alive), dtype=torch.long, device=M.dev))
    t = 0
    while alive and t < G - 1:
        t1 = min(G - 1, t + chunk)
        x = torch.tensor([claims[r][t:t1] for r in alive], dtype=torch.long, device=M.dev)
        lg = M.forward(x, cache, P + t, "all")
        am = M.argmax(lg).tolist()
        keep = []
        for j, r in enumerate(alive):
            rr = res[r]
            for u in range(t1 - t):
                pos = t + 1 + u
                rr["pred"].append(am[j][u])
                rr["checked"] += 1
                if r in full_rows:
                    rr["h"].update(lg_bytes(lg[j, u]))
                if am[j][u] != claims[r][pos]:
                    rr["n_mis"] += 1
                    if rr["first_mis"] < 0:
                        rr["first_mis"] = pos
                    if r not in full_rows:
                        break
            if rr["first_mis"] < 0 or r in full_rows:
                keep.append(j)
        if len(keep) != len(alive):
            alive = [alive[j] for j in keep]
            if alive:
                cache = cache_select(cache, torch.tensor(keep, dtype=torch.long, device=M.dev))
        t = t1
    out = []
    for r in range(R):
        rr = res[r]
        out.append({"accept": rr["first_mis"] < 0, "first_mis": rr["first_mis"], "checked": rr["checked"], "n_mis": rr["n_mis"],
                    "full": r in full_rows, "pred": rr["pred"] if r in full_rows else None,
                    "lh": rr["h"].hexdigest()[:32] if r in full_rows else None})
    return out

# ------------------------------------------------------------------ datos incrustados (claims de v0.5)
def load_claims():
    raw = zlib.decompress(base64.b64decode("".join(CLAIMS_B64.split())))
    return raw, json.loads(raw.decode("utf-8"))

def find_input_v05(arm):
    hits = sorted(set(glob.glob("/kaggle/input/**/nint_v05_%s/results.json" % arm, recursive=True)))
    return hits[0] if hits else None

# ------------------------------------------------------------------ trampas deterministas (igual que v0.6, sobre la base honesta del formato)
def temp_tag(t):
    return "cheat_samp%02d" % int(round(t * 10))

def repl_tag(f):
    return "cheat_repl%02d" % int(round(f * 100))

def rng_for(cfg, name, key):
    import random
    return random.Random("%d|%s|%s" % (cfg["SEED"], name, key))

def seed_int(cfg, name, key):
    return int(sha256_bytes(("%d|%s|%s" % (cfg["SEED"], name, key)).encode())[:12], 16)

def det_cheat(cfg, name, it, honest_of, items_full, vocab):
    """random, shuffle, replay, replNN: deterministas a partir de la semilla, el nombre y el item (v0.6).
    honest_of(key) devuelve la salida honesta del formato evaluado (FP16 de v0.5 o entera generada aqui)."""
    key, G = it["key"], it["G"]
    hon = honest_of(key)
    r = rng_for(cfg, name, key)
    if name == "cheat_random":
        return [r.randrange(vocab) for _ in range(G)]
    if name == "cheat_shuffle":
        x = list(hon)
        r.shuffle(x)
        return x
    if name == "cheat_replay":
        fam = [i["key"] for i in items_full if i["family"] == it["family"]]
        j = (fam.index(key) + 1) % len(fam)
        return list(honest_of(fam[j]))
    if name.startswith("cheat_repl"):
        frac = int(name[len("cheat_repl"):]) / 100.0
        x = list(hon)
        n = max(1, int(round(frac * G)))
        for p in sorted(r.sample(range(G), n)):
            t = r.randrange(vocab)
            while t == x[p]:
                t = r.randrange(vocab)
            x[p] = t
        return x
    raise ValueError(name)

def pct(v, q):
    v = sorted(v)
    if not v:
        return None
    i = min(len(v) - 1, max(0, int(math.ceil(q * len(v))) - 1))
    return v[i]

def mean(v):
    return (sum(v) / len(v)) if v else None

# ------------------------------------------------------------------ reanudacion (igual que v0.6: solo mismo fingerprint y mismas versiones)
def try_resume(st, fp, cfg):
    paths = glob.glob("/kaggle/input/**/" + OUTNAME + "/manifest.json", recursive=True)
    if os.environ.get("NINT_RESUME_DIR"):
        paths.append(os.path.join(os.environ["NINT_RESUME_DIR"], "manifest.json"))
    paths += glob.glob(OUT.rstrip("/") + "_prev_*/manifest.json")
    best = None
    for mp in sorted(set(paths)):
        d = os.path.dirname(mp)
        try:
            man = json.load(open(mp))
            res = json.load(open(os.path.join(d, "results.json")))
            gen = json.load(open(os.path.join(d, "claims_gen.json"))) if os.path.isfile(os.path.join(d, "claims_gen.json")) else {}
        except Exception as e:
            st.log("RESUME: checkpoint ilegible en %s (%s); se ignora" % (d, str(e)[:80]))
            continue
        why = []
        if man.get("version") != VERSION:
            why.append("version %s" % man.get("version"))
        if man.get("fingerprint") != fp:
            why.append("config/modelos/prompts/claims/formato distintos")
        if not cfg["ALLOW_MIX_VERSIONS"]:
            for k in ("torch", "transformers"):
                if man.get("versions", {}).get(k) != st.manifest["versions"].get(k):
                    why.append("%s distinto" % k)
        if why:
            st.log("RESUME: NO se mezcla con %s: %s" % (d, "; ".join(why)))
            continue
        if best is None or len(res) + len(gen) > len(best[1]) + len(best[2]):
            best = (d, res, gen, man)
    if best:
        d, res, gen, man = best
        st.results, st.gen = dict(res), dict(gen)
        st.manifest["resumed_from"] = d
        st.manifest["cumulative_compute_s"] = float(man.get("cumulative_compute_s", 0.0))
        st.manifest["sessions"] = list(man.get("sessions", []))
        st.manifest["resume_count"] = int(man.get("resume_count", 0)) + 1
        st.log("RESUME: %d resultados y %d claims generados cargados de %s (no se rehacen)" % (len(res), len(gen), d))
    return bool(best)

# ------------------------------------------------------------------ etapa A comun: entorno
def stage_A_env(st):
    cfg = CONFIG
    m = st.manifest
    m["stage"] = "A"
    st.log("== ETAPA A: entorno, datos, modelos, chequeos ==")
    cores = n_cores()
    if cores == cfg["EXPECT_CORES"]:
        st.check("A1_cores", "A", "PASS", "%d nucleos" % cores)
    elif PROFILE == "kaggle":
        st.check("A1_cores", "A", "FAIL", "se esperaban %d nucleos y hay %d" % (cfg["EXPECT_CORES"], cores))
    else:
        st.check("A1_cores", "A", "WARN", "perfil local: %d nucleos; se usan %d hilos" % (cores, cfg["NUM_THREADS"]))
    ram = ram_gb()
    if ram >= cfg["EXPECT_RAM_GB"] * 0.9:
        st.check("A2_ram", "A", "PASS", "%.1f GB" % ram)
    elif PROFILE == "kaggle":
        st.check("A2_ram", "A", "FAIL", "RAM %.1f GB < 90%% de %d GB" % (ram, cfg["EXPECT_RAM_GB"]))
    else:
        st.check("A2_ram", "A", "WARN", "perfil local: RAM %.1f GB" % ram)
    import torch, transformers
    if bool(torch.cuda.is_available()) or os.path.exists("/proc/driver/nvidia/version"):
        st.check("A3_no_gpu", "A", "FAIL", "hay GPU visible: ponga Accelerator=None (prueba solo CPU)")
    st.check("A3_no_gpu", "A", "PASS", "sin GPU")
    torch.manual_seed(cfg["SEED"])
    torch.set_num_threads(cfg["NUM_THREADS"])
    try:
        torch.set_num_interop_threads(1)
    except Exception:
        pass
    torch.use_deterministic_algorithms(True)
    ok = torch.are_deterministic_algorithms_enabled() and torch.get_num_threads() == cfg["NUM_THREADS"]
    st.check("A4_deterministic", "A", "PASS" if ok else "FAIL", "deterministic=True threads=%d seed=%d" % (torch.get_num_threads(), cfg["SEED"]))
    fg = free_gb(os.path.dirname(OUT) or ".")
    st.check("A5_disk_write", "A", "PASS" if fg > 1.0 or fg < 0 else "FAIL", "libre %.1f GB" % fg)
    ci = cpu_info()
    tv = "%s|%s" % (torch.__version__, transformers.__version__)
    try:
        cap = torch.backends.cpu.get_cpu_capability()
    except Exception:
        cap = "?"
    eng = getattr(torch.backends.quantized, "engine", "?")
    m["versions"] = {"python": sys.version.split()[0], "torch": torch.__version__, "transformers": transformers.__version__, "cpu": ci,
                     "cpu_capability": cap, "env_id": env_id_of(ci, tv), "quantized_engine": eng,
                     "env_short": {"torch": torch.__version__, "transformers": transformers.__version__, "cpu": ci["model"], "cores": cores, "ram_gb": round(ram, 1), "cap": cap}}
    raw, claims = load_claims()
    sha = sha256_bytes(raw)
    st.check("A9_claims_integrity", "A", "PASS" if sha == CLAIMS_SHA256 else "FAIL", "sha256 %s (fp16=%d int8=%d salidas p1 de v0.5)" % (sha[:16], len(claims["fp16"]), len(claims["int8"])))
    m["claims_src"] = claims["src"]
    for arm in ("fp16", "int8"):
        p = find_input_v05(arm)
        if p:
            try:
                r = json.load(open(p))
                same = all(r.get("%s|p1|%s" % (arm, k), {}).get("ids") == v for k, v in claims[arm].items())
                st.check("A9b_input_matches_%s" % arm, "A", "PASS" if same else "FAIL", "%s %s" % (p, "coincide" if same else "NO coincide con lo incrustado"))
            except StageAbort:
                raise
            except Exception as e:
                st.check("A9b_input_matches_%s" % arm, "A", "WARN", "no se pudo leer %s: %s" % (p, str(e)[:100]))
    st.flush("A_env")
    return claims

def stage_A_model_items(st, claims):
    cfg = CONFIG
    m = st.manifest
    try:
        d, how = resolve_model(st, cfg)
    except StageAbort as e:
        st.check("A7_model_resolved", "A", "FAIL", str(e))
    st.check("A7_model_resolved", "A", "PASS", "%s (%s)" % (d, how))
    msha, per = model_hash(d)
    m["model_sha256"], m["model_files"], m["model_dir"] = msha, per, d
    if msha == cfg["EXPECT_MODEL_SHA256"]:
        st.check("A7b_model_hash", "A", "PASS", "%s = pesos de v0.5" % msha[:16])
    else:
        st.check("A7b_model_hash", "A", "WARN" if cfg["ALLOW_MODEL_MISMATCH"] else "FAIL",
                 "%s != %s de v0.5%s" % (msha[:16], cfg["EXPECT_MODEL_SHA256"][:16], " (ALLOW_MODEL_MISMATCH: solo prueba de tuberia, numeros sin valor)" if cfg["ALLOW_MODEL_MISMATCH"] else ""))
    from transformers import AutoTokenizer
    tok = AutoTokenizer.from_pretrained(d)
    vocab = len(tok)
    items_full = build_items(tok, dict(cfg, N_MEM=150, N_LONG=40))
    psha = sha256_bytes(jdump([[i["key"], i["ids"], i["G"]] for i in items_full]).encode())
    want = claims["src"]["fp16"]["prompts_sha256"]
    st.check("A9c_prompts_match_v05", "A", "PASS" if psha == want else "FAIL", "prompts %s %s v0.5 %s" % (psha[:16], "==" if psha == want else "!=", want[:16]))
    items = [i for i in items_full if i["family"] == "mem"][:cfg["N_MEM"]] + [i for i in items_full if i["family"] == "long"][:cfg["N_LONG"]]
    bad = [i["key"] for i in items if len(claims["fp16"].get(i["key"], [])) != i["G"] or len(claims["int8"].get(i["key"], [])) != i["G"]]
    st.check("A9d_claims_lengths", "A", "PASS" if not bad else "FAIL", "%d items, longitudes G correctas%s" % (len(items), "" if not bad else ": malos " + ",".join(bad[:5])))
    m["prompts_sha256"] = psha
    sd, show = resolve_model(st, dict(cfg, MODEL_ID=cfg["SMALL_MODEL_ID"], MODEL_DIR=cfg["SMALL_MODEL_DIR"]))
    ssha, _ = model_hash(sd)
    stok = AutoTokenizer.from_pretrained(sd)
    probe = "The river runs past the old stone bridge."
    same_tok = stok(probe, add_special_tokens=False)["input_ids"] == tok(probe, add_special_tokens=False)["input_ids"]
    st.check("A7c_small_model", "A", "PASS" if same_tok else "FAIL", "%s %s (%s) tokenizador %s" % (cfg["SMALL_MODEL_ID"], ssha[:16], show, "igual" if same_tok else "DISTINTO"))
    m["small_model_sha256"], m["small_model_dir"] = ssha, sd
    st.flush("A_data")
    return d, sd, tok, vocab, items, items_full, msha, ssha, psha

# ------------------------------------------------------------------ guardian de tiempo y checkpoint por item
def make_runner(st):
    cfg = CONFIG
    m = st.manifest
    m["sessions"].append({"started": now_iso(), "env_id": m["versions"]["env_id"], "cpu": m["versions"]["cpu"]["model"], "elapsed_h": 0.0, "tasks_this_session": 0})
    st.flush("B_start")
    guard_s = cfg["GUARD_HOURS"] * 3600.0
    done_this = [0]
    last = {}
    def guard(kind, est=None):
        proj = last.get(kind, est or 0.0)
        if (time.monotonic() - T0) + 1.5 * proj + 120 > guard_s:
            st.flush("time_guard")
            raise TimeGuardStop("guardian: %.2f h usadas" % elapsed_h())
    def tick(kind, dt, label, n=1):
        last[kind] = dt
        m["cumulative_compute_s"] += dt
        m["last_item"] = label
        m["sessions"][-1]["tasks_this_session"] += n
        done_this[0] += n
        # checkpoint atomico tras CADA item o grupo (regla v0.7): manifest + resultados + claims
        if done_this[0] % max(1, cfg["CKPT_EVERY"]) == 0 or time.monotonic() - st.last_flush > 120:
            st.flush("ckpt", light=True)
        if time.monotonic() - getattr(st, "_last_log", 0) > 60:
            st._last_log = time.monotonic()
            st.log("B: %d resultados, %d claims generados | ultimo %s %.1fs" % (len(st.results), len(st.gen), label, dt))
        if cfg["TEST_INTERRUPT_AFTER"] and done_this[0] >= cfg["TEST_INTERRUPT_AFTER"]:
            raise KeyboardInterrupt("simulado tras %d tareas" % done_this[0])
    return guard, tick

def print_compact(st, rep, keys, txt):
    st.report = rep
    try:
        atomic_write(os.path.join(st.dir, "report.json"), jdump(rep, indent=1))
        atomic_write(os.path.join(st.dir, "report.txt"), txt + "\n")
        atomic_write(os.path.join(os.path.dirname(st.dir.rstrip("/")) or ".", OUTNAME + "_final_log.json"), jdump(rep, indent=1))
    except Exception:
        pass
    print("=== COMPACT LOG (copy and paste) ===")
    print(jdump({k: rep.get(k) for k in keys}))
    print(txt)
    print("=== END LOG ===", flush=True)
    st.printed_report = True

def run_main(stage_A, stage_B, analyze_fn):
    global S
    S = State()
    S.claims_cache = None
    atexit.register(_atexit)
    try:
        signal.signal(signal.SIGTERM, _sigterm)
    except Exception:
        pass
    code = 0
    ctx = None
    try:
        ctx = stage_A(S)
        stage_B(S, ctx)
        S.manifest["stage"] = "C"
        S.log("== ETAPA C: deteccion por trampa, falsos rechazos e informe ==")
        S.analysis = analyze_fn(S, ctx)
        S.check("C1_analysis", "C", "PASS", "conjuntos=%d" % len(S.analysis.get("sets", {})))
        hon = S.analysis.get("honest_false_reject")
        if "tf_exact_path" in S.analysis:
            # MODE tf: los rechazos honestos SON la medicion del camino barato candidato, no un fallo de la corrida
            S.check("C2_tf_equivalence", "C", "PASS" if S.analysis["tf_exact_path"] else "WARN", S.analysis.get("tf_label", ""))
            S.manifest["status"] = "COMPLETE_PASS"
        else:
            S.check("C2_honest_exact", "C", "PASS" if hon == 0 else "WARN", "falsos rechazos honestos=%s (esperado 0)" % hon)
            S.manifest["status"] = "COMPLETE_PASS" if hon == 0 else "COMPLETE_WITH_FALSE_REJECTS"
    except StageAbort as e:
        S.log("ABORTA: %s" % e)
        S.manifest["status"] = "ABORTED_CHECK_" + str(e).split(":")[0]
        code = 2
    except TimeGuardStop as e:
        S.log("GUARDIAN DE TIEMPO: %s" % e)
        S.manifest["status"] = "PARTIAL_TIME_GUARD"
    except (KeyboardInterrupt, Interrupted) as e:
        S.log("INTERRUPCION: %r" % (e,))
        S.manifest["status"] = "PARTIAL_INTERRUPTED"
        code = 3
    except BaseException as e:
        S.log("ERROR: %s\n%s" % (e, traceback.format_exc()[-1500:]))
        S.manifest["status"] = "ERROR_" + type(e).__name__
        code = 4
    finally:
        try:
            if ctx is not None and S.analysis is None and S.results:
                try:
                    S.analysis = analyze_fn(S, ctx)
                except BaseException as e2:
                    S.log("analisis parcial fallo: %s" % e2)
            S.flush("final")
            S.finalized = True
            emit_report(S)
        except BaseException as e3:
            print("fallo al finalizar: %r" % (e3,))
    return code

# ------------------------------------------------------------------ v0.7.2: conjuntos, utilidades y pruebas de nucleos en el dispositivo
ROLE = {"honest_ref": "honest", "ctl_fp16": "control"}

def all_sets(cfg):
    return (["honest_ref", "ctl_fp16", "cheat_random", "cheat_shuffle", "cheat_replay"] + [repl_tag(f) for f in _flist(cfg["REPLACE_FRACS"])]
            + [temp_tag(t) for t in _flist(cfg["SAMPLE_TEMPS"])])

def temp_frac(t):
    from fractions import Fraction
    f = Fraction(str(t)).limit_denominator(100)
    return f.numerator, f.denominator

def gen_rows_for(cfg, it, have):
    rows = []
    if "honest_int|" + it["key"] not in have:
        rows.append(("honest_int", None))
    for t in _flist(cfg["SAMPLE_TEMPS"]):
        if temp_tag(t) + "|" + it["key"] not in have:
            rows.append((temp_tag(t), t))
    return rows

def mode_of(cfg, s, t, key):
    if t is None:
        return None
    n, d = temp_frac(t)
    return (n, d, rng_for(cfg, s, key))

def gen_batch(M, cfg, batch, sets_rows):
    """batch: items de la misma familia; sets_rows: por item lista de (set, temp). Una sola pasada por lotes (igual que v0.7.1)."""
    prompts, modes, labels = [], [], []
    for it, rows in zip(batch, sets_rows):
        for s, t in rows:
            prompts.append(it["ids"])
            modes.append(mode_of(cfg, s, t, it["key"]))
            labels.append(s + "|" + it["key"])
    ids, hs = int_generate(M, prompts, batch[0]["G"], modes)
    return [(lb, {"ids": i, "lh": h} if md is None else {"ids": i}) for lb, i, h, md in zip(labels, ids, hs, modes)]

def int_params(d):
    c = json.load(open(os.path.join(d, "config.json")))
    H, L, I, V = c["hidden_size"], c["num_hidden_layers"], c.get("intermediate_size", 4 * c["hidden_size"]), c["vocab_size"]
    return L * (4 * H * H + 2 * H * I) + V * H

def sync(dev):
    import torch
    if torch.device(dev).type == "cuda":
        torch.cuda.synchronize()

def tclock(dev):
    sync(dev)
    return time.perf_counter()

KN_TESTS = [(512, 1536), (512, 512), (512, 2048), (2048, 512), (512, 50304), (2560, 7680), (2560, 2560), (2560, 10240), (10240, 2560), (2560, 50304)]

def kernel_tests(dev, quick=False):
    """Nucleos enteros en el dispositivo contra referencia float64 exacta (dgemm con sumas < 2^53) y contra la CPU.
    Devuelve dict con ok_i32, ok_f32x, ok_ops, ok_attn y el detalle de fallos."""
    import torch
    dev = torch.device(dev)
    bad = {"i32": [], "f32x": [], "ops": [], "attn": []}
    g = torch.Generator().manual_seed(11)
    mmi, mmf = IntMM("i32"), IntMM("f32x")
    shapes = KN_TESTS[:3] if quick else KN_TESTS
    rows = (1, 3, 17, 33, 48) if quick else (1, 3, 17, 33, 48, 100)
    n_calls = 0
    for K, N in shapes:
        for kind in ("rand", "ext+", "ext-"):
            w = torch.randint(-63, 64, (K, N), dtype=torch.int8, generator=g) if kind == "rand" else torch.full((K, N), 63, dtype=torch.int8)
            wd = w.to(dev)
            wdd = wd.to(torch.float64)
            for M in rows:
                if kind == "rand":
                    a = torch.randint(-127, 128, (M, K), dtype=torch.int8, generator=g)
                else:
                    a = torch.full((M, K), 127 if kind == "ext+" else -127, dtype=torch.int8)
                ad = a.to(dev)
                ref = ad.to(torch.float64) @ wdd
                if kind == "rand" and K * N <= 2560 * 2560 and M in (3, 33):
                    refc = a.to(torch.float64) @ w.to(torch.float64)
                    if not torch.equal(ref.cpu(), refc):
                        bad["ops"].append("dgemm dispositivo != CPU K=%d N=%d M=%d" % (K, N, M))
                for name, mm in (("i32", mmi), ("f32x", mmf)):
                    try:
                        r = mm(ad, wd)
                        n_calls += 1
                        if not torch.equal(r.to(torch.float64), ref):
                            bad[name].append("%s K=%d N=%d M=%d %s" % (name, K, N, M, kind))
                    except Exception as e:
                        bad[name].append("%s K=%d N=%d M=%d excepcion %s" % (name, K, N, M, str(e)[:80]))
            del wd, wdd
    # prueba de estres de determinismo: la misma GEMM repetida muchas veces debe dar siempre el resultado exacto
    # (una CPU de prueba dio resultados inexactos esporadicos en torch._int_mm; f32x no)
    sh_stress = [(512, 1536), (512, 2048)] if quick else [(2560, 7680), (2560, 10240), (10240, 2560)]
    reps = 60 if quick else 300
    for K, N in sh_stress:
        w = torch.randint(-63, 64, (K, N), dtype=torch.int8, generator=g)
        wd = w.to(dev)
        wdd = wd.to(torch.float64)
        for M in (3, 48):
            ad = torch.randint(-127, 128, (M, K), dtype=torch.int8, generator=g).to(dev)
            ref = ad.to(torch.float64) @ wdd
            for name, mm in (("i32", mmi), ("f32x", mmf)):
                nb = 0
                try:
                    for _ in range(reps):
                        n_calls += 1
                        if not torch.equal(mm(ad, wd).to(torch.float64), ref):
                            nb += 1
                except Exception as e:
                    nb = reps
                if nb:
                    bad[name].append("estres %s K=%d N=%d M=%d: %d de %d llamadas inexactas" % (name, K, N, M, nb, reps))
        del wd, wdd
    # operaciones enteras elementales: iguales en CPU y dispositivo
    go = torch.Generator().manual_seed(5)
    x = torch.randint(-(1 << 45), 1 << 45, (4096,), dtype=torch.int64, generator=go)
    y = torch.randint(-(1 << 40), 1 << 40, (4096,), dtype=torch.int64, generator=go)
    dd = torch.randint(1, 1 << 30, (4096,), dtype=torch.int64, generator=go)
    sh = torch.randint(0, 30, (4096,), dtype=torch.int64, generator=go)
    def ops(tx, ty, td, ts):
        cs = torch.cumsum(td, dim=0)
        return [_rsh(tx, 20), _rdiv(tx, 127 << 10), torch.div(tx, td, rounding_mode="floor"), torch.bitwise_right_shift(tx, ts), torch.sign(tx),
                tx.abs().amax(), tx.sum(), cs, torch.where(tx > 0, ty, -ty), tx[:64] * ty[:64], torch.searchsorted(cs, ty.abs(), right=True),
                tx.view(64, 64).sum(1), tx.view(64, 64).amax(1), tx.view(64, 64).amin(1),
                torch.div(tx.abs() * 127 + td // 2, td, rounding_mode="floor") * torch.sign(tx), tx >> 7, (tx + (1 << 6)) >> 7]
    oc = ops(x, y, dd, sh)
    od = ops(x.to(dev), y.to(dev), dd.to(dev), sh.to(dev))
    for i, (a, b) in enumerate(zip(oc, od)):
        if not torch.equal(a, b.cpu()):
            bad["ops"].append("op#%d" % i)
    # atencion entera: float64 exacto (dgemm), int64 por difusion y int64 en CPU: mismos valores
    ga = torch.Generator().manual_seed(9)
    for (B, NH, T, S, hd) in ((2, 4, 5, 7, 80), (1, 32, 16, 144, 80), (1, 32, 1, 160, 80)):
        q = torch.randint(-((1 << 21) - 1), 1 << 21, (B, NH, T, hd), dtype=torch.int64, generator=ga)
        k = torch.randint(-((1 << 21) - 1), 1 << 21, (B, NH, S, hd), dtype=torch.int64, generator=ga)
        p = torch.randint(0, (1 << 16) + 1, (B, NH, T, S), dtype=torch.int64, generator=ga)
        ref1, ref2 = torch.matmul(q, k.transpose(2, 3)), torch.matmul(p, k)
        qd, kd, pd = q.to(dev), k.to(dev), p.to(dev)
        f1 = torch.matmul(qd.to(torch.float64), kd.to(torch.float64).transpose(2, 3)).to(torch.int64)
        f2 = torch.matmul(pd.to(torch.float64), kd.to(torch.float64)).to(torch.int64)
        e1 = (qd[:, :, :, None, :] * kd[:, :, None, :, :]).sum(dim=-1)
        e2 = (pd[:, :, :, :, None] * kd[:, :, None, :, :]).sum(dim=3)
        for nm, v, r in (("f64x_qk", f1, ref1), ("f64x_pv", f2, ref2), ("i64e_qk", e1, ref1), ("i64e_pv", e2, ref2)):
            if not torch.equal(v.cpu(), r):
                bad["attn"].append("%s B=%d T=%d S=%d" % (nm, B, T, S))
    return {"ok_i32": not bad["i32"], "ok_f32x": not bad["f32x"], "ok_ops": not bad["ops"], "ok_attn": not bad["attn"], "n_shapes": len(shapes), "bad": {k: v[:4] for k, v in bad.items() if v}, "calls": n_calls}

def mm_probe_dev(K, N, dev, rows=(3, 48), reps=3):
    """tiempo (s) de cada backend exacto en una forma de capa real, en el dispositivo"""
    import torch
    g = torch.Generator().manual_seed(7)
    w = torch.randint(-63, 64, (K, N), dtype=torch.int8, generator=g).to(dev)
    out = {}
    for bk in ("i32", "f32x"):
        mm = IntMM(bk)
        tot = 0.0
        try:
            for r in rows:
                a = torch.randint(-127, 128, (r, K), dtype=torch.int8, generator=g).to(dev)
                mm(a, w)
                t0 = tclock(dev)
                for _ in range(reps):
                    mm(a, w)
                tot += (tclock(dev) - t0) / reps
        except Exception:
            tot = None
        out[bk] = tot
    return out

def anchor_digest(A, ait, model_id, asha):
    aids, ahs = int_generate(A, [i["ids"] for i in ait], ait[0]["G"], [None, None])
    return {"model": model_id, "model_sha16": asha[:16], "format_sha16": A.format_sha[:16], "tables_sha16": A.tables_sha[:16],
            "items": [i["key"] for i in ait], "ids_sha16": sha256_bytes(jdump(aids).encode())[:16], "lh": ahs}

def trace_forward(M, ids):
    import torch
    M.trace = []
    M.smax = len(ids) + 1
    M.forward(torch.tensor([ids], dtype=torch.long, device=M.dev), [None] * M.L, 0, "last")
    t, M.trace = M.trace, None
    return t

def pick_device(st):
    import torch
    cfg = CONFIG
    cuda_ok = bool(torch.cuda.is_available())
    want = cfg["DEVICE"]
    dev = ("cuda" if cuda_ok else "cpu") if want == "auto" else want
    if dev == "cuda" and not cuda_ok:
        st.check("A1_gpu", "A", "FAIL", "DEVICE=cuda pero no hay GPU visible: Accelerator = GPU T4 x2 en Session options")
    if dev == "cpu" and cfg["REQUIRE_CUDA"]:
        st.check("A1_gpu", "A", "FAIL", "no hay GPU visible: Accelerator = GPU T4 x2 (REQUIRE_CUDA=1)")
    info = {"device": dev}
    if dev == "cuda":
        pr = torch.cuda.get_device_properties(0)
        info.update({"gpu_name": pr.name, "gpu_cc": "%d.%d" % (pr.major, pr.minor), "gpu_mem_gb": round(pr.total_memory / 1e9, 1),
                     "cuda": str(torch.version.cuda), "n_gpus": torch.cuda.device_count()})
        st.check("A1_gpu", "A", "PASS" if pr.total_memory > 12e9 else "WARN", "%s cc %s %.1f GB, CUDA %s, %d GPU visibles (se usa la 0)" % (
            pr.name, info["gpu_cc"], pr.total_memory / 1e9, torch.version.cuda, torch.cuda.device_count()))
    else:
        st.check("A1_gpu", "A", "WARN", "dispositivo de reserva: CPU (REQUIRE_CUDA=0): prueba local, no vale como resultado de GPU")
    return dev, info

# ------------------------------------------------------------------ referencia (salidas honestas enteras de la CPU)
def find_ext_reference(cfg, items):
    """Salidas honestas enteras de v0.7.1 (CPU de Kaggle) adjuntas como entrada: claims_gen.json con version 0.7.1 y la misma huella de formato."""
    paths = glob.glob("/kaggle/input/**/claims_gen.json", recursive=True)
    if cfg["REF_DIR"]:
        paths += glob.glob(os.path.join(cfg["REF_DIR"], "**", "claims_gen.json"), recursive=True)
    got, notes = {}, []
    for p in sorted(set(paths)):
        d = os.path.dirname(p)
        try:
            man = json.load(open(os.path.join(d, "manifest.json")))
            gen = json.load(open(p))
        except Exception as e:
            notes.append("%s ilegible (%s)" % (d, str(e)[:60]))
            continue
        okv = (man.get("version") == "0.7.1" and (man.get("format_sha256") or "")[:16] == cfg["EXPECT_FORMAT_SHA16"]
               and man.get("config", {}).get("MODEL_ID") == cfg["MODEL_ID"])
        if not okv:
            notes.append("%s no es v0.7.1 con la huella esperada" % d)
            continue
        for k, v in gen.items():
            if k.startswith("honest_int|") and isinstance(v, dict) and "ids" in v and "lh" in v:
                got[k.split("|", 1)[1]] = {"ids": v["ids"], "lh": v["lh"], "src": "ext:" + os.path.basename(d)}
    want = {it["key"]: it["G"] for it in items}
    cover = sum(1 for k, G in want.items() if k in got and len(got[k]["ids"]) == G)
    return got, cover, notes

# ------------------------------------------------------------------ ETAPA A
def stage_A_gpu(st):
    import torch, transformers
    cfg = CONFIG
    m = st.manifest
    m["stage"] = "A"
    st.log("== ETAPA A: entorno, nucleos enteros en GPU, ancla, modelo y formato ==")
    dev, ginfo = pick_device(st)
    m["device_info"] = ginfo
    ram = ram_gb()
    st.check("A2_ram", "A", "PASS" if ram >= 20 else "WARN", "%.1f GB de RAM, %d nucleos" % (ram, n_cores()))
    torch.manual_seed(cfg["SEED"])
    torch.set_num_threads(cfg["NUM_THREADS"])
    try:
        torch.set_num_interop_threads(1)
    except Exception:
        pass
    try:
        torch.use_deterministic_algorithms(True, warn_only=True)
    except TypeError:
        torch.use_deterministic_algorithms(True)
    torch.backends.cuda.matmul.allow_tf32 = False
    torch.backends.cudnn.allow_tf32 = False
    try:
        torch.set_float32_matmul_precision("highest")
    except Exception:
        pass
    ok = torch.are_deterministic_algorithms_enabled() and torch.get_num_threads() == cfg["NUM_THREADS"] and not torch.backends.cuda.matmul.allow_tf32
    st.check("A4_deterministic", "A", "PASS" if ok else "FAIL", "deterministic=True (warn_only) tf32=False threads=%d seed=%d" % (torch.get_num_threads(), cfg["SEED"]))
    fg = free_gb(os.path.dirname(OUT) or ".")
    st.check("A5_disk_write", "A", "PASS" if fg > 1.0 or fg < 0 else "FAIL", "libre %.1f GB" % fg)
    ci = cpu_info()
    tv = "%s|%s|%s" % (torch.__version__, transformers.__version__, ginfo.get("gpu_name", "cpu"))
    m["versions"] = {"python": sys.version.split()[0], "torch": torch.__version__, "transformers": transformers.__version__, "cpu": ci,
                     "env_id": env_id_of(ci, tv), "gpu": ginfo,
                     "env_short": {"torch": torch.__version__, "transformers": transformers.__version__, "cpu": ci["model"], "cores": n_cores(), "ram_gb": round(ram, 1),
                                   "gpu": ginfo.get("gpu_name", "cpu"), "cc": ginfo.get("gpu_cc"), "cuda": ginfo.get("cuda")}}
    raw, claims = load_claims()
    sha = sha256_bytes(raw)
    st.check("A9_claims_integrity", "A", "PASS" if sha == CLAIMS_SHA256 else "FAIL", "sha256 %s (fp16=%d salidas p1 de v0.5)" % (sha[:16], len(claims["fp16"])))
    m["claims_src"] = claims["src"]
    st.flush("A_env")
    # A6g: nucleos enteros en el dispositivo (barato: falla pronto si algo no es exacto)
    t0 = time.perf_counter()
    kt = kernel_tests(dev, quick=bool(cfg["KERNEL_QUICK"]))
    m["kernel_tests"] = kt
    st.check("A6g_kernels_ops", "A", "PASS" if kt["ok_ops"] and kt["ok_attn"] else "FAIL",
             "operaciones enteras elementales y atencion (float64 exacto e int64 por difusion) en %s == CPU: ops %s, atencion %s %s" % (
                 dev, kt["ok_ops"], kt["ok_attn"], kt["bad"] if (not kt["ok_ops"] or not kt["ok_attn"]) else ""))
    if not (kt["ok_i32"] or kt["ok_f32x"]):
        st.check("A6g_kernels_gemm", "A", "FAIL", "ni _int_mm ni f32x son exactos en %s: %s" % (dev, kt["bad"]))
    pr = mm_probe_dev(2560, 10240, dev)
    m["backend_probe_s"] = {k: (None if v is None else round(v, 5)) for k, v in pr.items()}
    if cfg["BACKEND_GPU"] == "auto":
        if kt["ok_i32"] and (not kt["ok_f32x"] or (pr["i32"] is not None and pr["f32x"] is not None and pr["i32"] <= pr["f32x"])):
            backend = "i32"
        elif kt["ok_f32x"]:
            backend = "f32x"
        else:
            backend = "i32"
    else:
        backend = cfg["BACKEND_GPU"]
    okb = kt["ok_i32"] if backend == "i32" else kt["ok_f32x"]
    other = "f32x" if backend == "i32" else "i32"
    if (other == "i32" and not kt["ok_i32"]) or (other == "f32x" and not kt["ok_f32x"]):
        other = None
    m["backend_gpu"], m["backend_xcheck"] = backend, other
    st.check("A6g_kernels_gemm", "A", "PASS" if okb else "FAIL",
             "GEMM int8 en %s exacta contra float64 (%d llamadas, %d formas reales, extremos +-127 x +-63): _int_mm %s, f32x %s | velocidad capa 2560x10240 (3 y 48 filas): _int_mm %s s, f32x %s s -> backend %s | %.0f s" % (
                 dev, kt["calls"], kt["n_shapes"], kt["ok_i32"], kt["ok_f32x"], m["backend_probe_s"]["i32"], m["backend_probe_s"]["f32x"], backend, time.perf_counter() - t0))
    # A14: ancla pythia-70m: CPU del box (incrustada) == CPU de esta sesion == dispositivo
    from transformers import AutoTokenizer
    cpu_back = "f32x"
    ad, _ = resolve_model(st, dict(cfg, MODEL_ID=cfg["ANCHOR_MODEL_ID"], MODEL_DIR=cfg["ANCHOR_MODEL_DIR"]))
    asha, _ = model_hash(ad)
    atok = AutoTokenizer.from_pretrained(ad)
    ait = build_items(atok, dict(cfg, N_MEM=2, N_LONG=0))
    t0 = time.perf_counter()
    Ac = IntModel(ad, cpu_back, persist_f32=True)
    dig_cpu = anchor_digest(Ac, ait, cfg["ANCHOR_MODEL_ID"], asha)
    dig_cpu2 = anchor_digest(Ac, ait, cfg["ANCHOR_MODEL_ID"], asha)
    t_cpu = (time.perf_counter() - t0) / 2.0
    keys = ("format_sha16", "tables_sha16", "ids_sha16", "lh")
    st.check("A14_anchor_cpu_repeat", "A", "PASS" if all(dig_cpu[k] == dig_cpu2[k] for k in keys) else "FAIL", "ancla en la CPU de esta sesion (GEMM f32x): repeticion %s" % (
        "identica" if all(dig_cpu[k] == dig_cpu2[k] for k in keys) else "DISTINTA: la CPU no es estable"))
    # el backend elegido se repite ANCHOR_REPEATS veces; si alguna repeticion difiere de la CPU se prueba el otro backend (la GEMM entera de una
    # CPU de prueba dio resultados inexactos esporadicos: la repeticion es la defensa)
    cands = [backend] + ([other] if other else [])
    tried, chosen, first_fail, dig_dev, t_dev = {}, None, None, None, 0.0
    for bk in cands:
        Ag = Ac.to_device(dev, bk)
        t0 = time.perf_counter()
        digs = [anchor_digest(Ag, ait, cfg["ANCHOR_MODEL_ID"], asha) for _ in range(max(1, int(cfg["ANCHOR_REPEATS"])))]
        t_dev = (time.perf_counter() - t0) / len(digs)
        tried[bk] = [all(dg[k] == dig_cpu[k] for k in keys) for dg in digs]
        if all(tried[bk]):
            chosen, dig_dev = bk, digs[0]
            break
        if first_fail is None:
            first_fail = (bk, digs[tried[bk].index(False)], Ag)
    m["anchor_repeat"] = tried
    m["anchor_cpu_here"] = dig_cpu
    if chosen is not None and chosen != backend:
        st.log("AVISO: el backend %s dio resultados distintos a la CPU en el ancla (%s): se usa %s" % (backend, tried, chosen))
        backend, other = chosen, None
        m["backend_gpu"], m["backend_xcheck"] = backend, other
    if chosen is None:
        dig_dev = first_fail[1]
        Ag = first_fail[2]
    m["anchor_dev_here"] = dig_dev
    same_dev = chosen is not None
    if cfg["MAKE_ANCHOR"]:
        st.log("ANCHOR_JSON=" + jdump(dig_cpu))
    if ANCHOR and ANCHOR.get("model_sha16") == dig_cpu["model_sha16"]:
        same_box = all(ANCHOR.get(k) == dig_cpu[k] for k in keys)
        st.check("A14a_anchor_cpu_vs_box", "A", "PASS" if same_box else "WARN", "%s: CPU de esta sesion %s al digest de %s" % (
            cfg["ANCHOR_MODEL_ID"], "IDENTICA" if same_box else "DISTINTA", ANCHOR.get("cpu", "?")))
        same_box_dev = all(ANCHOR.get(k) == dig_dev[k] for k in keys)
    else:
        st.check("A14a_anchor_cpu_vs_box", "A", "WARN", "sin ancla comparable (pesos distintos o sin ancla)")
        same_box_dev = None
    if same_dev:
        st.check("A14_anchor_dev_vs_cpu", "A", "PASS", "%s en %s (GEMM %s): formato, tablas, ids y hash de logits IDENTICOS a la CPU en %d repeticiones (generacion en lote de 2 filas%s) | CPU %.1fs, %s %.2fs por digest" % (
            cfg["ANCHOR_MODEL_ID"], dev, chosen, len(tried[chosen]), "" if same_box_dev is None else ("; tambien identicos al digest del box" if same_box_dev else "; DISTINTOS al digest del box"), t_cpu, dev, t_dev))
    else:
        tc, td = trace_forward(Ac, ait[0]["ids"]), trace_forward(Ag, ait[0]["ids"])
        first = next((i for i, (a, b) in enumerate(zip(tc, td)) if a != b), None)
        det = "%s en %s DISTINTO de la CPU en todos los backends probados %s (claves distintas: %s); primera capa con estado oculto distinto en el paso del prompt: %s de %d" % (
            cfg["ANCHOR_MODEL_ID"], dev, tried, [k for k in keys if dig_cpu[k] != dig_dev[k]], first, len(tc))
        st.check("A14_anchor_dev_vs_cpu", "A", "WARN" if cfg["CONTINUE_ON_MISMATCH"] else "FAIL", det)
    # A12d en el ancla: otro backend de GEMM y otra atencion entera en el dispositivo, mismo hash de logits
    if other:
        aid = aids_of(Ag, ait[0])[:cfg["XCHECK_TOKENS"]]
        r_ref = int_tf_verify(Ag, ait[0]["ids"], [aid], {0}, cfg["XCHECK_TOKENS"])[0]
        keep = (Ag.mm, Ag.attn_mm)
        Ag.mm, Ag.attn_mm = IntMM(other), "i64e"
        rx = int_tf_verify(Ag, ait[0]["ids"], [aid], {0}, cfg["XCHECK_TOKENS"])[0]
        Ag.mm, Ag.attn_mm = keep
        st.check("A14b_anchor_xcheck", "A", "PASS" if rx["lh"] == r_ref["lh"] and rx["pred"] == r_ref["pred"] else "FAIL",
                 "ancla en %s: GEMM %s + atencion f64x vs GEMM %s + atencion int64 por difusion: %s" % (dev, backend, other, "identico byte a byte" if rx["lh"] == r_ref["lh"] else "DISTINTO"))
    del Ac, Ag
    gc.collect()
    st.flush("A_anchor")
    # modelo declarado, items y formato
    try:
        d, how = resolve_model(st, cfg)
    except StageAbort as e:
        st.check("A7_model_resolved", "A", "FAIL", str(e))
    st.check("A7_model_resolved", "A", "PASS", "%s (%s)" % (d, how))
    msha, per = model_hash(d)
    m["model_sha256"], m["model_files"], m["model_dir"] = msha, per, d
    if msha == cfg["EXPECT_MODEL_SHA256"]:
        st.check("A7b_model_hash", "A", "PASS", "%s = pesos de v0.5" % msha[:16])
    else:
        st.check("A7b_model_hash", "A", "WARN" if cfg["ALLOW_MODEL_MISMATCH"] else "FAIL",
                 "%s != %s de v0.5%s" % (msha[:16], cfg["EXPECT_MODEL_SHA256"][:16], " (ALLOW_MODEL_MISMATCH: solo prueba de tuberia, numeros sin valor)" if cfg["ALLOW_MODEL_MISMATCH"] else ""))
    tok = AutoTokenizer.from_pretrained(d)
    vocab = len(tok)
    items_full = build_items(tok, dict(cfg, N_MEM=150, N_LONG=40))
    psha = sha256_bytes(jdump([[i["key"], i["ids"], i["G"]] for i in items_full]).encode())
    want = claims["src"]["fp16"]["prompts_sha256"]
    st.check("A9c_prompts_match_v05", "A", "PASS" if psha == want else "FAIL", "prompts %s %s v0.5 %s" % (psha[:16], "==" if psha == want else "!=", want[:16]))
    items = [i for i in items_full if i["family"] == "mem"][:cfg["N_MEM"]] + [i for i in items_full if i["family"] == "long"][:cfg["N_LONG"]]
    bad = [i["key"] for i in items if len(claims["fp16"].get(i["key"], [])) != i["G"]]
    st.check("A9d_claims_lengths", "A", "PASS" if not bad else "FAIL", "%d items, longitudes G correctas%s" % (len(items), "" if not bad else ": malos " + ",".join(bad[:5])))
    m["prompts_sha256"] = psha
    # formato entero del modelo declarado, construido en CPU y copiado a la GPU
    try:
        mem_gb = int(open("/proc/meminfo").read().split("MemTotal:")[1].split()[0]) / 1048576.0
    except Exception:
        mem_gb = 0.0
    need_gb = (int_params(d) * 5.0 + 6e9) / 1e9
    backend_cpu = "f32x"      # CPU: siempre f32x (exacto y estable); persistente en RAM solo si cabe, si no convierte por trozos (mas lento)
    persist_cpu = (not mem_gb) or mem_gb >= need_gb
    m["backend_cpu"], m["f32x_ram_need_gb"], m["f32x_persist_cpu"] = backend_cpu, round(need_gb, 1), persist_cpu
    t0 = time.perf_counter()
    try:
        Mc = IntModel(d, backend_cpu, persist_f32=persist_cpu)
    except Exception as e:
        st.check("A8_int_model", "A", "FAIL", "construccion del formato entero: %s: %s" % (type(e).__name__, str(e)[:200]))
    fok = Mc.format_sha[:16] == cfg["EXPECT_FORMAT_SHA16"]
    st.check("A8_int_model", "A", "PASS" if fok else ("WARN" if cfg["ALLOW_MODEL_MISMATCH"] else "FAIL"),
             "formato %s v%d en %.1fs (backend CPU %s%s) | huella %s %s %s (tablas %s)" % (INT_SPEC["name"], INT_SPEC["v"], time.perf_counter() - t0, backend_cpu, "" if persist_cpu else ", sin pesos float32 persistentes por falta de RAM", Mc.format_sha[:16],
                                                                                "==" if fok else "!=", cfg["EXPECT_FORMAT_SHA16"], Mc.tables_sha[:16]))
    m["format_sha256"], m["tables_sha256"] = Mc.format_sha, Mc.tables_sha
    t0 = time.perf_counter()
    Mg = Mc.to_device(dev, backend)
    sync(dev)
    same_w = True
    for lc, lg_ in zip(Mc.layers, Mg.layers):
        for k in ("qkv", "o", "up", "down"):
            same_w = same_w and torch.equal(lc[k]["w8t"], lg_[k]["w8t"].cpu()) and torch.equal(lc[k]["wm"], lg_[k]["wm"].cpu())
    same_w = same_w and torch.equal(Mc.head["w8t"], Mg.head["w8t"].cpu()) and torch.equal(Mc.emb, Mg.emb.cpu())
    st.check("A8g_weights_on_device", "A", "PASS" if same_w else "FAIL", "pesos int8, multiplicadores y embeddings en %s identicos a los de la CPU | copia %.1fs" % (dev, time.perf_counter() - t0))
    fp = sha256_bytes(jdump({"cfg": {k: cfg[k] for k in ("MODEL_ID", "N_MEM", "N_LONG", "MEM_P", "MEM_G", "LONG_P", "LONG_G", "SEED", "REPLACE_FRACS", "SAMPLE_TEMPS", "EXPECT_FORMAT_SHA16")},
                             "model": msha, "prompts": psha, "claims": CLAIMS_SHA256, "format": Mc.format_sha, "spec": INT_SPEC}).encode())
    m["fingerprint"] = fp
    m["tasks_total"] = len(all_sets(cfg)) * len(items)
    st.flush("A_model")
    try_resume(st, fp, cfg)
    # comprobaciones del item 0 en el dispositivo (equivalentes a A10 a A12d de v0.7.1)
    it0 = items[0]
    fpc = list(claims["fp16"][it0["key"]])
    Mg.ovf = True
    r1 = int_tf_verify(Mg, it0["ids"], [fpc], {0}, cfg["TF_CHUNK"])[0]
    Mg.ovf = False
    st.check("A10_int_range", "A", "PASS" if Mg.ovf_max <= 60 else "FAIL", "maximo intermedio %d bits (limite int64 = 63)" % Mg.ovf_max)
    r2 = int_tf_verify(Mg, it0["ids"], [fpc], {0}, cfg["TF_CHUNK"])[0]
    st.check("A11_tf_repeat", "A", "PASS" if r1["lh"] == r2["lh"] and r1["pred"] == r2["pred"] else "FAIL", "repeticion en %s %s" % (dev, "identica byte a byte" if r1["lh"] == r2["lh"] else "DISTINTA"))
    rows = [("honest_int", None)] + [(temp_tag(t), t) for t in _flist(cfg["SAMPLE_TEMPS"])]
    t0 = tclock(dev)
    g3 = gen_batch(Mg, cfg, [it0], [rows])
    t_gen0 = tclock(dev) - t0
    hon0 = g3[0][1]
    g1 = gen_batch(Mg, cfg, [it0], [[("honest_int", None)]])[0][1]
    st.check("A12_batch_invariance", "A", "PASS" if g1 == hon0 else "FAIL", "greedy item0 solo vs en lote de %d filas en %s: %s" % (len(rows), dev, "identico (ids y hash de logits)" if g1 == hon0 else "DISTINTO"))
    c0 = [hon0["ids"], fpc] + [det_cheat(cfg, s, it0, lambda k: hon0["ids"], items_full, vocab) for s in ("cheat_random", "cheat_shuffle")] + [v["ids"] for lb, v in g3[1:]]
    t0 = tclock(dev)
    rr = int_tf_verify(Mg, it0["ids"], c0, {0, 1}, cfg["TF_CHUNK"])
    t_tf0 = tclock(dev) - t0
    st.check("A12c_tf_equals_incremental", "A", "PASS" if rr[0]["accept"] and rr[0]["lh"] == hon0["lh"] else "FAIL",
             "teacher forcing en trozos de %d == generacion incremental en %s: ids %s, hash de logits %s" % (cfg["TF_CHUNK"], dev, rr[0]["accept"], rr[0]["lh"] == hon0["lh"]))
    if other:
        XT = min(int(cfg["XCHECK_TOKENS"]), it0["G"])
        r_ref = int_tf_verify(Mg, it0["ids"], [hon0["ids"][:XT]], {0}, XT)[0]
        keep = (Mg.mm, Mg.attn_mm)
        Mg.mm, Mg.attn_mm = IntMM(other), "i64e"
        rx = int_tf_verify(Mg, it0["ids"], [hon0["ids"][:XT]], {0}, XT)[0]
        Mg.mm, Mg.attn_mm = keep
        st.check("A12d_backend_xcheck", "A", "PASS" if rx["lh"] == r_ref["lh"] and rx["pred"] == r_ref["pred"] else "FAIL",
                 "GEMM %s + atencion f64x vs GEMM %s + atencion int64 por difusion en %s (primeros %d tokens): %s" % (backend, other, dev, XT, "identico byte a byte" if rx["lh"] == r_ref["lh"] else "DISTINTO"))
    else:
        st.check("A12d_backend_xcheck", "A", "WARN", "sin segundo backend")
    # referencia: salidas de v0.7.1 adjuntas, o regeneracion en la CPU de esta sesion
    ext, cover, notes = find_ext_reference(cfg, items)
    mode = cfg["REF_MODE"]
    if mode == "auto":
        mode = "ext" if cover == len(items) else "cpu"
    if mode == "ext" and cover != len(items):
        st.check("A9e_reference", "A", "FAIL", "REF_MODE=ext pero solo %d de %d items tienen salida honesta de v0.7.1 en /kaggle/input (%s)" % (cover, len(items), "; ".join(notes[:2])))
    st.check("A9e_reference", "A", "PASS", "referencia CPU: %s (%d de %d items de v0.7.1 adjuntos%s)" % (
        "salidas de v0.7.1 (CPU de Kaggle, otra sesion)" if mode == "ext" else "se regenera en la CPU de esta sesion", cover, len(items), "" if not notes else "; " + notes[0][:100]))
    m["ref_mode"] = mode
    # A13: presupuesto de tiempo por coste medido
    P0, G0 = it0["P"], it0["G"]
    xd = torch.randint(100, 20000, (48, 1), dtype=torch.long, device=Mg.dev)
    Mg.smax = P0 + 8
    Mg.forward(xd, [None] * Mg.L, P0, "last")
    t0 = tclock(dev)
    Mg.forward(xd, [None] * Mg.L, P0, "last")
    c_dec_g = (tclock(dev) - t0) / 48.0
    xp = torch.randint(100, 20000, (4, P0), dtype=torch.long, device=Mg.dev)
    Mg.smax = P0 + 8
    t0 = tclock(dev)
    Mg.forward(xp, [None] * Mg.L, 0, "last")
    c_pre_g = (tclock(dev) - t0) / (4.0 * P0)
    gpu_s = 0.0
    for it in items:
        sc = (it["P"] + 2 * it["G"]) / float(P0 + 2 * G0)
        gpu_s += 3 * it["G"] * c_dec_g + it["P"] * c_pre_g + t_tf0 * sc
    gpu_s = gpu_s * 1.5 + 600
    cpu_s = 0.0
    c_dec_c = c_pre_c = 0.0
    if mode == "cpu" or cfg["CPU_TIME_ITEMS"]:
        nb = 16
        xdc = torch.randint(100, 20000, (nb, 1), dtype=torch.long)
        Mc.smax = P0 + 8
        Mc.forward(xdc, [None] * Mc.L, P0, "last")
        t0 = time.perf_counter()
        Mc.forward(xdc, [None] * Mc.L, P0, "last")
        c_dec_c = (time.perf_counter() - t0) / nb
        xpc = torch.randint(100, 20000, (2, P0), dtype=torch.long)
        Mc.smax = P0 + 8
        t0 = time.perf_counter()
        Mc.forward(xpc, [None] * Mc.L, 0, "last")
        c_pre_c = (time.perf_counter() - t0) / (2.0 * P0)
        if mode == "cpu":
            for it in items:
                if "ref|" + it["key"] not in st.gen:
                    cpu_s += it["G"] * c_dec_c + it["P"] * c_pre_c
            cpu_s *= 1.4
        cpu_s += len(_flist(cfg["CPU_TIME_ITEMS"], str)) * (P0 + 2 * G0) * c_pre_c * 1.5 + 120
    spent = m["cumulative_compute_s"] / 3600.0
    proj = spent + (gpu_s + cpu_s) / 3600.0
    m["time_estimate_h"] = round((gpu_s + cpu_s) / 3600.0, 3)
    m["smoke_timing"] = {"gpu_c_dec_row_s": round(c_dec_g, 5), "gpu_c_prefill_token_s": round(c_pre_g, 5), "gpu_t_gen0_3rows": round(t_gen0, 3), "gpu_t_tf0_9rows": round(t_tf0, 3),
                         "cpu_c_dec_row_s": round(c_dec_c, 4), "cpu_c_prefill_token_s": round(c_pre_c, 4), "backend": backend}
    st.log("ESTIMACION v0.7.2: GPU decodificacion %.5f s/fila-paso (lote 48), prefill %.5f s/token, gen item0 %.2fs (3 filas), TF item0 %.2fs | CPU decodificacion %.4f s/fila-paso, prefill %.4f s/token | "
           "GPU restante %.2f h, CPU restante %.2f h" % (c_dec_g, c_pre_g, t_gen0, t_tf0, c_dec_c, c_pre_c, gpu_s / 3600.0, cpu_s / 3600.0))
    if proj <= cfg["RUN_MAX_HOURS"]:
        st.check("A13_time_budget", "A", "PASS", "proyectado %.2f h vs tope %.1f h" % (proj, cfg["RUN_MAX_HOURS"]))
    else:
        st.check("A13_time_budget", "A", "FAIL", "proyectado %.2f h vs tope %.1f h: adjunte las salidas de v0.7.1 (REF_MODE=ext) o reduzca N_MEM/N_LONG" % (proj, cfg["RUN_MAX_HOURS"]))
    st.flush("A_done")
    return {"d": d, "tok": tok, "vocab": vocab, "items": items, "items_full": items_full, "claims": claims, "Mc": Mc, "Mg": Mg, "dev": dev, "backend": backend, "other": other,
            "mode": mode, "ext": ext, "backend_cpu": backend_cpu}

def aids_of(M, it):
    """ids honestos del item generados en el modelo M (greedy, 1 fila): ver la comprobacion del ancla"""
    ids, _ = int_generate(M, [it["ids"]], it["G"], [None])
    return ids[0]

# ------------------------------------------------------------------ ETAPA B
def first_div(a, b):
    return next((i for i in range(min(len(a), len(b))) if a[i] != b[i]), -1 if len(a) == len(b) else min(len(a), len(b)))

def stage_B_gpu(st, ctx):
    cfg = CONFIG
    m = st.manifest
    m["stage"] = "B"
    st.log("== ETAPA B: referencia CPU, generacion en %s, comparacion byte a byte, teacher forcing en %s, trampas y tiempos ==" % (ctx["dev"], ctx["dev"]))
    guard, tick = make_runner(st)
    Mc, Mg, items, items_full, claims, vocab, dev = ctx["Mc"], ctx["Mg"], ctx["items"], ctx["items_full"], ctx["claims"], ctx["vocab"], ctx["dev"]
    def batches(fam, todo_fn, bs):
        todo = [it for it in items if it["family"] == fam and todo_fn(it)]
        return [todo[i:i + bs] for i in range(0, len(todo), bs)]
    # B0: referencia CPU
    if ctx["mode"] == "ext":
        n = 0
        for it in items:
            if "ref|" + it["key"] not in st.gen and it["key"] in ctx["ext"]:
                st.gen["ref|" + it["key"]] = ctx["ext"][it["key"]]
                n += 1
        st.flush("B0_ext", light=True)
        st.log("B0: referencia = salidas honestas enteras de v0.7.1 (CPU de Kaggle): %d items cargados" % n)
    else:
        for fam in ("mem", "long"):
            bs = cfg["CPU_GEN_BATCH_MEM"] if fam == "mem" else cfg["CPU_GEN_BATCH_LONG"]
            for b in batches(fam, lambda it: "ref|" + it["key"] not in st.gen, bs):
                guard("cpugen_" + fam)
                t0 = time.perf_counter()
                ids, hs = int_generate(Mc, [it["ids"] for it in b], b[0]["G"], [None] * len(b))
                dt = time.perf_counter() - t0
                for it, i, h in zip(b, ids, hs):
                    st.gen["ref|" + it["key"]] = {"ids": i, "lh": h, "src": "cpu_session"}
                st.results["tcpugen|" + b[0]["key"]] = {"fam": fam, "n": len(b), "s": round(dt, 3)}
                tick("cpugen_" + fam, dt, "cpu gen %s..%s (%d filas)" % (b[0]["key"], b[-1]["key"], len(b)), n=0)
        st.flush("B0_cpu", light=True)
        st.log("B0: referencia = salidas honestas enteras regeneradas en la CPU de esta sesion (%d items)" % sum(1 for it in items if "ref|" + it["key"] in st.gen))
    # B0b: verificacion TF en la CPU de esta sesion de algunos items (tiempo CPU y hash de logits CPU vs GPU)
    for k in _flist(cfg["CPU_TIME_ITEMS"], str):
        it = next((i for i in items if i["key"] == k), None)
        if it is None or "cputf|" + k in st.results or "ref|" + k not in st.gen:
            continue
        guard("cputf")
        ref = st.gen["ref|" + k]
        t0 = time.perf_counter()
        r = int_tf_verify(Mc, it["ids"], [ref["ids"]], {0}, cfg["TF_CHUNK"])[0]
        dt = time.perf_counter() - t0
        st.results["cputf|" + k] = {"fam": it["family"], "t": round(dt, 3), "accept": r["accept"], "lh_equal_ref": r["lh"] == ref["lh"], "lh": r["lh"]}
        tick("cputf", dt, "cpu tf " + k, n=0)
    ctx["Mc"] = None
    del Mc
    gc.collect()
    m["cpu_model_released"] = True
    # B1: generacion en GPU (honesto + 2 de muestreo por item) y comparacion byte a byte con la referencia CPU
    for fam in ("mem", "long"):
        bs = cfg["GEN_BATCH_MEM"] if fam == "mem" else cfg["GEN_BATCH_LONG"]
        for b in batches(fam, lambda it: bool(gen_rows_for(cfg, it, st.gen)) or "gencmp|" + it["key"] not in st.results, bs):
            guard("gen_" + fam)
            rows = [gen_rows_for(cfg, it, st.gen) for it in b]
            t0 = tclock(dev)
            if sum(len(r) for r in rows):
                for lb, v in gen_batch(Mg, cfg, b, rows):
                    st.gen[lb] = v
            dt = tclock(dev) - t0
            for it in b:
                g, r = st.gen["honest_int|" + it["key"]], st.gen["ref|" + it["key"]]
                st.results["gencmp|" + it["key"]] = {"fam": fam, "ids_equal": g["ids"] == r["ids"], "lh_equal": g["lh"] == r["lh"], "first_div": first_div(g["ids"], r["ids"])}
            if sum(len(r) for r in rows):
                st.results["tgen|" + b[0]["key"]] = {"fam": fam, "n": len(b), "rows": sum(len(r) for r in rows), "s": round(dt, 3)}
            tick("gen_" + fam, dt, "gen %s %s..%s (%d filas)" % (dev, b[0]["key"], b[-1]["key"], sum(len(r) for r in rows)), n=0)
    st.flush("B1_done", light=True)
    ok_gen = sum(1 for it in items if st.results.get("gencmp|" + it["key"], {}).get("ids_equal") and st.results["gencmp|" + it["key"]]["lh_equal"])
    st.log("B1: generacion en %s == referencia CPU (ids y hash de logits): %d de %d items" % (dev, ok_gen, len(items)))
    # B2: teacher forcing en GPU de las salidas honestas de la CPU y de las trampas
    sets = all_sets(cfg)
    full = {0, 1}
    hon_of = lambda k: st.gen["ref|" + k]["ids"]
    for it in items:
        if all("%s|%s" % (s, it["key"]) in st.results for s in sets):
            continue
        guard("tf_" + it["family"])
        cl = []
        for s in sets:
            if s == "honest_ref":
                cl.append(list(hon_of(it["key"])))
            elif s == "ctl_fp16":
                cl.append(list(claims["fp16"][it["key"]]))
            elif s.startswith("cheat_samp"):
                cl.append(st.gen[s + "|" + it["key"]]["ids"])
            else:
                cl.append(det_cheat(cfg, s, it, hon_of, items, vocab))
        t0 = tclock(dev)
        rr = int_tf_verify(Mg, it["ids"], cl, full, cfg["TF_CHUNK"])
        dt = tclock(dev) - t0
        hon = cl[0]
        ref = st.gen["ref|" + it["key"]]
        for s, c, r in zip(sets, cl, rr):
            rec = {"set": s, "item": it["key"], "family": it["family"], "G": it["G"], "accept": r["accept"], "first_mis": r["first_mis"],
                   "checked": r["checked"], "n_mis": r["n_mis"] if r["full"] else None, "same_as_honest": (c == hon) and s != "honest_ref",
                   "claim_sha16": sha256_bytes(jdump(c).encode())[:16]}
            if s == "honest_ref":
                rec["lh_equal_ref"] = r["lh"] == ref["lh"]
                rec["pred_equal_ref"] = r["pred"] == ref["ids"]
                rec["t_item"] = round(dt, 3)
            st.results["%s|%s" % (s, it["key"])] = rec
        tick("tf_" + it["family"], dt, "tf %s %s" % (dev, it["key"]), n=len(sets))
    st.flush("B2_done", light=True)
    # B2b: TF de una sola fila en GPU de los items con tiempo en CPU: mismo hash que la CPU y razon de tiempos
    for k in _flist(cfg["CPU_TIME_ITEMS"], str):
        it = next((i for i in items if i["key"] == k), None)
        if it is None or "gputf1|" + k in st.results or "ref|" + k not in st.gen:
            continue
        guard("gputf1")
        ref = st.gen["ref|" + k]
        t0 = tclock(dev)
        r = int_tf_verify(Mg, it["ids"], [ref["ids"]], {0}, cfg["TF_CHUNK"])[0]
        dt = tclock(dev) - t0
        st.results["gputf1|" + k] = {"fam": it["family"], "t": round(dt, 3), "accept": r["accept"], "lh_equal_ref": r["lh"] == ref["lh"], "lh": r["lh"]}
        tick("gputf1", dt, "gpu tf1 " + k, n=0)
    # B3: regeneracion en GPU sin lote (B=1): igual a la referencia CPU
    for k in _flist(cfg["REGEN_CHECK_ITEMS"], str):
        it = next((i for i in items if i["key"] == k), None)
        if it is None or "regen|" + k in st.results:
            continue
        guard("regen")
        t0 = tclock(dev)
        ids, hs = int_generate(Mg, [it["ids"]], it["G"], [None])
        ref = st.gen["ref|" + k]
        st.results["regen|" + k] = {"set": "regen", "item": k, "equal": ids[0] == ref["ids"] and hs[0] == ref["lh"], "t": round(tclock(dev) - t0, 3)}
        tick("regen", tclock(dev) - t0, "regen " + k, n=0)
    # B4: otro backend de GEMM y otra atencion entera en el dispositivo: mismo hash de logits
    if ctx["other"]:
        for k in _flist(cfg["XCHECK_ITEMS"], str):
            it = next((i for i in items if i["key"] == k), None)
            if it is None or "xcheck|" + k in st.results or "ref|" + k not in st.gen:
                continue
            guard("xcheck")
            t0 = tclock(dev)
            XT = min(int(cfg["XCHECK_TOKENS"]), it["G"])
            hid = st.gen["ref|" + k]["ids"][:XT]
            r_ref = int_tf_verify(Mg, it["ids"], [hid], {0}, XT)[0]
            keep = (Mg.mm, Mg.attn_mm)
            Mg.mm, Mg.attn_mm = IntMM(ctx["other"]), "i64e"
            r = int_tf_verify(Mg, it["ids"], [hid], {0}, XT)[0]
            Mg.mm, Mg.attn_mm = keep
            st.results["xcheck|" + k] = {"set": "xcheck", "item": k, "backend": ctx["other"] + "+attn_i64e", "equal": r["accept"] and r["lh"] == r_ref["lh"] and r["pred"] == r_ref["pred"],
                                         "t": round(tclock(dev) - t0, 3)}
            tick("xcheck", tclock(dev) - t0, "xcheck " + k, n=0)
    st.flush("B_done")

# ------------------------------------------------------------------ ETAPA C
def analyze_gpu(st, ctx):
    cfg = CONFIG
    items = ctx["items"]
    sets = all_sets(cfg)
    out = {"families": {}}
    def fam_items(fam):
        return [it for it in items if fam == "all" or it["family"] == fam]
    for fam in ("all", "mem", "long"):
        its = fam_items(fam)
        if not its:
            continue
        gc_ = [st.results.get("gencmp|" + it["key"]) for it in its]
        gc_ = [r for r in gc_ if r]
        hr = [st.results.get("honest_ref|" + it["key"]) for it in its]
        hr = [r for r in hr if r]
        ident = 0
        for it in its:
            g, h = st.results.get("gencmp|" + it["key"]), st.results.get("honest_ref|" + it["key"])
            if g and h and g["ids_equal"] and g["lh_equal"] and h["accept"] and h["lh_equal_ref"] and h["pred_equal_ref"]:
                ident += 1
        F = {"n_items": len(its),
             "gen": {"n": len(gc_), "ids_equal": sum(1 for r in gc_ if r["ids_equal"]), "lh_equal": sum(1 for r in gc_ if r["lh_equal"]),
                     "both": sum(1 for r in gc_ if r["ids_equal"] and r["lh_equal"])},
             "tf_honest": {"n": len(hr), "accept": sum(1 for r in hr if r["accept"]), "lh_equal": sum(1 for r in hr if r["lh_equal_ref"]),
                           "both": sum(1 for r in hr if r["accept"] and r["lh_equal_ref"] and r["pred_equal_ref"])},
             "identical_items": ident, "identical_fraction": round(ident / float(len(its)), 4), "sets": {}}
        for s in sets:
            rs = [st.results.get("%s|%s" % (s, it["key"])) for it in its]
            rs = [r for r in rs if r]
            if not rs:
                continue
            excl = sum(1 for r in rs if r["same_as_honest"])
            ev = [r for r in rs if not r["same_as_honest"]] if ROLE.get(s) is None else rs
            rej = [r for r in ev if not r["accept"]]
            row = {"n": len(rs), "excluded_same_as_honest": excl, "n_eval": len(ev), "rejected": len(rej),
                   "reject_rate": round(len(rej) / len(ev), 4) if ev else None,
                   "first_mis_mean": round(mean([r["first_mis"] for r in rej]), 2) if rej else None,
                   "checked_frac_mean": round(mean([r["checked"] / float(r["G"]) for r in ev]), 4) if ev else None}
            if s == "ctl_fp16" and all(r.get("n_mis") is not None for r in rs):
                row["tf_top1_agree_fp16_mean"] = round(mean([1 - r["n_mis"] / float(r["G"]) for r in rs]), 4)
            F["sets"][s] = row
        out["families"][fam] = F
    A = out["families"].get("all", {})
    out["identical_fraction"] = A.get("identical_fraction")
    out["gen"], out["tf_honest"], out["sets"] = A.get("gen"), A.get("tf_honest"), A.get("sets", {})
    h = out["sets"].get("honest_ref")
    out["honest_false_reject"] = None if not h else h["reject_rate"]
    cheats = [s for s in sets if ROLE.get(s) is None and s in out["sets"]]
    det = [out["sets"][s]["reject_rate"] for s in cheats if out["sets"][s]["reject_rate"] is not None]
    out["worst_cheat_detection"] = min(det) if det else None
    for kind in ("regen", "xcheck"):
        rs = [v for k, v in st.results.items() if k.startswith(kind + "|")]
        out[kind] = {"n": len(rs), "equal": sum(1 for r in rs if r["equal"])}
    # CPU de esta sesion vs GPU (mismo item, misma fila): hash de logits y tiempos
    cmp_ = []
    for k in _flist(cfg["CPU_TIME_ITEMS"], str):
        c, g = st.results.get("cputf|" + k), st.results.get("gputf1|" + k)
        if c and g:
            cmp_.append({"item": k, "cpu_s": c["t"], "gpu_s": g["t"], "lh_equal_cpu_gpu": c["lh"] == g["lh"], "cpu_accept": c["accept"], "gpu_accept": g["accept"],
                         "speedup": round(c["t"] / g["t"], 1) if g["t"] > 0 else None})
    out["cpu_vs_gpu_tf1"] = cmp_
    tm = {}
    for fam in ("mem", "long"):
        gen_r = [v for k, v in st.results.items() if k.startswith("tgen|") and v["fam"] == fam]
        cpu_r = [v for k, v in st.results.items() if k.startswith("tcpugen|") and v["fam"] == fam]
        tf_r = [st.results["honest_ref|" + it["key"]]["t_item"] for it in items if it["family"] == fam and "honest_ref|" + it["key"] in st.results and "t_item" in st.results["honest_ref|" + it["key"]]]
        tm[fam] = {"gpu_gen_s_per_item_3rows": round(sum(v["s"] for v in gen_r) / max(1, sum(v["n"] for v in gen_r)), 3) if gen_r else None,
                   "cpu_gen_s_per_item_1row": round(sum(v["s"] for v in cpu_r) / max(1, sum(v["n"] for v in cpu_r)), 3) if cpu_r else None,
                   "gpu_tf_s_per_item_%dsets" % len(sets): round(mean(tf_r), 3) if tf_r else None,
                   "cpu_tf_ref_s_per_item_v071": cfg["CPU_REF_S_MEM"] if fam == "mem" else cfg["CPU_REF_S_LONG"]}
    out["timing"] = tm
    return out

def run_main_gpu():
    global S
    S = State()
    S.claims_cache = None
    atexit.register(_atexit)
    try:
        signal.signal(signal.SIGTERM, _sigterm)
    except Exception:
        pass
    code = 0
    ctx = None
    try:
        ctx = stage_A_gpu(S)
        stage_B_gpu(S, ctx)
        S.manifest["stage"] = "C"
        S.log("== ETAPA C: identidad byte a byte, deteccion por trampa, tiempos e informe ==")
        S.analysis = analyze_gpu(S, ctx)
        frac = S.analysis.get("identical_fraction")
        gen_all = (S.analysis["gen"] or {}).get("both") == (S.analysis["gen"] or {}).get("n") and (S.analysis["gen"] or {}).get("n", 0) > 0
        S.check("C1_analysis", "C", "PASS", "conjuntos=%d" % len(S.analysis.get("sets", {})))
        S.check("C2_gpu_equals_cpu", "C", "PASS" if frac == 1.0 and gen_all else "WARN",
                "items identicos byte a byte (generacion y verificacion en %s == salidas honestas de la CPU): %s; generacion %s" % (ctx["dev"], frac, S.analysis["gen"]))
        S.manifest["status"] = "COMPLETE_PASS" if frac == 1.0 and gen_all else "COMPLETE_NOT_IDENTICAL"
    except StageAbort as e:
        S.log("ABORTA: %s" % e)
        S.manifest["status"] = "ABORTED_CHECK_" + str(e).split(":")[0]
        code = 2
    except TimeGuardStop as e:
        S.log("GUARDIAN DE TIEMPO: %s" % e)
        S.manifest["status"] = "PARTIAL_TIME_GUARD"
    except (KeyboardInterrupt, Interrupted) as e:
        S.log("INTERRUPCION: %r" % (e,))
        S.manifest["status"] = "PARTIAL_INTERRUPTED"
        code = 3
    except BaseException as e:
        S.log("ERROR: %s\n%s" % (e, traceback.format_exc()[-1800:]))
        S.manifest["status"] = "ERROR_" + type(e).__name__
        code = 4
    finally:
        try:
            if ctx is not None and S.analysis is None and S.results:
                try:
                    S.analysis = analyze_gpu(S, ctx)
                except BaseException as e2:
                    S.log("analisis parcial fallo: %s" % e2)
            S.flush("final")
            S.finalized = True
            emit_report(S)
        except BaseException as e3:
            print("fallo al finalizar: %r" % (e3,))
    return code

def emit_report(st):
    m = st.manifest
    a = st.analysis or {}
    di = m.get("device_info") or {}
    rep = {"v": VERSION, "nb": OUTNAME, "status": m.get("status"), "stage": m.get("stage"), "model": m["config"]["MODEL_ID"],
           "model_sha256_16": (m.get("model_sha256") or "")[:16], "format_sha16": (m.get("format_sha256") or "")[:16],
           "format_expected": m["config"]["EXPECT_FORMAT_SHA16"], "backend_gpu": m.get("backend_gpu"), "backend_cpu": m.get("backend_cpu"), "device": di.get("gpu_name", di.get("device")),
           "ref_mode": m.get("ref_mode"), "claims_sha256_16": CLAIMS_SHA256[:16],
           "done": "%d/%d" % (sum(1 for k in st.results if "|" in k and k.split("|")[0] in all_sets(CONFIG)), m.get("tasks_total", 0)),
           "last": m.get("last_item"), "checks": {c["id"]: c["status"] for c in st.checks},
           "fails": [c["id"] + ":" + c["detail"][:200] for c in st.checks if c["status"] in ("FAIL", "WARN")],
           "elapsed_h": round(elapsed_h(), 3), "cumulative_compute_h": round(m.get("cumulative_compute_s", 0) / 3600, 3), "resumes": m.get("resume_count", 0),
           "env": m["versions"].get("env_short") if m.get("versions") else None,
           "identical_fraction": a.get("identical_fraction"), "gen": a.get("gen"), "tf_honest": a.get("tf_honest"),
           "honest_false_reject": a.get("honest_false_reject"), "worst_cheat_detection": a.get("worst_cheat_detection"),
           "detection": {s: v["reject_rate"] for s, v in (a.get("sets") or {}).items()}, "regen": a.get("regen"), "xcheck": a.get("xcheck"),
           "cpu_vs_gpu_tf1": a.get("cpu_vs_gpu_tf1"), "timing": a.get("timing"), "analysis": a}
    lines = ["NINT verificacion cruzada v%s DEFENSA 1 en GPU (formato entero NI-INT v1: mismos bytes que en CPU?) | status=%s | etapa=%s | modelo=%s | dispositivo=%s | GEMM GPU=%s CPU=%s | referencia=%s" % (
                 VERSION, rep["status"], rep["stage"], rep["model"], rep["device"], rep["backend_gpu"], rep["backend_cpu"], rep["ref_mode"]),
             "tareas %s | horas sesion %.2f | horas computo %.2f | reanudaciones %s | formato %s (esperado %s)" % (rep["done"], rep["elapsed_h"], rep["cumulative_compute_h"], rep["resumes"],
                                                                                          rep["format_sha16"], rep["format_expected"])]
    for fam, F in (a.get("families") or {}).items():
        lines.append("[%s] items %d | identicos byte a byte (gen + TF): %d (%.4f) | generacion GPU == CPU: %s | TF GPU de salidas CPU: %s" % (
            fam, F["n_items"], F["identical_items"], F["identical_fraction"], F["gen"], F["tf_honest"]))
    if a:
        lines.append("rechazo por conjunto (exacto): %s" % " ".join("%s=%s" % (s.replace("cheat_", ""), "-" if v["reject_rate"] is None else "%.3f" % v["reject_rate"]) for s, v in (a.get("sets") or {}).items()))
        lines.append("regeneracion GPU sin lote: %s | otro backend GEMM + otra atencion: %s | CPU vs GPU TF 1 fila: %s" % (a.get("regen"), a.get("xcheck"), a.get("cpu_vs_gpu_tf1")))
        lines.append("tiempos (s por item): %s" % a.get("timing"))
    if rep["fails"]:
        lines.append("avisos/fallos: " + " | ".join(rep["fails"]))
    print_compact(st, rep, ("v", "nb", "status", "stage", "done", "device", "backend_gpu", "backend_cpu", "ref_mode", "format_sha16", "checks", "fails", "elapsed_h", "cumulative_compute_h", "resumes",
                            "identical_fraction", "gen", "tf_honest", "honest_false_reject", "worst_cheat_detection", "detection", "regen", "xcheck", "cpu_vs_gpu_tf1", "timing"), "\n".join(lines))

def main():
    return run_main_gpu()


