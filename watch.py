"""Read-only foreground health watcher; Ctrl-C stops it."""

import argparse
from datetime import datetime, timezone
import json
import sys
import time

from recovery import diagnose, load_config


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read-only Termux SSH/HTTP watcher; Ctrl-C to stop")
    parser.add_argument("config", help="private JSON config")
    parser.add_argument("--interval", type=int, default=300, help="seconds between checks (minimum 60)")
    args = parser.parse_args(argv)
    if args.interval < 60:
        parser.error("--interval must be at least 60 seconds")
    try:
        with open(args.config, encoding="utf-8") as source:
            config = load_config(json.load(source))
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as error:
        parser.error(f"Cannot load config: {error}")
    try:
        while True:
            diagnosis = diagnose(config)
            print(json.dumps({"timestamp": datetime.now(timezone.utc).isoformat(),
                              **diagnosis.__dict__}), flush=True)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
