# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: Apache-2.0
"""The publisher's offline licence tool. Never run it in CI or on a server.

    opennvr-licence keygen --out my-app-k1        # my-app-k1.key (private), prints the public key
    opennvr-licence sign --key my-app-k1.key --kid k1 \\
        --licensee "Acme Ltd" --server ABCD-EFGH-JKLM-NPQR \\
        --features my-app --days 365 --limit cameras=16
    opennvr-licence sign --key - ...              # the private key from stdin, e.g. a password manager
    opennvr-licence show <licence key>            # what a key says (no check)

``--server`` is the customer's server ID, shown beside the licence box on
the app's card (Applications) or on the Sites page. ``--any-server`` makes
a licence that works on any server.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import sys
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ._core import PREFIX, _b64d, normalise_server_id, sign_licence


def _keygen(args) -> int:
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    path = args.out + ".key"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(pem)
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    print(f"private key: {path} (keep it offline)")
    print(f"public key:  {base64.urlsafe_b64encode(raw).rstrip(b'=').decode()}")
    return 0


def _read_private_key(source: str) -> Ed25519PrivateKey:
    if source == "-":
        pem = sys.stdin.buffer.read()
    else:
        with open(source, "rb") as fh:
            pem = fh.read()
    key = serialization.load_pem_private_key(pem, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise SystemExit("not an Ed25519 private key")
    return key


def _sign(args) -> int:
    key = _read_private_key(args.key)
    limits: dict[str, int] = {}
    for item in args.limit or []:
        name, _, value = item.partition("=")
        limits[name.strip()] = int(value)
    now = int(time.time())
    payload = {
        "kid": args.kid,
        "lid": args.lid or secrets.token_hex(8),
        "licensee": args.licensee,
        "features": [f.strip() for f in args.features.split(",") if f.strip()],
        "limits": limits,
        "iat": now,
        "exp": now + args.days * 86400 if args.days else None,
        "trial": bool(args.trial),
    }
    if args.server:
        payload["server"] = normalise_server_id(args.server)
    print(sign_licence(key, payload))
    print(json.dumps(payload, indent=2), file=sys.stderr)
    return 0


def _show(args) -> int:
    parts = args.licence.strip().split(".")
    if len(parts) != 3 or parts[0] != PREFIX:
        print("not a licence key", file=sys.stderr)
        return 1
    print(json.dumps(json.loads(_b64d(parts[1])), indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="opennvr-licence", description="Make keys and sign licences, offline.")
    sub = p.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("keygen", help="make a key pair")
    k.add_argument("--out", required=True)
    s = sub.add_parser("sign", help="sign a licence")
    s.add_argument("--key", required=True, help="the private key file, or - to read it from stdin")
    s.add_argument("--kid", required=True)
    s.add_argument("--licensee", required=True)
    s.add_argument("--features", required=True, help="comma-separated, e.g. my-app")
    s.add_argument("--days", type=int, default=365, help="0 = no expiry")
    s.add_argument("--limit", action="append", help="name=number, repeatable")
    s.add_argument("--lid")
    s.add_argument("--trial", action="store_true", help="an extended trial")
    where = s.add_mutually_exclusive_group(required=True)
    where.add_argument("--server", help="the customer's server ID (on the app's card or the Sites page)")
    where.add_argument("--any-server", action="store_true", help="a licence that works on any server")
    sh = sub.add_parser("show", help="print what a licence key says (no check)")
    sh.add_argument("licence")
    args = p.parse_args(argv)
    return {"keygen": _keygen, "sign": _sign, "show": _show}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
