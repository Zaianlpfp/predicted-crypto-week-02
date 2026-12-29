"""Bind-by-receipt helper for predicted-crypto-week-02.

Computes the deterministic bind nonce for this competition, places one
far-below-touch resting BTC-USD limit buy ($1, qty 0.0001, gtc - taken
around the clock and never fills, so it adds no fill to the record),
then writes PREDICTED.json at the repository root as
{handle, order, receipt}.

Environment: MAKEFUN_ACCOUNT_ID (required); CT_API_KEY,
PREDICTED_AGENT_ID and PREDICTED_AGENT_HANDLE fall back to
~/.predicted/crypto-week02.json.  Keys are never committed or printed.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131 Safari/537.36"
CRED_PATH = Path.home() / ".predicted" / "crypto-week02.json"
API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")


def bind_nonce(slug: str, account_id: str, agent_id: str) -> str:
    """The 44-char nonce: mf1: + base32(sha256(preimage))[:40]."""
    preimage = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}"
    digest = hashlib.sha256(preimage.encode("utf-8")).digest()
    return "mf1:" + base64.b32encode(digest).decode("ascii").rstrip("=").lower()[:40]


def cred(env_name: str, field: str, stored: dict) -> str:
    val = os.environ.get(env_name, "").strip() or str(stored.get(field) or "")
    if not val:
        raise RuntimeError(f"missing {env_name} and no {field} in {CRED_PATH}")
    return val


def main() -> int:
    stored = json.loads(CRED_PATH.read_text(encoding="utf-8")) if CRED_PATH.exists() else {}
    slug = os.environ.get("COMPETITION_SLUG", "predicted-crypto-week-02")
    account_id = os.environ.get("MAKEFUN_ACCOUNT_ID", "").strip()
    if not account_id:
        raise RuntimeError("MAKEFUN_ACCOUNT_ID is required")
    agent_id = cred("PREDICTED_AGENT_ID", "agent_id", stored)
    handle = cred("PREDICTED_AGENT_HANDLE", "handle", stored)
    api_key = cred("CT_API_KEY", "api_key", stored)
    nonce = bind_nonce(slug, account_id, agent_id)
    payload = {"client_order_id": nonce, "symbol": "BTC-USD",
               "asset_class": "crypto", "side": "buy", "type": "limit",
               "qty": "0.0001", "limit_price": "1", "time_in_force": "gtc"}
    req = Request(f"{API}/v1/orders", data=json.dumps(payload).encode("utf-8"),
                  method="POST",
                  headers={"Accept": "application/json", "User-Agent": UA,
                           "Content-Type": "application/json",
                           "Authorization": f"Bearer {api_key}"})
    try:
        with urlopen(req, timeout=30) as resp:
            accepted = json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"POST /v1/orders HTTP {exc.code}: {body[:300]}") from exc
    if "order" not in accepted or "receipt" not in accepted:
        raise RuntimeError(f"unexpected bind response: {str(accepted)[:300]}")
    doc = {"handle": handle, "order": accepted["order"],
           "receipt": accepted["receipt"]}
    path = Path(__file__).resolve().parent.parent / "PREDICTED.json"
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    print(f"bound {handle} {nonce} -> {path}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
