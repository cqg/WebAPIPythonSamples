"""Offline tests of the advanced_examples samples against a scripted fake WebAPI server."""
import _thread
import contextlib
import gc
import io
import json
import os
import socket
import threading
import time
import unittest
import warnings
from unittest import mock

import algo_builder_orders
import algo_orders_new
import managed_orders
import multileg_algo_order
import orders_new
import real_time_new
import repo_root
import webapi_session as ws
from WebAPI import websocket
from WebAPI.market_data_2_pb2 import MarketDataSubscription
from WebAPI.order_2_pb2 import CompoundOrder, Order
from WebAPI.webapi_2_pb2 import ClientMsg
from tests.fake_webapi import FakeExchange, FakeWebApiClient, OrderStatus

CREDENTIALS = ['--user', 'tester', '--password', 'secret-password']
ACCOUNT = ['--account-id', '12345']


class SampleTestCase(unittest.TestCase):

    def setUp(self):
        self.exchange = FakeExchange()
        clean_env = {k: v for k, v in os.environ.items()
                     if not k.startswith('CQG_WEBAPI_') and k.upper() != 'HTTPS_PROXY'}
        patches = [
            mock.patch.dict(os.environ, clean_env, clear=True),
            mock.patch('WebAPI.webapi_client.WebApiClient',
                       lambda need_to_log=True, connected=False: FakeWebApiClient(self.exchange, need_to_log)),
            mock.patch.object(ws, 'REPLY_TIMEOUT_SECONDS', 3),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.output = io.StringIO()
        redirect = contextlib.redirect_stdout(self.output)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def tearDown(self):
        deadline = time.monotonic() + 5
        while any(t.name == 'webapi-router' and t.is_alive() for t in threading.enumerate()):
            self.assertLess(time.monotonic(), deadline, "router thread still running after the sample returned")
            time.sleep(0.05)

    def run_sample(self, module, *args):
        start = time.monotonic()
        try:
            return module.main(list(args))
        finally:
            self.elapsed = time.monotonic() - start

    def interrupt_main_after(self, delay):
        """Presses Ctrl+C after delay seconds; the timer is cancelled when the test ends, so it can't hit a later test."""
        timer = threading.Timer(delay, _thread.interrupt_main)
        timer.daemon = True
        self.addCleanup(timer.cancel)
        timer.start()

    def interrupt_when_order_arrives(self, delay=0.2):
        def on_new_order(order):
            self.interrupt_main_after(delay)
        self.exchange.on_new_order = on_new_order


class AlgoBuilderOrdersTests(SampleTestCase):

    def test_without_user_only_prints_the_definition(self):
        self.assertIsNone(self.run_sample(algo_builder_orders))
        self.assertEqual(self.exchange.sent, [])
        self.assertIn('"@type":"UniformSlicer"', self.output.getvalue())

    def test_user_without_account_is_an_error(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            algo_builder_orders.main(CREDENTIALS)
        self.assertEqual(self.exchange.sent, [])

    def test_order_is_sent_as_algo_builder_and_followed_until_filled(self):
        self.exchange.order_behavior = 'fill'
        monitor = self.run_sample(algo_builder_orders, *CREDENTIALS, *ACCOUNT, '--symbol', 'EP')
        self.assertEqual(monitor.status, OrderStatus.FILLED)
        self.assertEqual(monitor.fill_qty, algo_builder_orders.order_qty)
        self.assertEqual(self.exchange.sent_kinds(), ['logon', 'symbol', 'trade_subscription', 'new_order', 'logoff'])

        order = self.exchange.new_orders[0].new_order.order
        self.assertEqual(order.algo_strategy, 'CQG ALGOBUILDER')
        self.assertEqual((order.order_type, order.duration), (Order.ORDER_TYPE_MKT, Order.DURATION_DAY))
        self.assertEqual((order.account_id, order.contract_id), (12345, 2))
        self.assertEqual([a.name for a in order.extra_attributes], ['ALGO_CQG_json_definition'])
        self.assertEqual(json.loads(order.extra_attributes[0].value),
                         json.loads(algo_builder_orders.build_algo_definition()))

    def test_name_option(self):
        self.exchange.order_behavior = 'fill'
        self.run_sample(algo_builder_orders, *CREDENTIALS, *ACCOUNT, '--name', 'Slice Peg Ice')
        definition = json.loads(self.exchange.new_orders[0].new_order.order.extra_attributes[0].value)
        self.assertEqual(definition['@algo_template_name'], 'Slice Peg Ice')

    def test_status_reject(self):
        self.exchange.order_behavior = 'reject'
        monitor = self.run_sample(algo_builder_orders, *CREDENTIALS, *ACCOUNT)
        self.assertEqual(monitor.status, OrderStatus.REJECTED)
        self.assertIn('Account is incorrect', self.output.getvalue())

    def test_request_reject(self):
        self.exchange.order_behavior = 'reject_request'
        monitor = self.run_sample(algo_builder_orders, *CREDENTIALS, *ACCOUNT)
        self.assertTrue(monitor.final.is_set())
        self.assertEqual(len(monitor.rejects), 1)
        self.assertIn('Algo strategy is not allowed', self.output.getvalue())

    def test_cancel_after(self):
        monitor = self.run_sample(algo_builder_orders, *CREDENTIALS, *ACCOUNT, '--cancel-after', '0.5')
        self.assertEqual(monitor.status, OrderStatus.CANCELLED)
        cancel = self.exchange.cancels[0].cancel_order
        new = self.exchange.new_orders[0].new_order.order
        # The working order also got a status without the 'order' field; the cancel must still name it.
        self.assertEqual((cancel.order_id, cancel.orig_cl_order_id, cancel.account_id), ('O2', new.cl_order_id, 12345))
        self.assertTrue(cancel.cl_order_id.startswith(new.cl_order_id))
        self.assertNotEqual(cancel.cl_order_id, new.cl_order_id)
        self.assertEqual(self.exchange.sent_kinds()[-2:], ['cancel', 'logoff'])

    def test_rejected_cancel_request_says_order_is_still_working(self):
        self.exchange.cancel_behavior = 'reject_request'
        with self.assertRaisesRegex(RuntimeError, 'Cancel was rejected; order CHAIN1 .* is still working'):
            self.run_sample(algo_builder_orders, *CREDENTIALS, *ACCOUNT, '--cancel-after', '0.3')
        self.assertLess(self.elapsed, 2.5, "a rejected cancel must not wait for the reply timeout")

    def test_rejected_cancel_status_says_order_is_still_working(self):
        self.exchange.cancel_behavior = 'reject'
        with self.assertRaisesRegex(RuntimeError, 'still working'):
            self.run_sample(algo_builder_orders, *CREDENTIALS, *ACCOUNT, '--cancel-after', '0.3')
        self.assertLess(self.elapsed, 2.5)
        self.assertIn('REJECT_CANCEL: Too late to cancel', self.output.getvalue())

    def test_activeat_order_is_cancelled(self):
        self.exchange.order_behavior = 'activeat'
        monitor = self.run_sample(algo_builder_orders, *CREDENTIALS, *ACCOUNT, '--cancel-after', '0.2')
        self.assertEqual(monitor.status, OrderStatus.CANCELLED)
        self.assertEqual(self.exchange.cancels[0].cancel_order.order_id, 'O1')

    def test_ctrl_c_cancels_working_order(self):
        self.interrupt_when_order_arrives(0.3)
        monitor = self.run_sample(algo_builder_orders, *CREDENTIALS, *ACCOUNT)
        self.assertEqual(monitor.status, OrderStatus.CANCELLED)
        self.assertEqual(len(self.exchange.cancels), 1)

    def test_ctrl_c_before_acknowledgement_waits_for_it_then_cancels(self):
        self.exchange.order_behavior = 'slow_ack'
        self.interrupt_when_order_arrives(0.2)
        monitor = self.run_sample(algo_builder_orders, *CREDENTIALS, *ACCOUNT)
        self.assertEqual(monitor.status, OrderStatus.CANCELLED)
        # The cancel is sent only after the first status arrives (1 s later), with the order ID it reports.
        self.assertEqual(self.exchange.cancels[0].cancel_order.order_id, 'O1')
        self.assertGreater(self.elapsed, 1.0)

    def test_missing_reply_times_out_instead_of_hanging(self):
        self.exchange.answer_symbol_resolution = False
        with self.assertRaisesRegex(TimeoutError, 'resolution of ZUC'):
            self.run_sample(algo_builder_orders, *CREDENTIALS, *ACCOUNT)
        self.assertLess(self.elapsed, 10)
        self.assertEqual(self.exchange.sent_kinds()[-1], 'logoff')

    def test_dropped_connection_ends_the_sample(self):
        self.exchange.order_behavior = 'drop'
        with self.assertRaisesRegex(ConnectionError, 'order CHAIN1 .*may still be working'):
            self.run_sample(algo_builder_orders, *CREDENTIALS, *ACCOUNT)

    def test_dropped_connection_while_cancelling(self):
        self.exchange.cancel_behavior = 'drop'
        with self.assertRaisesRegex(ConnectionError, 'order cancellation.*may still be working'):
            self.run_sample(algo_builder_orders, *CREDENTIALS, *ACCOUNT, '--cancel-after', '0.3')

    def test_failed_logon(self):
        self.exchange.logon_ok = False
        with self.assertRaisesRegex(PermissionError, 'incorrect'):
            self.run_sample(algo_builder_orders, *CREDENTIALS, *ACCOUNT)

    def test_error_while_disconnecting_does_not_hide_the_original_error(self):
        self.exchange.logon_ok = False
        with mock.patch.object(FakeWebApiClient, 'disconnect', side_effect=TypeError('send failed')):
            with self.assertRaisesRegex(PermissionError, 'incorrect'):
                self.run_sample(algo_builder_orders, *CREDENTIALS, *ACCOUNT)

    def test_verbose_output_never_contains_the_password(self):
        self.exchange.order_behavior = 'fill'
        self.run_sample(algo_builder_orders, *CREDENTIALS, *ACCOUNT, '--verbose')
        output = self.output.getvalue()
        self.assertIn('Client message sent', output)
        self.assertIn('***', output)
        self.assertNotIn('secret-password', output)

    def test_connection_settings_from_environment(self):
        os.environ.update({'CQG_WEBAPI_USER': 'env-user', 'CQG_WEBAPI_PASSWORD': 'env-password',
                           'CQG_WEBAPI_ACCOUNT_ID': '777', 'CQG_WEBAPI_HOST': 'wss://example.invalid:443'})
        self.exchange.order_behavior = 'fill'
        self.run_sample(algo_builder_orders)
        self.assertEqual(self.exchange.sent[0].logon.user_name, 'env-user')
        self.assertEqual(self.exchange.sent[0].logon.password, 'env-password')
        self.assertEqual(self.exchange.new_orders[0].new_order.order.account_id, 777)
        self.assertEqual(self.exchange.client.url, 'wss://example.invalid:443')


class OrdersNewTests(SampleTestCase):

    def test_limit_order_is_priced_away_from_market_and_cancelled(self):
        monitor = self.run_sample(orders_new, *CREDENTIALS, *ACCOUNT, '--limit-offset-ticks', '4',
                                  '--cancel-after', '0.3')
        self.assertEqual(monitor.status, OrderStatus.CANCELLED)
        order = self.exchange.new_orders[0].new_order.order
        self.assertEqual(order.order_type, Order.ORDER_TYPE_LMT)
        self.assertEqual(order.side, ws.SIDE_BUY)
        self.assertEqual(order.scaled_limit_price, self.exchange.best_bid - 4 * 25)  # tick 0.25 / scale 0.01
        self.assertFalse(order.algo_strategy)
        levels = [r.level for r in self.exchange.market_data_requests]
        self.assertEqual(levels, [MarketDataSubscription.LEVEL_TRADES_BBA, MarketDataSubscription.LEVEL_NONE])

    def test_sell_limit_is_above_best_ask(self):
        self.run_sample(orders_new, *CREDENTIALS, *ACCOUNT, '--side', 'sell', '--cancel-after', '0.2')
        order = self.exchange.new_orders[0].new_order.order
        self.assertEqual(order.side, ws.SIDE_SELL)
        self.assertEqual(order.scaled_limit_price, self.exchange.best_ask + 10 * 25)

    def test_cleared_best_bid_is_not_used_as_a_price(self):
        self.exchange.bid_cleared = True
        with self.assertRaisesRegex(RuntimeError, 'No best bid'):
            self.run_sample(orders_new, *CREDENTIALS, *ACCOUNT)
        self.assertEqual(self.exchange.new_orders, [])

    def test_market_order(self):
        self.exchange.order_behavior = 'fill'
        monitor = self.run_sample(orders_new, *CREDENTIALS, *ACCOUNT, '--order-type', 'MKT', '--qty', '3')
        self.assertEqual((monitor.status, monitor.fill_qty), (OrderStatus.FILLED, 3))
        order = self.exchange.new_orders[0].new_order.order
        self.assertEqual(order.order_type, Order.ORDER_TYPE_MKT)
        self.assertFalse(order.HasField('scaled_limit_price'))
        self.assertEqual(self.exchange.market_data_requests, [])


class AlgoOrdersNewTests(SampleTestCase):

    def test_default_algo_and_tca(self):
        self.exchange.order_behavior = 'fill'
        self.exchange.tca = '{"ArrivalPrice":7762.5}'
        monitor = self.run_sample(algo_orders_new, *CREDENTIALS, *ACCOUNT, '--order-type', 'MKT')
        self.assertEqual(monitor.status, OrderStatus.FILLED)
        order = self.exchange.new_orders[0].new_order.order
        self.assertEqual(order.algo_strategy, 'CQG ARRIVALPRICE')
        self.assertEqual([(a.name, a.value) for a in order.extra_attributes], [('ALGO_CQG_cost_model', '1')])
        self.assertEqual(self.output.getvalue().count('TCA: {"ArrivalPrice":7762.5}'), 1)

    def test_strategy_and_parameters(self):
        self.run_sample(algo_orders_new, *CREDENTIALS, *ACCOUNT, '--algo-strategy', 'CQG PEG',
                        '--param', 'CQG_tick_offset=2', '--param', 'ALGO_CQG_dont_retreat_with_market=Y',
                        '--cancel-after', '0.2')
        order = self.exchange.new_orders[0].new_order.order
        self.assertEqual(order.algo_strategy, 'CQG PEG')
        self.assertEqual([(a.name, a.value) for a in order.extra_attributes],
                         [('ALGO_CQG_tick_offset', '2'), ('ALGO_CQG_dont_retreat_with_market', 'Y')])

    def test_bad_parameter(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            algo_orders_new.main([*CREDENTIALS, *ACCOUNT, '--param', 'no-equals-sign'])


class MultilegAlgoOrderTests(SampleTestCase):
    """multileg_algo_order.py: per-leg tracking of a compound (multileg) algo order."""

    def run_multileg(self, *args):
        return self.run_sample(multileg_algo_order, *CREDENTIALS, *ACCOUNT, *args)

    def leg_cl_order_ids(self):
        entries = self.exchange.new_compounds[0].new_compound_order.compound_order.compound_order_entries
        return [entry.order.cl_order_id for entry in entries]

    def test_compound_order_is_built_as_the_algo_server_expects(self):
        outcome, monitors = self.run_multileg()
        self.assertEqual(outcome, 'accepted')
        request = self.exchange.new_compounds[0]
        compound = request.new_compound_order.compound_order
        self.assertEqual(compound.type, CompoundOrder.TYPE_INDEPENDENT)
        orders = [entry.order for entry in compound.compound_order_entries]
        self.assertEqual(len(orders), 2)
        self.assertEqual([o.contract_id for o in orders], [2, 3])  # EPZ26, EPH27
        self.assertEqual([o.side for o in orders], [ws.SIDE_BUY, ws.SIDE_SELL])
        self.assertEqual({o.algo_strategy for o in orders}, {'CQG ROLL'})
        self.assertEqual({o.account_id for o in orders}, {12345})
        self.assertEqual(len({o.cl_order_id for o in orders}), 2)
        extras = [{a.name: a.value for a in o.extra_attributes} for o in orders]
        self.assertEqual(extras[0]['ALGO_CQG_group_id'], extras[1]['ALGO_CQG_group_id'])
        self.assertEqual([e['ALGO_CQG_leg_index'] for e in extras], ['0', '1'])
        self.assertEqual({e['ALGO_CQG_number_of_legs'] for e in extras}, {'2'})
        self.assertEqual(extras[0]['ALGO_CQG_cost_model'], '1')
        self.assertNotIn('ALGO_CQG_cost_model', extras[1])
        self.assertEqual(self.exchange.sent_kinds(),
                         ['logon', 'symbol', 'symbol', 'trade_subscription', 'compound_order', 'logoff'])

    def test_accepted_only_when_every_leg_is_acknowledged(self):
        # Both IN_TRANSIT statuses arrive in one message; both legs must be tracked.
        outcome, monitors = self.run_multileg()
        self.assertEqual(outcome, 'accepted')
        self.assertEqual([m.status for m in monitors], [OrderStatus.WORKING, OrderStatus.WORKING])
        self.assertEqual(self.exchange.cancels, [])
        self.assertIn('keeps working after this sample exits', self.output.getvalue())

    def test_leg_rejected_after_other_leg_works_is_a_failure_and_working_leg_is_cancelled(self):
        self.exchange.compound_behavior = 'leg_rejected_late'
        outcome, monitors = self.run_multileg()
        self.assertEqual(outcome, 'rejected')
        self.assertEqual(monitors[1].status, OrderStatus.REJECTED)
        self.assertEqual(monitors[0].status, OrderStatus.CANCELLED)
        self.assertEqual([c.cancel_order.orig_cl_order_id for c in self.exchange.cancels], self.leg_cl_order_ids()[:1])
        output = self.output.getvalue()
        self.assertIn('REJECTED:', output)
        self.assertIn('Algo strategy is not allowed for this leg', output)
        self.assertNotIn('ACCEPTED', output)

    def test_request_reject_reports_the_reason(self):
        self.exchange.compound_behavior = 'reject_request'
        outcome, monitors = self.run_multileg()
        self.assertEqual(outcome, 'rejected')
        self.assertEqual(self.exchange.cancels, [])
        self.assertIn('request rejected: Algo strategy is not allowed', self.output.getvalue())

    def test_legs_cancelled_by_the_server_are_final_not_working(self):
        self.exchange.compound_behavior = 'cancelled'
        outcome, monitors = self.run_multileg()
        self.assertEqual(outcome, 'finished')
        self.assertNotIn('keeps working', self.output.getvalue())

    def test_filled_legs_are_final(self):
        self.exchange.compound_behavior = 'fill'
        outcome, monitors = self.run_multileg('--cancel-after', '5')
        self.assertEqual(outcome, 'finished')
        self.assertEqual([m.fill_qty for m in monitors], [1, 1])
        self.assertEqual(self.exchange.cancels, [])

    def test_cancel_after(self):
        outcome, monitors = self.run_multileg('--cancel-after', '0.3')
        self.assertEqual(outcome, 'cancelled')
        self.assertEqual([m.status for m in monitors], [OrderStatus.CANCELLED, OrderStatus.CANCELLED])
        # Cancelling one leg cancels the algo, so the other leg is not cancelled separately.
        self.assertEqual(len(self.exchange.cancels), 1)

    def test_ctrl_c_before_all_legs_are_acknowledged_cancels(self):
        self.exchange.compound_behavior = 'slow'  # leg 1 is acknowledged only after 1 s
        original = self.exchange._new_compound

        def new_compound(client, request):
            original(client, request)
            self.interrupt_main_after(0.5)
        self.exchange._new_compound = new_compound
        outcome, monitors = self.run_multileg()
        self.assertEqual(outcome, 'cancelled')
        self.assertTrue(all(m.final.is_set() for m in monitors))

    def test_unknown_symbol_is_reported_and_no_order_is_sent(self):
        with self.assertRaisesRegex(LookupError, "Can't resolve NOPE: Unknown symbol NOPE"):
            self.run_multileg('--symbol2', 'NOPE')
        self.assertEqual(self.exchange.new_compounds, [])
        self.assertEqual(self.exchange.sent_kinds()[-1], 'logoff')

    def test_unrelated_messages_before_replies_are_skipped(self):
        # The fake sends an unrelated message before the logon result and before each symbol report.
        self.exchange.noise_before_logon = True
        outcome, monitors = self.run_multileg()
        self.assertEqual(outcome, 'accepted')

    def test_activeat_legs_are_not_reported_as_accepted(self):
        # The algo server reports nothing until it has built the algo, so ACTIVEAT legs are not accepted yet.
        self.exchange.compound_behavior = 'activeat'
        outcome, monitors = self.run_multileg()
        self.assertEqual(outcome, 'not_working')
        self.assertEqual([m.status for m in monitors], [OrderStatus.ACTIVEAT, OrderStatus.ACTIVEAT])
        self.assertEqual(self.exchange.cancels, [])
        output = self.output.getvalue()
        self.assertIn('ACTIVEAT (not WORKING yet):', output)
        self.assertIn('ACTIVEAT: will be placed at a specified time', output)
        self.assertIn('can still reject', output)
        self.assertIn('stays open after this sample exits', output)
        self.assertNotIn('ACCEPTED', output)

    def test_activeat_order_is_cancelled_by_cancel_after(self):
        self.exchange.compound_behavior = 'activeat'
        outcome, monitors = self.run_multileg('--cancel-after', '0.3')
        self.assertEqual(outcome, 'cancelled')
        self.assertEqual([m.status for m in monitors], [OrderStatus.CANCELLED, OrderStatus.CANCELLED])

    def test_rejection_while_cancel_after_waits_is_reported_as_rejected(self):
        # Composition fails after the legs were acknowledged: the algo server rejects every leg.
        self.exchange.compound_behavior = 'activeat_then_rejected'
        outcome, monitors = self.run_multileg('--cancel-after', '10')
        self.assertEqual(outcome, 'rejected')
        self.assertEqual([m.status for m in monitors], [OrderStatus.REJECTED, OrderStatus.REJECTED])
        self.assertEqual(self.exchange.cancels, [])
        self.assertLess(self.elapsed, 5)
        output = self.output.getvalue()
        self.assertIn('REJECTED:', output)
        self.assertNotIn('FINISHED', output)

    def test_leg_rejected_while_cancel_after_waits_cancels_the_other_leg(self):
        self.exchange.compound_behavior = 'work_then_leg_rejected'
        outcome, monitors = self.run_multileg('--cancel-after', '10')
        self.assertEqual(outcome, 'rejected')
        self.assertEqual([m.status for m in monitors], [OrderStatus.CANCELLED, OrderStatus.REJECTED])
        self.assertEqual([c.cancel_order.orig_cl_order_id for c in self.exchange.cancels], self.leg_cl_order_ids()[:1])
        self.assertLess(self.elapsed, 5)
        output = self.output.getvalue()
        self.assertIn('ACCEPTED:', output)
        self.assertIn('REJECTED:', output)
        self.assertNotIn('CANCELLED:', output)

    def test_only_working_or_filled_legs_count_as_accepted(self):
        def leg(status, fill_qty=0):
            return mock.Mock(status=status, rejects=[], fill_qty=fill_qty)
        for status in (OrderStatus.ACTIVEAT, OrderStatus.SUSPENDED, OrderStatus.DISCONNECTED):
            name = OrderStatus.Status.Name(status)
            self.assertEqual(multileg_algo_order.leg_state(leg(status)), 'not_working', name)
            self.assertEqual(multileg_algo_order.order_outcome([leg(status), leg(status)]), 'not_working', name)
            self.assertEqual(multileg_algo_order.order_outcome([leg(OrderStatus.WORKING), leg(status)]), 'not_working',
                             name)
        self.assertEqual(multileg_algo_order.leg_state(leg(OrderStatus.DISCONNECTED, fill_qty=1)), 'live')
        self.assertEqual(multileg_algo_order.order_outcome([leg(OrderStatus.WORKING), leg(OrderStatus.FILLED, 1)]),
                         'accepted')
        self.assertIsNone(multileg_algo_order.order_outcome([leg(OrderStatus.WORKING), leg(OrderStatus.IN_TRANSIT)]))

    def test_second_ctrl_c_while_cancelling_says_legs_may_still_be_working(self):
        self.exchange.compound_cancel_delay = 5  # the cancel is still unconfirmed when Ctrl+C is pressed again
        original_new_compound, original_cancel = self.exchange._new_compound, self.exchange._cancel

        def new_compound(client, request):
            original_new_compound(client, request)
            self.interrupt_main_after(0.5)

        def cancel(client, request):
            # The cancel is sent only after the first Ctrl+C has been handled, so the second can't merge with it.
            original_cancel(client, request)
            _thread.interrupt_main()
        self.exchange._new_compound = new_compound
        self.exchange._cancel = cancel
        with self.assertRaises(KeyboardInterrupt):
            self.run_multileg('--cancel-after', '30')  # keeps the sample waiting for the first Ctrl+C
        output = self.output.getvalue()
        self.assertIn('Cancelling the order...', output)
        self.assertIn('Interrupted while cancelling; legs may still be working:', output)
        self.assertIn('leg 0 EPZ26 buy: WORKING', output)
        self.assertEqual(self.exchange.sent_kinds()[-1], 'logoff')

    def test_password_is_not_printed(self):
        self.run_multileg('--verbose')
        self.assertNotIn('secret-password', self.output.getvalue())


class RealTimeNewTests(SampleTestCase):

    def test_subscribes_prints_quotes_and_unsubscribes(self):
        printer = self.run_sample(real_time_new, *CREDENTIALS, '--seconds', '0.5')
        self.assertTrue(printer.snapshot_received.is_set())
        self.assertGreaterEqual(printer.quotes, 3)
        self.assertEqual([r.level for r in self.exchange.market_data_requests],
                         [MarketDataSubscription.LEVEL_TRADES_BBA, MarketDataSubscription.LEVEL_NONE])
        self.assertEqual(self.exchange.sent_kinds()[-1], 'logoff')
        output = self.output.getvalue()
        self.assertIn('TYPE_BESTBID', output)
        self.assertIn('7762.5', output)

    def test_ctrl_c_stops_early_and_still_unsubscribes(self):
        def on_market_data(subscription):
            self.interrupt_main_after(0.5)
        self.exchange.on_market_data = on_market_data
        self.run_sample(real_time_new, *CREDENTIALS, '--seconds', '30')
        self.assertLess(self.elapsed, 10)
        self.assertEqual(self.exchange.market_data_requests[-1].level, MarketDataSubscription.LEVEL_NONE)


class ProtocolTests(unittest.TestCase):
    """The checkout's protocol code and the 2.303 messages the samples rely on."""

    def test_protocol_version_check(self):
        self.assertGreaterEqual(ws.webapi_2_pb2.PROTOCOL_VERSION_MINOR, repo_root.MIN_PROTOCOL_VERSION_MINOR)
        with mock.patch.object(ws.webapi_2_pb2, 'PROTOCOL_VERSION_MINOR', 230), \
                mock.patch.dict('sys.modules', {'repo_root': None}):
            import importlib.util
            spec = importlib.util.spec_from_file_location('repo_root_copy', repo_root.__file__)
            with self.assertRaisesRegex(ImportError, 'needs WebAPI protocol 2.303 or later, but the protocol code in '
                                                     '.* is 2.230'):
                spec.loader.exec_module(importlib.util.module_from_spec(spec))

    def test_managed_order_link_on_the_wire(self):
        client_msg = ws.new_order_message(7, 12345, 2, 'EX1', ws.SIDE_BUY, 1, Order.ORDER_TYPE_MKT)
        client_msg.order_requests[0].new_order.order.managed_order_link.managed_order_legs.add(
            node_path='/1', account_id=54321, managed_chain_order_id='MCHAIN')
        received = ClientMsg()
        received.ParseFromString(client_msg.SerializeToString())
        leg, = received.order_requests[0].new_order.order.managed_order_link.managed_order_legs
        self.assertEqual((leg.node_path, leg.account_id, leg.managed_chain_order_id), ('/1', 54321, 'MCHAIN'))

    def test_status_names(self):
        self.assertEqual(ws.status_name(OrderStatus.MANAGED), 'MANAGED')
        self.assertEqual(ws.status_name(OrderStatus.WORKING), 'WORKING')
        self.assertEqual(ws.status_name(99), 'status 99')
        self.assertEqual(ws.transaction_status_name(31), 'ACCESS_REMOVED')
        self.assertEqual((ws.side_name(ws.SIDE_BUY), ws.side_name(ws.SIDE_SELL)), ('buy', 'sell'))


MANAGED_ACCOUNT = ['--managed-account-id', '54321']


class ManagedOrdersTests(SampleTestCase):
    """managed_orders.py: a managed order executed by a linked executing order."""

    def setUp(self):
        super().setUp()
        self.exchange.managed_accounts = {54321}

    def run_managed(self, *args):
        return self.run_sample(managed_orders, *CREDENTIALS, *ACCOUNT, *MANAGED_ACCOUNT, '--symbol', 'EP', *args)

    def assert_linked(self, executing_order, managed_chain):
        leg, = executing_order.managed_order_link.managed_order_legs
        self.assertEqual((leg.node_path, leg.account_id, leg.managed_chain_order_id), ('/1', 54321, managed_chain))

    def test_twap_execution_fills_are_copied_to_the_managed_order(self):
        result = self.run_managed()
        managed_order, executing_order = [r.new_order.order for r in self.exchange.new_orders]
        self.assertEqual((managed_order.account_id, managed_order.order_type, managed_order.side),
                         (54321, Order.ORDER_TYPE_LMT, ws.SIDE_BUY))
        self.assertEqual(managed_order.scaled_limit_price, 776275 + 4 * 25)  # 4 ticks above the best ask
        self.assertEqual((executing_order.account_id, executing_order.order_type, executing_order.algo_strategy),
                         (12345, Order.ORDER_TYPE_MKT, 'CQG TWAP'))
        self.assertEqual(executing_order.qty.significand, 2)
        self.assertEqual({a.name: a.value for a in executing_order.extra_attributes},
                         {'ALGO_CQG_max_duration_in_minutes': '1'})
        self.assertFalse(managed_order.HasField('managed_order_link'))
        self.assert_linked(executing_order, result.managed.chain_order_id)
        self.assertEqual(result.executing.status, OrderStatus.FILLED)
        self.assertEqual(result.managed.status, OrderStatus.FILLED)
        self.assertEqual(result.copied_fill_qty, 2)
        executing_link, = managed_orders.latest_order(result.managed).managed_order_link.executing_orders
        self.assertEqual(executing_link.executing_chain_order_id, result.executing.chain_order_id)
        self.assertEqual(self.exchange.cancels, [])
        output = self.output.getvalue()
        self.assertIn(f'is MANAGED', output)
        self.assertIn('Placing managed order: buy 2 EPZ26 LMT 7763.75 on account 54321', output)
        self.assertIn(f'linked to: executing order {result.executing.chain_order_id} (account 12345, leg /1)', output)
        self.assertIn('within the limit', output)

    def test_limit_execution_fills_better_than_the_managed_limit(self):
        result = self.run_managed('--execution', 'limit')
        managed_order, executing_order = [r.new_order.order for r in self.exchange.new_orders]
        self.assertEqual(executing_order.order_type, Order.ORDER_TYPE_LMT)
        self.assertEqual(executing_order.scaled_limit_price, 776275)  # the best ask
        self.assertFalse(executing_order.algo_strategy)
        self.assert_linked(executing_order, result.managed.chain_order_id)
        self.assertEqual(result.managed_limit_price, 7763.75)
        self.assertAlmostEqual(result.managed.avg_fill_price, 7762.75)
        self.assertLess(result.managed.avg_fill_price, result.managed_limit_price)
        self.assertEqual(result.copied_fill_qty, 2)

    def test_sell_limit_execution(self):
        result = self.run_managed('--execution', 'limit', '--side', 'sell', '--qty', '1')
        managed_order, executing_order = [r.new_order.order for r in self.exchange.new_orders]
        self.assertEqual(managed_order.scaled_limit_price, 776250 - 4 * 25)  # 4 ticks below the best bid
        self.assertEqual((executing_order.side, executing_order.scaled_limit_price), (ws.SIDE_SELL, 776250))
        self.assertGreater(result.managed.avg_fill_price, result.managed_limit_price)

    def test_existing_managed_order_is_executed_and_not_cancelled(self):
        self.exchange.add_managed_order('CLIENT1', 54321, 2, ws.SIDE_SELL, 3, 776000, filled=1)
        result = self.run_managed('--managed-order-id', 'CLIENT1', '--execution', 'limit')
        executing_order, = [r.new_order.order for r in self.exchange.new_orders]
        self.assertEqual((executing_order.side, executing_order.qty.significand), (ws.SIDE_SELL, 2))
        self.assert_linked(executing_order, 'CLIENT1')
        self.assertEqual(result.managed_fills_before, 1)
        self.assertEqual(result.copied_fill_qty, 2)
        self.assertEqual(result.managed.status, OrderStatus.FILLED)
        self.assertEqual(self.exchange.cancels, [])

    def test_unknown_managed_order(self):
        with self.assertRaisesRegex(LookupError, 'Order NOPE not found'):
            self.run_managed('--managed-order-id', 'NOPE')
        self.assertEqual(self.exchange.new_orders, [])
        self.assertEqual(self.exchange.sent_kinds()[-1], 'logoff')

    def test_list(self):
        self.exchange.add_managed_order('CLIENT1', 54321, 2, ws.SIDE_BUY, 3, 776000)
        self.exchange.add_managed_order('CLIENT2', 54321, 2, ws.SIDE_SELL, 1, 777000)
        self.assertIsNone(self.run_sample(managed_orders, *CREDENTIALS, *MANAGED_ACCOUNT, '--symbol', 'EP', '--list'))
        output = self.output.getvalue()
        self.assertIn('2 MANAGED order(s) on account 54321', output)
        self.assertIn('CLIENT1: buy 3 EPZ26 LMT 7760, filled 0, not being executed 3; links: none', output)
        self.assertIn('CLIENT2: sell 1 EPZ26 LMT 7770', output)
        self.assertEqual(self.exchange.new_orders, [])

    def test_account_that_is_not_managed_gets_no_order(self):
        self.exchange.managed_accounts = set()  # 54321 is an ordinary account
        with self.assertRaisesRegex(ValueError, r'Account 54321 \(FAKE54321\) is not a managed account'):
            self.run_managed()
        self.assertEqual(self.exchange.new_orders, [])  # a managed order is priced through the market
        self.assertEqual(self.exchange.sent_kinds()[-1], 'logoff')

    def test_unknown_managed_account(self):
        with self.assertRaisesRegex(LookupError, "Account 999 is not one of this user's accounts"):
            self.run_sample(managed_orders, *CREDENTIALS, *ACCOUNT, '--managed-account-id', '999', '--symbol', 'EP')
        self.assertEqual(self.exchange.new_orders, [])

    def test_existing_order_on_another_managed_account(self):
        self.exchange.managed_accounts = {54321, 65432}
        self.exchange.add_managed_order('OTHER1', 65432, 2, ws.SIDE_BUY, 1, 776000)
        with self.assertRaisesRegex(ValueError, 'Order OTHER1 is on account 65432, not on the managed account 54321'):
            self.run_managed('--managed-order-id', 'OTHER1')
        self.assertEqual(self.exchange.new_orders, [])

    def test_wait_until_rechecks_without_a_new_message(self):
        # The router sets 'changed' before the order monitors process a message; the condition is polled as well.
        router = mock.Mock()
        router.stopped.is_set.return_value = False
        done = threading.Event()
        timer = threading.Timer(0.3, done.set)
        timer.start()
        self.addCleanup(timer.cancel)
        start = time.monotonic()
        managed_orders.wait_until(done.is_set, router, threading.Event(), "test condition", 5)
        self.assertLess(time.monotonic() - start, 2)

    def test_rejected_link(self):
        self.exchange.executing_behavior = 'reject'
        result = self.run_managed()
        self.assertTrue(result.executing.rejects)
        self.assertIn('Cannot set managed order link: invalid chain order ID.', self.output.getvalue())
        self.assertEqual(result.managed.status, OrderStatus.CANCELLED)  # cancelled at the end

    def test_cancel_after_cancels_the_executing_order_then_the_managed_order(self):
        self.exchange.executing_behavior = 'work'
        result = self.run_managed('--cancel-after', '0.3')
        self.assertEqual(result.executing.status, OrderStatus.CANCELLED)
        self.assertEqual(result.managed.status, OrderStatus.CANCELLED)
        self.assertEqual([c.cancel_order.account_id for c in self.exchange.cancels], [12345, 54321])

    def test_keep_managed_order(self):
        self.exchange.executing_behavior = 'work'
        result = self.run_managed('--cancel-after', '0.3', '--keep-managed-order')
        self.assertEqual(result.managed.status, OrderStatus.MANAGED)
        self.assertEqual([c.cancel_order.account_id for c in self.exchange.cancels], [12345])
        self.assertIn('stays open', self.output.getvalue())

    def test_fills_not_copied_to_the_managed_order(self):
        self.exchange.executing_behavior = 'no_copy'
        with self.assertRaisesRegex(TimeoutError, 'No fills on the managed order'):
            self.run_managed()
        self.assertEqual([c.cancel_order.account_id for c in self.exchange.cancels], [54321])

    def test_ctrl_c_cancels_the_executing_order_then_the_managed_order(self):
        self.exchange.executing_behavior = 'work'

        def on_new_order(order):
            if order.account_id == 12345:
                self.interrupt_main_after(0.3)
        self.exchange.on_new_order = on_new_order
        result = self.run_managed()
        self.assertEqual(result.executing.status, OrderStatus.CANCELLED)
        self.assertEqual(result.managed.status, OrderStatus.CANCELLED)

    def test_password_is_not_printed(self):
        self.run_managed('--verbose')
        self.assertNotIn('secret-password', self.output.getvalue())


class ConnectTimeoutTests(unittest.TestCase):
    """ws.connect with the real upstream WebSocket against a local server that accepts but never answers."""

    def setUp(self):
        self.server = socket.socket()
        self.server.bind(('127.0.0.1', 0))
        self.server.listen(5)  # connections are queued by the OS and never answered
        self.addCleanup(self.server.close)
        self.port = self.server.getsockname()[1]
        clean_env = {k: v for k, v in os.environ.items() if k.upper() != 'HTTPS_PROXY'}
        patch = mock.patch.dict(os.environ, clean_env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

    def assert_connect_times_out(self, host):
        start = time.monotonic()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always', ResourceWarning)
            with self.assertRaisesRegex(TimeoutError, f"Can't connect to {host}: no response in 0.5 seconds"):
                ws.connect(host, timeout=0.5)
            gc.collect()  # an unclosed socket warns when it is collected
        self.assertLess(time.monotonic() - start, 5)
        self.assertEqual([str(w.message) for w in caught if issubclass(w.category, ResourceWarning)], [])
        self.assertIs(websocket.socket, socket, "connect() must put back the socket module of WebAPI.websocket")

    def test_unanswered_websocket_upgrade(self):
        self.assert_connect_times_out(f'ws://127.0.0.1:{self.port}')

    def test_unanswered_tls_handshake(self):
        self.assert_connect_times_out(f'wss://127.0.0.1:{self.port}')

    def test_unanswered_proxy_connect(self):
        os.environ['HTTPS_PROXY'] = f'http://127.0.0.1:{self.port}'
        self.assert_connect_times_out('wss://demoapi.cqg.com:443')


if __name__ == '__main__':
    unittest.main()
