"""Online tests against a real WebAPI server (the CQG demo server by default).

Nothing is hard-coded: the tests run only when credentials are provided in environment variables.

  CQG_WEBAPI_USER, CQG_WEBAPI_PASSWORD   required; all tests are skipped without them
  CQG_WEBAPI_HOST                        default wss://demoapi.cqg.com:443
  CQG_WEBAPI_ACCOUNT_ID                  needed by the account and order tests
  CQG_WEBAPI_SYMBOL                      default EP; must have CQG ALGOBUILDER enabled for the account
  CQG_WEBAPI_ALLOW_ORDERS=1              place orders that rest away from the market and are cancelled
  CQG_WEBAPI_ALLOW_FILLS=1               also place a small CQG ALGOBUILDER order that is expected to fill, and a 1-lot
                                         CQG ROLL multileg order cancelled after 5 seconds unless it has filled
  CQG_WEBAPI_ROLL_SYMBOLS                legs of the CQG ROLL order, default EPZ26,EPH27 (buy the first, sell the second)
  CQG_WEBAPI_MANAGED_ACCOUNT_ID          a managed account: checks that it is reported as managed, and with
                                         CQG_WEBAPI_ALLOW_FILLS=1 executes managed orders placed on it with orders on
                                         CQG_WEBAPI_ACCOUNT_ID (a 2-lot MKT CQG TWAP and a 1-lot LMT at the best price)
  HTTPS_PROXY                            HTTP proxy to tunnel the connection through, if needed

Fill tests leave positions on the accounts; managed order tests buy on the managed account every run, so a demo
account's daily loss limit can eventually reject new managed orders.
Order tests need the market to be open; outside trading hours an order may stay in a status other than WORKING (such
as ACTIVEAT or SUSPENDED); it is still cancelled.
Every sample logs on separately; the tests space logons out and retry when the server reports too frequent logons,
so a full run takes a minute or two.

Example (PowerShell):
  $env:CQG_WEBAPI_USER = '...'; $env:CQG_WEBAPI_PASSWORD = '...'; $env:CQG_WEBAPI_ACCOUNT_ID = '...'
  $env:CQG_WEBAPI_ALLOW_ORDERS = '1'
  python -m unittest tests.test_online -v
"""
import contextlib
import io
import os
import time
import unittest
from unittest import mock

import algo_builder_orders
import algo_orders_new
import managed_orders
import multileg_algo_order
import orders_new
import real_time_new
import webapi_session as ws
from WebAPI.order_2_pb2 import Order
from WebAPI.webapi_2_pb2 import ClientMsg

ENV = os.environ
HOST = ENV.get('CQG_WEBAPI_HOST') or ws.DEFAULT_HOST
USER = ENV.get('CQG_WEBAPI_USER')
PASSWORD = ENV.get('CQG_WEBAPI_PASSWORD')
ACCOUNT_ID = int(ENV.get('CQG_WEBAPI_ACCOUNT_ID') or 0)
SYMBOL = ENV.get('CQG_WEBAPI_SYMBOL') or 'EP'
ROLL_SYMBOLS = (ENV.get('CQG_WEBAPI_ROLL_SYMBOLS') or 'EPZ26,EPH27').split(',')
MANAGED_ACCOUNT_ID = int(ENV.get('CQG_WEBAPI_MANAGED_ACCOUNT_ID') or 0)
ALLOW_ORDERS = ENV.get('CQG_WEBAPI_ALLOW_ORDERS') == '1'
ALLOW_FILLS = ENV.get('CQG_WEBAPI_ALLOW_FILLS') == '1'

needs_credentials = unittest.skipUnless(USER and PASSWORD, "set CQG_WEBAPI_USER and CQG_WEBAPI_PASSWORD")
needs_account = unittest.skipUnless(ACCOUNT_ID, "set CQG_WEBAPI_ACCOUNT_ID")
needs_orders = unittest.skipUnless(ALLOW_ORDERS and ACCOUNT_ID,
                                   "set CQG_WEBAPI_ALLOW_ORDERS=1 and CQG_WEBAPI_ACCOUNT_ID to place orders")
needs_fills = unittest.skipUnless(ALLOW_FILLS and ACCOUNT_ID,
                                  "set CQG_WEBAPI_ALLOW_FILLS=1 and CQG_WEBAPI_ACCOUNT_ID to place an order that fills")
needs_managed_account = unittest.skipUnless(MANAGED_ACCOUNT_ID, "set CQG_WEBAPI_MANAGED_ACCOUNT_ID")

PASSIVE_TICKS = '40'  # limit orders rest this far from the market, so they don't fill before being cancelled
LOGON_SPACING_SECONDS = 5
LOGON_RETRY_SECONDS = (30, 60, 90)  # waits after the server rejects a logon as too frequent
_last_logon = [0.0]


def with_logon_pacing(action):
    """Runs action (which logs on) no sooner than LOGON_SPACING_SECONDS after the previous logon, retrying when the
    server rejects the logon as too frequent. A rejected logon happens before anything else, so retrying is safe."""
    for retry_wait in LOGON_RETRY_SECONDS + (None,):
        wait = _last_logon[0] + LOGON_SPACING_SECONDS - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_logon[0] = time.monotonic()
        try:
            return action()
        except PermissionError as e:
            if 'Too frequent logon' not in str(e) or retry_wait is None:
                raise
            time.sleep(retry_wait)


def run_quietly(test, module, *args, symbol_option=True):
    """Runs a sample's main(); its output is attached to assertion messages via test.details(), and to any error the
    sample raises."""
    output = io.StringIO()
    argv = (['--symbol', SYMBOL] if symbol_option else []) + list(args)
    try:
        with contextlib.redirect_stdout(output):
            return with_logon_pacing(lambda: module.main(argv))
    except Exception as e:
        if isinstance(e, RuntimeError) and 'No best' in str(e):
            test.skipTest(f"no market for {SYMBOL}: {e}")
        e.add_note(f"--- sample output ---\n{output.getvalue()[-3000:]}")
        raise
    finally:
        test.sample_output = output.getvalue()


class OnlineTestCase(unittest.TestCase):
    sample_output = ''

    def details(self):
        """The sample's output, attached to assertion messages."""
        return f"\n--- sample output ---\n{self.sample_output[-3000:]}"


@needs_credentials
class ReadOnlyTests(OnlineTestCase):
    """Logs on and requests information; no orders are placed."""

    @classmethod
    def setUpClass(cls):
        def connect_and_logon():
            client = ws.connect(HOST)
            try:
                ws.logon(client, USER, PASSWORD)
            except Exception:
                with contextlib.redirect_stdout(io.StringIO()):
                    ws.close(client, None)
                raise
            return client

        cls.client = with_logon_pacing(connect_and_logon)
        cls.router = None
        try:
            cls.ids = ws.request_ids()
            cls.router = ws.MessageRouter(cls.client).start()
            cls.contract = ws.resolve_symbol(cls.router, SYMBOL, next(cls.ids))
        except Exception:
            ws.close(cls.client, cls.router)
            raise

    @classmethod
    def tearDownClass(cls):
        with contextlib.redirect_stdout(io.StringIO()):
            ws.close(cls.client, cls.router)

    def information(self, fill):
        request_id = next(self.ids)
        client_msg = ClientMsg()
        request = client_msg.information_requests.add()
        request.id = request_id
        fill(request)
        report = self.router.request(('information_report', request_id), client_msg, "information report")
        self.assertIn(report.status_code, (0, 1), report)
        return report

    def test_symbol_resolution(self):
        self.assertGreater(self.contract.contract_id, 0)
        self.assertGreater(self.contract.tick_size, 0)
        self.assertGreater(self.contract.correct_price_scale, 0)

    @needs_account
    def test_account_is_available(self):
        report = self.information(lambda r: r.accounts_request.SetInParent())
        accounts = [a.account_id for b in report.accounts_report.brokerages for s in b.sales_series for a in s.accounts]
        self.assertIn(ACCOUNT_ID, accounts)

    @needs_account
    def test_algo_builder_is_enabled_for_market_day_orders(self):
        def fill(request):
            request.order_entitlement_request.account_id = ACCOUNT_ID
            request.order_entitlement_request.contract_id = self.contract.contract_id
        report = self.information(fill)
        entitlements = [(e.order_type, e.duration) for e in report.order_entitlement_report.order_entitlements
                        if 'CQG ALGOBUILDER' in e.algo_strategies]
        self.assertIn((Order.ORDER_TYPE_MKT, Order.DURATION_DAY), entitlements,
                      f"CQG ALGOBUILDER is not enabled for account {ACCOUNT_ID} on {SYMBOL}")

    def test_algo_builder_takes_one_json_definition_parameter(self):
        report = self.information(lambda r: r.algo_strategy_definition_request.algo_strategies.append('CQG ALGOBUILDER'))
        definitions = report.algo_strategy_definition_report.algo_strategy_definitions
        self.assertEqual(len(definitions), 1)
        self.assertIn('name="CQG_json_definition" fixTag="9650"', definitions[0].definition)

    def test_best_bid_ask(self):
        bid, ask = ws.best_bid_ask(self.router, self.contract.contract_id, self.ids)
        if bid is not None and ask is not None:
            self.assertLessEqual(bid, ask)

    def test_real_time_new(self):
        printer = run_quietly(self, real_time_new, '--seconds', '3')
        self.assertTrue(printer.snapshot_received.is_set(), "no market data snapshot received" + self.details())


@needs_credentials
@needs_orders
class OrderTests(OnlineTestCase):
    """Places orders that rest away from the market and cancels them."""

    def assert_cancelled_without_fills(self, monitor):
        self.assertTrue(monitor.statuses, f"no order status received; rejects: {monitor.rejects}" + self.details())
        self.assertEqual(ws.OrderStatus.Status.Name(monitor.status), 'CANCELLED', self.details())
        self.assertEqual(monitor.fill_qty, 0, self.details())

    def test_orders_new_limit_order(self):
        monitor = run_quietly(self, orders_new, '--order-type', 'LMT', '--limit-offset-ticks', PASSIVE_TICKS,
                              '--cancel-after', '3')
        self.assert_cancelled_without_fills(monitor)

    def test_algo_orders_new_arrival_price_limit_order(self):
        monitor = run_quietly(self, algo_orders_new, '--order-type', 'LMT', '--limit-offset-ticks', PASSIVE_TICKS,
                              '--cancel-after', '5')
        self.assert_cancelled_without_fills(monitor)

    def test_algo_builder_order(self):
        with mock.patch.multiple(algo_builder_orders, order_qty=2, SLICE_SIZE=1, PEG_TICK_OFFSET=int(PASSIVE_TICKS)):
            monitor = run_quietly(self, algo_builder_orders, '--cancel-after', '5', '--name', 'online test')
        self.assert_cancelled_without_fills(monitor)


@needs_credentials
@needs_fills
class FillTests(OnlineTestCase):
    """Orders that may trade: a 2-lot CQG ALGOBUILDER order that joins the market (expected to fill within a few
    minutes) and a 1-lot CQG ROLL multileg order."""

    def test_algo_builder_order_fills(self):
        with mock.patch.multiple(algo_builder_orders, order_qty=2, SLICE_SIZE=1, SLICE_INTERVAL_SECONDS=5,
                                 PEG_TICK_OFFSET=0, MAX_DURATION_IN_MINUTES=3):
            monitor = run_quietly(self, algo_builder_orders, '--name', 'online fill test')
        self.assertEqual(ws.OrderStatus.Status.Name(monitor.status), 'FILLED', self.details())
        self.assertEqual(monitor.fill_qty, 2, self.details())

    def test_multileg_roll_order(self):
        """1-lot CQG ROLL: both legs must be acknowledged and end filled or cancelled (by --cancel-after)."""
        args = ['--qty', '1', '--cancel-after', '5', '--symbol1', ROLL_SYMBOLS[0], '--symbol2', ROLL_SYMBOLS[1]]
        outcome, monitors = run_quietly(self, multileg_algo_order, *args, symbol_option=False)
        self.assertIn(outcome, ('cancelled', 'finished'), self.details())
        self.assertEqual(len(monitors), 2)
        for monitor in monitors:
            self.assertIn(ws.OrderStatus.Status.Name(monitor.status), ('CANCELLED', 'FILLED'), self.details())


@needs_credentials
@needs_managed_account
class ManagedAccountTests(OnlineTestCase):
    """The managed account, seen with protocol 2.303 (no orders)."""

    def test_managed_account_is_reported_as_managed(self):
        def accounts():
            client = ws.connect(HOST)
            router = None
            try:
                ws.logon(client, USER, PASSWORD)
                router = ws.MessageRouter(client).start()
                client_msg = ClientMsg()
                request = client_msg.information_requests.add()
                request.id = 1
                request.accounts_request.SetInParent()
                report = router.request(('information_report', 1), client_msg, "accounts report")
                return {a.account_id: a for b in report.accounts_report.brokerages for s in b.sales_series
                        for a in s.accounts}
            finally:
                with contextlib.redirect_stdout(io.StringIO()):
                    ws.close(client, router)

        accounts = with_logon_pacing(accounts)
        self.assertIn(MANAGED_ACCOUNT_ID, accounts, f"{USER} can't see account {MANAGED_ACCOUNT_ID}")
        self.assertTrue(accounts[MANAGED_ACCOUNT_ID].is_managed_account,
                        f"account {MANAGED_ACCOUNT_ID} is not a managed account")
        if ACCOUNT_ID in accounts:
            self.assertFalse(accounts[ACCOUNT_ID].is_managed_account,
                             f"the execution account {ACCOUNT_ID} is a managed account")


@needs_credentials
@needs_fills
@needs_managed_account
class ManagedOrderTests(OnlineTestCase):
    """Managed orders placed on CQG_WEBAPI_MANAGED_ACCOUNT_ID, executed by linked orders on CQG_WEBAPI_ACCOUNT_ID."""

    def run_managed(self, *args):
        return run_quietly(self, managed_orders, '--managed-account-id', str(MANAGED_ACCOUNT_ID), *args)

    def assert_executed(self, result, qty):
        self.assertIsNotNone(result.executing, self.details())
        statuses = [ws.status_name(s.status) for s in result.managed.statuses]
        self.assertIn('MANAGED', statuses, self.details())
        self.assertEqual(ws.status_name(result.executing.status), 'FILLED', self.details())
        self.assertEqual(result.executing.fill_qty, qty, self.details())
        self.assertEqual(result.copied_fill_qty, qty, "fills not copied to the managed order" + self.details())
        self.assertEqual(ws.status_name(result.managed.status), 'FILLED', self.details())
        # The link is reported on both orders.
        executing_link = managed_orders.latest_order(result.executing).managed_order_link
        self.assertIn(result.managed.chain_order_id,
                      [leg.managed_chain_order_id for leg in executing_link.managed_order_legs], self.details())
        managed_link = managed_orders.latest_order(result.managed).managed_order_link
        self.assertIn(result.executing.chain_order_id,
                      [e.executing_chain_order_id for e in managed_link.executing_orders], self.details())

    def test_twap_execution(self):
        """A 2-lot managed buy order executed by a 1-minute MKT CQG TWAP."""
        result = self.run_managed('--execution', 'twap', '--qty', '2', '--twap-minutes', '1')
        self.assert_executed(result, 2)

    def test_limit_execution_at_a_better_price_than_the_managed_limit(self):
        """A 1-lot managed buy order (limit 4 ticks above the best ask) executed by a LMT order at the best ask."""
        result = self.run_managed('--execution', 'limit', '--qty', '1', '--cancel-after', '30')
        self.assert_executed(result, 1)
        self.assertLess(result.managed.avg_fill_price, result.managed_limit_price, self.details())


if __name__ == '__main__':
    unittest.main()
