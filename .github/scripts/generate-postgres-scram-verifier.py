#!/usr/bin/env python3

import base64
import hashlib
import hmac
import os
import secrets
import stringprep
import subprocess
import sys
import unicodedata
from pathlib import Path


def postgres_password_bytes(raw_password: bytes) -> bytes:
    try:
        password = raw_password.decode("utf-8")
    except UnicodeDecodeError:
        return raw_password

    mapped = "".join(
        " " if stringprep.in_table_c12(character)
        else "" if stringprep.in_table_b1(character)
        else character
        for character in password
    )
    normalized = unicodedata.ucd_3_2_0.normalize("NFKC", mapped)
    prohibited_tables = (
        stringprep.in_table_a1,
        stringprep.in_table_c12,
        stringprep.in_table_c21,
        stringprep.in_table_c22,
        stringprep.in_table_c3,
        stringprep.in_table_c4,
        stringprep.in_table_c5,
        stringprep.in_table_c6,
        stringprep.in_table_c7,
        stringprep.in_table_c8,
        stringprep.in_table_c9,
    )
    if any(
        table(character)
        for character in normalized
        for table in prohibited_tables
    ):
        return raw_password

    has_randal = any(stringprep.in_table_d1(character) for character in normalized)
    has_lcat = any(stringprep.in_table_d2(character) for character in normalized)
    if has_randal and (
        has_lcat
        or not normalized
        or not stringprep.in_table_d1(normalized[0])
        or not stringprep.in_table_d1(normalized[-1])
    ):
        return raw_password
    return normalized.encode("utf-8")


def generate_verifier(raw_password: bytes, salt: bytes | None = None) -> bytes:
    salt = salt or secrets.token_bytes(16)
    salted_password = hashlib.pbkdf2_hmac(
        "sha256", postgres_password_bytes(raw_password), salt, 4096, dklen=32
    )
    client_key = hmac.new(salted_password, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted_password, b"Server Key", hashlib.sha256).digest()
    return (
        b"SCRAM-SHA-256$4096:"
        + base64.b64encode(salt)
        + b"$"
        + base64.b64encode(stored_key)
        + b":"
        + base64.b64encode(server_key)
    )


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: generate-postgres-scram-verifier.py PUBLIC_KEY_FILE")
    password_file = os.environ.get("POSTGRES_PASSWORD_FILE")
    if not password_file:
        raise SystemExit("POSTGRES_PASSWORD_FILE is required")
    verifier = generate_verifier(Path(password_file).read_bytes())
    encrypted = subprocess.run(
        [
            "openssl",
            "pkeyutl",
            "-encrypt",
            "-pubin",
            "-inkey",
            sys.argv[1],
            "-pkeyopt",
            "rsa_padding_mode:oaep",
            "-pkeyopt",
            "rsa_oaep_md:sha256",
        ],
        input=verifier,
        check=True,
        capture_output=True,
    ).stdout
    sys.stdout.write(base64.b64encode(encrypted).decode("ascii") + "\n")


if __name__ == "__main__":
    main()
