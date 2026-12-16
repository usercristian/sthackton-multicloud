#!/usr/bin/env python3
"""Utilitario seguro e idempotente para validacao de rede e Secrets Kubernetes.

Evita exposicao de senhas/tokens em argumentos de linha de comando (argv),
elimina pipes com heredoc sobre stdin e valida o contrato de URL-encoding e TLS
de NGO_DATABASE_URL e DONATION_DATABASE_URL sem vazar credenciais em logs.
"""

import argparse
import base64
import ipaddress
import json
import os
import sys
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlsplit


def _read_password(password_file: str, password_env: str) -> str:
    if password_file:
        path = Path(password_file)
        if not path.is_file():
            raise SystemExit("ERRO: Arquivo de senha informado nao existe.")
        value = path.read_text(encoding="utf-8")
    elif password_env:
        value = os.environ.get(password_env, "")
    else:
        raise SystemExit("ERRO: Informe --password-file ou --password-env.")
    if not value:
        raise SystemExit("ERRO: Senha vazia ao montar Secret Kubernetes.")
    return value


def validate_private_ip(candidate: str, public_ip: str = "") -> str:
    cleaned = (candidate or "").strip()
    cleaned_public = (public_ip or "").strip()
    if not cleaned:
        raise ValueError("IP privado do PostgreSQL esta vazio.")
    try:
        addr = ipaddress.IPv4Address(cleaned)
    except ValueError as exc:
        raise ValueError(
            f"Endereco PostgreSQL '{cleaned}' nao e um IPv4 valido."
        ) from exc
    if not addr.is_private:
        raise ValueError(
            f"Endereco PostgreSQL '{cleaned}' nao pertence a faixa privada."
        )
    if cleaned_public and cleaned == cleaned_public:
        raise ValueError(
            "Endereco PostgreSQL coincide com o IP publico da instancia."
        )
    return cleaned


def build_database_urls(
    user: str,
    password: str,
    host: str,
    port: str,
    sslmode: str = "require",
    connect_timeout: str = "10",
) -> tuple[str, str]:
    encoded_user = quote(user, safe="")
    encoded_password = quote(password, safe="")
    query = f"sslmode={quote(sslmode, safe='')}&connect_timeout={quote(str(connect_timeout), safe='')}"
    ngo_url = f"postgresql://{encoded_user}:{encoded_password}@{host}:{port}/ngos?{query}"
    donation_url = (
        f"postgresql://{encoded_user}:{encoded_password}@{host}:{port}/donations?{query}"
    )
    return ngo_url, donation_url


def build_db_secret_manifest(
    *,
    namespace: str,
    name: str,
    host: str,
    port: str,
    user: str,
    password: str,
    public_ip: str = "",
) -> dict:
    validated_host = validate_private_ip(host, public_ip)
    try:
        port_int = int(str(port).strip())
    except ValueError as exc:
        raise ValueError("Porta PostgreSQL invalida.") from exc
    if not (1 <= port_int <= 65535):
        raise ValueError("Porta PostgreSQL fora da faixa 1-65535.")
    if not user or not user.strip():
        raise ValueError("Usuario PostgreSQL nao informado.")
    if not password:
        raise ValueError("Senha PostgreSQL nao informada.")

    ngo_url, donation_url = build_database_urls(
        user=user.strip(),
        password=password,
        host=validated_host,
        port=str(port_int),
    )
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": name,
            "namespace": namespace,
        },
        "type": "Opaque",
        "stringData": {
            "POSTGRES_HOST": validated_host,
            "POSTGRES_PORT": str(port_int),
            "POSTGRES_USER": user.strip(),
            "POSTGRES_PASSWORD": password,
            "NGO_DATABASE_URL": ngo_url,
            "DONATION_DATABASE_URL": donation_url,
        },
    }


def validate_db_secret_payload(
    raw_json: str,
    *,
    expected_host: str,
    expected_port: int,
    expected_user: str = "",
) -> None:
    if not raw_json or not raw_json.strip():
        raise ValueError("Conteudo JSON do Secret solidarytech-db-secret esta vazio.")
    try:
        secret = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise ValueError(
            "Conteudo retornado para solidarytech-db-secret nao e JSON valido."
        ) from exc
    if not isinstance(secret, dict):
        raise ValueError("Objeto JSON do Secret solidarytech-db-secret invalido.")

    data = secret.get("data")
    if not isinstance(data, dict):
        raise ValueError("Campo 'data' ausente em solidarytech-db-secret.")

    def decode_key(key: str) -> str:
        raw_b64 = data.get(key)
        if not isinstance(raw_b64, str) or not raw_b64:
            raise ValueError(f"Chave obrigatoria '{key}' ausente em solidarytech-db-secret.")
        try:
            return base64.b64decode(raw_b64).decode("utf-8")
        except Exception as exc:
            raise ValueError(
                f"Falha ao decodificar chave '{key}' em solidarytech-db-secret."
            ) from exc

    pg_host = decode_key("POSTGRES_HOST")
    pg_port = decode_key("POSTGRES_PORT")
    pg_user = decode_key("POSTGRES_USER")
    pg_password = decode_key("POSTGRES_PASSWORD")

    validate_private_ip(pg_host)
    if pg_host != expected_host:
        raise ValueError(
            f"POSTGRES_HOST no Secret ({pg_host}) diverge do IP privado esperado ({expected_host})."
        )
    if pg_port != str(expected_port):
        raise ValueError(
            f"POSTGRES_PORT no Secret ({pg_port}) diverge da porta esperada ({expected_port})."
        )
    if expected_user and pg_user != expected_user:
        raise ValueError("POSTGRES_USER no Secret diverge do usuario esperado.")

    for key, expected_db in (
        ("NGO_DATABASE_URL", "/ngos"),
        ("DONATION_DATABASE_URL", "/donations"),
    ):
        uri = decode_key(key)
        try:
            parts = urlsplit(uri)
            port = parts.port
        except ValueError as exc:
            raise ValueError(f"{key} possui formato de URI invalido.") from exc

        if parts.scheme != "postgresql":
            raise ValueError(f"{key} deve usar esquema postgresql://.")
        if parts.hostname != expected_host:
            raise ValueError(f"{key} nao aponta para o IP privado esperado.")
        if port != expected_port:
            raise ValueError(f"{key} nao aponta para a porta esperada.")
        if parts.path != expected_db:
            raise ValueError(f"{key} nao aponta para o banco esperado ({expected_db}).")
        if unquote(parts.username or "") != pg_user:
            raise ValueError(f"{key} possui usuario divergente de POSTGRES_USER.")
        if unquote(parts.password or "") != pg_password:
            raise ValueError(
                f"{key} possui senha divergente de POSTGRES_PASSWORD apos URL-decode."
            )

        params = dict(parse_qsl(parts.query, keep_blank_values=True))
        if params.get("sslmode") != "require":
            raise ValueError(f"{key} deve definir sslmode=require.")
        if params.get("connect_timeout") != "10":
            raise ValueError(f"{key} deve definir connect_timeout=10.")


def build_docker_secret_manifest(
    *,
    namespace: str,
    name: str,
    server: str,
    username: str,
    password: str,
) -> dict:
    if not server or not username or not password:
        raise ValueError("Parametros obrigatorios ausentes para dockerconfigjson.")
    auth_raw = f"{username}:{password}".encode("utf-8")
    docker_config = {
        "auths": {
            server: {
                "username": username,
                "password": password,
                "auth": base64.b64encode(auth_raw).decode("ascii"),
            }
        }
    }
    encoded_config = base64.b64encode(
        json.dumps(docker_config, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": name,
            "namespace": namespace,
        },
        "type": "kubernetes.io/dockerconfigjson",
        "data": {
            ".dockerconfigjson": encoded_config,
        },
    }


def build_opaque_secret_manifest(
    *,
    namespace: str,
    name: str,
    entries: dict[str, str],
) -> dict:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": name,
            "namespace": namespace,
        },
        "type": "Opaque",
        "stringData": entries,
    }


def normalize_pem_key(raw: str) -> str:
    normalized = (raw or "").replace("\r\n", "\n").replace("\r", "\n")
    if "\\n" in normalized and "\n" not in normalized.strip():
        normalized = normalized.replace("\\n", "\n")
    normalized = normalized.strip()
    if not normalized:
        raise ValueError("Conteudo da chave privada PEM esta vazio.")
    if "-----BEGIN " not in normalized or "-----END " not in normalized:
        raise ValueError("Chave privada PEM sem cabecalho/rodape valido.")
    return normalized + "\n"


def _cmd_validate_private_ip(args: argparse.Namespace) -> int:
    try:
        validate_private_ip(args.ip, args.public_ip)
    except ValueError as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1
    return 0


def _cmd_render_db_secret(args: argparse.Namespace) -> int:
    password = _read_password(args.password_file, args.password_env)
    try:
        manifest = build_db_secret_manifest(
            namespace=args.namespace,
            name=args.name,
            host=args.host,
            port=args.port,
            user=args.user,
            password=password,
            public_ip=args.public_ip,
        )
    except ValueError as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(json.dumps(manifest))
    return 0


def _cmd_validate_db_secret(args: argparse.Namespace) -> int:
    if args.input_file:
        path = Path(args.input_file)
        if not path.is_file():
            print("ERRO: Arquivo JSON do Secret nao encontrado.", file=sys.stderr)
            return 1
        raw_json = path.read_text(encoding="utf-8")
    else:
        raw_json = sys.stdin.read()

    try:
        validate_db_secret_payload(
            raw_json,
            expected_host=args.expected_host,
            expected_port=int(args.expected_port),
            expected_user=args.expected_user,
        )
    except ValueError as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1
    return 0


def _cmd_render_docker_secret(args: argparse.Namespace) -> int:
    password = os.environ.get(args.password_env, "")
    try:
        manifest = build_docker_secret_manifest(
            namespace=args.namespace,
            name=args.name,
            server=args.server,
            username=args.username,
            password=password,
        )
    except ValueError as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(json.dumps(manifest))
    return 0


def _cmd_render_opaque_secret(args: argparse.Namespace) -> int:
    entries: dict[str, str] = {}
    for spec in args.from_env or []:
        if "=" not in spec:
            print(f"ERRO: Mapeamento invalido '{spec}'; use CHAVE=VAR_ENV.", file=sys.stderr)
            return 1
        key, env_name = spec.split("=", 1)
        value = os.environ.get(env_name, "")
        if not value:
            print(f"ERRO: Variavel obrigatoria '{env_name}' esta vazia.", file=sys.stderr)
            return 1
        entries[key] = value
    for spec in args.from_optional_env or []:
        if "=" not in spec:
            print(f"ERRO: Mapeamento invalido '{spec}'; use CHAVE=VAR_ENV.", file=sys.stderr)
            return 1
        key, env_name = spec.split("=", 1)
        entries[key] = os.environ.get(env_name, "")
    for spec in args.from_literal or []:
        if "=" not in spec:
            print(f"ERRO: Literal invalido '{spec}'; use CHAVE=VALOR.", file=sys.stderr)
            return 1
        key, value = spec.split("=", 1)
        entries[key] = value
    manifest = build_opaque_secret_manifest(
        namespace=args.namespace,
        name=args.name,
        entries=entries,
    )
    sys.stdout.write(json.dumps(manifest))
    return 0


def _cmd_write_pem_key(args: argparse.Namespace) -> int:
    raw = os.environ.get(args.env_var, "")
    try:
        normalized = normalize_pem_key(raw)
    except ValueError as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1
    key_path = Path(args.output)
    key_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
        os.fchmod(handle.fileno(), 0o600)
        handle.write(normalized)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Helper seguro para validacao de rede e geracao de Secrets Kubernetes."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_ip = sub.add_parser("validate-private-ip")
    p_ip.add_argument("ip")
    p_ip.add_argument("--public-ip", default="")
    p_ip.set_defaults(func=_cmd_validate_private_ip)

    p_db = sub.add_parser("render-db-secret")
    p_db.add_argument("--namespace", required=True)
    p_db.add_argument("--name", default="solidarytech-db-secret")
    p_db.add_argument("--host", required=True)
    p_db.add_argument("--port", default="5432")
    p_db.add_argument("--user", required=True)
    p_db.add_argument("--password-file", default="")
    p_db.add_argument("--password-env", default="")
    p_db.add_argument("--public-ip", default="")
    p_db.set_defaults(func=_cmd_render_db_secret)

    p_val = sub.add_parser("validate-db-secret")
    p_val.add_argument("--input-file", default="")
    p_val.add_argument("--expected-host", required=True)
    p_val.add_argument("--expected-port", default="5432")
    p_val.add_argument("--expected-user", default="")
    p_val.set_defaults(func=_cmd_validate_db_secret)

    p_docker = sub.add_parser("render-docker-secret")
    p_docker.add_argument("--namespace", required=True)
    p_docker.add_argument("--name", default="ghcr-secret")
    p_docker.add_argument("--server", default="ghcr.io")
    p_docker.add_argument("--username", required=True)
    p_docker.add_argument("--password-env", required=True)
    p_docker.set_defaults(func=_cmd_render_docker_secret)

    p_opaque = sub.add_parser("render-opaque-secret")
    p_opaque.add_argument("--namespace", required=True)
    p_opaque.add_argument("--name", required=True)
    p_opaque.add_argument("--from-env", action="append")
    p_opaque.add_argument("--from-optional-env", action="append")
    p_opaque.add_argument("--from-literal", action="append")
    p_opaque.set_defaults(func=_cmd_render_opaque_secret)

    p_pem = sub.add_parser("write-pem-key")
    p_pem.add_argument("--env-var", required=True)
    p_pem.add_argument("--output", required=True)
    p_pem.set_defaults(func=_cmd_write_pem_key)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
