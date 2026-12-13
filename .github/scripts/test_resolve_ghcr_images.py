#!/usr/bin/env python3
"""Local unit tests for resolve-ghcr-images.py without remote calls."""

from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parent / "resolve-ghcr-images.py"
SPEC = importlib.util.spec_from_file_location("resolve_ghcr_images", MODULE_PATH)
assert SPEC and SPEC.loader
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)


SAMPLE_KUSTOMIZATION = """apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
namespace: solidarytech
resources:
  - ../../base
images:
  - name: ghcr.io/usercristian/sthackton-multicloud/ngo-service
    newName: ghcr.io/usercristian/sthackton-multicloud/ngo-service
    newTag: sha-cb05a6160791906ec002a5205a2f16f92b5a8c4d
  - name: ghcr.io/usercristian/sthackton-multicloud/donation-service
    newName: ghcr.io/usercristian/sthackton-multicloud/donation-service
    newTag: sha-cb05a6160791906ec002a5205a2f16f92b5a8c4d
    digest: sha256:0000000000000000000000000000000000000000000000000000000000000000
  - name: ghcr.io/usercristian/sthackton-multicloud/volunteer-service
    newName: ghcr.io/usercristian/sthackton-multicloud/volunteer-service
    newTag: sha-cb05a6160791906ec002a5205a2f16f92b5a8c4d
"""


class ResolveGhcrImagesTests(unittest.TestCase):
    def test_parse_and_update_kustomization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "kustomization.yaml"
            path.write_text(SAMPLE_KUSTOMIZATION, encoding="utf-8")

            images = MOD.parse_kustomization_images(path)
            self.assertEqual(len(images), 3)
            self.assertEqual(images[0]["newTag"], "sha-cb05a6160791906ec002a5205a2f16f92b5a8c4d")
            self.assertTrue(images[1]["digest"].startswith("sha256:"))

            valid_digest = "sha256:" + ("a" * 64)
            MOD.update_kustomization_file(
                path,
                {
                    "ghcr.io/usercristian/sthackton-multicloud/ngo-service": (
                        "sha-1111111111111111111111111111111111111111",
                        valid_digest,
                    ),
                    "ghcr.io/usercristian/sthackton-multicloud/donation-service": (
                        "sha-2222222222222222222222222222222222222222",
                        "",
                    ),
                },
            )
            updated = MOD.parse_kustomization_images(path)
            self.assertEqual(updated[0]["newTag"], "sha-1111111111111111111111111111111111111111")
            self.assertEqual(updated[0]["digest"], valid_digest)
            self.assertEqual(updated[1]["newTag"], "sha-2222222222222222222222222222222222222222")
            self.assertEqual(updated[1]["digest"], "")
            self.assertEqual(updated[2]["newTag"], "sha-cb05a6160791906ec002a5205a2f16f92b5a8c4d")

    def test_resolve_images_verified_and_fallback(self) -> None:
        images = [
            {
                "name": "ghcr.io/usercristian/sthackton-multicloud/ngo-service",
                "newName": "ghcr.io/usercristian/sthackton-multicloud/ngo-service",
                "newTag": "sha-aaaaaaa",
                "digest": "",
            },
            {
                "name": "ghcr.io/usercristian/sthackton-multicloud/volunteer-service",
                "newName": "ghcr.io/usercristian/sthackton-multicloud/volunteer-service",
                "newTag": "sha-missing",
                "digest": "",
            },
        ]
        existing = {
            "ghcr.io/usercristian/sthackton-multicloud/ngo-service:sha-aaaaaaa",
            "ghcr.io/usercristian/sthackton-multicloud/volunteer-service:sha-bbbbbbb",
        }
        resolved = MOD.resolve_images(
            images,
            manifest_checker=lambda ref: ref in existing,
            fallback_finder=lambda _: [("sha-ccccccc", ""), ("sha-bbbbbbb", "")],
        )
        self.assertEqual(resolved[0]["status"], "verified")
        self.assertEqual(resolved[1]["status"], "fallback")
        self.assertEqual(resolved[1]["resolved_tag"], "sha-bbbbbbb")

    def test_resolve_images_fails_when_no_manifest_exists(self) -> None:
        images = [
            {
                "name": "ghcr.io/usercristian/sthackton-multicloud/ngo-service",
                "newName": "ghcr.io/usercristian/sthackton-multicloud/ngo-service",
                "newTag": "sha-missing",
                "digest": "",
            }
        ]
        with self.assertRaises(RuntimeError) as ctx:
            MOD.resolve_images(
                images,
                manifest_checker=lambda _: False,
                fallback_finder=lambda _: [],
            )
        self.assertIn("ci-apps.yml", str(ctx.exception))

    def test_oci_registry_orders_tags_by_git_recency(self) -> None:
        def fake_http(url: str, _headers: dict[str, str]) -> object:
            if "ghcr.io/token" in url:
                return {"token": "fake-bearer"}
            return {
                "name": "usercristian/sthackton-multicloud/ngo-service",
                "tags": ["latest", "sha-1111111", "sha-2222222", "sha-3333333"],
            }

        ordered = MOD.fetch_candidates_oci_registry(
            "ghcr.io/usercristian/sthackton-multicloud/ngo-service",
            "usercristian",
            "fake-token",
            git_commits=[
                "3333333000000000000000000000000000000000",
                "1111111000000000000000000000000000000000",
            ],
            http_get=fake_http,
        )
        self.assertEqual(
            [tag for tag, _ in ordered],
            ["sha-3333333", "sha-1111111", "sha-2222222"],
        )


if __name__ == "__main__":
    unittest.main()
