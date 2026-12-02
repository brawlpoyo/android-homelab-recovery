"""Guided, read-only setup for an existing private Termux homelab."""

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

from recovery import diagnose, load_config


def main(argv=None):
    parser = argparse.ArgumentParser(description="Create a private read-only monitoring config")
    parser.add_argument("--output", type=Path, default=Path("config.json"))
    args = parser.parse_args(argv)
    if args.output.is_symlink() or args.output.exists():
        print(f"Refusing to overwrite {args.output}", file=sys.stderr)
        return 2
    print("Read-only setup. Have your Termux SSH host key verified and key-based login working first.")
    print("No passwords, tokens or SSH private-key contents are requested.")
    try:
        host = input("Android private hostname or IPv4 address: ").strip()
        port_text = input("Termux SSH port [8022]: ").strip() or "8022"
        user = input("Termux SSH username: ").strip()
        key = input("Absolute SSH private-key file path [use SSH default]: ").strip()
        name = input("Service name (a short label): ").strip()
        url = input("HTTP(S) 2xx health URL on that same host: ").strip()
        config = {"host": host, "ssh_port": int(port_text), "ssh_user": user,
                  "services": {name: url}}
        if key:
            config["ssh_key"] = key
        load_config(config)
        if key and (not Path(key).is_file() or not os.access(key, os.R_OK)):
            raise ValueError("SSH key path is not a readable file")
        # Write completely before exposing the config. A hard-link publish is
        # atomic and refuses an existing destination, including a symlink.
        fd, temporary = tempfile.mkstemp(prefix=".config-", dir=args.output.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump(config, file, indent=2)
                file.write("\n")
                file.flush()
                os.fsync(file.fileno())
            os.link(temporary, args.output, follow_symlinks=False)
        finally:
            os.unlink(temporary)
        print(f"Private config saved to {args.output}. Checking SSH and HTTP (no restarts)...")
        result = diagnose(config)
        print(json.dumps(result.__dict__))
        if result.layer != "healthy":
            print("Diagnosis is not healthy. Check the SSH host key, login and URL; no restart was attempted.")
        return 0 if result.layer == "healthy" else 1
    except (ValueError, OSError, EOFError, KeyboardInterrupt) as error:
        print(f"Setup stopped: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
