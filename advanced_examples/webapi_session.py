"""Helpers shared by the advanced_examples samples.

Threading model
---------------
After logon, one background thread (MessageRouter) owns the WebSocket: it is the only thread that reads from or
writes to the connection. The main thread queues outgoing messages (router.send / router.request) and waits for
the replies the router hands back to it, always with a timeout. So:
  - the socket is never used by two threads at once;
  - the main thread never blocks in a socket read, so Ctrl+C works (also on Windows);
  - a missing reply raises TimeoutError and a dropped connection raises ConnectionError instead of hanging;
  - replies are matched by request ID, so unrelated messages arriving in between are not mistaken for them.
Before that, connect() and logon() run on the main thread with a socket timeout (REPLY_TIMEOUT_SECONDS per step), so
an unresponsive server or proxy raises TimeoutError instead of hanging.

Connection settings can be given on the command line or in environment variables:
CQG_WEBAPI_HOST, CQG_WEBAPI_USER, CQG_WEBAPI_PASSWORD, CQG_WEBAPI_ACCOUNT_ID.
If HTTPS_PROXY is set, the connection is tunnelled through that HTTP proxy.
"""
import argparse
import getpass
import itertools
import os
import queue
import socket
import threading
import time
from base64 import b64encode
from urllib.parse import unquote, urlparse

import repo_root  # noqa: F401  (makes the checkout's WebAPI, common and google packages importable)
from WebAPI import webapi_2_pb2, webapi_client, websocket
from WebAPI.market_data_2_pb2 import MarketDataSubscription, MarketDataSubscriptionStatus, Quote
from WebAPI.order_2_pb2 import Order
from WebAPI.order_side_2_pb2 import OrderSide
from WebAPI.order_statuses_2_pb2 import OrderStatus, TransactionStatus
from WebAPI.user_session_2_pb2 import LogonResult
from WebAPI.webapi_2_pb2 import ClientMsg

DEFAULT_HOST = 'wss://demoapi.cqg.com:443'
REPLY_TIMEOUT_SECONDS = 30
POLL_SECONDS = 0.2

SIDE_BUY = OrderSide.ORDER_SIDE_BUY
SIDE_SELL = OrderSide.ORDER_SIDE_SELL
FINAL_ORDER_STATUSES = {OrderStatus.REJECTED, OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.EXPIRED}


def status_name(status):
    """Name of an OrderStatus.Status value (the field is a plain integer, so a value newer than the code is shown as
    a number)."""
    try:
        return OrderStatus.Status.Name(status)
    except ValueError:
        return f"status {status}"


def transaction_status_name(status):
    """Name of a TransactionStatus.Status value."""
    try:
        return TransactionStatus.Status.Name(status)
    except ValueError:
        return f"transaction status {status}"


def side_name(side):
    return 'buy' if side == SIDE_BUY else 'sell'


# ---------------------------------------------------------------------------------------------------------------------
# Command line

def add_connection_arguments(parser, host_name='', user_name='', password='', account_id=None, symbol_name=None):
    """Adds --host, --user, --password, [--account-id], [--symbol] and --verbose options.

    Defaults come from the given values (the settings at the top of a sample) and then from the
    CQG_WEBAPI_* environment variables. --account-id is added only if account_id is not None,
    --symbol only if symbol_name is not None.
    """
    env = os.environ.get
    parser.add_argument('--host', default=host_name or env('CQG_WEBAPI_HOST') or DEFAULT_HOST,
                        help=f"WebAPI server URL (default: {DEFAULT_HOST})")
    parser.add_argument('-u', '--user', default=user_name or env('CQG_WEBAPI_USER', ''),
                        help="WebAPI user name (default: CQG_WEBAPI_USER)")
    parser.add_argument('-p', '--password', default=password or env('CQG_WEBAPI_PASSWORD', ''),
                        help="WebAPI password (default: CQG_WEBAPI_PASSWORD); prompted for if not set")
    if account_id is not None:
        parser.add_argument('-a', '--account-id', type=int, default=account_id or int(env('CQG_WEBAPI_ACCOUNT_ID') or 0),
                            help="account to trade (default: CQG_WEBAPI_ACCOUNT_ID); see your user's accounts report")
    if symbol_name is not None:
        parser.add_argument('-s', '--symbol', default=symbol_name, help=f"symbol (default: {symbol_name})")
    parser.add_argument('-v', '--verbose', action='store_true',
                        help="print every WebAPI message sent and received (the password is masked)")


def check_connection_arguments(parser, args, need_account=False):
    """Validates the options added by add_connection_arguments and prompts for a missing password."""
    if not args.user:
        parser.error("--user (or CQG_WEBAPI_USER) is required")
    if need_account and not args.account_id:
        parser.error("--account-id (or CQG_WEBAPI_ACCOUNT_ID) is required: use an account_id from your accounts report")
    if not args.password:
        args.password = getpass.getpass(f"Password for {args.user}: ")


# ---------------------------------------------------------------------------------------------------------------------
# Connection and logon

def connect(host, verbose=False, timeout=None):
    """Returns a WebApiClient connected to host. Uses the HTTP proxy in HTTPS_PROXY if it is set.

    Each step (TCP connection, proxy CONNECT, TLS handshake, WebSocket upgrade) times out after timeout seconds
    (default REPLY_TIMEOUT_SECONDS) and raises TimeoutError, so an unresponsive server or proxy can't hang the sample.
    """
    timeout = REPLY_TIMEOUT_SECONDS if timeout is None else timeout
    proxy = os.environ.get('HTTPS_PROXY') or os.environ.get('https_proxy')
    # The upstream WebSocket opens its socket with no timeout; this gives it one, and tunnels it through the proxy.
    # Only connecting uses the replacement, so the original module is put back afterwards.
    original_socket_module = websocket.socket
    websocket.socket = _SocketModule(proxy, timeout)
    client = webapi_client.WebApiClient(need_to_log=verbose)
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                client.connect(host)
                break
            except websocket.WebSocketWantReadError:
                # Only part of the handshake response has been received yet, keep reading
                if time.monotonic() >= deadline:
                    raise socket.timeout('timed out') from None
    except socket.timeout:
        _close_socket(client)
        raise TimeoutError(f"Can't connect to {host}: no response in {timeout} seconds") from None
    except BaseException:
        _close_socket(client)
        raise
    finally:
        websocket.socket = original_socket_module
    _set_timeout(client, None)
    return client


def logon(client, user_name, password, client_app_id='WebApiTest', client_version='python-samples', timeout=None):
    """Logs on with the protocol version of the generated code and returns the LogonResult.

    Must be called before the MessageRouter is started.
    """
    timeout = REPLY_TIMEOUT_SECONDS if timeout is None else timeout
    client_msg = ClientMsg()
    logon_msg = client_msg.logon
    logon_msg.user_name = user_name
    logon_msg.password = password
    logon_msg.client_app_id = client_app_id
    logon_msg.client_version = client_version
    logon_msg.protocol_version_major = webapi_2_pb2.PROTOCOL_VERSION_MAJOR
    logon_msg.protocol_version_minor = webapi_2_pb2.PROTOCOL_VERSION_MINOR

    # WebApiClient logs messages as they are sent, which would print the password: send unlogged, log a masked copy.
    verbose = getattr(client, '_need_to_log', False)
    client._need_to_log = False
    try:
        client.send_client_message(client_msg)
    finally:
        client._need_to_log = verbose
    if verbose:
        masked = ClientMsg()
        masked.CopyFrom(client_msg)
        masked.logon.password = '***'
        print("Client message sent:\n" + str(masked))

    _set_timeout(client, timeout)
    try:
        while True:
            try:
                server_msg = client.receive_server_message()
            except socket.timeout:
                raise TimeoutError(f"No logon result in {timeout} seconds") from None
            if server_msg.HasField('logon_result'):
                break
    finally:
        _set_timeout(client, None)
    result = server_msg.logon_result
    if result.result_code != LogonResult.ResultCode.RESULT_CODE_SUCCESS:
        raise PermissionError("Can't log on: " + result.text_message)
    return result


# ---------------------------------------------------------------------------------------------------------------------
# Message router

class MessageRouter:
    """The only thread that uses the connection after logon; see the module description."""

    def __init__(self, client):
        self._client = client
        self._outgoing = queue.Queue()
        self._lock = threading.Lock()
        self._pending = {}  # reply key -> _Waiter
        self._listeners = []
        self._stopping = threading.Event()
        self.stopped = threading.Event()  # set when the router thread has exited
        self.error = None  # why the router thread exited, if not stopped by request
        self._thread = threading.Thread(target=self._run, name='webapi-router', daemon=True)

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        """Stops the router thread after it has sent the queued messages."""
        self._stopping.set()
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=5)

    def add_listener(self, listener):
        """listener(server_msg) is called on the router thread for every message received."""
        with self._lock:
            self._listeners = self._listeners + [listener]

    def remove_listener(self, listener):
        with self._lock:
            self._listeners = [l for l in self._listeners if l is not listener]

    def send(self, client_msg):
        """Queues a message; the router thread sends it within POLL_SECONDS."""
        if self.stopped.is_set():
            raise ConnectionError(f"Connection is closed{': ' + str(self.error) if self.error else ''}")
        self._outgoing.put(client_msg)

    def request(self, key, client_msg, description, timeout=None):
        """Sends client_msg and returns the reply routed with the given key (see _dispatch)."""
        timeout = REPLY_TIMEOUT_SECONDS if timeout is None else timeout
        waiter = _Waiter()
        with self._lock:
            self._pending[key] = waiter  # registered before sending, so the reply can't be missed
        try:
            self.send(client_msg)
            wait_for(waiter.event, self, description, timeout)
            if waiter.error is not None:
                raise waiter.error
            return waiter.reply
        finally:
            with self._lock:
                if self._pending.get(key) is waiter:
                    del self._pending[key]

    def _run(self):
        _set_timeout(self._client, POLL_SECONDS)
        try:
            while True:
                self._send_queued()
                if self._stopping.is_set():
                    break
                try:
                    server_msg = self._client.receive_server_message()
                except socket.timeout:
                    continue
                self._dispatch(server_msg)
        except Exception as e:
            if not self._stopping.is_set():
                self.error = e
                print(f"Connection lost: {e}")
        finally:
            self.stopped.set()

    def _send_queued(self):
        while True:
            try:
                client_msg = self._outgoing.get_nowait()
            except queue.Empty:
                return
            self._client.send_client_message(client_msg)

    def _dispatch(self, server_msg):
        for report in server_msg.information_reports:
            self._deliver(('information_report', report.id), report)
        for completion in server_msg.trade_snapshot_completions:
            self._deliver(('trade_snapshot_completion', completion.subscription_id), completion)
        for status in server_msg.trade_subscription_statuses:
            if status.status_code != 0:
                self._fail(('trade_snapshot_completion', status.id),
                           RuntimeError(f"Trade subscription {status.id} failed: {status.status_code} "
                                        f"{status.details.text or status.text_message}"))
        for status in server_msg.market_data_subscription_statuses:
            self._deliver(('market_data_status', status.contract_id), status)
        if server_msg.HasField('logged_off'):
            self._deliver(('logged_off',), server_msg.logged_off)
        for listener in self._listeners:
            try:
                listener(server_msg)
            except Exception as e:
                print(f"Message listener failed: {e!r}")

    def _deliver(self, key, reply):
        with self._lock:
            waiter = self._pending.get(key)
            if waiter is not None and not waiter.event.is_set():
                waiter.reply = reply
                waiter.event.set()

    def _fail(self, key, error):
        with self._lock:
            waiter = self._pending.get(key)
            if waiter is not None and not waiter.event.is_set():
                waiter.error = error
                waiter.event.set()


class _Waiter:
    def __init__(self):
        self.event = threading.Event()
        self.reply = None
        self.error = None


def wait_for(event, router, description, timeout=None):
    """Waits for event in short steps, so that Ctrl+C stays responsive.

    Raises ConnectionError if the router stops (connection lost) and TimeoutError after timeout seconds.
    """
    deadline = None if timeout is None else time.monotonic() + timeout
    while not event.wait(0.5):
        if router.stopped.is_set() and not event.is_set():
            raise ConnectionError(f"Connection lost while waiting for {description}"
                                  f"{': ' + str(router.error) if router.error else ''}")
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError(f"No {description} in {timeout} seconds")


def request_ids(start=1):
    """Iterator of request IDs; IDs must be unique per session."""
    return itertools.count(start)


# ---------------------------------------------------------------------------------------------------------------------
# Common requests

def resolve_symbol(router, symbol, request_id):
    """Returns the ContractMetadata of symbol."""
    client_msg = ClientMsg()
    information_request = client_msg.information_requests.add()
    information_request.id = request_id
    information_request.symbol_resolution_request.symbol = symbol
    report = router.request(('information_report', request_id), client_msg, f"resolution of {symbol}")
    if not report.HasField('symbol_resolution_report'):
        # InformationReport has only text_message (no 'details' like other status messages)
        raise LookupError(f"Can't resolve {symbol}: {report.text_message or f'status code {report.status_code}'}")
    return report.symbol_resolution_report.contract_metadata


def subscribe_to_orders(router, subscription_id):
    """Subscribes to order updates and waits until the snapshot of current orders has been received."""
    client_msg = ClientMsg()
    trade_subscription = client_msg.trade_subscriptions.add()
    trade_subscription.id = subscription_id
    trade_subscription.subscribe = True
    trade_subscription.subscription_scopes.append(1)  # 1 means order statuses
    router.request(('trade_snapshot_completion', subscription_id), client_msg, "trade subscription snapshot")


def subscribe_market_data(router, contract_id, level, request_id):
    """Subscribes to (or, with LEVEL_NONE, unsubscribes from) market data and returns the subscription status."""
    client_msg = ClientMsg()
    subscription = client_msg.market_data_subscriptions.add()
    subscription.contract_id = contract_id
    subscription.request_id = request_id
    subscription.level = level
    status = router.request(('market_data_status', contract_id), client_msg, "market data subscription status")
    if status.status_code != MarketDataSubscriptionStatus.STATUS_CODE_SUCCESS:
        raise RuntimeError(f"Market data subscription failed: {status.status_code} "
                           f"{status.details.text or status.text_message}")
    return status


def best_bid_ask(router, contract_id, ids, timeout=15):
    """Returns (scaled best bid, scaled best ask) from a short market data subscription; None where not available."""
    snapshot = threading.Event()
    prices = {}
    result = {}

    def on_message(server_msg):
        if snapshot.is_set():
            return
        for data in server_msg.real_time_market_data:
            if data.contract_id != contract_id:
                continue
            for quote in data.quotes:
                if quote.type in (Quote.TYPE_BESTBID, Quote.TYPE_BESTASK):
                    if quote.HasField('volume') and quote.volume.significand == 0:
                        prices.pop(quote.type, None)  # zero volume means the best bid/ask was cleared
                    else:
                        prices[quote.type] = quote.scaled_price
            if data.is_snapshot or len(prices) == 2:
                result.update(prices)
                snapshot.set()

    router.add_listener(on_message)
    try:
        subscribe_market_data(router, contract_id, MarketDataSubscription.LEVEL_TRADES_BBA, next(ids))
        try:
            wait_for(snapshot, router, "market data snapshot", timeout)
        finally:
            subscribe_market_data(router, contract_id, MarketDataSubscription.LEVEL_NONE, next(ids))
    finally:
        router.remove_listener(on_message)
    return result.get(Quote.TYPE_BESTBID), result.get(Quote.TYPE_BESTASK)


def logoff(router, timeout=10):
    """Logs off; returns the LoggedOff message."""
    client_msg = ClientMsg()
    client_msg.logoff.text_message = 'sample finished'
    return router.request(('logged_off',), client_msg, "logoff confirmation", timeout)


def close(client, router):
    """Logs off (if still connected), stops the router and disconnects."""
    try:
        if router is not None and not router.stopped.is_set():
            try:
                logoff(router)
            except (TimeoutError, ConnectionError) as e:
                print(e)
    finally:
        if router is not None:
            router.stop()
        ws = getattr(client, 'websocket_client', None)
        if ws is not None and getattr(ws, 'socket', True) is None:
            return  # the server already closed the connection (WebSocket.close() would fail on the closed socket)
        try:
            client.disconnect()
        except Exception:
            # The close message couldn't be sent (e.g. the server closed the connection in the meantime);
            # still close our end of it, and don't hide the error that brought us here.
            sock = getattr(ws, 'socket', None)
            if sock is not None and hasattr(sock, 'close'):
                try:
                    sock.close()
                except OSError:
                    pass


# ---------------------------------------------------------------------------------------------------------------------
# Orders

def new_order_message(request_id, account_id, contract_id, cl_order_id, side, qty, order_type,
                      duration=Order.DURATION_DAY, scaled_limit_price=None, algo_strategy=None, extra_attributes=()):
    """Builds a ClientMsg with a new order request.

    extra_attributes is a sequence of (name, value); algo parameters are passed this way (see algo_orders_new.py).
    """
    client_msg = ClientMsg()
    order_request = client_msg.order_requests.add()
    order_request.request_id = request_id
    order = order_request.new_order.order
    order.account_id = account_id
    order.when_utc_timestamp.GetCurrentTime()
    order.contract_id = contract_id
    order.cl_order_id = cl_order_id
    order.order_type = order_type
    order.duration = duration
    order.side = side
    order.qty.significand = qty
    order.qty.exponent = 0
    if scaled_limit_price is not None:
        order.scaled_limit_price = scaled_limit_price
    if algo_strategy:
        order.algo_strategy = algo_strategy
    for name, value in extra_attributes:
        attribute = order.extra_attributes.add()
        attribute.name = name
        attribute.value = str(value)
    return client_msg


def cancel_order_message(request_id, account_id, order_id, orig_cl_order_id, cl_order_id):
    client_msg = ClientMsg()
    order_request = client_msg.order_requests.add()
    order_request.request_id = request_id
    cancel = order_request.cancel_order
    cancel.order_id = order_id
    cancel.account_id = account_id
    cancel.orig_cl_order_id = orig_cl_order_id
    cancel.cl_order_id = cl_order_id
    cancel.when_utc_timestamp.GetCurrentTime()
    return client_msg


def decimal_value(decimal):
    """Value of a cqg.Decimal (quantities)."""
    return decimal.significand * 10 ** decimal.exponent


def new_cl_order_id(prefix='S'):
    """cl_order_id must be unique per trader per day."""
    return f"{prefix}{time.time_ns() // 1_000_000}"


class OrderMonitor:
    """Tracks the status of one order chain. process() is called on the router thread (add it as a listener)."""

    def __init__(self, cl_order_id, print_tca=False, chain_order_id=None):
        """Tracks the order placed with cl_order_id, or the existing order chain_order_id (cl_order_id None)."""
        self._lock = threading.Lock()
        self._request_ids = set()
        self._cancel_request_ids = set()
        self._print_tca = print_tca
        self._last_tca = None
        self.original_cl_order_id = cl_order_id
        self.chain_order_id = chain_order_id
        self.order_id = None
        self.cl_order_id = cl_order_id  # current one; changes when the order is modified or cancelled
        self.status = None
        self.fill_qty = 0
        self.avg_fill_price = None  # average fill price (correct price, not scaled)
        self.statuses = []  # every status seen, oldest first
        self.rejects = []  # OrderRequestReject messages for our requests
        self.acknowledged = threading.Event()  # set on the first status update (or when final)
        self.final = threading.Event()  # set when filled, cancelled, rejected or expired
        self.cancel_rejected = threading.Event()  # set when a cancel request is rejected
        self.cancel_finished = threading.Event()  # set when final or when a cancel request is rejected

    def add_request(self, request_id, is_cancel=False):
        with self._lock:
            self._request_ids.add(request_id)
            if is_cancel:
                self._cancel_request_ids.add(request_id)

    def cancel_target(self):
        """Returns (order_id, cl_order_id) to use in a cancel request."""
        with self._lock:
            return self.order_id, self.cl_order_id

    def describe(self):
        status = status_name(self.status) if self.status is not None else 'no status'
        return f"order {self.chain_order_id or self.original_cl_order_id} ({status}, filled {self.fill_qty})"

    def _set_final(self):
        self.acknowledged.set()
        self.final.set()
        self.cancel_finished.set()

    def _set_cancel_rejected(self):
        self.cancel_rejected.set()
        self.cancel_finished.set()

    def process(self, server_msg):
        with self._lock:
            for reject in server_msg.order_request_rejects:
                if reject.request_id in self._request_ids:
                    self.rejects.append(reject)
                    print(f"Order request {reject.request_id} rejected ({reject.reject_code}): "
                          f"{reject.details.text or reject.text_message}")
                    if reject.request_id in self._cancel_request_ids:
                        self._set_cancel_rejected()
                    elif self.order_id is None:
                        self._set_final()

            for order_status in server_msg.order_statuses:
                if self.chain_order_id is None:
                    if order_status.order.cl_order_id != self.cl_order_id:
                        continue
                    self.chain_order_id = order_status.chain_order_id
                elif order_status.chain_order_id != self.chain_order_id:
                    continue

                self.order_id = order_status.order_id
                if order_status.HasField('order'):  # sent only when order attributes changed
                    self.cl_order_id = order_status.order.cl_order_id
                self.status = order_status.status
                self.fill_qty = decimal_value(order_status.fill_qty)
                if self.fill_qty:
                    self.avg_fill_price = order_status.avg_fill_price_correct
                self.statuses.append(order_status)
                print(f"Order {self.chain_order_id}: {status_name(self.status)}, filled {self.fill_qty}"
                      + (f" at {self.avg_fill_price:g}" if self.fill_qty else ""))
                for transaction in order_status.transaction_statuses:
                    if transaction.text_message:
                        print(f"  {transaction_status_name(transaction.status)}: {transaction.text_message}")
                    if transaction.status == TransactionStatus.REJECT_CANCEL:
                        self._set_cancel_rejected()
                if self._print_tca:
                    for attribute in order_status.exchange_extra_attributes:
                        # TCA = Transaction Cost Analysis: JSON with algo execution analytics; may appear only
                        # after the algo has worked for a while.
                        if attribute.name == 'TCAValues' and attribute.value != self._last_tca:
                            self._last_tca = attribute.value
                            print(f"  TCA: {attribute.value}")
                self.acknowledged.set()
                if self.status in FINAL_ORDER_STATUSES:
                    self._set_final()


def place_order(router, monitor, client_msg, ids, account_id, cancel_after=None):
    """Sends a new order and waits until it is final.

    Ctrl+C, or cancel_after seconds after the order is acknowledged, cancels it.
    """
    request_id = client_msg.order_requests[0].request_id
    monitor.add_request(request_id)
    print("Order sent, press Ctrl+C to cancel it.")
    router.send(client_msg)
    try:
        if cancel_after is None:
            wait_for(monitor.final, router, "order completion")
            return monitor
        wait_for(monitor.acknowledged, router, "order acknowledgement", REPLY_TIMEOUT_SECONDS)
        try:
            wait_for(monitor.final, router, "order completion", cancel_after)
            return monitor
        except TimeoutError:
            print(f"Cancelling the order after {cancel_after} seconds...")
    except KeyboardInterrupt:
        if monitor.final.is_set():
            return monitor
        print("Cancelling the order...")
    except (TimeoutError, ConnectionError) as e:
        raise type(e)(f"{e}; {monitor.describe()} may still be working") from None
    try:
        cancel(router, monitor, next(ids), account_id)
    except KeyboardInterrupt:
        print(f"Interrupted while cancelling: {monitor.describe()} may still be working.")
        raise
    return monitor


def cancel(router, monitor, request_id, account_id):
    """Cancels the monitored order and waits until it is final.

    Raises RuntimeError if the cancel is rejected, TimeoutError/ConnectionError if its outcome is unknown; in all
    these cases the order may still be working.
    """
    try:
        # An order still in transit can be cancelled only after the server has acknowledged it.
        wait_for(monitor.acknowledged, router, "order acknowledgement", REPLY_TIMEOUT_SECONDS)
        if monitor.final.is_set():
            return
        order_id, cl_order_id = monitor.cancel_target()
        monitor.cancel_rejected.clear()
        monitor.cancel_finished.clear()
        if monitor.final.is_set():
            monitor.cancel_finished.set()
        monitor.add_request(request_id, is_cancel=True)
        router.send(cancel_order_message(request_id, account_id, order_id, cl_order_id,
                                         f"{monitor.original_cl_order_id}C{request_id}"))
        wait_for(monitor.cancel_finished, router, "order cancellation", REPLY_TIMEOUT_SECONDS)
    except (TimeoutError, ConnectionError) as e:
        raise type(e)(f"{e}; {monitor.describe()} may still be working") from None
    if not monitor.final.is_set():
        raise RuntimeError(f"Cancel was rejected; {monitor.describe()} is still working")


# ---------------------------------------------------------------------------------------------------------------------
# Internals

def _set_timeout(client, timeout):
    ws = getattr(client, 'websocket_client', None)
    if ws is not None and getattr(ws, 'socket', True) is not None:
        ws.settimeout(timeout)


def _close_socket(client):
    sock = getattr(getattr(client, 'websocket_client', None), 'socket', None)
    if sock is not None and hasattr(sock, 'close'):
        try:
            sock.close()
        except OSError:
            pass


class _SocketModule:
    """Stands in for the socket module in WebAPI.websocket: connections get a timeout and, if proxy is set, go
    through that HTTP proxy. The timeout stays on the socket for the TLS handshake and WebSocket upgrade."""

    def __init__(self, proxy, timeout):
        self.proxy = proxy
        self.timeout = timeout

    def __getattr__(self, name):
        return getattr(socket, name)

    def create_connection(self, address, *args, **kwargs):
        if self.proxy:
            return _connect_via_proxy(self.proxy, address, self.timeout)
        return socket.create_connection(address, timeout=self.timeout)


def _connect_via_proxy(proxy, address, timeout):
    """Opens a TCP connection to address (host, port) through an HTTP proxy using CONNECT."""
    proxy_url = urlparse(proxy if '://' in proxy else 'http://' + proxy)
    host, port = address
    sock = socket.create_connection((proxy_url.hostname, proxy_url.port or 8080), timeout=timeout)
    try:
        request = f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n"
        if proxy_url.username:
            credentials = f"{unquote(proxy_url.username)}:{unquote(proxy_url.password or '')}"
            request += f"Proxy-Authorization: Basic {b64encode(credentials.encode()).decode()}\r\n"
        sock.sendall((request + "\r\n").encode())
        response = b''
        while b'\r\n\r\n' not in response:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("Proxy closed the connection during CONNECT")
            response += chunk
        status_line = response.split(b'\r\n', 1)[0].decode('latin-1')
        if len(status_line.split()) < 2 or status_line.split()[1] != '200':
            raise ConnectionError(f"Proxy refused CONNECT to {host}:{port}: {status_line}")
    except BaseException:
        sock.close()  # also on a timeout, which the caller reports
        raise
    return sock
