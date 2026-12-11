# Places a multileg algo order (CQG ROLL by default) and reports whether it was accepted.
#
# A multileg algo is sent as one compound order of independent leg orders, tied together by the ALGO_CQG_group_id,
# ALGO_CQG_leg_index and ALGO_CQG_number_of_legs extra attributes; the algo server builds one algo order from them.
# Each leg keeps its own order status:
#   - CQG acknowledges each leg, but the algo server reports a leg WORKING only once it has built the algo, so the
#     order counts as accepted only when every leg is WORKING (or filled) and none is rejected;
#   - a leg in another open status (SUSPENDED: waiting submission to execution system; ACTIVEAT: waiting for the
#     execution system to start accepting orders; DISCONNECTED) is reported by that status, not as accepted: the
#     algo server can still reject it;
#   - if one leg is rejected, the server rejects the others too, and anything still working is cancelled here (also
#     when the rejection arrives while --cancel-after is waiting);
#   - cancelling one leg cancels the whole algo.
#
# By default the sample exits once every leg is acknowledged and leaves the order open. Use --cancel-after to cancel
# it, or press Ctrl+C while the sample is waiting. Connection settings can be set below, passed on the command line or
# set in CQG_WEBAPI_* environment variables; run with --help for details.

import argparse
import threading
import time
import uuid

import webapi_session as ws
from WebAPI.order_2_pb2 import CompoundOrder, Order
from WebAPI.webapi_2_pb2 import ClientMsg

host_name = ''  # empty means CQG_WEBAPI_HOST or wss://demoapi.cqg.com:443
user_name = ''
password = ''
account_id = 0  # change the value according to your account_id

# Contracts of the two legs: buy symbol1, sell symbol2. Update them when the front contract expires.
symbol1 = 'EPZ26'
symbol2 = 'EPH27'

qty = 1
algo_strategy = 'CQG ROLL'

OrderStatus = ws.OrderStatus
LIVE_STATUSES = (OrderStatus.WORKING, OrderStatus.IN_CANCEL, OrderStatus.IN_MODIFY)
# Open statuses other than WORKING, described as in WebAPI's shared_1.proto.
NOT_WORKING_STATUSES = {
    OrderStatus.SUSPENDED: "waiting submission to execution system",
    OrderStatus.ACTIVEAT: "will be placed at a specified time (waiting execution system to start accepting orders)",
    OrderStatus.DISCONNECTED: "may be canceled because a disconnect occurred",
}


class LegDef:
    def __init__(self, symbol, side, order_type=Order.ORDER_TYPE_MKT, extras=None):
        self.symbol = symbol
        self.side = side
        self.order_type = order_type
        self.extras = extras if extras is not None else {}


def default_legs(first_symbol, second_symbol):
    return [LegDef(first_symbol, ws.SIDE_BUY, extras={'ALGO_CQG_cost_model': '1'}),
            LegDef(second_symbol, ws.SIDE_SELL)]


def compound_order_message(request_id, account, cl_order_id, legs, contract_ids, quantity, strategy):
    """Builds the compound order; returns (ClientMsg, cl_order_id of each leg)."""
    group_id = str(uuid.uuid4())
    client_msg = ClientMsg()
    order_request = client_msg.order_requests.add()
    order_request.request_id = request_id
    compound = order_request.new_compound_order.compound_order
    compound.type = CompoundOrder.TYPE_INDEPENDENT
    compound.cl_compound_id = cl_order_id + 'C'
    leg_cl_order_ids = []
    for index, (leg, contract_id) in enumerate(zip(legs, contract_ids)):
        leg_cl_order_id = f'{cl_order_id}-{index}'
        extras = [('ALGO_CQG_group_id', group_id), ('ALGO_CQG_leg_index', index),
                  ('ALGO_CQG_number_of_legs', len(legs))] + list(leg.extras.items())
        leg_msg = ws.new_order_message(request_id, account, contract_id, leg_cl_order_id, leg.side, quantity,
                                       leg.order_type, algo_strategy=strategy, extra_attributes=extras)
        compound.compound_order_entries.add().order.CopyFrom(leg_msg.order_requests[0].new_order.order)
        leg_cl_order_ids.append(leg_cl_order_id)
    return client_msg, leg_cl_order_ids


def leg_state(monitor):
    """Returns 'pending', 'not_working', 'live', 'final' (filled or cancelled) or 'rejected' (rejected or expired).

    'live' (WORKING or partly filled) is the first proof that the algo server accepted the algo. 'not_working' is
    any other open status (SUSPENDED, ACTIVEAT, DISCONNECTED, ...): the algo server hasn't accepted the leg yet.
    """
    if monitor.status is None:
        return 'rejected' if monitor.rejects else 'pending'
    if monitor.status in (OrderStatus.REJECTED, OrderStatus.EXPIRED):
        return 'rejected'
    if monitor.status in (OrderStatus.FILLED, OrderStatus.CANCELLED):
        return 'final'
    if monitor.status == OrderStatus.IN_TRANSIT:
        return 'pending'
    if monitor.status in LIVE_STATUSES or monitor.fill_qty:
        return 'live'
    return 'not_working'


def order_outcome(monitors):
    """Returns None while any leg is unacknowledged, otherwise 'rejected', 'finished', 'not_working' or 'accepted'."""
    states = [leg_state(m) for m in monitors]
    if 'rejected' in states:
        return 'rejected'  # reported as soon as any leg is rejected
    if 'pending' in states:
        return None
    if all(s == 'final' for s in states):
        return 'finished'
    return 'not_working' if 'not_working' in states else 'accepted'


def settled_outcome(monitors):
    """Returns 'rejected' as soon as any leg is rejected, 'finished' once every leg is filled or cancelled, else None."""
    outcome = order_outcome(monitors)
    return outcome if outcome in ('rejected', 'finished') else None


def wait_until(condition, router, changed, description, timeout):
    """Waits until condition() returns a true value and returns it; changed is set on every leg status update."""
    deadline = time.monotonic() + timeout
    while True:
        changed.clear()  # cleared before checking, so an update arriving after the check is not missed
        result = condition()
        if result:
            return result
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"No {description} in {timeout} seconds")
        try:
            ws.wait_for(changed, router, description, remaining)
        except TimeoutError:
            raise TimeoutError(f"No {description} in {timeout} seconds") from None


def cancel_live_legs(router, monitors, ids, account):
    """Cancels every leg that is not final and waits until all of them are."""
    for monitor in monitors:
        if monitor.final.is_set():
            continue
        try:
            ws.cancel(router, monitor, next(ids), account)
        except RuntimeError:
            # Cancelling one leg cancels the whole algo, so the cancel of another leg can be rejected while that leg
            # is already being cancelled: wait for its final status before giving up.
            try:
                ws.wait_for(monitor.final, router, "leg cancellation", ws.REPLY_TIMEOUT_SECONDS)
            except TimeoutError:
                raise RuntimeError(f"Cancel was rejected; {monitor.describe()} is still working") from None


def cancel_after_interrupt(router, monitors, ids, account, legs):
    """Cancels the order after Ctrl+C; if that is interrupted again or fails, says which legs may still be working."""
    try:
        cancel_live_legs(router, monitors, ids, account)
    except KeyboardInterrupt:
        print("Interrupted while cancelling; legs may still be working:\n" + describe_legs(legs, monitors))
        raise
    except (TimeoutError, ConnectionError) as e:
        raise type(e)(f"{e}; legs may still be working:\n{describe_legs(legs, monitors)}") from None


def describe_legs(legs, monitors):
    lines = []
    for index, (leg, monitor) in enumerate(zip(legs, monitors)):
        if monitor.status is not None:
            status = ws.status_name(monitor.status)
        elif monitor.rejects:
            reject = monitor.rejects[-1]
            status = f"request rejected: {reject.details.text or reject.text_message}"
        else:
            status = 'no status'
        lines.append(f"  leg {index} {leg.symbol} {ws.side_name(leg.side)}: {status}, "
                     f"filled {monitor.fill_qty}")
    return "\n".join(lines)


def not_working_report(legs, monitors):
    """Describes an order whose legs are open but not all WORKING, using the CQG status names."""
    statuses = []
    for monitor in monitors:
        if leg_state(monitor) == 'not_working' and monitor.status not in statuses:
            statuses.append(monitor.status)
    lines = ["/".join(ws.status_name(s) for s in statuses) + " (not WORKING yet):",
             describe_legs(legs, monitors)]
    for status in statuses:
        if status in NOT_WORKING_STATUSES:
            lines.append(f"{ws.status_name(status)}: {NOT_WORKING_STATUSES[status]}.")
    lines.append("The algo server reports legs WORKING only once it has accepted the algo, so it can still reject "
                 "this order.")
    return "\n".join(lines)


def parse_command_line(argv=None):
    parser = argparse.ArgumentParser(description="Places a multileg algo order and reports whether it was accepted.")
    ws.add_connection_arguments(parser, host_name, user_name, password, account_id)
    parser.add_argument('--symbol1', default=symbol1, help=f"contract bought by leg 0 (default: {symbol1})")
    parser.add_argument('--symbol2', default=symbol2, help=f"contract sold by leg 1 (default: {symbol2})")
    parser.add_argument('--qty', type=int, default=qty)
    parser.add_argument('--algo-strategy', default=algo_strategy, help=f"default: {algo_strategy}")
    parser.add_argument('--cancel-after', type=float, metavar='SECONDS',
                        help="cancel the order this many seconds after every leg is acknowledged, instead of leaving "
                             "it open")
    args = parser.parse_args(argv)
    ws.check_connection_arguments(parser, args, need_account=True)
    return args


def main(argv=None):
    """Runs the sample; returns (outcome, leg monitors).

    outcome is 'accepted' (left WORKING), 'not_working' (left open in another status, such as ACTIVEAT or SUSPENDED,
    not yet accepted by the algo server), 'finished' (all legs filled or cancelled by the server), 'rejected' or
    'cancelled' (by --cancel-after or Ctrl+C).
    """
    args = parse_command_line(argv)
    legs = default_legs(args.symbol1, args.symbol2)
    client = ws.connect(args.host, args.verbose)
    router = None
    monitors = []
    try:
        ws.logon(client, args.user, args.password)
        ids = ws.request_ids()
        router = ws.MessageRouter(client).start()
        contract_ids = [ws.resolve_symbol(router, leg.symbol, next(ids)).contract_id for leg in legs]
        ws.subscribe_to_orders(router, next(ids))

        request_id = next(ids)
        client_msg, leg_cl_order_ids = compound_order_message(request_id, args.account_id, ws.new_cl_order_id('ML'),
                                                              legs, contract_ids, args.qty, args.algo_strategy)
        monitors = [ws.OrderMonitor(cl_order_id, print_tca=True) for cl_order_id in leg_cl_order_ids]
        changed = threading.Event()
        for monitor in monitors:
            monitor.add_request(request_id)
            router.add_listener(monitor.process)
        router.add_listener(lambda server_msg: changed.set())

        compound_id = client_msg.order_requests[0].new_compound_order.compound_order.cl_compound_id
        print(f"Placing {args.algo_strategy} order {compound_id}, press Ctrl+C to cancel it.")
        router.send(client_msg)
        try:
            outcome = wait_until(lambda: order_outcome(monitors), router, changed, "order acknowledgement",
                                 ws.REPLY_TIMEOUT_SECONDS)
            if outcome == 'rejected':
                print("REJECTED:\n" + describe_legs(legs, monitors))
                cancel_live_legs(router, monitors, ids, args.account_id)
            elif outcome == 'finished':
                print("FINISHED:\n" + describe_legs(legs, monitors))
            else:
                if outcome == 'accepted':
                    print("ACCEPTED:\n" + describe_legs(legs, monitors))
                else:
                    print(not_working_report(legs, monitors))
                if args.cancel_after is None:
                    state = 'keeps working' if outcome == 'accepted' else 'stays open'
                    print(f"The order {state} after this sample exits; run with --cancel-after to cancel it.")
                else:
                    try:
                        outcome = wait_until(lambda: settled_outcome(monitors), router, changed, "order completion",
                                             args.cancel_after)
                    except TimeoutError:
                        print(f"Cancelling the order after {args.cancel_after} seconds...")
                        cancel_live_legs(router, monitors, ids, args.account_id)
                        outcome = 'cancelled'
                    print(f"{outcome.upper()}:\n" + describe_legs(legs, monitors))
                    if outcome == 'rejected':
                        cancel_live_legs(router, monitors, ids, args.account_id)
        except KeyboardInterrupt:
            print("Cancelling the order...")
            cancel_after_interrupt(router, monitors, ids, args.account_id, legs)
            outcome = 'cancelled'
            print("CANCELLED:\n" + describe_legs(legs, monitors))
        except (TimeoutError, ConnectionError) as e:
            raise type(e)(f"{e}; legs may still be working:\n{describe_legs(legs, monitors)}") from None
        return outcome, monitors
    finally:
        ws.close(client, router)


if __name__ == "__main__":
    main()
