# Android Homelab Diagnose (experimental)

A small advisory diagnostic for services on an Android device running Termux SSH. It tests whether the SSH port accepts TCP, whether a non-interactive SSH `true` command succeeds, and whether each configured HTTP GET endpoint returns 2xx. **It never restarts or changes services.** It is not a watchdog, an automatic recovery system, or proof that an application and all its dependencies are healthy.

## Requirements

- Linux with Python 3.10+ and an OpenSSH `ssh` client on the machine running this script. No Python packages or administrator privileges are required. Windows is not supported/tested; macOS is not tested.
- An Android host reachable from that machine on its Termux SSH port and on the chosen service ports (for example via a private LAN or VPN). No public exposure is needed.
- A working SSH login with a *pre-verified* host key in your normal `known_hosts`; a key file is optional if your normal non-interactive SSH credentials work. This tool deliberately does not prompt for passwords or accept unknown host keys.
- HTTP endpoints that are safe to request with GET and accurately indicate service health. Use HTTPS with a trusted certificate where appropriate; Python verifies certificates normally.

## Quick start

1. Download this repository using GitHub's **Code → Download ZIP** and extract it, or run `git clone https://github.com/brawlpoyo/android-homelab-recovery.git`. Open a terminal in the extracted or cloned folder containing `recovery.py`.
2. Copy `config.example.json` to `config.json`. Change the placeholder host **and every URL** to your own device's same DNS name or IPv4 address. Change `ssh_port`, `ssh_user`, and the optional `ssh_key` *absolute path*. Remove any example service you do not have. At least one service is required. Never paste the private key contents, passwords, tokens, or URL query parameters into this file. `config.json` is ignored by Git; still protect its permissions and do not share it.
3. First verify the SSH server's host-key fingerprint using a trusted source (such as your own device console). Then establish the host key and confirm SSH login manually using the **same host, port, user and key** as your config. For example, on Linux:

   ```sh
   ssh -F /dev/null -p 8022 -i /home/you/.ssh/id_ed25519_android termux@android.example.test true
   ```

   Replace all example values. Check the displayed host-key fingerprint against your trusted source **before** accepting it. If you do not use a key file, omit `-i ...`. If you omit `ssh_user` in config, your local username is used. Do not copy host keys blindly from `ssh-keyscan`.
4. Check a health URL manually, ensuring that it uses the same hostname as `host`, returns HTTP 2xx without redirecting, and only performs a safe read. For example, you can inspect its response with `curl -i` if curl is available. The program itself only needs Python and OpenSSH.
5. Run:

   ```sh
   python3 recovery.py config.json
   ```

A healthy result looks like `{"layer":"healthy","action":"none","affected":[]}`. To run the included offline/loopback tests: `python3 -m unittest discover -s tests -v`.

## Reading the result

Output is one JSON object. `affected` lists only services whose HTTP probe **failed**, not every service potentially impacted by SSH. `layer` is a coarse hint, not a root-cause finding:

- `healthy`: SSH login worked and every HTTP endpoint returned 2xx.
- `service`: SSH login worked but at least one HTTP endpoint did not return 2xx (`action: review` means inspect, **not** automatically restart).
- `ssh`: the SSH connection/login/command failed, even if some HTTP endpoints returned 2xx. An SSH failure does not prove a service is down.
- `unreachable_or_stopped`: the SSH port and all HTTP endpoints failed. It could be the phone, network, name resolution, or endpoints; this cannot distinguish them.

Exit code **0** means `healthy`, **1** means a diagnostic result other than `healthy` (valid JSON on stdout), and **2** means a configuration/usage error (message on stderr, no diagnostic JSON). Scripts should inspect both the exit code and JSON; a failed check is not authorization to change or restart anything.

## Safety and limitations

The tool makes network connections to the configured host, GETs each named service and runs a fixed SSH command `true`; it does not write remote files. A badly designed GET endpoint may have side effects. HTTP redirects and environment proxies are not followed. URL queries and embedded credentials are rejected. Only the exact configured hostname and its service URLs are probed, though DNS resolution can change what IP that name points to. SSH uses strict host-key checking, batch mode, disabled forwarding, a 3-second connection timeout, and no user SSH config (`-F /dev/null`). Host-key trust for a nondefault port must match that port. If you normally rely on SSH config aliases, configure the actual reachable hostname/user/key/port instead.

A 2xx response only means that endpoint answered; a generic web homepage may mask a broken database or background service. An HTTP failure can reflect authentication, routing, TLS, a redirect or server behavior, not necessarily a crashed app. Each HTTP result has a four-second total deadline. A timed-out request runs in a daemon thread until it completes or this one-shot program exits; do not import `http_probe` into a long-lived process that repeatedly polls unresponsive servers. All probes run sequentially, so this is not a low-latency monitor. Do not expose private service endpoints to the public internet merely to run it. Test first in your own environment before relying on its interpretation.

This is intentionally **experimental**. No automated recovery, scheduling, retries, or production reliability guarantees are provided.
