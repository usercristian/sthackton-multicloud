#!/usr/bin/env python3
"""Validate GHCR immutable image references in a Kustomize overlay before deploy.

Uses `docker manifest inspect` authenticated with a temporary Docker config.
When a configured `sha-*` tag returns `manifest unknown`, attempts fallback to
the latest published `sha-*` tag in GHCR (via GitHub Packages API or OCI v2
tags list ordered by local git history) and optionally updates the local
kustomization.yaml copy prior to `kustomize build | kubectl apply`.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

SHA_TAG_RE = re.compile(r"^sha-[0-9a-f]{7,40}$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


def parse_kustomization_images(kustomization_path: Path) -> list[dict[str, str]]:
    """Extract GHCR image override entries from a kustomization.yaml file."""
    lines = kustomization_path.read_text(encoding="utf-8").splitlines()
    images: list[dict[str, str]] = []
    in_images = False
    current: dict[str, str] | None = None

    for line in lines:
        stripped = line.strip()
        if not in_images:
            if line.startswith("images:"):
                in_images = True
            continue

        if line and not line.startswith(" ") and not line.startswith("#"):
            break

        if line.startswith("  - name: "):
            if current is not None:
                images.append(current)
            name = line.removeprefix("  - name: ").strip()
            current = {"name": name, "newName": name, "newTag": "", "digest": ""}
        elif current is not None and stripped.startswith("newName:"):
            current["newName"] = stripped.removeprefix("newName:").strip()
        elif current is not None and stripped.startswith("newTag:"):
            current["newTag"] = stripped.removeprefix("newTag:").strip()
        elif current is not None and stripped.startswith("digest:"):
            current["digest"] = stripped.removeprefix("digest:").strip()

    if current is not None:
        images.append(current)

    return [img for img in images if img["newName"].startswith("ghcr.io/")]


def update_kustomization_file(
    kustomization_path: Path,
    updates: dict[str, tuple[str, str]],
) -> None:
    """Update newTag (and digest if provided, removing stale digest) in kustomization.yaml."""
    if not updates:
        return

    lines = kustomization_path.read_text(encoding="utf-8").splitlines(keepends=True)
    new_lines: list[str] = []
    current_name: str | None = None
    pending_digest: str | None = None

    for line in lines:
        if line.startswith("  - name: "):
            if pending_digest:
                new_lines.append(f"    digest: {pending_digest}\n")
                pending_digest = None
            current_name = line.removeprefix("  - name: ").strip()
            new_lines.append(line)
            continue

        if current_name in updates:
            resolved_tag, resolved_digest = updates[current_name]
            if line.startswith("    newTag: "):
                new_lines.append(f"    newTag: {resolved_tag}\n")
                pending_digest = resolved_digest or None
                continue
            if line.startswith("    digest: "):
                if pending_digest:
                    new_lines.append(f"    digest: {pending_digest}\n")
                    pending_digest = None
                continue

        if pending_digest and not line.startswith("    "):
            new_lines.append(f"    digest: {pending_digest}\n")
            pending_digest = None
            current_name = None

        new_lines.append(line)

    if pending_digest:
        new_lines.append(f"    digest: {pending_digest}\n")

    kustomization_path.write_text("".join(new_lines), encoding="utf-8")


def _http_get_json(url: str, headers: dict[str, str], timeout: int = 15) -> object:
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_candidates_github_packages(
    image_name: str,
    token: str,
    http_get: Callable[[str, dict[str, str]], object] = _http_get_json,
) -> list[tuple[str, str]]:
    """Return newest-first (tag, digest) candidates via GitHub Packages REST API."""
    # image_name: ghcr.io/<owner>/<repo>/<service>
    path = image_name.removeprefix("ghcr.io/")
    parts = path.split("/", 1)
    if len(parts) != 2:
        return []
    owner, pkg_path = parts
    encoded_pkg = urllib.parse.quote(pkg_path, safe="")
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "solidarytech-bootstrap",
    }

    for scope in ("users", "orgs"):
        url = (
            f"https://api.github.com/{scope}/{urllib.parse.quote(owner, safe='')}"
            f"/packages/container/{encoded_pkg}/versions?per_page=30"
        )
        try:
            payload = http_get(url, headers)
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError):
            continue
        if not isinstance(payload, list):
            continue
        candidates: list[tuple[str, str]] = []
        for version in payload:
            if not isinstance(version, dict):
                continue
            digest = str(version.get("name") or "")
            if not DIGEST_RE.fullmatch(digest):
                digest = ""
            tags = (
                version.get("metadata", {})
                .get("container", {})
                .get("tags", [])
            )
            for tag in tags:
                if isinstance(tag, str) and SHA_TAG_RE.fullmatch(tag):
                    candidates.append((tag, digest))
        if candidates:
            return candidates
    return []


def fetch_candidates_oci_registry(
    image_name: str,
    username: str,
    token: str,
    git_commits: list[str] | None = None,
    http_get: Callable[[str, dict[str, str]], object] = _http_get_json,
) -> list[tuple[str, str]]:
    """Return (tag, '') candidates via GHCR OCI Registry v2 /tags/list ordered by git history."""
    repo_path = image_name.removeprefix("ghcr.io/")
    basic = base64.b64encode(f"{username}:{token}".encode("utf-8")).decode("ascii")
    token_url = (
        "https://ghcr.io/token?service=ghcr.io&scope="
        + urllib.parse.quote(f"repository:{repo_path}:pull", safe="")
    )
    try:
        tok_resp = http_get(token_url, {"Authorization": f"Basic {basic}"})
        if not isinstance(tok_resp, dict) or not tok_resp.get("token"):
            return []
        bearer = str(tok_resp["token"])
        tags_resp = http_get(
            f"https://ghcr.io/v2/{repo_path}/tags/list",
            {"Authorization": f"Bearer {bearer}"},
        )
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError):
        return []

    if not isinstance(tags_resp, dict):
        return []
    raw_tags = [
        t for t in (tags_resp.get("tags") or [])
        if isinstance(t, str) and SHA_TAG_RE.fullmatch(t)
    ]
    if not raw_tags:
        return []

    if git_commits is None:
        git_commits = _load_local_git_commits()

    rank = {sha: idx for idx, sha in enumerate(git_commits)}

    def sort_key(tag: str) -> tuple[int, str]:
        sha_part = tag.removeprefix("sha-")
        if sha_part in rank:
            return (rank[sha_part], tag)
        for full_sha, idx in rank.items():
            if full_sha.startswith(sha_part):
                return (idx, tag)
        return (len(rank) + 1, tag)

    ordered = sorted(raw_tags, key=sort_key)
    return [(tag, "") for tag in ordered]


def _load_local_git_commits(limit: int = 300) -> list[str]:
    try:
        res = subprocess.run(
            ["git", "rev-list", f"--max-count={limit}", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        )
        return [line.strip() for line in res.stdout.splitlines() if line.strip()]
    except (subprocess.SubprocessError, OSError):
        return []


def docker_login(docker_config: Path, username: str, token: str) -> None:
    env = os.environ.copy()
    env["DOCKER_CONFIG"] = str(docker_config)
    res = subprocess.run(
        ["docker", "login", "ghcr.io", "-u", username, "--password-stdin"],
        input=token,
        text=True,
        capture_output=True,
        env=env,
    )
    if res.returncode != 0:
        raise RuntimeError("Falha ao autenticar no GHCR via docker login.")


def docker_manifest_exists(docker_config: Path, image_ref: str) -> bool:
    env = os.environ.copy()
    env["DOCKER_CONFIG"] = str(docker_config)
    res = subprocess.run(
        ["docker", "manifest", "inspect", image_ref],
        capture_output=True,
        text=True,
        env=env,
    )
    return res.returncode == 0


def resolve_images(
    images: list[dict[str, str]],
    manifest_checker: Callable[[str], bool],
    fallback_finder: Callable[[str], list[tuple[str, str]]],
) -> list[dict[str, str]]:
    """Validate each GHCR image and resolve latest published sha-* fallback on manifest unknown."""
    results: list[dict[str, str]] = []
    for entry in images:
        name = entry["name"]
        new_name = entry["newName"]
        new_tag = entry["newTag"]
        digest = entry["digest"]

        primary_ref = f"{new_name}:{new_tag}" if new_tag else new_name
        digest_ref = f"{new_name}@{digest}" if digest else ""

        primary_ok = bool(new_tag) and manifest_checker(primary_ref)
        if primary_ok and (not digest_ref or manifest_checker(digest_ref)):
            results.append(
                {
                    "name": name,
                    "image": new_name,
                    "configured_tag": new_tag,
                    "resolved_tag": new_tag,
                    "resolved_digest": digest,
                    "status": "verified",
                }
            )
            continue

        resolved_tag = ""
        resolved_digest = ""
        for candidate_tag, candidate_digest in fallback_finder(new_name):
            candidate_ref = f"{new_name}:{candidate_tag}"
            if manifest_checker(candidate_ref):
                resolved_tag = candidate_tag
                if candidate_digest and manifest_checker(f"{new_name}@{candidate_digest}"):
                    resolved_digest = candidate_digest
                break

        if not resolved_tag:
            raise RuntimeError(
                f"Manifesto indisponível no GHCR para '{primary_ref}' e nenhuma tag "
                f"publicada 'sha-*' encontrada como fallback. Execute o workflow "
                f".github/workflows/ci-apps.yml (workflow_dispatch) para publicar as "
                f"imagens multi-arch no GHCR e atualizar os overlays GitOps."
            )

        results.append(
            {
                "name": name,
                "image": new_name,
                "configured_tag": new_tag,
                "resolved_tag": resolved_tag,
                "resolved_digest": resolved_digest,
                "status": "fallback",
            }
        )
    return results


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Valida manifestos GHCR no overlay Kustomize e resolve fallback sha-*."
    )
    parser.add_argument("--kustomization", required=True, type=Path)
    parser.add_argument("--username", required=True)
    parser.add_argument("--update-kustomization", action="store_true")
    parser.add_argument("--output-json", type=Path, default=None)
    args = parser.parse_args()

    token = os.environ.get("GHCR_PULL_TOKEN", "").strip()
    if not token:
        print("ERRO: Variável GHCR_PULL_TOKEN não definida.", file=sys.stderr)
        return 1

    images = parse_kustomization_images(args.kustomization)
    if not images:
        print(
            f"ERRO: Nenhuma imagem ghcr.io encontrada em {args.kustomization}.",
            file=sys.stderr,
        )
        return 1

    docker_config = Path(tempfile.mkdtemp(prefix="solidarytech-ghcr-"))
    os.chmod(docker_config, 0o700)
    try:
        docker_login(docker_config, args.username, token)

        def check_manifest(ref: str) -> bool:
            return docker_manifest_exists(docker_config, ref)

        def find_fallbacks(image_name: str) -> list[tuple[str, str]]:
            candidates = fetch_candidates_github_packages(image_name, token)
            if candidates:
                return candidates
            return fetch_candidates_oci_registry(image_name, args.username, token)

        resolved = resolve_images(images, check_manifest, find_fallbacks)
    except RuntimeError as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(docker_config, ignore_errors=True)

    fallback_updates: dict[str, tuple[str, str]] = {}
    for item in resolved:
        if item["status"] == "verified":
            print(f"OK GHCR verificado: {item['image']}:{item['resolved_tag']}")
        else:
            print(
                f"AVISO: '{item['image']}:{item['configured_tag']}' ausente no GHCR "
                f"(manifest unknown); usando fallback publicado '{item['resolved_tag']}'. "
                f"Execute ci-apps.yml para sincronizar o overlay no Git."
            )
            fallback_updates[item["name"]] = (
                item["resolved_tag"],
                item["resolved_digest"],
            )

    if args.update_kustomization and fallback_updates:
        update_kustomization_file(args.kustomization, fallback_updates)
        print(
            f"Overlay local {args.kustomization} atualizado temporariamente com "
            f"{len(fallback_updates)} tag(s) de fallback validadas no GHCR."
        )

    if args.output_json is not None:
        args.output_json.write_text(json.dumps(resolved, indent=2), encoding="utf-8")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
