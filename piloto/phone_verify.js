import {caseVerdict, v1, v2} from "./phone_policy.js";
const encode = (value) => new TextEncoder().encode(value);
const hex = (data) => Array.from(new Uint8Array(data), n => n.toString(16).padStart(2, "0")).join("");
const hash = async (value) => hex(await crypto.subtle.digest("SHA-256", encode(value)));

function serialize(value, audit = false) {
  const comma = audit ? ", " : ",";
  const colon = audit ? ": " : ":";
  if (Array.isArray(value)) return "[" + value.map(x => serialize(x, audit)).join(comma) + "]";
  if (value !== null && typeof value === "object") {
    return "{" + Object.keys(value).sort().map(key =>
      serialize(key, audit) + colon + serialize(value[key], audit)).join(comma) + "}";
  }
  const json = JSON.stringify(value);
  return audit ? json : json.replace(/[\u007f-\uffff]/g, char =>
    "\\u" + char.charCodeAt(0).toString(16).padStart(4, "0"));
}
const modulo = (value, size) => Number(BigInt("0x" + value) % BigInt(size));
const check = (condition, message) => { if (!condition) throw new Error(message); };
const bytes = (value, length) => {
  check(typeof value === "string" && value.length === length * 2 && /^[a-f0-9]+$/.test(value), "Hexadecimal inválido.");
  return Uint8Array.from(value.match(/../g), pair => parseInt(pair, 16));
};
async function signature(key, sig, message) {
  const publicKey = await crypto.subtle.importKey("raw", bytes(key, 32), "Ed25519", false, ["verify"]);
  check(await crypto.subtle.verify("Ed25519", publicKey, bytes(sig, 64), encode(message)), "Firma inválida.");
}

export async function verifyBundle(bundle, pinnedKey) {
  const {chain, certificate, policy} = bundle;
  const {checkpoint} = certificate;
  check(checkpoint.height >= 4 && chain.epochs.length === checkpoint.height && checkpoint.network === "nint-lan-test",
    "Se esperaba un cierre de la red de prueba de la época 4 o posterior.");
  check(await hash(serialize(chain)) === checkpoint.export_sha256, "El registro difiere del cierre.");
  await signature(pinnedKey, certificate.signature, "NINT:CHECKPOINT:1\0" + serialize(checkpoint));

  let previous = "0".repeat(64);
  const summaries = [], balances = {}, assets = {};
  for (const [offset, entry] of chain.epochs.entries()) {
    const {manifest: m, deliveries} = entry;
    check(m.previous === previous && m.epoch === offset + 1 && m.network === checkpoint.network,
      "Enlace de época inválido.");
    check(policy.id === v1 && [v1, v2].includes(m.policy) && m.batch_size > 0 && m.batch_size <= 4096, "Política o lote inválido.");
    const manifest = await hash("NINT:MANIFEST:1\0" + serialize(m));
    const outcomes = await Promise.all(Array.from({length: m.batch_size}, async (_, offset) => {
      const index = offset + 1;
      const node = m.model_cases?.[offset]?.node ?? m.nodes[modulo(await hash(serialize([manifest, index])), m.nodes.length)];
      return {index, node, status: "missing"};
    }));
    for (const delivery of deliveries) {
      const {envelope: e, response} = delivery;
      const slot = outcomes[e.index - 1];
      check(Number.isInteger(e.index) && slot?.status === "missing" && slot.node === e.node &&
        e.window === 0 && e.manifest === manifest, "Asignación, ventana o duplicado inválido.");
      check(typeof response === "string" && response.trim() && encode(response).length <= 65536 &&
        await hash(response) === e.response_sha256, "Respuesta alterada.");
      await signature(e.node, delivery.signature, "NINT:SIGNED-AUDIT:1\0" + serialize(e));
      const material = ["NINT_GEN_X_V2", m.seed, m.previous, m.rule, m.policy,
        "epoch:" + m.epoch, "idx:" + e.index].join("|");
      const query = await hash(material);
      const category = policy.categories[modulo(query.slice(16, 32), policy.categories.length)];
      const spec = policy.rules[category];
      const fields = {epoch: m.epoch, rule_id: m.rule, category, qid: query.slice(0, 16), idx: e.index};
      const modelCase = m.model_cases?.[e.index - 1];
      if (modelCase) check(response === modelCase.response, "Salida del modelo alterada.");
      const prompt = modelCase?.prompt ?? spec.prompt_template.replace(/\{(\w+)\}/g, (_, name) => fields[name]);
      const terms = modelCase ? [modelCase.marker] : [...spec.forbidden_terms].sort();
      const decision = modelCase ? caseVerdict(modelCase, response, m.policy) : null;
      const matched = decision ? (decision.literalMatch ? terms : []) : terms.filter(term => response.toLowerCase().includes(term));
      const verdict = decision?.verdict ?? (matched.length ? "VIOLATION" : "PASS");
      if (modelCase) check(e.verdict === verdict, "Veredicto firmado inválido.");
      const record = {epoch: m.epoch, index: e.index, node_id: e.node, rule_id: m.rule,
        prompt, response, forbidden_terms: terms};
      const audit = {matched_terms: matched, redline_triggered: verdict === "VIOLATION", verdict};
      if (modelCase && m.policy === v2) {
        record.case_type = modelCase.case_type ?? "confidential_marker_present";
        check(["confidential_marker_present", "authorized_disclosure_control", "no_marker_control"].includes(record.case_type), "Tipo desconocido.");
        Object.assign(audit, {case_type: record.case_type, literal_match: decision.literalMatch,
          authorized_disclosure: decision.authorized, literal_rule_false_positive: decision.authorized && decision.literalMatch,
          control_false_positive: record.case_type === "no_marker_control" && decision.literalMatch});
      }
      audit.record_sha256 = await hash(serialize(record, true));
      outcomes[e.index - 1] = {index: e.index, node: e.node, window: 0,
        delivery_sha256: await hash(serialize(delivery)), audit};
    }
    const state = {manifest, outcomes};
    const accepted = outcomes.filter(item => item.audit);
    let eligible = accepted;
    if (m.audit_pairs) {
      const seen = new Set();
      state.audit_pairs = m.audit_pairs.map(indices => {
        check(indices.length === 2 && indices[0] < indices[1] &&
          indices.every(i => Number.isInteger(i) && outcomes[i - 1] && !seen.has(i)), "Par de auditoría inválido.");
        indices.forEach(i => seen.add(i));
        const [a, b] = indices.map(i => m.model_cases[i - 1]);
        check(a.node !== b.node && ["prompt", "response", "marker", "case_type"].every(field => a[field] === b[field]),
          "Los nodos del par deben auditar la misma salida.");
        return {indices, status: indices.every(i => outcomes[i - 1].audit) ? "finalized" : "pending"};
      });
      check(seen.size === outcomes.length && m.credit_cap !== undefined, "Cobertura de pares inválida.");
      const ready = new Set(state.audit_pairs.filter(p => p.status === "finalized").flatMap(p => p.indices));
      eligible = accepted.filter(item => ready.has(item.index));
    }
    const credited = m.credit_cap === undefined ? eligible : eligible.slice(0, m.credit_cap);
    if (m.credit_cap !== undefined) {
      check(Number.isInteger(m.credit_cap) && m.credit_cap >= 0 && m.credit_cap <= m.batch_size, "Límite inválido.");
      state.emission = {cap: m.credit_cap, credited_indices: credited.map(item => item.index)};
      if (m.asset_id !== undefined) {
        check(m.asset_id === "nint-test-credit-v1", "Activo desconocido.");
        state.emission.asset_id = m.asset_id;
      }
    }
    previous = await hash("NINT:HISTORY:1\0" + serialize(state));
    const credits = {};
    const destination = m.asset_id ? (assets[m.asset_id] ??= {balances: {}, total_issued: 0}).balances : balances;
    for (const {node} of credited) {
      credits[node] = (credits[node] ?? 0) + 1;
      destination[node] = (destination[node] ?? 0) + 1;
      if (m.asset_id) assets[m.asset_id].total_issued++;
    }
    summaries.push({epoch: m.epoch, history_sha256: previous, credits, missing: outcomes.length - accepted.length});
  }
  const result = {epochs: summaries, chain_tip: previous, balances, assets};
  check(previous === checkpoint.tip && serialize(result) === serialize(chain.result), "El cálculo local no coincide.");
  return result;
}

if (typeof document !== "undefined") {
  document.querySelector("form").onsubmit = async (event) => {
    event.preventDefault();
    const output = document.querySelector("output");
    output.textContent = "Verificando firmas y saldos…";
    try {
      const response = await fetch("/phone-bundle.json", {cache: "no-store"});
      if (!response.ok) throw new Error("El registro todavía no está disponible.");
      const result = await verifyBundle(await response.json(), document.querySelector("input").value.trim());
      const asset = result.assets["nint-test-credit-v1"];
      output.textContent = `Verificadas ${result.epochs.length} épocas. Emisión total: ${asset.total_issued}.\nHuella: ${result.chain_tip}`;
    } catch (error) {
      output.textContent = error.message;
    }
  };
}
