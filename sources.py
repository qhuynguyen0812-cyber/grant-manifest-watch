"""Collect a self-contained public snapshot. Reads only; no wallet integration."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from decimal import Decimal
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from strict_json import read_json

CG = "https://api.coingecko.com/api/v3"
CG_PRO = "https://pro-api.coingecko.com/api/v3"
RPC = "https://api.mainnet-beta.solana.com"
MAINNET = "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d"
BASE58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def mint_address(value):
    if not isinstance(value, str) or not 32 <= len(value) <= 44 or any(c not in BASE58 for c in value):
        return False
    number = 0
    for c in value:
        number = number * 58 + BASE58.index(c)
    return len(value) - len(value.lstrip("1")) + (number.bit_length() + 7) // 8 == 32


class DirectHTTP(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


DIRECT = build_opener(DirectHTTP)


def fetch(url, payload=None, headers=None):
    data = json.dumps(payload).encode() if payload is not None else None
    request = Request(url, data=data, headers={"User-Agent": "GrantManifestWatch/1", **(headers or {})})
    try:
        with DIRECT.open(request, timeout=12) as response:
            return read_json(response.read(), parse_float=Decimal)
    except HTTPError as error:
        raise ValueError(f"HTTP {error.code}") from error
    except (OSError, HTTPException) as error:
        raise ValueError("source unavailable") from error


def rpc(method, params):
    reply = fetch(RPC, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                  {"Content-Type": "application/json"})
    if "result" not in reply:
        raise ValueError(f"{method} RPC error")
    return reply["result"]


def catalog(asset):
    fields = {key: "false" for key in ("localization", "tickers", "market_data", "community_data",
                                       "developer_data", "sparkline")}
    url, headers = cg_request(f"/coins/{asset}", fields)
    entry = fetch(url, headers=headers)
    if not isinstance(entry, dict) or entry.get("id") != asset:
        raise ValueError("catalogue ID mismatch")
    platforms = entry.get("detail_platforms")
    mapping = platforms.get("solana") if isinstance(platforms, dict) else None
    if not isinstance(mapping, dict) or not mint_address(mapping.get("contract_address")):
        raise ValueError("Solana catalogue mapping unavailable")
    return {"source": url, "id": entry["id"], "symbol": entry.get("symbol"),
            "mint": mapping.get("contract_address"), "decimals": mapping.get("decimal_place")}


def cg_request(path, params):
    pro_key = os.environ.get("COINGECKO_PRO_KEY")
    if pro_key:
        return CG_PRO + path + "?" + urlencode(params), {"x-cg-pro-api-key": pro_key}
    demo_key = os.environ.get("COINGECKO_DEMO_KEY")
    return CG + path + "?" + urlencode(params), {"x-cg-demo-api-key": demo_key} if demo_key else {}


def read_chain(mints):
    if rpc("getGenesisHash", []) != MAINNET:
        raise ValueError("unexpected genesis hash")
    # Pin all mint records to one batch. Bracket that batch with finalized epoch observations.
    before = rpc("getEpochInfo", [{"commitment": "finalized"}])
    reply = rpc("getMultipleAccounts", [mints, {"encoding": "jsonParsed", "commitment": "finalized",
                                                 "minContextSlot": before["absoluteSlot"]}])
    slot = reply["context"]["slot"]
    after = rpc("getEpochInfo", [{"commitment": "finalized", "minContextSlot": slot}])
    if before["epoch"] != after["epoch"] or not before["absoluteSlot"] <= slot <= after["absoluteSlot"]:
        raise ValueError("epoch or slot changed inconsistently; retry")
    if len(reply["value"]) != len(mints):
        raise ValueError("incomplete account batch")
    return {"source": RPC, "genesis": MAINNET, "slot": slot, "epoch": before["epoch"],
            "before_slot": before["absoluteSlot"], "after_slot": after["absoluteSlot"],
            "accounts": dict(zip(mints, reply["value"]))}


def collect(grants):
    assets = sorted({row["asset"] for row in grants})
    mints = sorted({row["mint"] for row in grants})
    result = {"catalog": {}, "quotes": {}, "chain": {}, "errors": {}}
    for asset in assets:
        try:
            result["catalog"][asset] = catalog(asset)
        except (KeyError, TypeError, ValueError) as error:
            result["errors"][asset] = str(error)
    query = {"ids": ",".join(assets), "vs_currencies": "usd", "include_last_updated_at": "true"}
    result["quote_source"], headers = cg_request("/simple/price", query)
    try:
        quotes = fetch(result["quote_source"], headers=headers)
        if not isinstance(quotes, dict):
            raise ValueError("invalid batch price response")
        for asset in assets:
            quote = quotes.get(asset)
            if not isinstance(quote, dict):
                result["errors"][f"quote:{asset}"] = "quote unavailable"
                continue
            result["quotes"][asset] = {"usd": str(quote.get("usd", "")), "asof": quote.get("last_updated_at")}
    except (ValueError, KeyError, TypeError) as error:
        result["errors"]["quotes"] = str(error)
    try:
        result["chain"] = read_chain(mints)
    except (ValueError, KeyError, TypeError) as error:
        result["errors"]["chain"] = str(error)
    result["captured_at"] = int(datetime.now(timezone.utc).timestamp())
    return result
