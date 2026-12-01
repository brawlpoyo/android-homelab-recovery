import unittest
from unittest.mock import patch
from recovery import classify, load_config, diagnose


class DiagnosisTests(unittest.TestCase):
    def test_phone_unreachable_never_recommends_restart(self):
        self.assertEqual(classify(phone=False, ssh=False, services={"cloud": False}).action, "none")
        self.assertEqual(classify(phone=False, ssh=False, services={"cloud": False}).layer, "unreachable_or_stopped")

    def test_ssh_unavailable_never_recommends_restart(self):
        result = classify(phone=True, ssh=False, services={"cloud": False})
        self.assertEqual((result.layer, result.action), ("ssh", "none"))

    def test_ssh_failure_does_not_mark_healthy_http_service_affected(self):
        result = classify(phone=True, ssh=False, services={"cloud": True, "ledger": False})
        self.assertEqual(result.affected, ("ledger",))

    def test_failed_service_with_ssh_recommends_only_named_recovery(self):
        result = classify(phone=True, ssh=True, services={"cloud": False, "ledger": True})
        self.assertEqual((result.layer, result.action, result.affected), ("service", "review", ("cloud",)))

    def test_all_healthy_needs_no_action(self):
        result = classify(phone=True, ssh=True, services={"cloud": True})
        self.assertEqual((result.layer, result.action), ("healthy", "none"))

    def test_android_ssh_port_and_identity_are_used(self):
        config = load_config({"host": "example.test", "ssh_port": 8022, "ssh_user": "termux",
                              "services": {"cloud": "http://example.test:8080/status.php"}})
        with patch("recovery.tcp_probe", return_value=True) as tcp, \
             patch("recovery.ssh_probe", return_value=True) as ssh, \
             patch("recovery.http_probe", return_value=True):
            self.assertEqual(diagnose(config).layer, "healthy")
        tcp.assert_called_once_with("example.test", 8022)
        ssh.assert_called_once_with("example.test", 8022, "termux", None)

    def test_closed_ssh_port_with_healthy_http_is_not_phone_outage(self):
        config = load_config({"host": "example.test", "ssh_port": 8022,
                              "services": {"cloud": "http://example.test:8080/status.php"}})
        with patch("recovery.tcp_probe", return_value=False), \
             patch("recovery.http_probe", return_value=True):
            self.assertEqual(diagnose(config).layer, "ssh")

    def test_rejects_unrelated_or_malformed_service_urls(self):
        base = {"host": "example.test", "services": {"cloud": "http://example.test/"}}
        for url in ("http://other.test/", "http://example.test:abc/", "http://example.test/#secret", "http://user:pass@example.test/"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                load_config({**base, "services": {"cloud": url}})
        with self.assertRaises(ValueError):
            load_config([])

    def test_redirect_is_not_followed_even_when_target_is_healthy(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from threading import Thread
        from recovery import http_probe
        visited = []
        class Redirect(BaseHTTPRequestHandler):
            def do_GET(self):
                visited.append(self.path)
                if self.path == '/start':
                    self.send_response(302)
                    self.send_header('Location', '/target')
                else:
                    self.send_response(200)
                self.end_headers()
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Redirect)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            self.assertFalse(http_probe(f'http://127.0.0.1:{server.server_port}/start'))
            self.assertEqual(visited, ['/start'])
        finally:
            server.shutdown()
            server.server_close()
            worker.join()

    def test_http_probe_ignores_environment_proxy(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from threading import Thread
        from recovery import http_probe
        class Healthy(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(204)
                self.end_headers()
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Healthy)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with patch('urllib.request.getproxies', return_value={'http': 'http://127.0.0.1:1'}), \
                 patch('urllib.request.proxy_bypass', return_value=False):
                self.assertTrue(http_probe(f'http://127.0.0.1:{server.server_port}/'))
        finally:
            server.shutdown()
            server.server_close()
            worker.join()

    def test_http_probe_reports_service_error_and_connection_refusal(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from threading import Thread
        from recovery import http_probe
        class Error(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(503)
                self.end_headers()
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Error)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            self.assertFalse(http_probe(f'http://127.0.0.1:{server.server_port}/'))
            port = server.server_port
        finally:
            server.shutdown()
            server.server_close()
            worker.join()
        self.assertFalse(http_probe(f'http://127.0.0.1:{port}/'))

    def test_disconnecting_http_server_is_unhealthy_not_a_crash(self):
        import socket
        from threading import Thread
        from recovery import http_probe
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        def disconnect():
            try:
                connection, _ = listener.accept()
                with connection:
                    connection.settimeout(2)
                    connection.recv(4096)
            finally:
                listener.close()
        worker = Thread(target=disconnect, daemon=True)
        worker.start()
        try:
            self.assertFalse(http_probe(f'http://127.0.0.1:{port}/'))
        finally:
            worker.join(timeout=3)

    def test_http_probe_has_total_deadline_even_when_server_drips_bytes(self):
        import socket
        import time
        from threading import Thread
        from recovery import http_probe
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        def drip():
            try:
                conn, _ = listener.accept()
                with conn:
                    conn.settimeout(2)
                    conn.recv(4096)
                    conn.sendall(b'HTTP/1.1 200 OK\r\nX-Slow: ')
                    for _ in range(13):
                        time.sleep(.4)
                        try:
                            conn.sendall(b'x')
                        except OSError:
                            break
            finally:
                listener.close()
        worker = Thread(target=drip, daemon=True)
        worker.start()
        start = time.monotonic()
        self.assertFalse(http_probe(f'http://127.0.0.1:{port}/'))
        self.assertLess(time.monotonic() - start, 5)

    def test_ssh_uses_strict_host_key_checking_without_shell(self):
        from recovery import ssh_probe
        with patch('recovery.subprocess.run') as run:
            run.return_value.returncode = 0
            self.assertTrue(ssh_probe('example.test', 8022, 'termux', '/safe/key'))
        command = run.call_args.args[0]
        self.assertIn('StrictHostKeyChecking=yes', command)
        self.assertIn('BatchMode=yes', command)
        self.assertIn('ClearAllForwardings=yes', command)
        self.assertIn('PermitLocalCommand=no', command)
        self.assertEqual(command[-1], 'true')
        self.assertNotIn('shell', run.call_args.kwargs)

    def test_rejects_control_chars_and_sensitive_url_queries(self):
        from recovery import load_config
        for url in ('http://example.test/\r\nX: y', 'http://example.test/?token=secret',
                    'http://example.test/#fragment', 'http://user:pass@example.test/'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                load_config({'host': 'example.test', 'services': {'cloud': url}})
        with self.assertRaises(ValueError):
            load_config({'host': 'example.test', 'ssh_key': '/tmp/key\rX',
                         'services': {'cloud': 'http://example.test/'}})

    def test_ssh_failures_are_noninteractive_and_nonfatal(self):
        import subprocess
        from recovery import ssh_probe
        with patch('recovery.subprocess.run') as run:
            run.return_value.returncode = 255
            self.assertFalse(ssh_probe('example.test', 22, 'termux', None))
            run.side_effect = subprocess.TimeoutExpired(['ssh'], 6)
            self.assertFalse(ssh_probe('example.test', 22, 'termux', None))
            run.side_effect = FileNotFoundError('ssh')
            self.assertFalse(ssh_probe('example.test', 22, 'termux', None))

    def test_config_rejects_recovery_commands_and_shell_injection(self):
        with self.assertRaises(ValueError):
            load_config({"host": "host; rm -rf /", "services": {"cloud": "http://example.test/"}})
        with self.assertRaises(ValueError):
            load_config({"host": "example.test", "services": {"cloud": "http://example.test/"}, "recover": "reboot"})

    def test_cli_exit_status_matches_diagnostic_result(self):
        import json
        import subprocess
        import sys
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'config.json'
            config.write_text(json.dumps({'host': '127.0.0.1', 'ssh_port': 1,
                                          'services': {'cloud': 'http://127.0.0.1:1/'}}))
            run = subprocess.run([sys.executable, 'recovery.py', str(config)],
                                 capture_output=True, text=True, timeout=15)
        self.assertEqual(run.returncode, 1)
        self.assertEqual(json.loads(run.stdout)['layer'], 'unreachable_or_stopped')

    def test_bad_config_exits_two_without_traceback(self):
        import subprocess
        import sys
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'config.json'
            config.write_text('{broken json')
            run = subprocess.run([sys.executable, 'recovery.py', str(config)],
                                 capture_output=True, text=True, timeout=15)
        self.assertEqual(run.returncode, 2)
        self.assertEqual(run.stdout, '')
        self.assertNotIn('Traceback', run.stderr)


if __name__ == "__main__":
    unittest.main()
