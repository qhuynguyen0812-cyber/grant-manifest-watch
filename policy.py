"""Evaluate a grant manifest in exact token base units against a frozen observation."""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction
from math import ceil

from sources import MAINNET, mint_address

SPL = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN22 = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
MAX_QUOTE_AGE = 300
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
        raise ValueError("provide 1 to 50 grant rows")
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


def fee_schedule(config, epoch):
    older, newer = config["olderTransferFee"], config["newerTransferFee"]
    first = integer(older["epoch"], MAX_U64)
    second = integer(newer["epoch"], MAX_U64)
    if first > second:
        raise ValueError("invalid fee schedule order")
    rates = [(integer(term["transferFeeBasisPoints"], 10000), integer(term["maximumFee"], MAX_U64))
             for term in (older, newer)]
    return (*rates[int(epoch >= second)], second)


def fee_at(config, epoch, gross):
    rate, cap, second = fee_schedule(config, epoch)
    return transfer_fee_units(gross, rate, cap), second


def transfer_fee_units(gross, rate, cap):
    return min(cap, (gross * rate + 9999) // 10000)


def minimum_gross_units(net, rate, cap):
    # After the fee cap, net is gross - cap. Without the cap it is
    # floor(gross * (10000-rate) / 10000). Either branch can meet the floor.
    gross = net + cap
    if rate < 10000:
        gross = min(gross, ceil(Fraction(net * 10000, 10000 - rate)))
    return gross


def floor_adjustment(grant, decision, snapshot):
    """Minimum passing gross and increase at the verified observation, or None."""
    if decision["reasons"] != ["BELOW_USD_FLOOR"]:
        return None
    decimals = decision["decimals"]
    scale = 10 ** decimals
    price = Fraction(decision["quote_usd"])
    target = ceil(Fraction(grant["minimum_net_usd"]) * scale / price)
    info = snapshot["chain"]["accounts"][grant["mint"]]["data"]["parsed"]["info"]
    rate = cap = 0
    for extension in info.get("extensions", []):
        if extension["extension"] == "transferFeeConfig":
            rate, cap, _ = fee_schedule(extension["state"], decision["epoch"])
    gross = minimum_gross_units(target, rate, cap)
    # A manifest quantity can have at most 98 places after "0.".
    quantum = 10 ** max(0, decimals - 98)
    gross = (gross + quantum - 1) // quantum * quantum
    fee = transfer_fee_units(gross, rate, cap)
    if gross > MAX_U64 or fee > Fraction(grant["maximum_token_fee"]) * scale:
        return None
    current = int(decision["gross_units"])
    with localcontext() as ctx:
        ctx.prec = 40
        return tuple(format(Decimal(n).scaleb(-decimals).normalize(), "f") for n in (gross, gross - current))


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
            if not 0 <= age <= MAX_QUOTE_AGE:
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
