#!/usr/bin/env python3
"""Prepare ingress-rule updates for the temporary self-healing runner access."""

import json
import sys
from pathlib import Path


def is_self_healing_rule(rule, runner_cidr, description):
    tcp_options = rule.get("tcp-options") or {}
    destination = tcp_options.get("destination-port-range") or {}
    return (
        rule.get("description") == description
        and rule.get("source") == runner_cidr
        and str(rule.get("protocol")) == "6"
        and rule.get("source-type", "CIDR_BLOCK") == "CIDR_BLOCK"
        and not rule.get("is-stateless", False)
        and destination.get("min") == 6443
        and destination.get("max") == 6443
    )


def has_run_description(rule, description):
    return rule.get("description") == description


def convert_port_options(options):
    if not isinstance(options, dict):
        return None
    converted = {}
    for old_name, new_name in (
        ("destination-port-range", "destinationPortRange"),
        ("source-port-range", "sourcePortRange"),
    ):
        port_range = options.get(old_name)
        if isinstance(port_range, dict):
            converted[new_name] = {
                key: port_range[key]
                for key in ("min", "max")
                if port_range.get(key) is not None
            }
    return converted or None


def convert_rule(rule):
    converted = {
        "isStateless": rule.get("is-stateless", False),
        "protocol": rule["protocol"],
    }
    for old_name, new_name in (
        ("description", "description"),
        ("source", "source"),
        ("source-type", "sourceType"),
    ):
        if rule.get(old_name) is not None:
            converted[new_name] = rule[old_name]

    icmp_options = rule.get("icmp-options")
    if isinstance(icmp_options, dict):
        converted["icmpOptions"] = {
            key: icmp_options[key]
            for key in ("type", "code")
            if icmp_options.get(key) is not None
        }

    for old_name, new_name in (
        ("tcp-options", "tcpOptions"),
        ("udp-options", "udpOptions"),
    ):
        options = convert_port_options(rule.get(old_name))
        if options:
            converted[new_name] = options
    return converted


def main():
    if len(sys.argv) != 6:
        raise SystemExit(
            "Usage: oci-self-healing-security-list.py "
            "<add|remove|check> <source> <output> <runner-cidr> <description>"
        )

    mode, source_path, output_path, runner_cidr, description = sys.argv[1:]
    rules = json.loads(Path(source_path).read_text())
    if rules is None:
        rules = []
    if not isinstance(rules, list):
        raise SystemExit("OCI ingress rules must be a JSON list.")

    matches = [
        rule for rule in rules
        if is_self_healing_rule(rule, runner_cidr, description)
    ]
    named_rules = [
        rule for rule in rules
        if has_run_description(rule, description)
    ]
    if mode == "add":
        if named_rules and not matches:
            raise SystemExit(
                "The run-specific rule description already exists with "
                "unexpected ingress settings."
            )
        if len(matches) > 1:
            raise SystemExit("Duplicate self-healing ingress rules found.")
        if not matches:
            rules.append({
                "description": description,
                "is-stateless": False,
                "protocol": "6",
                "source": runner_cidr,
                "source-type": "CIDR_BLOCK",
                "tcp-options": {
                    "destination-port-range": {"min": 6443, "max": 6443}
                },
            })
        result = {"rule_added": not matches}
    elif mode == "remove":
        rules = [
            rule for rule in rules
            if not has_run_description(rule, description)
        ]
        result = len(named_rules)
    elif mode == "check":
        if any(has_run_description(rule, description) for rule in rules):
            raise SystemExit("Self-healing ingress rule remains in the Security List.")
        result = "absent"
    else:
        raise SystemExit(f"Unsupported mode: {mode}")

    Path(output_path).write_text(
        json.dumps([convert_rule(rule) for rule in rules])
    )
    if isinstance(result, dict):
        print(json.dumps(result))
    else:
        print(result)


if __name__ == "__main__":
    main()
