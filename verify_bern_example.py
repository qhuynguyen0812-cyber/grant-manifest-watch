"""Compare the demo's recorded BERN fee policy with two later finalized transactions."""
import json
from collections import Counter
from decimal import Decimal
from pathlib import Path

from grantwatch import verify_bundle
from policy import TOKEN22, inspect
from sources import MAINNET, rpc
from strict_json import read_json

ROOT = Path(__file__).resolve().parent
SIGNATURES = (
    "5XUswTJ8a8v7PLXCewHjK5LBdk6fK3uS3iH5ZVKgQH45F3Lz93EsRdgvp8JbNEzW3gAfP7MWPoPZJELXoSreCC3c",
    "JjATa6c8aZ9cxr8nZrJc7EjEtLm8Cf4Es4zpeh8r9jSbtLZShqrSzWK4Fka8BdtEvdnBf7gRA23LbUwrvRbzqZz",
)


def compare(signature, tx, row, snapshot):
    if (tx is None or tx["meta"]["err"] is not None or tx["transaction"]["signatures"][0] != signature
            or tx["slot"] <= snapshot["chain"]["slot"]):
        raise ValueError("Expected the selected successful transaction after the fee observation.")
    message, meta = tx["transaction"]["message"], tx["meta"]
    keys = [k["pubkey"] for k in message["accountKeys"]]
    mint = row["mint"]

    def balances(items):
        return {keys[b["accountIndex"]]: int(b["uiTokenAmount"]["amount"]) for b in items
                if b["mint"] == mint and b["programId"] == TOKEN22}

    before, after = balances(meta["preTokenBalances"]), balances(meta["postTokenBalances"])
    instructions = list(message["instructions"])
    for group in meta["innerInstructions"]:
        instructions.extend(group["instructions"])

    predicted = Counter()
    transfers = []
    for ix in instructions:
        parsed = ix.get("parsed")
        if ix["programId"] != TOKEN22 or not isinstance(parsed, dict):
            continue
        info = parsed["info"]
        if parsed["type"] != "transferChecked" or info["mint"] != mint:
            continue
        token = info["tokenAmount"]
        gross = int(token["amount"])
        quantity = format(Decimal(gross).scaleb(-token["decimals"]), "f")
        decision = inspect({**row, "tokens": quantity}, snapshot)
        if decision.get("gross_units") != str(gross) or decision["decimals"] != token["decimals"]:
            raise ValueError("Mint precision or gross amount differs from the archived observation.")
        fee = int(decision["fee_units"])
        predicted[info["source"]] -= gross
        predicted[info["destination"]] += gross - fee
        transfers.append({"source": info["source"], "destination": info["destination"],
                          "gross_units": str(gross), "predicted_fee_units": str(fee)})

    if not transfers or not predicted.keys() <= (before.keys() | after.keys()):
        raise ValueError("Missing transfers or token balance evidence.")
    deltas = []
    for key in sorted(before.keys() | after.keys()):
        observed = after.get(key, 0) - before.get(key, 0)
        if predicted[key] != observed:
            raise ValueError(f"Balance change differs for {key}: predicted {predicted[key]}, observed {observed}")
        deltas.append({"account": key, "predicted_units": str(predicted[key]), "observed_units": str(observed)})
    return {"signature": signature, "slot": tx["slot"], "transfers": transfers, "account_deltas": deltas}


def main():
    bundle = read_json((ROOT / "demo/observation.json").read_bytes())
    verify_bundle(bundle)
    evidence = bundle["evidence"]
    row = next(r for r in evidence["manifest"]["grants"] if r["id"] == "zero-fee-award")
    snapshot = evidence["snapshot"]
    if rpc("getGenesisHash", []) != MAINNET or snapshot["chain"]["genesis"] != MAINNET:
        raise ValueError("Expected Solana mainnet for both observations.")
    results = []
    for sig in SIGNATURES:
        tx = rpc("getTransaction", [sig, {"commitment": "finalized", "encoding": "jsonParsed",
                                          "maxSupportedTransactionVersion": 1}])
        results.append(compare(sig, tx, row, snapshot))
    print(json.dumps({"mint": row["mint"], "bundle_sha256": bundle["sha256"],
                      "observation_slot": snapshot["chain"]["slot"], "transactions": results}, indent=2))


if __name__ == "__main__":
    main()
