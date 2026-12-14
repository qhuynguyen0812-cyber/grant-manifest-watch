"""Read grant and market records without silently discarding repeated fields."""
import json


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            # Remote field names may themselves contain private data.
            raise ValueError("duplicate field in JSON object")
        result[key] = value
    return result


def _reject_constant(_):
    raise ValueError("non-finite constant in JSON document")


def read_json(data, *, parse_float=None):
    """Decode each object separately so names can repeat across grant rows."""
    return json.loads(data, object_pairs_hook=_unique, parse_float=parse_float,
                      parse_constant=_reject_constant)
