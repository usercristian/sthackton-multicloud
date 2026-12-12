#!/usr/bin/env python3

import configparser
import os
import sys
from pathlib import Path


CREDENTIAL_KEYS = {
    "AWS_ACCESS_KEY_ID": "aws_access_key_id",
    "AWS_SECRET_ACCESS_KEY": "aws_secret_access_key",
    "AWS_SESSION_TOKEN": "aws_session_token",
}


def clean_value(value):
    value = value.strip().strip("\"'").strip()
    if any(character in value for character in ("\r", "\n", "\0")):
        raise ValueError
    return value


def write_credentials_file(path, contents):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as credentials_file:
        os.fchmod(credentials_file.fileno(), 0o600)
        credentials_file.write(contents)


def read_ini_credentials(credentials_file):
    parser = configparser.ConfigParser(interpolation=None, strict=True)
    try:
        with credentials_file.open(encoding="utf-8") as source:
            parser.read_file(source)
    except (configparser.Error, OSError, UnicodeError):
        raise ValueError from None

    section_name = next(
        (name for name in parser.sections() if name.lower() == "default"),
        None,
    )
    if section_name is not None:
        section = parser[section_name]
    elif parser.sections():
        section = parser[parser.sections()[0]]
    elif parser.defaults():
        section = parser.defaults()
    else:
        raise ValueError

    values = {}
    for environment_name, ini_name in CREDENTIAL_KEYS.items():
        values[environment_name] = clean_value(section.get(ini_name, ""))
    if not values["AWS_ACCESS_KEY_ID"] or not values["AWS_SECRET_ACCESS_KEY"]:
        raise ValueError
    return values


def main():
    github_env = os.environ.get("GITHUB_ENV")
    runner_temp = os.environ.get("RUNNER_TEMP")
    if not github_env or not runner_temp:
        raise SystemExit("ERRO: Ambiente do GitHub Actions incompleto.")

    credentials_file = Path(runner_temp) / "aws-credentials"
    ini_contents = os.environ.get("AWS_CREDENTIALS", "")
    if not ini_contents.strip():
        raise SystemExit(
            "ERRO: GitHub Secret AWS_CREDENTIALS ausente ou vazio; "
            "configure o bloco INI do AWS Academy."
        )

    try:
        write_credentials_file(credentials_file, ini_contents)
        values = read_ini_credentials(credentials_file)
    except (OSError, ValueError):
        raise SystemExit(
            "ERRO: GitHub Secret AWS_CREDENTIALS contém um INI inválido; "
            "aws_access_key_id e aws_secret_access_key são obrigatórios."
        ) from None

    for value in values.values():
        if value:
            sys.stdout.write(f"::add-mask::{value}\n")

    with Path(github_env).open("a", encoding="utf-8") as environment_file:
        environment_file.write(
            f"AWS_SHARED_CREDENTIALS_FILE={credentials_file}\n"
        )
        for name, value in values.items():
            environment_file.write(f"{name}={value}\n")


if __name__ == "__main__":
    main()
