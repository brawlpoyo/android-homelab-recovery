"""Opt-in, bounded recovery of explicitly mapped Termux runit services."""

import argparse
import fcntl
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time

from recovery import diagnose, load_config

PREFIX = "/data/data/com.termux/files/usr"


def load_policy(data: dict, config: dict | None = None) -> dict:
    if not isinstance(data, dict) or set(data) != {"restart_services", "cooldown_seconds"}:
        raise ValueError("Policy requires restart_services and cooldown_seconds only")
    mapping = data["restart_services"]
    if not isinstance(mapping, dict) or not mapping:
        raise ValueError("restart_services must be a nonempty object")
    for service, target in mapping.items():
        if (not isinstance(service, str) or not isinstance(target, str) or
            not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,40}", service) or
            not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,40}", target) or
            target == "sshd" or (config is not None and service not in config["services"])):
            raise ValueError("Invalid or unmapped recovery service (sshd is forbidden)")
    cooldown = data["cooldown_seconds"]
    if type(cooldown) is not int or not 300 <= cooldown <= 604800:
        raise ValueError("cooldown_seconds must be 300..604800")
    return data


def restart_service(config: dict, service: str) -> bool:
    """Use a fixed Termux runit command and reject unsafe service names."""
    if not isinstance(service, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,40}", service) or service == "sshd":
        raise ValueError("Invalid runit service name")
    command = ["ssh", "-F", "/dev/null", "-p", str(config.get("ssh_port", 22)),
               "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
               "-o", "ClearAllForwardings=yes", "-o", "PermitLocalCommand=no",
               "-o", "ConnectTimeout=3"]
    if config.get("ssh_key"):
        command.extend(["-i", config["ssh_key"], "-o", "IdentitiesOnly=yes"])
    user = config.get("ssh_user", "")
    command.extend([f"{user}@{config['host']}" if user else config["host"],
                    f"{PREFIX}/bin/env", f"SVDIR={PREFIX}/var/service", f"{PREFIX}/bin/sv"])
    try:
        status = subprocess.run([*command, "status", service], capture_output=True, timeout=15)
        # An intentionally stopped or unknown runit target must not be started.
        if status.returncode != 0 or not status.stdout.startswith(f"run: {service}: ".encode("ascii")):
            return False
        # try-restart cannot turn an intervening stopped target back on.
        return subprocess.run([*command, "try-restart", service], capture_output=True, timeout=15).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _read_state(path: Path) -> dict:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, "r", encoding="utf-8") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("State file must be private and owned by this user")
        data = json.load(file)
    if not isinstance(data, dict) or any(not isinstance(k, str) or type(v) not in (int, float) or
                                         not math.isfinite(v) or v < 0 for k, v in data.items()):
        raise ValueError("Invalid state file")
    return data


def _write_state(path: Path, data: dict) -> None:
    fd, name = tempfile.mkstemp(prefix=".state-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            os.chmod(name, 0o600)
            json.dump(data, file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(name, path)
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory_fd)  # Durable rename before a remote restart.
        finally:
            os.close(directory_fd)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def run_cycle(config: dict, policy: dict, state_path: Path, *, apply: bool = False) -> dict:
    """One attempt maximum, only after two matching diagnoses with SSH healthy."""
    config = load_config(config)
    policy = load_policy(policy, config)
    state_path = Path(state_path)
    if apply:
        state_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory = state_path.parent.stat()
        if not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid() or directory.st_mode & 0o077:
            raise ValueError("State directory must be private and owned by this user")
        lock_path = state_path.with_name(state_path.name + ".lock")
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            lock_info = os.fstat(lock_fd)
            if not stat.S_ISREG(lock_info.st_mode) or lock_info.st_uid != os.getuid() or lock_info.st_mode & 0o077:
                raise ValueError("Lock file must be private and owned by this user")
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return _cycle(config, policy, state_path, apply=True)
        finally:
            os.close(lock_fd)
    return _cycle(config, policy, state_path, apply=False)


def _cycle(config: dict, policy: dict, state_path: Path, *, apply: bool) -> dict:
    first = diagnose(config)
    if first.layer != "service":
        return {"action": "none", "reason": first.layer}
    candidates = [s for s in policy["restart_services"] if s in first.affected]
    if not candidates:
        return {"action": "none", "reason": "no_allowlisted_failure"}
    time.sleep(5)
    second = diagnose(config)
    confirmed = [s for s in candidates if second.layer == "service" and s in second.affected]
    if not confirmed:
        return {"action": "none", "reason": "failure_not_confirmed"}
    if not apply:
        service = confirmed[0]
        return {"action": "would_restart", "service": service,
                "target": policy["restart_services"][service]}
    state = _read_state(state_path)
    now = time.time()
    for service in confirmed:
        target = policy["restart_services"][service]
        key = f"{config['host']}:{config.get('ssh_port', 22)}:{config.get('ssh_user', '')}:{target}"
        last = state.get(key, 0)
        if now >= last and now - last >= policy["cooldown_seconds"]:
            break  # Never restart multiple services in one run.
    else:
        return {"action": "none", "reason": "cooldown", "service": confirmed[0]}
    state[key] = now
    _write_state(state_path, state)  # Fail closed if cooldown cannot be persisted.
    attempted = restart_service(config, target)
    if not attempted:
        return {"action": "restart_failed", "service": service}
    time.sleep(5)
    after = diagnose(config)
    return {"action": "recovered" if after.layer == "healthy" else "restart_attempted",
            "service": service, "postcheck_layer": after.layer,
            "remaining_affected": list(after.affected)}


def result_exit_code(result: dict) -> int:
    """Keep unresolved incidents visible to unattended callers."""
    if result["action"] == "none":
        return 0 if result["reason"] == "healthy" else 1
    return 0 if result["action"] == "recovered" else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="Opt-in Termux runit recovery; dry-run unless --apply")
    parser.add_argument("config", help="private diagnosis JSON config")
    parser.add_argument("policy", help="private service-to-runit-name policy JSON")
    parser.add_argument("--apply", action="store_true", help="permit a bounded remote restart")
    parser.add_argument("--state", type=Path, default=Path.home() / ".local/state/android-homelab-recovery/state.json")
    args = parser.parse_args()
    try:
        with open(args.config, encoding="utf-8") as f:
            config = load_config(json.load(f))
        with open(args.policy, encoding="utf-8") as f:
            policy = load_policy(json.load(f), config)
        result = run_cycle(config, policy, args.state, apply=args.apply)
    except (OSError, ValueError, UnicodeError, json.JSONDecodeError, BlockingIOError) as error:
        parser.error(f"Cannot run recovery: {error}")
    print(json.dumps(result))
    sys.exit(result_exit_code(result))


if __name__ == "__main__":
    main()
