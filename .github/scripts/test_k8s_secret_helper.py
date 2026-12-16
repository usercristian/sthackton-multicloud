#!/usr/bin/env python3
"""Testes unitarios para k8s-secret-helper.py."""

import base64
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlsplit

HELPER_PATH = Path(__file__).resolve().parent / "k8s-secret-helper.py"
SPEC = importlib.util.spec_from_file_location("k8s_secret_helper", HELPER_PATH)
helper = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(helper)


class K8sSecretHelperTests(unittest.TestCase):
    def test_validate_private_ip_accepts_private_and_rejects_public(self):
        self.assertEqual(helper.validate_private_ip("10.20.1.143", "52.54.174.238"), "10.20.1.143")
        with self.assertRaises(ValueError):
            helper.validate_private_ip("52.54.174.238")
        with self.assertRaises(ValueError):
            helper.validate_private_ip("10.20.1.143", "10.20.1.143")
        with self.assertRaises(ValueError):
            helper.validate_private_ip("not-an-ip")

    def test_render_and_validate_db_secret_with_special_characters(self):
        special_pwd = "P@ss&w#rd:100%?+=/!$"
        manifest = helper.build_db_secret_manifest(
            namespace="solidarytech",
            name="solidarytech-db-secret",
            host="10.20.1.143",
            port="5432",
            user="solidaryadmin",
            password=special_pwd,
        )
        sd = manifest["stringData"]
        encoded_pwd = quote(special_pwd, safe="")
        self.assertIn(encoded_pwd, sd["NGO_DATABASE_URL"])
        self.assertIn(encoded_pwd, sd["DONATION_DATABASE_URL"])
        self.assertTrue(sd["NGO_DATABASE_URL"].endswith("/ngos?sslmode=require&connect_timeout=10"))
        self.assertTrue(
            sd["DONATION_DATABASE_URL"].endswith("/donations?sslmode=require&connect_timeout=10")
        )

        # Simula representacao retornada por kubectl get secret -o json (base64 em .data)
        k8s_secret = {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": manifest["metadata"],
            "data": {
                k: base64.b64encode(v.encode("utf-8")).decode("ascii")
                for k, v in sd.items()
            },
        }
        helper.validate_db_secret_payload(
            json.dumps(k8s_secret),
            expected_host="10.20.1.143",
            expected_port=5432,
            expected_user="solidaryadmin",
        )

        # Round-trip de URI parsing deve recuperar exatamente a senha original
        for key in ("NGO_DATABASE_URL", "DONATION_DATABASE_URL"):
            parts = urlsplit(sd[key])
            self.assertEqual(unquote(parts.password or ""), special_pwd)
            params = dict(parse_qsl(parts.query, keep_blank_values=True))
            self.assertEqual(params["sslmode"], "require")
            self.assertEqual(params["connect_timeout"], "10")

    def test_validate_db_secret_rejects_empty_and_invalid_json_without_crash(self):
        with self.assertRaisesRegex(ValueError, "vazio"):
            helper.validate_db_secret_payload("", expected_host="10.20.1.143", expected_port=5432)
        with self.assertRaisesRegex(ValueError, "JSON valido"):
            helper.validate_db_secret_payload("{not-json", expected_host="10.20.1.143", expected_port=5432)

    def test_validate_db_secret_cli_reads_file_and_never_leaks_secret_on_error(self):
        special_pwd = "TopS@cret&Pwd#99:?"
        bad_secret = {
            "data": {
                "POSTGRES_HOST": base64.b64encode(b"10.20.1.143").decode("ascii"),
                "POSTGRES_PORT": base64.b64encode(b"5432").decode("ascii"),
                "POSTGRES_USER": base64.b64encode(b"solidaryadmin").decode("ascii"),
                "POSTGRES_PASSWORD": base64.b64encode(special_pwd.encode()).decode("ascii"),
                "NGO_DATABASE_URL": base64.b64encode(
                    f"postgresql://solidaryadmin:{quote(special_pwd, safe='')}@10.20.1.143:5432/ngos".encode()
                ).decode("ascii"),
                "DONATION_DATABASE_URL": base64.b64encode(
                    f"postgresql://solidaryadmin:{quote(special_pwd, safe='')}@10.20.1.143:5432/donations".encode()
                ).decode("ascii"),
            }
        }
        with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as tmp:
            json.dump(bad_secret, tmp)
            tmp_path = tmp.name
        try:
            proc = subprocess.run(
                [
                    sys.executable,
                    str(HELPER_PATH),
                    "validate-db-secret",
                    "--input-file",
                    tmp_path,
                    "--expected-host",
                    "10.20.1.143",
                    "--expected-port",
                    "5432",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("sslmode=require", proc.stderr)
            self.assertNotIn(special_pwd, proc.stdout + proc.stderr)
            self.assertNotIn(quote(special_pwd, safe=""), proc.stdout + proc.stderr)
        finally:
            os.unlink(tmp_path)

    def test_normalize_pem_key_handles_escaped_newlines_and_crlf(self):
        raw_escaped = "-----BEGIN PRIVATE KEY-----\\nABC123\\n-----END PRIVATE KEY-----"
        normalized = helper.normalize_pem_key(raw_escaped)
        self.assertEqual(
            normalized,
            "-----BEGIN PRIVATE KEY-----\nABC123\n-----END PRIVATE KEY-----\n",
        )


if __name__ == "__main__":
    unittest.main()
