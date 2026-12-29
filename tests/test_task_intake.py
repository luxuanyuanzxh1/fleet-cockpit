"""The monitor never retries a submitted message, even across scheduled runs."""
import pathlib
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'backend'))
import task_intake_delivery as delivery
import mini_https


class IntakeTests(unittest.TestCase):
    def test_dingtalk_current_legacy_and_unavailable_are_distinct(self):
        row = {'subject': 'example', 'id': 1}
        for payload in ([row], {'items': [row]}, {'data': {'tasks': [row]}},
                        {'success': True, 'result': {'todoCards': [row]}}):
            self.assertEqual(delivery.task_rows(payload), [row])
        self.assertEqual(delivery.task_rows({'result': {'todoCards': []}}), [])
        for bad in ({}, {'success': False, 'result': {'todoCards': []}}, {'items': {}}):
            with self.assertRaises(ValueError):
                delivery.task_rows(bad)

    def test_no_redirects_and_no_second_send_on_response_loss(self):
        conn = Mock()
        conn.getresponse.side_effect = TimeoutError()
        with patch.object(delivery, 'connect', return_value=conn) as opener:
            with self.assertRaises(TimeoutError):
                delivery.send_message('test', 'open_id', 'recipient', 'body', 'idempotent', None)
            opener.assert_called_once()
            conn.request.assert_called_once()
            conn.close.assert_called_once()
        for status, response in [(302, b'{}'), (503, b'{}'), (200, b'{"code":0,"data":{}}')]:
            conn = Mock()
            conn.getresponse.return_value.status = status
            conn.getresponse.return_value.read.return_value = response
            with patch.object(delivery, 'connect', return_value=conn):
                with self.assertRaises(RuntimeError):
                    delivery.send_message('test', 'open_id', 'recipient', 'body', 'idempotent', None)
                conn.request.assert_called_once()

    def test_feishu_business_error_does_not_acknowledge_or_leak(self):
        conn = Mock()
        conn.getresponse.return_value.status = 200
        conn.getresponse.return_value.read.return_value = b'{"code":1,"msg":"private-marker"}'
        with patch.object(delivery, 'connect', return_value=conn):
            with self.assertRaises(delivery.Rejected) as err:
                delivery.access('app', 'secret', None)
        self.assertNotIn('private-marker', str(err.exception))

    def test_duplicate_targets_partial_and_ambiguous_delivery(self):
        targets = [('recipient-a', 'open_id'), ('recipient-a', 'open_id'), ('recipient-b', 'chat_id')]
        batch = [{'id': 'one'}, {'id': 'two'}]
        records = []
        state = {'seen': []}
        def note(data):
            records.append(repr(data))
        send = Mock(side_effect=[None, TimeoutError()])
        with self.assertRaises(TimeoutError):
            delivery.deliver(state, batch, targets, send, note)
        self.assertEqual(send.call_count, 2)
        self.assertEqual(state['seen'], [])
        self.assertTrue(all('recipient' not in r for r in records))
        with self.assertRaises(delivery.Unconfirmed):
            delivery.deliver(state, list(reversed(batch)), targets, send, note)
        self.assertEqual(send.call_count, 2)
        self.assertEqual(state['seen'], [])

    def test_explicit_rejection_resumes_only_missing_recipient(self):
        targets = [('one', 'open_id'), ('two', 'chat_id')]
        batch = [{'id': 'unique'}]
        state = {'seen': []}
        send = Mock(side_effect=[None, delivery.Rejected(), None])
        with self.assertRaises(delivery.Rejected):
            delivery.deliver(state, batch, targets, send, lambda _: None)
        delivery.deliver(state, batch, targets, send, lambda _: None)
        self.assertEqual([c.args[0] for c in send.call_args_list], ['one', 'two', 'two'])
        self.assertEqual(send.call_args_list[1].args[2], send.call_args_list[2].args[2])
        self.assertEqual(state['seen'], ['unique'])
        self.assertFalse(state.get('deliveries'))

    def test_only_the_visible_batch_is_acknowledged_and_unknown_items_are_held(self):
        rows = [{'id': str(i)} for i in range(13)]
        state = {'seen': ['0']}
        batch = delivery.fresh_batch(rows + rows, state)
        self.assertEqual([it['id'] for it in batch], [str(i) for i in range(1, 11)])
        delivery.deliver(state, batch, [('one', 'open_id')], Mock(), lambda _: None)
        self.assertEqual(delivery.fresh_batch(rows, state), rows[11:])
        with self.assertRaises(TimeoutError):
            delivery.deliver(state, rows[11:], [('one', 'open_id')], Mock(side_effect=TimeoutError()), lambda _: None)
        self.assertEqual(delivery.fresh_batch(rows + [{'id': 'new'}], state), [{'id': 'new'}])

    def test_no_unchecked_port_or_insecure_tunnel(self):
        with patch.object(mini_https, 'free_port', side_effect=OSError()), \
                patch.object(mini_https.subprocess, 'Popen') as spawn:
            with self.assertRaises(OSError), mini_https.temporary_proxy():
                pass
            spawn.assert_not_called()
