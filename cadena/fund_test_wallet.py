"""Transfer a small amount from a local disposable devnet key to a test wallet."""

import argparse
import base64
import json
from pathlib import Path
from urllib.request import Request, urlopen

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils

URL = "http://127.0.0.1:1317"
ORDER = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141


def varint(n):
    result = bytearray()
    while n >= 128:
        result.append((n & 127) | 128)
        n >>= 7
    result.append(n)
    return bytes(result)


def field(index, data):
    return bytes((index * 8 + 2,)) + varint(len(data)) + data


def post(path, payload):
    data = json.dumps(payload).encode()
    with urlopen(Request(URL + path, data=data, headers={"Content-Type": "application/json"}),
                 timeout=25) as response:
        return json.load(response)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--key", required=True, type=Path)
    parser.add_argument("--from", dest="sender", required=True)
    parser.add_argument("--to", required=True)
    args = parser.parse_args()
    key = ec.derive_private_key(int.from_bytes(args.key.read_bytes(), "big"), ec.SECP256K1())
    public = key.public_key().public_bytes(serialization.Encoding.X962,
                                           serialization.PublicFormat.CompressedPoint)
    prepared = post("/wallet/prepare", {
        "From":args.sender, "To":args.to, "Amount":"1",
        "PublicKey":base64.b64encode(public).decode(),
    })
    if prepared["chainId"] != "nint-local-1":
        raise ValueError("unexpected target chain")
    body, auth = (base64.b64decode(prepared[k]) for k in ("bodyBytes", "authInfoBytes"))
    account = int(prepared["accountNumber"])
    document = field(1, body) + field(2, auth) + field(3, b"nint-local-1")
    if account:
        document += b"\x20" + varint(account)
    der = key.sign(document, ec.ECDSA(hashes.SHA256()))
    r, s = utils.decode_dss_signature(der)
    signature = r.to_bytes(32, "big") + min(s, ORDER-s).to_bytes(32, "big")
    raw = field(1, body) + field(2, auth) + field(3, signature)
    print(json.dumps(post("/wallet/broadcast", {"TxBytes":base64.b64encode(raw).decode()})))


if __name__ == "__main__":
    main()
