#!/usr/bin/env python3
"""Generate the RS256 keypair and public-only JSON used by NexusFlow.

The private key is written only to the auth-service secret file. The public
file can contain multiple verification keys so a rotation can publish the next
key before auth-service starts signing with it.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", default="deploy/secrets")
    parser.add_argument("--kid", default="")
    parser.add_argument(
        "--keep-previous",
        action="store_true",
        help="Merge existing public keys into the generated set for rolling rotation.",
    )
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    out = Path(args.out_dir)
    private_path = out / "jwt_signing_key.pem"
    public_path = out / "jwt_public_keys.json"
    if not args.force and (private_path.exists() or public_path.exists()):
        parser.error("secret files already exist; pass --force to replace the signing key")

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    public_key = private_key.public_key()
    public_pem = public_key.public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")
    kid = args.kid.strip() or f"jwt-{int.from_bytes(os.urandom(6), 'big'):012x}"

    keys: list[dict[str, str]] = []
    if args.keep_previous and public_path.exists():
        previous = json.loads(public_path.read_text(encoding="utf-8"))
        for item in previous.get("keys", []):
            if isinstance(item, dict) and item.get("kid") != kid:
                keys.append({"kid": str(item["kid"]), "pem": str(item["pem"])})
    keys.insert(0, {"kid": kid, "pem": public_pem})

    out.mkdir(parents=True, exist_ok=True)
    private_pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    private_path.write_bytes(private_pem)
    try:
        private_path.chmod(0o600)
    except OSError:
        pass
    public_path.write_text(
        json.dumps({"keys": keys}, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {private_path}")
    print(f"wrote {public_path}")
    print(f"JWT_ACTIVE_KID={kid}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
