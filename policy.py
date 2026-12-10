"""Evaluate a grant manifest in exact token base units against a frozen observation."""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, localcontext

from sources import MAINNET, mint_address

SPL = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN22 = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
MAX_U64 = 2**64 - 1
NO_NOMINAL_EFFECT = {"transferFeeConfig", "transferHook", "mintCloseAuthority", "permanentDelegate",
                     "confidentialTransferMint", "confidentialTransferFeeConfig", "tokenMetadata",
                     "metadataPointer", "groupPointer", "groupMemberPointer", "tokenGroup", "tokenGroupMember"}


def amount(value):
    if not isinstance(value, str) or len(value) > 100 or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
        raise ValueError("expected a nonnegative decimal string")
    return Decimal(value)


def check_manifest(doc):
    rows = doc.get("grants") if isinstance(doc, dict) else None
    if not isinstance(rows, list) or not 1 <= len(rows) <= 50:
        raise ValueError("provide 1â€“50 grant rows")
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {
            "id", "asset", "mint", "tokens", "minimum_net_usd", "maximum_token_fee"
        }:
            raise ValueError("each row needs id, asset, mint, tokens, minimum_net_usd and maximum_token_fee")
        if not isinstance(row["id"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", row["id"]) or row["id"] in seen:
            raise ValueError("grant IDs must be unique, short ASCII identifiers")
        seen.add(row["id"])
        if not isinstance(row["asset"], str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,99}", row["asset"]):
            raise ValueError("asset must be a CoinGecko ID")
        if not mint_address(row["mint"]):
            raise ValueError("invalid Solana mint address")
        if amount(row["tokens"]) <= 0:
            raise ValueError("grant quantity must be positive")
        amount(row["minimum_net_usd"])
        amount(row["maximum_token_fee"])
    return rows


def integer(value, upper):
    if type(value) is int:
        number = value
    elif isinstance(value, str) and re.fullmatch(r"[0-9]{1,20}", value):
        number = int(value)
    else:
        raise ValueError("invalid integer in source")
    if not 0 <= number <= upper:
        raise ValueError("source integer outside protocol range")
    return number


def base_units(value, decimals):
    numerator, denominator = value.as_integer_ratio()
    units, dust = divmod(numerator * 10**decimals, denominator)
    if dust or not 0 <= units <= MAX_U64:
        raise ValueError("quantity cannot be represented in mint base units")
    return units


def fee_at(config, epoch, gross):
    older, newer = config["olderTransferFee"], config["newerTransferFee"]
    first = integer(older["epoch"], MAX_U64)
    second = integer(newer["epoch"], MAX_U64)
    if first > second:
        raise ValueError("invalid fee schedule order")
    rates = [(integer(term["transferFeeBasisPoints"], 10000), integer(term["maximumFee"], MAX_U64))
             for term in (older, newer)]
    rate, cap = rates[int(epoch >= second)]
    return min(cap, (gross * rate + 9999) // 10000), second


def inspect(row, snapshot):
    out = {"id": row["id"], "asset": row["asset"], "mint": row["mint"], "status": "REVIEW",
           "reasons": [], "notes": []}
    def reason(status, code):
        out["reasons"].append(code)
        out["status"] = status
        return out
    asset, mint = row["asset"], row["mint"]
    record = snapshot["catalog"].get(asset)
    if not record or record.get("id") != asset or not mint_address(record.get("mint")):
        return reason("REVIEW", "CATALOG_UNAVAILABLE")
    out["expected_mint"] = record["mint"]
    if mint != record["mint"]:
        return reason("HOLD", "MINT_MISMATCH")
    chain = snapshot["chain"]
    if not chain or chain.get("genesis") != MAINNET:
        return reason("REVIEW", "CHAIN_UNAVAILABLE")
    try:
        epoch = integer(chain["epoch"], MAX_U64)
        if not chain["before_slot"] <= chain["slot"] <= chain["after_slot"]:
            raise ValueError("slot outside epoch observation")
        account = chain["accounts"].get(mint)
        if not account:
            return reason("REVIEW", "MINT_ACCOUNT_UNAVAILABLE")
        parsed = account["data"]["parsed"]
        if account["owner"] not in (SPL, TOKEN22) or parsed["type"] != "mint" or account.get("executable") is not False:
            return reason("HOLD", "NOT_TOKEN_MINT")
        info = parsed["info"]
        decimals = integer(info["decimals"], 255)
        if info["isInitialized"] is not True or decimals != integer(record["decimals"], 255):
            return reason("REVIEW", "MINT_METADATA_CONFLICT")
        out.update(program=account["owner"], decimals=decimals, epoch=epoch)
        gross = base_units(amount(row["tokens"]), decimals)
        extlist = info.get("extensions", [])
        ext = {item["extension"]: item.get("state", {}) for item in extlist}
        if len(ext) != len(extlist) or (account["owner"] == SPL and ext):
            raise ValueError("inconsistent extensions")
        out["extensions"] = sorted(ext)
        if "nonTransferable" in ext or ext.get("pausableConfig", {}).get("paused") is True:
            return reason("HOLD", "TRANSFER_DISABLED")
        if any(k not in NO_NOMINAL_EFFECT for k in ext):
            return reason("REVIEW", "EXTENSION_REQUIRES_REVIEW")
        if "transferHook" in ext:
            if "programId" not in ext["transferHook"] or ext["transferHook"]["programId"] is not None:
                return reason("REVIEW", "TRANSFER_HOOK_REQUIRES_REVIEW")
        fee = 0
        if "transferFeeConfig" in ext:
            config = ext["transferFeeConfig"]
            fee, next_epoch = fee_at(config, epoch, gross)
            if next_epoch > epoch:
                following_fee, _ = fee_at(config, next_epoch, gross)
                out["next_fee"] = {"epoch": next_epoch, "fee_units": str(following_fee)}
                if following_fee != fee:
                    out["notes"].append("FEE_CHANGES_NEXT_SCHEDULE")
        with localcontext() as ctx:
            ctx.prec = 400
            scale = Decimal(10) ** decimals
            net_tokens = Decimal(gross-fee) / scale
            out.update(gross_units=str(gross), fee_units=str(fee), fee_tokens=format(Decimal(fee) / scale, "f"),
                       net_tokens=format(net_tokens, "f"))
            if Decimal(fee) / scale > amount(row["maximum_token_fee"]):
                return reason("HOLD", "TOKEN_FEE_OVER_LIMIT")
            quote = snapshot["quotes"].get(asset)
            if not quote:
                return reason("REVIEW", "PRICE_UNAVAILABLE")
            age = snapshot["captured_at"] - integer(quote["asof"], MAX_U64)
            out["quote_age_seconds"] = age
            if not 0 <= age <= 300:
                return reason("REVIEW", "PRICE_NOT_FRESH")
            usd = Decimal(quote["usd"])
            if not usd.is_finite() or not 0 < usd < Decimal("1e20") or usd.adjusted() < -100:
                raise ValueError("invalid price")
            net_usd = net_tokens * usd
            out.update(quote_usd=format(usd, "f"), net_usd=format(net_usd, "f"))
            if net_usd < amount(row["minimum_net_usd"]):
                return reason("HOLD", "BELOW_USD_FLOOR")
        return reason("PASS", "WITHIN_POLICY")
    except (KeyError, TypeError, ValueError, InvalidOperation, AttributeError, OverflowError):
        return reason("REVIEW", "UNUSABLE_SOURCE_OR_AMOUNT")
