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
            mock.patch.object(utils, 'sendAlert', side_effect=self.fake_send),
            mock.patch('time.time', side_effect=lambda: self.now),
        ]:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.dir.cleanup()

    def fake_send(self, lines, priority='high'):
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
            self.assertTrue(utils._sendEmail(['Subject line', 'body']))
        smtp.assert_called_once_with('smtp.gmail.com', 587, timeout=30)
        msg = smtp.return_value.sendmail.call_args[0][2]
        self.assertTrue(msg.startswith('Subject: [ALERT] Subject line'))

    def test_prints_real_error_and_returns_false(self):
        error = smtplib.SMTPAuthenticationError(535, b'Bad credentials')
        with mock.patch('smtplib.SMTP') as smtp, mock.patch('builtins.print') as printed:
            smtp.return_value.login.side_effect = error
            self.assertFalse(utils._sendEmail(['x']))
        self.assertIn('SMTPAuthenticationError', printed.call_args[0][0])


class SendAlertTest(unittest.TestCase):
    """sendAlert: ntfy (config['ntfy']) and/or email (config['gmail'])."""
    def setUp(self):
        support.reset_config(site_display_name='Red Camp')
        support.TEST_CONFIG.pop('gmail', None)
        support.TEST_CONFIG['site'] = {'url': 'https://redcamp.example.com/'}

    def sent_request(self, lines, **kw):
        with mock.patch('urllib.request.urlopen') as urlopen:
            self.assertTrue(utils.sendAlert(lines, **kw))
        request = urlopen.call_args[0][0]
        return request, json.loads(request.data)

    def test_ntfy_message(self):
        support.TEST_CONFIG['ntfy'] = {'url': 'https://ntfy.sh/some-topic'}
        request, body = self.sent_request(['Well Pipe 31\u00b0', 'Still active:', 'Outside -2'])
        self.assertEqual(request.full_url, 'https://ntfy.sh')
        self.assertEqual(body['topic'], 'some-topic')
        self.assertEqual(body['title'], 'Red Camp: Well Pipe 31\u00b0')
        self.assertEqual(body['message'], 'Still active:\nOutside -2')
        self.assertEqual(body['priority'], 4)
        self.assertEqual(body['click'], 'https://redcamp.example.com/')
        self.assertNotIn('Authorization', request.headers)

    def test_ntfy_one_line_and_priority_and_token(self):
        support.TEST_CONFIG['ntfy'] = {'url': 'https://ntfy.example.com/camp/', 'token': 'tk_x'}
        request, body = self.sent_request(['The lake is GLASS!'], priority='default')
        self.assertEqual(request.full_url, 'https://ntfy.example.com')
        self.assertEqual((body['topic'], body['message'], body['priority']), ('camp', 'The lake is GLASS!', 3))
        self.assertEqual(request.headers['Authorization'], 'Bearer tk_x')

    def test_ntfy_failure_printed_and_false(self):
        support.TEST_CONFIG['ntfy'] = {'url': 'https://ntfy.sh/t'}
        with mock.patch('urllib.request.urlopen', side_effect=OSError('offline')), \
             mock.patch('builtins.print') as printed:
            self.assertFalse(utils.sendAlert(['x']))
        self.assertIn('ntfy error: OSError: offline', printed.call_args[0][0])

    def test_both_channels_and_either_counts(self):
        support.TEST_CONFIG['ntfy'] = {'url': 'https://ntfy.sh/t'}
        support.TEST_CONFIG['gmail'] = {'username': 'u'}
        with mock.patch.object(utils, '_sendNtfy', return_value=False) as ntfy, \
             mock.patch.object(utils, '_sendEmail', return_value=True) as email:
            self.assertTrue(utils.sendAlert(['x']))
        ntfy.assert_called_once_with(['x'], 'high')
        email.assert_called_once_with(['x'])

    def test_no_channel(self):
        self.assertFalse(utils.alertsConfigured())
        with mock.patch('urllib.request.urlopen') as urlopen, mock.patch('smtplib.SMTP') as smtp:
            self.assertFalse(utils.sendAlert(['x']))
        urlopen.assert_not_called()
        smtp.assert_not_called()

    def test_ntfy_only_still_processes_temperature_alerts(self):
        support.TEST_CONFIG['ntfy'] = {'url': 'https://ntfy.sh/t'}
        self.assertTrue(utils.alertsConfigured())


if __name__ == '__main__':
    unittest.main()
