"""Read NINT balances and supply through the local CometBFT RPC."""

import argparse
import base64
import json
from urllib.request import Request, urlopen


def field(number, text):
    raw = text.encode("ascii")
    if len(raw) >= 128:
        raise ValueError("field exceeds supported query length")
    return bytes((number << 3 | 2, len(raw))) + raw


def read_fields(raw):
    def varint(offset):
        value = 0
        for shift in range(0, 70, 7):
            byte = raw[offset]
            offset += 1
            value |= (byte & 127) << shift
            if byte < 128:
                return value, offset
        raise ValueError("invalid protobuf varint")

    offset = 0
    while offset < len(raw):
        tag, offset = varint(offset)
        if tag & 7 != 2:
            raise ValueError("unexpected protobuf field type")
        length, offset = varint(offset)
        end = offset + length
        if end > len(raw):
            raise ValueError("truncated protobuf field")
        yield tag >> 3, raw[offset:end]
        offset = end


def call(url, method, params):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    req = Request(url, data=payload.encode(), headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=5) as response:
        body = json.load(response)
    if "error" in body:
        raise ValueError(body["error"])
    return body["result"]


def amount(url, method, request):
    response = call(url, "abci_query", {
        "path": "/cosmos.bank.v1beta1.Query/" + method, "data": request.hex(),
    })["response"]
    if response["code"]:
        raise ValueError(response["log"])
    outer = dict(read_fields(base64.b64decode(response["value"])))
    coin = dict(read_fields(outer[1]))
    if coin[1] != b"unint":
        raise ValueError("unexpected denomination")
    return int(coin[2])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rpc", default="http://127.0.0.1:27657")
    parser.add_argument("accounts", nargs="+")
    args = parser.parse_args()
    balances = {account: amount(args.rpc, "Balance", field(1, account) + field(2, "unint"))
                for account in args.accounts}
    supply = amount(args.rpc, "SupplyOf", field(1, "unint"))
    print(json.dumps({"denom": "unint", "balances": balances, "supply": supply}, indent=2))


if __name__ == "__main__":
    main()
