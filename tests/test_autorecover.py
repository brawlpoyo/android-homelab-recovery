import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from autorecover import load_policy, run_cycle
from recovery import Diagnosis


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.config = {'host': 'example.test', 'ssh_port': 8022, 'ssh_user': 'termux',
                       'services': {'cloud': 'http://example.test/health', 'ledger': 'http://example.test:8081/health'}}
        self.policy = {'restart_services': {'cloud': 'nginx'}, 'cooldown_seconds': 3600}
        self.bad = Diagnosis('service', 'review', ('cloud',))

    def test_only_confirmed_failed_allowlisted_service_can_restart(self):
        with tempfile.TemporaryDirectory() as root:
            state = Path(root) / 'state.json'
            config = {'host': 'example.test', 'ssh_port': 8022, 'ssh_user': 'termux',
                      'services': {'cloud': 'http://example.test/health', 'ledger': 'http://example.test:8081/health'}}
            policy = {'restart_services': {'cloud': 'nginx'}, 'cooldown_seconds': 3600}
            bad = Diagnosis('service', 'review', ('cloud',))
            with patch('autorecover.diagnose', side_effect=[bad, bad, bad]), \
                 patch('autorecover.restart_service', return_value=True) as restart, \
                 patch('autorecover.time.sleep'):
                result = run_cycle(config, policy, state, apply=True)
            self.assertEqual(result['action'], 'restart_attempted')
            restart.assert_called_once_with(config, 'nginx')

    def test_policy_rejects_shell_metacharacters(self):
        with self.assertRaises(ValueError):
            load_policy({'restart_services': {'cloud': 'nginx; reboot'}})

    def test_dry_run_never_restarts_or_writes_state(self):
        with tempfile.TemporaryDirectory() as root:
            state = Path(root) / 'state.json'
            with patch('autorecover.diagnose', side_effect=[self.bad, self.bad]), \
                 patch('autorecover.restart_service') as restart, patch('autorecover.time.sleep'):
                result = run_cycle(self.config, self.policy, state)
            self.assertEqual(result['action'], 'would_restart')
            restart.assert_not_called()
            self.assertFalse(state.exists())

    def test_ssh_failure_on_confirmation_never_restarts(self):
        with tempfile.TemporaryDirectory() as root:
            with patch('autorecover.diagnose', side_effect=[self.bad, Diagnosis('ssh', 'none', ('cloud',))]), \
                 patch('autorecover.restart_service') as restart, patch('autorecover.time.sleep'):
                result = run_cycle(self.config, self.policy, Path(root) / 'state.json', apply=True)
            self.assertEqual(result['reason'], 'failure_not_confirmed')
            restart.assert_not_called()

    def test_second_run_obeys_cooldown_even_if_first_restart_failed(self):
        with tempfile.TemporaryDirectory() as root:
            state = Path(root) / 'state.json'
            with patch('autorecover.diagnose', return_value=self.bad), \
                 patch('autorecover.restart_service', return_value=False) as restart, \
                 patch('autorecover.time.sleep'):
                first = run_cycle(self.config, self.policy, state, apply=True)
                second = run_cycle(self.config, self.policy, state, apply=True)
            self.assertEqual(first['action'], 'restart_failed')
            self.assertEqual(second['reason'], 'cooldown')
            restart.assert_called_once()

    def test_cooling_target_does_not_starve_another_failed_target(self):
        with tempfile.TemporaryDirectory() as root:
            state = Path(root) / 'state.json'
            policy = {'restart_services': {'cloud': 'nginx', 'ledger': 'ledgerd'}, 'cooldown_seconds': 3600}
            both_bad = Diagnosis('service', 'review', ('cloud', 'ledger'))
            with patch('autorecover.diagnose', return_value=both_bad), \
                 patch('autorecover.restart_service', return_value=False) as restart, \
                 patch('autorecover.time.sleep'):
                first = run_cycle(self.config, policy, state, apply=True)
                second = run_cycle(self.config, policy, state, apply=True)
            self.assertEqual(first['service'], 'cloud')
            self.assertEqual(second['service'], 'ledger')
            self.assertEqual(restart.call_count, 2)

    def test_rejects_unmapped_or_ssh_service(self):
        for mapping in ({'other': 'nginx'}, {'cloud': 'sshd'}, {'cloud': '../nginx'}):
            with self.subTest(mapping=mapping), self.assertRaises(ValueError):
                load_policy({'restart_services': mapping, 'cooldown_seconds': 3600}, self.config)

    def test_remote_restart_uses_absolute_termux_commands_and_strict_ssh(self):
        from autorecover import restart_service
        with patch('autorecover.subprocess.run') as run:
            run.return_value.returncode = 0
            run.return_value.stdout = b'run: nginx: (pid 42) 5s\n'
            self.assertTrue(restart_service(self.config, 'nginx'))
        command = run.call_args.args[0]
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args_list[0].args[0][-2:], ['status', 'nginx'])
        self.assertIn('StrictHostKeyChecking=yes', command)
        self.assertEqual(command[-5:], ['/data/data/com.termux/files/usr/bin/env',
                                        'SVDIR=/data/data/com.termux/files/usr/var/service',
                                        '/data/data/com.termux/files/usr/bin/sv', 'try-restart', 'nginx'])
        self.assertNotIn('shell', run.call_args.kwargs)

    def test_down_or_unknown_runit_target_is_never_restarted(self):
        from autorecover import restart_service
        for status in (b'down: nginx: 3s, normally up\n', b'fail: nginx: unable to change to service directory\n'):
            with self.subTest(status=status), patch('autorecover.subprocess.run') as run:
                run.return_value.returncode = 0
                run.return_value.stdout = status
                self.assertFalse(restart_service(self.config, 'nginx'))
                self.assertEqual(run.call_count, 1)
                self.assertEqual(run.call_args.args[0][-2:], ['status', 'nginx'])

    def test_restart_function_itself_rejects_untrusted_service_name(self):
        from autorecover import restart_service
        with patch('autorecover.subprocess.run') as run, self.assertRaises(ValueError):
            restart_service(self.config, 'nginx; reboot')
        run.assert_not_called()

    def test_nonfinite_state_fails_closed_before_restart(self):
        with tempfile.TemporaryDirectory() as root:
            state = Path(root) / 'state.json'
            state.write_text('{"example.test:8022:termux:nginx": NaN}')
            state.chmod(0o600)
            with patch('autorecover.diagnose', return_value=self.bad), \
                 patch('autorecover.restart_service') as restart, patch('autorecover.time.sleep'):
                with self.assertRaises(ValueError):
                    run_cycle(self.config, self.policy, state, apply=True)
            restart.assert_not_called()

    def test_insecure_state_directory_fails_closed(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'public'
            path.mkdir(mode=0o777)
            path.chmod(0o777)
            with patch('autorecover.restart_service') as restart, self.assertRaises(ValueError):
                run_cycle(self.config, self.policy, path / 'state.json', apply=True)
            restart.assert_not_called()

    def test_postcheck_ssh_failure_does_not_claim_recovery(self):
        with tempfile.TemporaryDirectory() as root:
            with patch('autorecover.diagnose', side_effect=[self.bad, self.bad,
                 Diagnosis('ssh', 'none', ())]), \
                 patch('autorecover.restart_service', return_value=True), patch('autorecover.time.sleep'):
                result = run_cycle(self.config, self.policy, Path(root) / 'state.json', apply=True)
            self.assertEqual(result['action'], 'restart_attempted')
            self.assertEqual(result['postcheck_layer'], 'ssh')

    def test_other_endpoint_still_failed_does_not_claim_recovery(self):
        with tempfile.TemporaryDirectory() as root:
            both_bad = Diagnosis('service', 'review', ('cloud', 'ledger'))
            other_bad = Diagnosis('service', 'review', ('ledger',))
            with patch('autorecover.diagnose', side_effect=[both_bad, both_bad, other_bad]), \
                 patch('autorecover.restart_service', return_value=True), patch('autorecover.time.sleep'):
                result = run_cycle(self.config, self.policy, Path(root) / 'state.json', apply=True)
            self.assertEqual(result['action'], 'restart_attempted')
            self.assertEqual(result['postcheck_layer'], 'service')

    def test_state_symlink_cannot_bypass_cooldown(self):
        with tempfile.TemporaryDirectory() as root:
            state = Path(root) / 'state.json'
            other = Path(root) / 'other.json'
            other.write_text('{}')
            state.symlink_to(other)
            with patch('autorecover.diagnose', return_value=self.bad), \
                 patch('autorecover.restart_service') as restart, patch('autorecover.time.sleep'), \
                 self.assertRaises(OSError):
                run_cycle(self.config, self.policy, state, apply=True)
            restart.assert_not_called()

    def test_dangling_state_symlink_cannot_reset_cooldown(self):
        with tempfile.TemporaryDirectory() as root:
            state = Path(root) / 'state.json'
            state.symlink_to(Path(root) / 'missing.json')
            with patch('autorecover.diagnose', return_value=self.bad), \
                 patch('autorecover.restart_service') as restart, patch('autorecover.time.sleep'), \
                 self.assertRaises(OSError):
                run_cycle(self.config, self.policy, state, apply=True)
            restart.assert_not_called()

    def test_state_directory_is_fsynced_before_restart(self):
        import os
        with tempfile.TemporaryDirectory() as root:
            state = Path(root) / 'state.json'
            real_fsync = os.fsync
            with patch('autorecover.diagnose', return_value=self.bad), \
                 patch('autorecover.restart_service', return_value=False) as restart, \
                 patch('autorecover.time.sleep'), patch('autorecover.os.fsync', wraps=real_fsync) as fsync:
                run_cycle(self.config, self.policy, state, apply=True)
            restart.assert_called_once()
            self.assertGreaterEqual(fsync.call_count, 2)

    def test_unhealthy_unreachable_is_not_silent_success(self):
        from autorecover import result_exit_code
        for reason in ('unreachable_or_stopped', 'ssh', 'no_allowlisted_failure', 'cooldown'):
            self.assertEqual(result_exit_code({'action': 'none', 'reason': reason}), 1)
        self.assertEqual(result_exit_code({'action': 'none', 'reason': 'healthy'}), 0)
        self.assertEqual(result_exit_code({'action': 'recovered'}), 0)
        self.assertEqual(result_exit_code({'action': 'would_restart'}), 1)
        self.assertEqual(result_exit_code({'action': 'restart_attempted'}), 1)


if __name__ == '__main__':
    unittest.main()