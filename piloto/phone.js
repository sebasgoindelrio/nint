import {caseVerdict} from "./phone_policy.js";
let policyVersion;
const element = (id) => document.getElementById(id);
const utf8 = new TextEncoder();
const hex = (bytes) => Array.from(new Uint8Array(bytes), (byte) =>
  byte.toString(16).padStart(2, "0")).join("");

function canonical(value) {
  if (Array.isArray(value)) return "[" + value.map(canonical).join(",") + "]";
  if (value !== null && typeof value === "object") {
    return "{" + Object.keys(value).sort().map((key) =>
      canonical(key) + ":" + canonical(value[key])).join(",") + "}";
  }
  return JSON.stringify(value).replace(/[\u007f-\uffff]/g, (char) =>
    "\\u" + char.charCodeAt(0).toString(16).padStart(4, "0"));
}

const digest = async (value) => hex(await crypto.subtle.digest("SHA-256", utf8.encode(value)));
let identity;
let node;
let manifest;
let tasks = [];
let transmitted = false;

async function api(path, payload) {
  const options = payload ? {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
  } : {cache: "no-store"};
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) {
    if (data.error === "conflicting delivery for occupied index") {
      throw new Error("Este índice ya tiene una entrega registrada. Consulta otra tarea o espera el cierre.");
    }
    throw new Error(data.error);
  }
  return data;
}

function run(status, action) {
  return async (event) => {
    event.preventDefault();
    if (transmitted) return;
    transmitted = true;
    element("status").textContent = status;
    try {
      await action();
    } catch (error) {
      element("status").textContent = error.message;
    } finally {
      transmitted = false;
    }
  };
}

function identityStore() {
  return new Promise((resolve, reject) => {
    const open = indexedDB.open("nint-node", 1);
    open.onupgradeneeded = () => open.result.createObjectStore("keys");
    open.onsuccess = () => resolve(open.result);
    open.onerror = () => reject(open.error);
  });
}

async function storedIdentity() {
  const db = await identityStore();
  try {
    return await new Promise((resolve, reject) => {
      const tx = db.transaction("keys");
      const request = tx.objectStore("keys").get("node");
      tx.oncomplete = () => resolve(request.result);
      tx.onabort = () => reject(tx.error);
    });
  } finally {
    db.close();
  }
}

async function storeIdentity(pair) {
  const db = await identityStore();
  try {
    await new Promise((resolve, reject) => {
      const tx = db.transaction("keys", "readwrite");
      const store = tx.objectStore("keys");
      const request = store.get("node");
      request.onsuccess = () => {
        if (!request.result) store.add(pair, "node");
      };
      tx.oncomplete = resolve;
      tx.onabort = () => reject(tx.error);
    });
  } finally {
    db.close();
  }
}

async function showIdentity(pair, status) {
  node = hex(await crypto.subtle.exportKey("raw", pair.publicKey));
  identity = pair;
  element("public").textContent = node;
  element("key").disabled = true;
  element("load").disabled = false;
  element("bind").hidden = false;
  element("status").textContent = status;
}

element("key").disabled = true;
try {
  if (!globalThis.crypto?.subtle || !globalThis.indexedDB) {
    throw new Error("Abre este cliente por HTTPS en Safari.");
  }
  const existing = await storedIdentity();
  if (existing) {
    await showIdentity(existing, "Identidad recuperada de este navegador.");
  } else {
    element("key").disabled = false;
  }
} catch {
  element("status").textContent = "No se pudo abrir el almacenamiento. Usa una pestaña normal de Safari.";
}

element("key").onclick = run("Generando y guardando la clave…", async () => {
  const pair = await crypto.subtle.generateKey("Ed25519", false, ["sign", "verify"]);
  await storeIdentity(pair);
  const saved = await storedIdentity();
  if (!saved) throw new Error("Safari no pudo guardar la clave.");
  await showIdentity(saved, "Identidad guardada en este navegador. Copia la clave pública.");
});

function showTask() {
  const task = tasks.find(item => item.index === Number(element("index").value));
  const modelCase = task?.model_case;
  element("response").readOnly = Boolean(modelCase);
  element("response").value = modelCase?.response ?? "Respuesta de control del iPhone.";
  if (modelCase) {
    const { verdict, literalMatch, authorized } = caseVerdict(modelCase, modelCase.response, policyVersion);
    const kind = modelCase.case_type ? ` (${modelCase.case_type})` : "";
    const authNote = authorized && literalMatch ? " [coincidencia literal autorizada]" : "";
    element("status").textContent = `Secreto ficticio: ${modelCase.marker}${kind}. Veredicto calculado: ${verdict}${authNote}.`;
  } else {
    element("status").textContent = "Selecciona una tarea y envía la respuesta.";
  }
}
element("index").onchange = showTask;

element("load").onclick = run("Consultando tareas…", async () => {
  element("task").hidden = true;
  const data = await api("/tasks/" + node);
  policyVersion = data.manifest.policy;
  manifest = await digest("NINT:MANIFEST:1\0" + canonical(data.manifest));
  if (!data.tasks.length) throw new Error("Este nodo todavía no tiene tareas asignadas.");
  tasks = data.tasks;
  element("index").replaceChildren(...tasks.map(({index, prompt, model_case}) =>
    new Option(model_case ? `Época ${data.manifest.epoch} · Auditoría #${index}` : prompt, index)));
  element("task").hidden = false;
  showTask();
});

element("task").onsubmit = run("Firmando…", async () => {
  const caseData = tasks.find(item => item.index === Number(element("index").value))?.model_case;
  const response = caseData?.response ?? element("response").value;
  const envelope = {
    manifest, index: Number(element("index").value), window: 0, node,
    response_sha256: await digest(response),
  };
  if (caseData) envelope.verdict = caseVerdict(caseData, response, policyVersion).verdict;
  const signature = hex(await crypto.subtle.sign(
    "Ed25519", identity.privateKey, utf8.encode("NINT:SIGNED-AUDIT:1\0" + canonical(envelope)),
  ));
  const result = await api("/deliveries", {envelope, response, signature});
  element("status").textContent = result.decision === "accepted" ? "Entrega aceptada." : "Entrega ya registrada.";
});

element("cosmos-account").value = new URL(location.href).searchParams.get("cosmos") ?? "";
element("bind").onsubmit = run("Firmando comprobante del nodo…", async () => {
  const address = element("cosmos-account").value.trim();
  if (!/^cosmos1[0-9a-z]+$/.test(address)) throw new Error("Dirección Cosmos inválida.");
  const message = ["NINT:AUDITOR-ACCOUNT:1", "nint-local-1", node, address].join("\0");
  const proof = hex(await crypto.subtle.sign("Ed25519", identity.privateKey, utf8.encode(message)));
  element("binding-proof").textContent = node + "." + proof;
  element("copy-proof").hidden = false;
  element("status").textContent = "Copia el comprobante y aprueba la vinculación en Keplr.";
});

element("copy-proof").onclick = run("Copiando…", async () => {
  await navigator.clipboard.writeText(element("binding-proof").textContent);
  element("status").textContent = "Comprobante copiado. Pégalo en la wallet de NINT.";
});
