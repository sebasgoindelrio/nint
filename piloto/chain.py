"""Replay an ordered export of finalized NINT epochs from genesis."""

import argparse
import json
from pathlib import Path

from nint_signed_epoch import Rejected, SignedEpoch, epoch_credits


def replay(epochs):
    previous = "0" * 64
    network = None
    balances = {}
    summaries = []
    asset_balances = {}
    for height, entry in enumerate(epochs, 1):
        manifest = entry["manifest"]
        if height == 1:
            network = manifest["network"]
        if (manifest["network"] != network or manifest["epoch"] != height
                or manifest["previous"] != previous):
            raise Rejected("invalid epoch link")
        ledger = SignedEpoch(manifest)
        for delivery in entry["deliveries"]:
            if ledger.submit(delivery) != "accepted":
                raise Rejected("duplicate delivery in canonical journal")
        state = ledger.finalize()
        previous = state["history_sha256"]
        credits = epoch_credits(state)
        asset = state.get("emission", {}).get("asset_id")
        if asset is None:
            destination = balances
        else:
            destination = asset_balances.setdefault(asset, {})
        for node, amount in credits.items():
            destination[node] = destination.get(node, 0) + amount
        summaries.append({"epoch": height, "history_sha256": previous, "credits": credits,
                          "missing": sum(item.get("status") == "missing" for item in state["outcomes"])})
    result = {"epochs": summaries, "chain_tip": previous, "balances": balances}
    if asset_balances:
        result["assets"] = {
            asset: {"balances": holders, "total_issued": sum(holders.values())}
            for asset, holders in asset_balances.items()
        }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("journal", type=Path)
    args = parser.parse_args()
    data = json.loads(args.journal.read_text(encoding="utf-8"))
    result = replay(data["epochs"])
    if result != data["result"]:
        raise SystemExit("Replay differs from the advertised state")
    print(json.dumps(result, indent=2, sort_keys=True))
