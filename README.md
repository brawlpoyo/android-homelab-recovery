# Android Homelab Diagnose + opt-in Recovery (experimental)

The default `recovery.py` command is **read-only**: it tests Termux SSH and HTTP GET endpoints and reports a coarse diagnosis. The separate `autorecover.py` command can restart *one explicitly mapped Termux runit service* after confirming a failure. It defaults to a dry run. Neither command can restart a phone, fix a network outage, or prove an application is fully healthy.

## Requirements

- Linux, Python 3.10+ and OpenSSH `ssh`; no Python packages or administrator access on the monitoring machine.
- An Android device with Termux, SSH and reachable service health endpoints. For recovery, install `termux-services` **on the Android device**, run your intended service under its runit supervisor, and confirm the service's runit name. Standard Termux path `/data/data/com.termux/files/usr` is assumed; alternate app installations are not supported.
- Pre-verified SSH host key in your normal `known_hosts`; non-interactive SSH authentication to the Termux user. The tool does not accept unknown host keys, use SSH config aliases, prompt for passwords, or enable public network access.

## Read-only quick start

1. Download this repository via GitHub **Code → Download ZIP**, or `git clone https://github.com/brawlpoyo/android-homelab-recovery.git`.
2. Copy `config.example.json` to `config.json`. Change the placeholder host **and every URL** to your own device's same DNS name or IPv4 address. Change `ssh_port`, `ssh_user`, and the optional `ssh_key` *absolute path*. Remove any example service you do not have. At least one service is required. Do not put credentials, tokens, or URL query parameters in this file. `config.json` is ignored by Git; still protect and do not share it.
3. Verify your SSH server's host-key fingerprint using a trusted source (e.g. the device console), then test SSH using the same actual host, port, user and key as your config. Example values **must be replaced**:

   ```sh
   ssh -F /dev/null -p 8022 -i /home/you/.ssh/id_ed25519_android termux@android.example.test true
   ```

   If you do not use a key file, omit `-i ...`. If you omit `ssh_user`, your local username is used. Do not blindly trust `ssh-keyscan`.
4. Check your chosen health URLs manually. They must return HTTP 2xx without redirecting and be safe to request with GET; HTTPS certificates are verified. Test with `curl -i` if available.
5. Run `python3 recovery.py config.json`. Run offline/loopback tests with `python3 -m unittest discover -s tests -v`.

A healthy result looks like `{"layer":"healthy","action":"none","affected":[]}`. `affected` lists only failed HTTP probes. `layer` is a hint, not a root-cause finding: `service` means SSH worked but an endpoint failed; `ssh` means SSH login failed even if HTTP worked; `unreachable_or_stopped` means neither SSH TCP nor any HTTP endpoint worked. Exit codes: **0** healthy, **1** unhealthy (JSON on stdout), **2** invalid config (stderr).

## Opt-in automatic recovery

**Only enable this for an isolated service that you have manually tested restarting, with an endpoint that accurately detects its failure.** A bad endpoint can cause an unnecessary restart. Never start with a critical database or SSH service. The monitor must run on a separate Linux host, not on the Android device it is meant to diagnose.

1. In Termux, install `termux-services` and start/restart a Termux shell so its supervisor runs. Verify your intended runit service is installed, enabled and healthy. Confirm you can manually execute `sv status NAME` and `sv restart NAME` for the *actual* runit service name; do not assume the example `nginx` exists. The recovery command invokes the absolute Termux `sv` path with `SVDIR` explicitly set, using the same strict SSH identity as diagnosis. It cannot manage a process not supervised by Termux runit.
2. Copy `policy.example.json` to `policy.json`. Map each **diagnostic service name** to the corresponding **runit service name**. For example, `"cloud": "nginx"` only makes sense if the `cloud` endpoint is served by that runit-managed `nginx`. Remove any examples that do not match your setup. `sshd` is forbidden. `cooldown_seconds` is required (minimum 300, maximum 604800); `3600` means at most one attempt per hour per mapped target. Policy files are ignored by Git; never commit personal configuration.
3. Test the read-only preview: `python3 autorecover.py config.json policy.json`. It performs two diagnoses five seconds apart, so it makes network requests, but an action of `would_restart` does not restart a remote service or write state. Verify its interpretation during a *controlled test failure*; merely running while everything is healthy cannot validate recovery.
4. When you accept that risk, run `python3 autorecover.py config.json policy.json --apply` manually during the controlled failure. The command performs two full diagnoses five seconds apart. It proceeds only if SSH works on both and the same allowlisted endpoint still fails. It locks and records the attempt **before** sending a remote `sv restart`, so a failed command still consumes the cooldown. It attempts no more than one restart per run, waits five seconds, then checks the endpoint again. `recovered` means SSH and the target endpoint passed the postcheck, not that every dependency is fixed. If SSH fails on postcheck, the recovery is **unverified** even if the HTTP endpoint answers. `restart_attempted` and `restart_failed` need inspection. State is stored by default at `~/.local/state/android-homelab-recovery/state.json` with restrictive permissions; preserve this file or cooldowns reset. Never put it in this Git repository.
5. Only after manual verification, schedule it under your own user account (no root needed), e.g. with `crontab -e` and the following **template**. Replace all paths with absolute paths and ensure cron can access the same SSH key and `known_hosts` as your interactive user:

   ```cron
   */5 * * * * /usr/bin/python3 /home/you/android-homelab-recovery/autorecover.py /home/you/android-homelab-recovery/config.json /home/you/android-homelab-recovery/policy.json --apply >> /home/you/android-homelab-recovery/recovery.log 2>&1
   ```

   Cron is **not installed or enabled by this repository**. Review the log and set up your own failure alerts; `recovery.log` may contain your hostname/service names and should not be shared. Remove `--apply` or remove the cron entry to stop remote restarts. Exit **0** covers no action, preview, or recovered endpoint; exit **1** covers attempted but unverified/failed restarts; exit **2** covers invalid input or state/lock errors.

## Safety and limitations

Both tools make network connections to the configured host. GET endpoints should not have side effects. HTTP redirects and environment proxies are not followed. Queries and embedded URL credentials are rejected. The hostname is checked against the URL hostname, though DNS can resolve to a different address over time. SSH runs with strict host-key checking, batch mode, no user SSH config or forwarding, and bounded timeouts. HTTP probes have a four-second total deadline, but a timed-out probe may leave a daemon thread running until the one-shot process exits. Each full diagnosis runs probes sequentially. A 2xx response may mask broken dependencies; an HTTP failure can reflect TLS, routing, authentication, rate limiting, or endpoint behavior rather than a crashed process. **The recovery mode cannot distinguish those causes**, so only enable it for a specifically validated service and endpoint. Recovery can interrupt in-flight requests; it does not guarantee restoration. Avoid long-lived processes importing these functions or untrusted users modifying your config, policy or state. No production reliability guarantee is provided.

MIT licensed. Unit tests simulate restarts and use loopback probes. A live, isolated disposable runit service on a Termux phone was also tested: dry run left it untouched, a confirmed HTTP 503 triggered one restart and HTTP 200 postcheck, and a second simulated failure was blocked by cooldown. The disposable service was removed afterward; existing Nextcloud and Firefly endpoints stayed healthy. This **does not** validate automatic recovery of existing applications: on this phone their Apache/PHP-FPM processes run in a proot stack, not as the runit service tested here. Do not map their endpoints to an unrelated runit service or enable periodic recovery for them.
