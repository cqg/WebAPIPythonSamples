# Executes a managed order with a linked executing order, as an order manager does.
#
# Orders placed on a managed account are not sent to an exchange: they get the MANAGED status and wait for an order
# manager, who executes them with ordinary orders (outrights, algos, spreaders) on an execution account. The legs of
# an executing order are linked to managed orders with Order.managed_order_link; fills of a linked leg are copied to
# its managed order, and the server reports the link on both orders. Managed orders are part of WebAPI protocol 2.303.
#
# The sample
#   1. checks that --managed-account-id is a managed account, then places a LMT order on it (or takes the existing
#      managed order --managed-order-id) and checks that it is MANAGED;
#   2. places an executing order for the remaining quantity on --account-id, linked to the managed order:
#        --execution twap:  MKT CQG TWAP order over --twap-minutes;
#        --execution limit: LMT order at the best ask (buy) or best bid (sell), a better price than the managed
#                           order's limit;
#   3. follows the executing order until it is final, then waits until its fills are copied to the managed order
#      and reports both orders and their links.
# A managed order placed by the sample is cancelled at the end if it isn't filled (--keep-managed-order keeps it).
#
# --list prints the MANAGED orders of the managed account and exits. Connection settings can be set below, passed
# on the command line or set in CQG_WEBAPI_* environment variables; run with --help for details.

import argparse
import os
import threading
import time

import webapi_session as ws
from WebAPI.order_2_pb2 import Order
from WebAPI.webapi_2_pb2 import ClientMsg

host_name = ''  # empty means CQG_WEBAPI_HOST or wss://demoapi.cqg.com:443
user_name = ''
password = ''
account_id = 0  # execution account; change the value according to your account_id
managed_account_id = 0  # managed account
symbol_name = 'ZUC'

SIDES = {'buy': ws.SIDE_BUY, 'sell': ws.SIDE_SELL}
TWAP_STRATEGY = 'CQG TWAP'
OUTRIGHT_NODE_PATH = '/1'  # an outright order is linked as a strategy with one leg


def parse_command_line(argv=None):
    parser = argparse.ArgumentParser(description="Executes a managed order with a linked executing order.")
    ws.add_connection_arguments(parser, host_name, user_name, password, account_id, symbol_name)
    parser.add_argument('-m', '--managed-account-id', type=int,
                        default=managed_account_id or int(os.environ.get('CQG_WEBAPI_MANAGED_ACCOUNT_ID') or 0),
                        help="managed account (default: CQG_WEBAPI_MANAGED_ACCOUNT_ID)")
    parser.add_argument('--managed-order-id', metavar='CHAIN_ORDER_ID',
                        help="execute this existing MANAGED order instead of placing one (see --list)")
    parser.add_argument('--list', action='store_true', help="print the MANAGED orders of the managed account and exit")
    parser.add_argument('--execution', choices=('twap', 'limit'), default='twap',
                        help="executing order: MKT CQG TWAP (default), or LMT at the best price, better than the "
                             "managed order's limit")
    parser.add_argument('--side', choices=SIDES, default='buy', help="side of a managed order placed by the sample")
    parser.add_argument('--qty', type=int, default=2, help="quantity of a managed order placed by the sample")
    parser.add_argument('--managed-limit-offset-ticks', type=int, default=4,
                        help="limit of a managed order placed by the sample, in ticks through the market (above the "
                             "best ask for a buy): the worst price the managed order accepts (default: 4)")
    parser.add_argument('--twap-minutes', type=float, default=1, help="CQG TWAP duration in minutes (default: 1)")
    parser.add_argument('--cancel-after', type=float, metavar='SECONDS',
                        help="cancel the executing order this many seconds after it is acknowledged")
    parser.add_argument('--keep-managed-order', action='store_true',
                        help="don't cancel an unfilled managed order placed by the sample")
    args = parser.parse_args(argv)
    ws.check_connection_arguments(parser, args, need_account=not args.list)
    if not args.managed_account_id:
        parser.error("--managed-account-id (or CQG_WEBAPI_MANAGED_ACCOUNT_ID) is required")
    return args


class ManagedOrderBook:
    """Keeps the latest status and order attributes of every order of an account (router listener)."""

    def __init__(self, account):
        self._account = account
        self._lock = threading.Lock()
        self._statuses = {}  # chain_order_id -> latest OrderStatus
        self._orders = {}  # chain_order_id -> latest Order ('order' is sent only when the order attributes change)

    def process(self, server_msg):
        with self._lock:
            for order_status in server_msg.order_statuses:
                chain = order_status.chain_order_id
                if order_status.HasField('order') and order_status.order.account_id == self._account:
                    self._orders[chain] = order_status.order
                if chain in self._orders:
                    self._statuses[chain] = order_status

    def managed(self):
        """[(OrderStatus, Order)] of the account's MANAGED orders."""
        with self._lock:
            return [(s, self._orders[chain]) for chain, s in self._statuses.items() if s.status == ws.OrderStatus.MANAGED]


class Result:
    """What the sample did (returned by main)."""

    def __init__(self, managed, managed_limit_price=None):
        self.managed = managed  # OrderMonitor of the managed order
        self.executing = None  # OrderMonitor of the executing order
        self.managed_limit_price = managed_limit_price  # correct (not scaled) price, None for a MKT managed order
        self.managed_fills_before = managed.fill_qty  # filled quantity of the managed order before execution

    @property
    def copied_fill_qty(self):
        """Quantity the executing order filled on the managed order."""
        return self.managed.fill_qty - self.managed_fills_before


def correct_price(scaled_price, contract):
    return scaled_price * contract.correct_price_scale


def better_or_equal(price, limit, side):
    return price <= limit if side == ws.SIDE_BUY else price >= limit


def remaining_qty_without_exec_orders(order_status):
    """Quantity of a managed order not filled and not being worked by executing orders; None if not sent."""
    if not order_status.HasField('remaining_qty_without_exec_orders'):
        return None
    return ws.decimal_value(order_status.remaining_qty_without_exec_orders)


def describe_links(order):
    """The links of an order_2.Order, as text."""
    link = order.managed_order_link
    parts = [f"managed order {leg.managed_chain_order_id} (account {leg.account_id}, leg {leg.node_path})"
             for leg in link.managed_order_legs]
    parts += [f"executing order {e.executing_chain_order_id} (account {e.account_id}, leg {e.node_path})"
              for e in link.executing_orders]
    return ", ".join(parts) or "none"


def latest_order(monitor):
    """The latest order_2.Order (order attributes) reported for the monitored order, or None."""
    for order_status in reversed(monitor.statuses):
        if order_status.HasField('order'):
            return order_status.order
    return None


def wait_until(condition, router, changed, description, timeout):
    """Waits until condition() is true; changed is set on every message received.

    The condition is also checked every POLL_SECONDS: changed may be set by the router before the order monitors
    have processed the message.
    """
    deadline = time.monotonic() + timeout
    while True:
        changed.clear()  # cleared before checking, so a message arriving after the check is not missed
        if condition():
            return
        if router.stopped.is_set():
            raise ConnectionError(f"Connection lost while waiting for {description}"
                                  f"{': ' + str(router.error) if router.error else ''}")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"No {description} in {timeout} seconds")
        changed.wait(min(remaining, ws.POLL_SECONDS))


def check_managed_account(router, account, request_id):
    """Raises unless account is a managed account of this user (seen with protocol 2.303)."""
    client_msg = ClientMsg()
    request = client_msg.information_requests.add()
    request.id = request_id
    request.accounts_request.SetInParent()
    report = router.request(('information_report', request_id), client_msg, "accounts report")
    accounts = {a.account_id: a for b in report.accounts_report.brokerages for s in b.sales_series for a in s.accounts}
    if account not in accounts:
        raise LookupError(f"Account {account} is not one of this user's accounts")
    if not accounts[account].is_managed_account:
        raise ValueError(f"Account {account} ({accounts[account].brokerage_account_number}) is not a managed account")


def list_managed_orders(book, contract, managed_account):
    orders = book.managed()
    print(f"{len(orders)} MANAGED order(s) on account {managed_account}:")
    for order_status, order in orders:
        same_contract = order.contract_id == contract.contract_id
        name = contract.title if same_contract else f"contract {order.contract_id}"
        price = ""
        if order.HasField('scaled_limit_price'):
            price = (f" LMT {correct_price(order.scaled_limit_price, contract):g}" if same_contract
                     else f" LMT (scaled) {order.scaled_limit_price}")
        remaining = remaining_qty_without_exec_orders(order_status)
        print(f"  {order_status.chain_order_id}: {ws.side_name(order.side)} {ws.decimal_value(order.qty)} {name}{price}, "
              f"filled {ws.decimal_value(order_status.fill_qty)}"
              + ("" if remaining is None else f", not being executed {remaining}")
              + f"; links: {describe_links(order)}")


def place_managed_order(router, contract, args, ids):
    """Sends the managed LMT order, priced through the market; returns (OrderMonitor, scaled limit price)."""
    side = SIDES[args.side]
    bid, ask = ws.best_bid_ask(router, contract.contract_id, ids)
    reference = ask if side == ws.SIDE_BUY else bid
    if reference is None:
        raise RuntimeError(f"No best {'ask' if side == ws.SIDE_BUY else 'bid'} for {contract.title}; "
                           "try when the market is open")
    offset = args.managed_limit_offset_ticks * round(contract.tick_size / contract.correct_price_scale)
    limit = reference + offset if side == ws.SIDE_BUY else reference - offset
    cl_order_id = ws.new_cl_order_id('MO')
    monitor = ws.OrderMonitor(cl_order_id)
    router.add_listener(monitor.process)
    message = ws.new_order_message(next(ids), args.managed_account_id, contract.contract_id, cl_order_id, side,
                                   args.qty, Order.ORDER_TYPE_LMT, scaled_limit_price=limit)
    monitor.add_request(message.order_requests[0].request_id)
    print(f"Placing managed order: {args.side} {args.qty} {contract.title} LMT "
          f"{correct_price(limit, contract):g} on account {args.managed_account_id}")
    router.send(message)
    return monitor, limit


def place_executing_order(router, contract, args, ids, managed, side, qty, limit):
    """Places the executing order linked to the managed order and follows it until it is final; returns its monitor."""
    cl_order_id = ws.new_cl_order_id('EX')
    executing = ws.OrderMonitor(cl_order_id, print_tca=args.execution == 'twap')
    router.add_listener(executing.process)
    if args.execution == 'twap':
        message = ws.new_order_message(next(ids), args.account_id, contract.contract_id, cl_order_id, side, qty,
                                       Order.ORDER_TYPE_MKT, algo_strategy=TWAP_STRATEGY,
                                       extra_attributes=[('ALGO_CQG_max_duration_in_minutes', args.twap_minutes)])
        description = f"MKT {TWAP_STRATEGY} over {args.twap_minutes:g} min"
        if limit is not None:
            print(f"Note: a MKT executing order is not bounded by the managed order's limit "
                  f"({correct_price(limit, contract):g}); the server copies its fills at any price.")
    else:
        bid, ask = ws.best_bid_ask(router, contract.contract_id, ids)
        price = ask if side == ws.SIDE_BUY else bid
        if price is None:
            raise RuntimeError(f"No best {'ask' if side == ws.SIDE_BUY else 'bid'} for {contract.title}; "
                               "try when the market is open")
        if limit is not None and not better_or_equal(price, limit, side):
            raise RuntimeError(f"The market ({correct_price(price, contract):g}) is beyond the managed order's limit "
                               f"({correct_price(limit, contract):g})")
        message = ws.new_order_message(next(ids), args.account_id, contract.contract_id, cl_order_id, side, qty,
                                       Order.ORDER_TYPE_LMT, scaled_limit_price=price)
        description = f"LMT {correct_price(price, contract):g}"
    # The link: the only leg ("/1") of this outright order executes the managed order.
    message.order_requests[0].new_order.order.managed_order_link.managed_order_legs.add(
        node_path=OUTRIGHT_NODE_PATH, account_id=args.managed_account_id, managed_chain_order_id=managed.chain_order_id)
    print(f"Placing executing order: {ws.side_name(side)} {qty} {description} on account {args.account_id}, linked to "
          f"managed order {managed.chain_order_id}")
    return ws.place_order(router, executing, message, ids, args.account_id, args.cancel_after)


def report(result, side):
    managed, executing = result.managed, result.executing
    if executing is not None:
        print(f"Executing {executing.describe()}"
              + (f", average price {executing.avg_fill_price:g}" if executing.fill_qty else ""))
        order = latest_order(executing)
        if order is not None:
            print(f"  linked to: {describe_links(order)}")
    print(f"Managed {managed.describe()}, {result.copied_fill_qty} filled by the executing order"
          + (f", average price {managed.avg_fill_price:g}" if managed.fill_qty else ""))
    order = latest_order(managed)
    if order is not None:
        print(f"  linked to: {describe_links(order)}")
    if managed.fill_qty and result.managed_limit_price is not None:
        within = better_or_equal(managed.avg_fill_price, result.managed_limit_price, side)
        print(f"  limit {result.managed_limit_price:g}: the average fill price is "
              f"{'within' if within else 'BEYOND'} the limit")


def main(argv=None):
    """Runs the sample; returns a Result (None with --list)."""
    args = parse_command_line(argv)
    client = ws.connect(args.host, args.verbose)
    router = None
    ids = ws.request_ids()
    placed = None  # OrderMonitor of a managed order placed by the sample
    try:
        ws.logon(client, args.user, args.password)
        router = ws.MessageRouter(client)
        book = ManagedOrderBook(args.managed_account_id)
        router.add_listener(book.process)
        changed = threading.Event()
        router.add_listener(lambda server_msg: changed.set())
        existing = None
        if args.managed_order_id:
            # Registered before subscribing, so the subscription snapshot (the current orders) is seen.
            existing = ws.OrderMonitor(None, chain_order_id=args.managed_order_id)
            router.add_listener(existing.process)
        router.start()
        contract = ws.resolve_symbol(router, args.symbol, next(ids))
        # Orders on the managed account are priced through the market: make sure they can't reach an exchange.
        check_managed_account(router, args.managed_account_id, next(ids))
        ws.subscribe_to_orders(router, next(ids))

        if args.list:
            list_managed_orders(book, contract, args.managed_account_id)
            return None

        if existing is not None:
            managed = existing
            order = latest_order(managed)
            if order is None:
                raise LookupError(f"Order {args.managed_order_id} not found; use --list to see the MANAGED orders")
            if order.account_id != args.managed_account_id:
                raise ValueError(f"Order {args.managed_order_id} is on account {order.account_id}, not on the managed "
                                 f"account {args.managed_account_id}")
            if order.contract_id != contract.contract_id:
                raise ValueError(f"Order {args.managed_order_id} is for contract {order.contract_id}, not "
                                 f"{contract.title}: use the --symbol of its contract")
            side = order.side
            limit = order.scaled_limit_price if order.HasField('scaled_limit_price') else None
            remaining = remaining_qty_without_exec_orders(managed.statuses[-1])
            qty = remaining if remaining is not None else ws.decimal_value(order.qty) - managed.fill_qty
        else:
            placed, limit = place_managed_order(router, contract, args, ids)
            managed = placed
            wait_until(lambda: managed.final.is_set() or managed.status not in (None, ws.OrderStatus.IN_TRANSIT),
                       router, changed, "managed order acknowledgement", ws.REPLY_TIMEOUT_SECONDS)
            side, qty = SIDES[args.side], args.qty
        result = Result(managed, None if limit is None else correct_price(limit, contract))

        if managed.status != ws.OrderStatus.MANAGED:
            raise RuntimeError(f"The managed order is not MANAGED: {managed.describe()}")
        print(f"Managed order {managed.chain_order_id} is MANAGED; quantity to execute: {qty}")
        if qty <= 0:
            return result

        result.executing = place_executing_order(router, contract, args, ids, managed, side, qty, limit)
        if result.executing.fill_qty:
            # The server copies the fills to the managed order; wait until it reports them.
            wait_until(lambda: result.copied_fill_qty >= result.executing.fill_qty, router, changed,
                       "fills on the managed order", ws.REPLY_TIMEOUT_SECONDS)
        report(result, side)
        return result
    finally:
        try:
            if placed is not None and not placed.final.is_set():
                if args.keep_managed_order or router is None or router.stopped.is_set():
                    print(f"The managed order {placed.describe()} stays open.")
                else:
                    print("Cancelling the managed order...")
                    try:
                        ws.cancel(router, placed, next(ids), args.managed_account_id)
                    except (TimeoutError, ConnectionError, RuntimeError) as e:
                        print(f"Can't cancel the managed order: {e}")
        finally:
            ws.close(client, router)


if __name__ == "__main__":
    main()
