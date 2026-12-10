const chainId = "nint-local-1";
const nint = {coinDenom:"NINT",coinMinimalDenom:"unint",coinDecimals:0};
const byId = (id) => document.getElementById(id);
const form = byId("send");
const registration = byId("register");
const binding = byId("bind-auditor");
const status = document.querySelector("output");
const b64 = (value) => btoa(String.fromCharCode(...value));
const decode = (value) => Uint8Array.from(atob(value), char => char.charCodeAt(0));
let account;

const chainInfo = {
  chainId, chainName:"NINT Local", rpc:location.protocol==="https:" ? location.origin+"/rpc" : "http://127.0.0.1:27657", rest:location.origin,
  bip44:{coinType:118},
  bech32Config:{bech32PrefixAccAddr:"cosmos",bech32PrefixAccPub:"cosmospub",
    bech32PrefixValAddr:"cosmosvaloper",bech32PrefixValPub:"cosmosvaloperpub",
    bech32PrefixConsAddr:"cosmosvalcons",bech32PrefixConsPub:"cosmosvalconspub"},
  currencies:[nint],feeCurrencies:[{...nint,gasPriceStep:{low:0,average:0,high:0}}],
  stakeCurrency:nint,features:[],
};
async function api(path, payload) {
  const response = await fetch(path,payload ? {
    method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload),
  } : {cache:"no-store"});
  const data = await response.json();
  if (!response.ok) throw Error(data.error ?? data.message ?? "Error de la devnet.");
  return data;
}

async function showBalance() {
  const result=await api("/cosmos/bank/v1beta1/balances/"+account.bech32Address+"/by_denom?denom=unint");
  byId("account").textContent=account.bech32Address+" · "+(result.balance?.amount ?? "0")+" NINT";
}

async function showReferral() {
  const info = await api("/wallet/referral?account=" + encodeURIComponent(account.bech32Address));
  byId("referral").hidden = false;
  registration.hidden = info.locked;
  byId("referral-state").textContent = info.inviter ? "Invitador registrado: " + info.inviter :
    info.locked ? "Esta cuenta ya recibió recompensas." : "Todavía no tienes invitador.";
}

byId("connect").onclick=async()=>{
  try {
    if (!window.keplr) throw Error("Abre esta página en el navegador de Keplr Mobile o en un navegador con la extensión Keplr.");
    await window.keplr.experimentalSuggestChain(chainInfo);
    await window.keplr.enable(chainId);
    account=await window.keplr.getKey(chainId);
    await showBalance();
    form.hidden=false;
    binding.hidden=false;
    await showReferral();
    status.textContent="";
  } catch(error) {status.textContent=error.message;}
};

function bytesField(index,data) {
  const out=[(index<<3)|2];
  let length=data.length;
  while (length>127) {out.push((length&127)|128);length>>>=7;}
  out.push(length);
  return [...out,...data];
}

async function signAndSend(path, value) {
  const prepared = await api(path, {...value,PublicKey:b64(account.pubKey)});
  if (prepared.chainId !== chainId) throw Error("Red inesperada.");
  const body = decode(prepared.bodyBytes);
  const auth = decode(prepared.authInfoBytes);
  const {signed,signature} = await window.keplr.signDirect(chainId,account.bech32Address,
    {chainId,bodyBytes:body,authInfoBytes:auth,accountNumber:BigInt(prepared.accountNumber)},
    {preferNoSetFee:true,preferNoSetMemo:true});
  if (signed.chainId!==chainId || b64(signed.bodyBytes)!==b64(body) ||
      b64(signed.authInfoBytes)!==b64(auth) || BigInt(signed.accountNumber)!==BigInt(prepared.accountNumber)) {
    throw Error("La wallet modificó la transacción preparada.");
  }
  const raw=[...bytesField(1,body),...bytesField(2,auth),...bytesField(3,decode(signature.signature))];
  return await api("/wallet/broadcast",{TxBytes:b64(raw)});
}

function onSubmit(target, action) {
  target.onsubmit = async (event) => {
    event.preventDefault();
    const buttons = [form,registration,binding].map(f => f.querySelector("button"));
    if (buttons.some(button => button.disabled)) return;
    buttons.forEach(button => {button.disabled=true;});
    try {
      const result = await action();
      status.textContent="Confirmada en bloque "+result.height+" · "+result.hash;
      await Promise.all([showBalance(), showReferral()]);
    } catch(error) {status.textContent=error.message;}
    finally {buttons.forEach(button=>{button.disabled=false;});}
  };
}

onSubmit(form, () => signAndSend("/wallet/prepare", {
  From:account.bech32Address,To:byId("destination").value.trim(),Amount:byId("amount").value,
}));
onSubmit(registration, () => signAndSend("/wallet/prepare-referral", {
  Invited:account.bech32Address,Inviter:byId("inviter").value.trim(),
}));

onSubmit(binding, () => {
  const proof = byId("proof").value.replace(/\s/g,"");
  if (!/^[a-f0-9]{64}\.[a-f0-9]{128}$/.test(proof)) throw Error("Comprobante incompleto.");
  const [AuditKey, Proof] = proof.split(".");
  return signAndSend("/wallet/prepare-binding", {Account:account.bech32Address,AuditKey,Proof});
});
