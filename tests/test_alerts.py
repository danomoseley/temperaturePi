import json
import os
import smtplib
import tempfile
import unittest
from unittest import mock

from tests import support
import utils

HOUR = 3600


class ProcessAlertsTest(unittest.TestCase):
    def setUp(self):
        support.reset_config()
        self.dir = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.dir.name, 'alert_state.json')
        self.sent = []
        self.email_works = True
        self.now = 1_000_000.0
        for p in [
            mock.patch.object(utils, '_alertStatePath', return_value=self.state),
            mock.patch.object(utils, 'sendAlertEmail', side_effect=self.fake_send),
            mock.patch('time.time', side_effect=lambda: self.now),
        ]:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.dir.cleanup()

    def fake_send(self, lines):
        if self.email_works:
            self.sent.append(lines)
        return self.email_works

    def run_alerts(self, alerts, **kw):
        self.sent.clear()
        utils.processAlerts(alerts, **kw)
        return self.sent

    def test_new_alert_emails_once(self):
        self.assertEqual(self.run_alerts({'low': 'Well Pipe 31'}), [['Well Pipe 31']])
        self.now += 5 * 60
        self.assertEqual(self.run_alerts({'low': 'Well Pipe 30'}), [])

    def test_repeats_after_repeat_hours(self):
        self.run_alerts({'low': 'Well Pipe 31'})
        self.now += 3.9 * HOUR
        self.assertEqual(self.run_alerts({'low': 'Well Pipe 31'}), [])
        self.now += 0.2 * HOUR
        self.assertEqual(self.run_alerts({'low': 'Well Pipe 29'}), [['Well Pipe 29']])

    def test_repeat_hours_from_config(self):
        support.TEST_CONFIG['alert_repeat_hours'] = 1
        self.run_alerts({'low': 'x'})
        self.now += 1.1 * HOUR
        self.assertEqual(len(self.run_alerts({'low': 'x'})), 1)

    def test_recovered_email_when_cleared(self):
        self.run_alerts({'low': 'Well Pipe 31'})
        self.assertEqual(self.run_alerts({}), [['Recovered: Well Pipe 31']])
        self.assertEqual(self.run_alerts({}), [])

    def test_other_active_alerts_listed(self):
        self.run_alerts({'a': 'A'})
        [email] = self.run_alerts({'a': 'A', 'b': 'B'})
        self.assertEqual(email, ['B', '', 'Still active:', 'A'])

    def test_failed_email_is_retried_next_run(self):
        self.email_works = False
        self.run_alerts({'low': 'Well Pipe 31'})
        self.email_works = True
        self.assertEqual(self.run_alerts({'low': 'Well Pipe 31'}), [['Well Pipe 31']])

    def test_failed_recovered_email_is_retried(self):
        self.run_alerts({'low': 'x'})
        self.email_works = False
        self.run_alerts({})
        self.email_works = True
        self.assertEqual(self.run_alerts({}), [['Recovered: x']])

    def test_partial_run_does_not_recover(self):
        self.run_alerts({'low': 'x'})
        sent = self.run_alerts({'exception': 'crash'}, partial=True)
        # Only the crash is known; the earlier alert is neither re-sent nor marked recovered.
        self.assertEqual(sent, [['crash']])
        self.assertIn('low', utils.getActiveAlertKeys())

    def test_corrupt_state_file_starts_fresh(self):
        with open(self.state, 'w') as f:
            f.write('{not json')
        self.assertEqual(self.run_alerts({'low': 'x'}), [['x']])
        with open(self.state) as f:
            self.assertIn('low', json.load(f))


class SendAlertEmailTest(unittest.TestCase):
    def setUp(self):
        support.reset_config()

    def test_returns_true_when_sent(self):
        with mock.patch('smtplib.SMTP') as smtp:
            self.assertTrue(utils.sendAlertEmail(['Subject line', 'body']))
        smtp.assert_called_once_with('smtp.gmail.com', 587, timeout=30)
        msg = smtp.return_value.sendmail.call_args.args[2]
        self.assertTrue(msg.startswith('Subject: [ALERT] Subject line'))

    def test_prints_real_error_and_returns_false(self):
        error = smtplib.SMTPAuthenticationError(535, b'Bad credentials')
        with mock.patch('smtplib.SMTP') as smtp, mock.patch('builtins.print') as printed:
            smtp.return_value.login.side_effect = error
            self.assertFalse(utils.sendAlertEmail(['x']))
        self.assertIn('SMTPAuthenticationError', printed.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
