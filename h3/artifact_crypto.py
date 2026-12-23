from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


ENVELOPE_KEY = "__artifact_encrypted__"
ENVELOPE_VERSION = 1
ALGORITHM = "AES-256-GCM"
AAD = b"dsh-artifact-v1"


def _key() -> bytes:
    raw = os.environ.get("ARTIFACT_ENCRYPTION_KEY", "").strip()
    if not raw:
        raise RuntimeError("ARTIFACT_ENCRYPTION_KEY is not configured")
    try:
        key = base64.b64decode(raw, validate=True)
    except Exception as exc:
        raise RuntimeError("ARTIFACT_ENCRYPTION_KEY is not valid base64") from exc
    if len(key) != 32:
        raise RuntimeError("ARTIFACT_ENCRYPTION_KEY must decode to 32 bytes")
    return key


def is_encrypted(payload: object) -> bool:
    return (
        isinstance(payload, dict)
        and payload.get(ENVELOPE_KEY) == ENVELOPE_VERSION
        and payload.get("alg") == ALGORITHM
        and isinstance(payload.get("nonce"), str)
        and isinstance(payload.get("ciphertext"), str)
    )


def encrypt_bytes(data: bytes) -> bytes:
    nonce = os.urandom(12)
    ciphertext = AESGCM(_key()).encrypt(nonce, data, AAD)
    envelope = {
        ENVELOPE_KEY: ENVELOPE_VERSION,
        "alg": ALGORITHM,
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
    }
    return json.dumps(
        envelope, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")


def decrypt_bytes(data: bytes) -> bytes:
    try:
        envelope = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, TypeError):
        return data
    if not is_encrypted(envelope):
        return data
    nonce = base64.b64decode(envelope["nonce"], validate=True)
    ciphertext = base64.b64decode(envelope["ciphertext"], validate=True)
    return AESGCM(_key()).decrypt(nonce, ciphertext, AAD)


def encrypt_file(path: str | Path) -> bool:
    target = Path(path)
    if not target.is_file():
        raise FileNotFoundError(str(target))
    data = target.read_bytes()
    try:
        current = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, TypeError):
        current = None
    if is_encrypted(current):
        return False
    target.write_bytes(encrypt_bytes(data))
    return True


def decrypt_file(path: str | Path) -> bool:
    target = Path(path)
    if not target.is_file():
        raise FileNotFoundError(str(target))
    data = target.read_bytes()
    try:
        current = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, TypeError):
        return False
    if not is_encrypted(current):
        return False
    target.write_bytes(decrypt_bytes(data))
    return True


def _result_paths(root: str | Path) -> list[Path]:
    base = Path(root)
    if not base.is_dir():
        return []
    return sorted(base.rglob("result.json"))


def encrypt_tree(root: str | Path) -> int:
    return sum(encrypt_file(path) for path in _result_paths(root))


def decrypt_tree(root: str | Path) -> int:
    return sum(decrypt_file(path) for path in _result_paths(root))


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 2:
        raise SystemExit("usage: artifact_crypto.py <encrypt|decrypt|encrypt-tree|decrypt-tree> PATH...")
    command, paths = args[0], args[1:]
    if command == "encrypt":
        for path in paths:
            encrypt_file(path)
    elif command == "decrypt":
        for path in paths:
            decrypt_file(path)
    elif command == "encrypt-tree":
        for path in paths:
            encrypt_tree(path)
    elif command == "decrypt-tree":
        for path in paths:
            decrypt_tree(path)
    else:
        raise SystemExit(f"unknown command: {command}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
