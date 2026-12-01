"""Advisory, network-requesting diagnosis for services hosted on Android."""

from dataclasses import dataclass
import argparse

import http.client
import json
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request


@dataclass(frozen=True)
class Diagnosis:
    layer: str
    action: str
    affected: tuple[str, ...]


def classify(*, phone: bool, ssh: bool, services: dict[str, bool]) -> Diagnosis:
    failed = tuple(name for name, healthy in services.items() if not healthy)
    if not phone:
        return Diagnosis("unreachable_or_stopped", "none", failed)
    if not ssh:
        return Diagnosis("ssh", "none", failed)
    return Diagnosis("service", "review", failed) if failed else Diagnosis("healthy", "none", ())


def load_config(data: dict) -> dict:
    if not isinstance(data, dict):
        raise ValueError("Config must be a JSON object")
    if not {"host", "services"} <= set(data) or not set(data) <= {"host", "services", "ssh_port", "ssh_user", "ssh_key"}:
        raise ValueError("Config needs host and services; recovery commands are not accepted")
    host = data["host"]
    if not isinstance(host, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}", host):
        raise ValueError("Invalid hostname")
    port = data.get("ssh_port", 22)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Invalid SSH port")
    user = data.get("ssh_user", "")
    if not isinstance(user, str) or (user and not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{0,40}", user)):
        raise ValueError("Invalid SSH user")
    key = data.get("ssh_key")
    if key is not None and (not isinstance(key, str) or not key.startswith("/") or
                            any(ord(c) < 32 or ord(c) == 127 for c in key)):
        raise ValueError("SSH key must be an absolute private file path")
    if not isinstance(data["services"], dict) or not data["services"]:
        raise ValueError("Services must be a nonempty mapping")
    for name, url in data["services"].items():
        parsed = urllib.parse.urlsplit(url) if isinstance(url, str) else None
        if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,40}", name):
            raise ValueError("Invalid service name")
        try:
            valid_port = parsed is not None and (parsed.port is None or 1 <= parsed.port <= 65535)
        except ValueError:
            valid_port = False
        if (not parsed or parsed.scheme not in {"http", "https"} or
            parsed.hostname != host.lower() or not valid_port or parsed.fragment or parsed.query or
            any(ord(c) < 32 or ord(c) == 127 for c in url) or
            parsed.username is not None or parsed.password is not None):
            raise ValueError("Invalid service URL")
    return data


def tcp_probe(host: str, port: int = 22, timeout: float = 3) -> bool:
    import socket
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def ssh_probe(host: str, port: int, user: str, key: str | None) -> bool:
    # No local shell, only a fixed remote `true` check; no interactive auth or new host-key acceptance.
    command = ["ssh", "-F", "/dev/null", "-p", str(port), "-o", "BatchMode=yes",
               "-o", "StrictHostKeyChecking=yes", "-o", "ClearAllForwardings=yes",
               "-o", "PermitLocalCommand=no", "-o", "ConnectTimeout=3"]
    if key:
        command.extend(["-i", key, "-o", "IdentitiesOnly=yes"])
    command.extend([f"{user}@{host}" if user else host, "true"])
    try:
        return subprocess.run(command, capture_output=True, timeout=6).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def http_probe(url: str) -> bool:
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, request, fp, code, message, headers, newurl):
            return None
    result = [False]
    def request_once() -> None:
        try:
            request = urllib.request.Request(url, method="GET", headers={"User-Agent": "android-homelab-diagnose/0.1"})
            with urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect).open(request, timeout=4) as response:
                result[0] = 200 <= response.status < 300
        except (urllib.error.URLError, http.client.HTTPException, OSError, TimeoutError, ValueError):
            pass
    # Socket timeouts are per read, not a total deadline; a slow drip can run forever.
    worker = threading.Thread(target=request_once, daemon=True)
    worker.start()
    worker.join(timeout=4)
    return result[0] if not worker.is_alive() else False


def diagnose(config: dict) -> Diagnosis:
    port = config.get("ssh_port", 22)
    port_open = tcp_probe(config["host"], port)
    ssh = ssh_probe(config["host"], port, config.get("ssh_user", ""), config.get("ssh_key")) if port_open else False
    services = {name: http_probe(url) for name, url in config["services"].items()}
    return classify(phone=port_open or any(services.values()), ssh=ssh, services=services)


def main() -> None:
    parser = argparse.ArgumentParser(description="Advisory layered health check; never restarts services")
    parser.add_argument("config", help="private JSON config with host and named service URLs")
    args = parser.parse_args()
    try:
        with open(args.config, encoding="utf-8") as source:
            config = load_config(json.load(source))
    except json.JSONDecodeError as error:
        parser.error(f"Invalid JSON at line {error.lineno}, column {error.colno}")
    except (OSError, UnicodeError, ValueError) as error:
        parser.error(f"Cannot load config: {error}")
    result = diagnose(config)
    print(json.dumps(result.__dict__))
    sys.exit(0 if result.layer == "healthy" else 1)


if __name__ == "__main__":
    main()
