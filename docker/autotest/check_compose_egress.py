#!/usr/bin/env python3
"""ENV=test egress rule: every service except the reverse proxy sits ONLY on internal networks.

    python3 <setup>/docker/autotest/check_compose_egress.py --config-json FILE      # `docker compose config` (JSON or YAML)
    python3 <setup>/docker/autotest/check_compose_egress.py --sources SETUP PROJECT  # offline: merge the source files

Exit 0 = the rule holds; 1 = a service has a way out (printed); 2 = usage / unreadable input.

The offline mode merges what decides the networks (setup's docker/network.yml, the core and
SERVICES compose files, setup's autotest overlay when the project uses setup's e2e runner, the
project's compose/common.yaml and compose/test.yaml) the way Compose
merges mappings. It is a model, not Compose: the --config-json mode on the real resolved
configuration is the authoritative check whenever Docker answers.
"""
import argparse
import re
import sys
from pathlib import Path

import yaml

# The one service allowed a non-internal network: it publishes the ports and only proxies to the
# web server. Everything that runs shop code, Node or a browser must stay inside.
EDGE_SERVICES = {"nginx-proxy"}


def merge(base, over):
    """Compose-style merge for what matters here: mappings merge recursively, lists become mappings."""
    if isinstance(base, list):
        base = {k: {} for k in base}
    if isinstance(over, list):
        over = {k: {} for k in over}
    if not isinstance(base, dict) or not isinstance(over, dict):
        return over if over is not None else base
    out = dict(base)
    for k, v in over.items():
        out[k] = merge(out[k], v) if k in out else v
    return out


def problems(model):
    """Every (service, network) pair that gives a non-edge service a way out; [] = the rule holds."""
    nets = model.get("networks") or {}
    out = []
    for name, svc in (model.get("services") or {}).items():
        mode = svc.get("network_mode")
        if mode not in (None, "none") and name not in EDGE_SERVICES:
            out.append(f"{name}: network_mode {mode}")
            continue
        joined = svc.get("networks")
        if joined is None:
            joined = {"default": {}}
        if isinstance(joined, list):
            joined = {k: {} for k in joined}
        if name in EDGE_SERVICES:
            continue
        for net in joined:
            spec = nets.get(net) or {}
            if spec.get("internal") is not True:
                out.append(f"{name}: network {net} ({spec.get('name', net)}) is not internal")
    return out


def load_sources(setup, project):
    """The compose model setup would build for ENV=test, reduced to services/networks."""
    docker = Path(setup) / "docker" / "docker"
    env = {}
    for f in (Path(project) / "env" / "common.env",):
        for line in f.read_text().splitlines():
            m = re.match(r"^([A-Z_][A-Z0-9_]*)=(.*)$", line)
            if m:
                env[m.group(1)] = m.group(2).strip().strip('"').strip("'")
    engine = env.get("DATABASE_ENGINE") or "mysql"
    files = [docker / "network.yml"] + [docker / n / "docker-compose.yml" for n in ("nginx-proxy", "apache", engine, "php-fpm")]
    services = env.get("SERVICES", "").split()
    files += [docker / n / "docker-compose.yml" for n in services]
    own = Path(project) / "config" / "playwright"
    if "playwright" in services and not (own.is_dir() and any(own.iterdir())):
        files.append(docker / "playwright" / "autotest.yml")
    files += [Path(project) / "compose" / n for n in ("base.yaml", "common.yaml", "test.yaml")]
    model = {}
    for f in files:
        if f.is_file():
            data = yaml.safe_load(f.read_text()) or {}
            model = merge(model, {k: data[k] for k in ("services", "networks") if k in data})
    # build-only images never run (setup profile build_only)
    for name, svc in list((model.get("services") or {}).items()):
        if "build_only" in (svc.get("profiles") or []):
            del model["services"][name]
    return model


def main(argv=None):
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--config-json")
    g.add_argument("--sources", nargs=2, metavar=("SETUP", "PROJECT"))
    a = ap.parse_args(argv)
    try:
        model = yaml.safe_load(Path(a.config_json).read_text()) if a.config_json else load_sources(*a.sources)
    except (OSError, ValueError, yaml.YAMLError) as e:
        print(f"check_compose_egress: cannot read the configuration: {e}", file=sys.stderr)
        return 2
    if not (model.get("services") or {}):
        print("check_compose_egress: no services in the configuration", file=sys.stderr)
        return 2
    bad = problems(model)
    for p in bad:
        print(f"WAY OUT: {p}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
