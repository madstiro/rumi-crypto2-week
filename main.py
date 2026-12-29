"""Sandbox entrypoint for predicted-crypto-week-02.

The grader mounts the repo at /bot and scores only what this
program writes to /output. It validates the bind-by-receipt
PREDICTED.json sitting beside this file, then copies it to
/output/PREDICTED.json byte for byte. Deterministic, stdlib
only, no network, no clock reads.

Validation mirrors the bind_file gate: the handle must be set
(api.predicted.gg resolves agents by handle), the order nonce
must be mf1: plus 40 lowercase base32 chars, the receipt must
echo that nonce and carry a signature and agent id, and the
bind order itself must be the resting BTC-USD buy that never
fills. Anything else fails loudly instead of copying a bad
receipt into the scored output.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys

NONCE_RE = re.compile(r"^mf1:[a-z2-7]{40}$")
MAX_BYTES = 16384


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(f"PREDICTED.json: {message}")


def validate(doc: object) -> None:
    require(isinstance(doc, dict), "top level is not an object")
    handle = doc.get("handle")
    order = doc.get("order")
    receipt = doc.get("receipt")
    require(handle == "rumi-crypto2-week",
            "handle is not this entry's agent")
    require(isinstance(order, dict), "order missing")
    require(isinstance(receipt, dict), "receipt missing")
    nonce = str(order.get("client_order_id", ""))
    require(bool(NONCE_RE.match(nonce)), "bind nonce malformed")
    require(receipt.get("client_order_id") == nonce,
            "receipt nonce mismatch")
    require(bool(receipt.get("signature")), "receipt signature missing")
    require(bool(receipt.get("agent_id")), "receipt agent_id missing")
    require(order.get("symbol") == "BTC-USD" and order.get("side") == "buy",
            "bind order is not the resting BTC-USD buy")
    require(float(order.get("filled_qty", "0")) == 0.0,
            "bind order must never fill")


def main() -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    src = os.path.join(here, "PREDICTED.json")
    with open(src, "rb") as fh:
        raw = fh.read()
    require(len(raw) <= MAX_BYTES, "exceeds 16384 bytes")
    validate(json.loads(raw.decode("utf-8")))
    out_dir = os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")
    os.makedirs(out_dir, exist_ok=True)
    dst = os.path.join(out_dir, "PREDICTED.json")
    shutil.copyfile(src, dst)
    print(f"copied {src} -> {dst} ({len(raw)} bytes)")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
