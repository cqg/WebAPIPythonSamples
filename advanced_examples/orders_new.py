# Places an order and follows it until it is filled, cancelled, rejected or expired.
#
# Replacement for orders.py with working threading: orders.py passes the *result* of its functions to
# Thread(target=...), so everything runs on the main thread, and its order loop never exits. Here a single
# router thread owns the connection (see webapi_session.py), the main thread waits with timeouts, and Ctrl+C
# cancels the order.
#
# By default a LMT order is placed --limit-offset-ticks away from the market on the passive side (below the best
# bid for a buy), so it rests instead of filling; use --order-type MKT for a market order.
# Connection settings can be set below, passed on the command line or set in CQG_WEBAPI_* environment variables.

import argparse

import webapi_session as ws
from WebAPI.order_2_pb2 import Order

host_name = ''  # empty means CQG_WEBAPI_HOST or wss://demoapi.cqg.com:443
user_name = ''
password = ''
account_id = 0  # change the value according to your account_id
symbol_name = 'ZUC'

ORDER_TYPES = {'MKT': Order.ORDER_TYPE_MKT, 'LMT': Order.ORDER_TYPE_LMT}
SIDES = {'buy': ws.SIDE_BUY, 'sell': ws.SIDE_SELL}


def add_order_arguments(parser, order_type='LMT'):
    ws.add_connection_arguments(parser, host_name, user_name, password, account_id, symbol_name)
    parser.add_argument('--side', choices=SIDES, default='buy')
    parser.add_argument('--qty', type=int, default=1)
    parser.add_argument('--order-type', choices=ORDER_TYPES, default=order_type)
    parser.add_argument('--limit-offset-ticks', type=int, default=10,
                        help="for LMT: ticks away from the best bid (buy) or best ask (sell), on the passive side")
    parser.add_argument('--cancel-after', type=float, metavar='SECONDS',
                        help="cancel the order this many seconds after it is acknowledged")


def limit_price(router, contract, side, offset_ticks, ids):
    """Returns the scaled limit price offset_ticks away from the market on the passive side."""
    bid, ask = ws.best_bid_ask(router, contract.contract_id, ids)
    reference = bid if side == ws.SIDE_BUY else ask
    if reference is None:
        raise RuntimeError(f"No best {'bid' if side == ws.SIDE_BUY else 'ask'} for {contract.title}; "
                           "use --order-type MKT or try when the market is open")
    scaled_tick = round(contract.tick_size / contract.correct_price_scale)
    price = reference - offset_ticks * scaled_tick if side == ws.SIDE_BUY else reference + offset_ticks * scaled_tick
    print(f"Best {'bid' if side == ws.SIDE_BUY else 'ask'} {reference * contract.correct_price_scale:g}, "
          f"limit price {price * contract.correct_price_scale:g}")
    return price


def run(args, algo_strategy=None, extra_attributes=(), print_tca=False):
    """Places the order described by args; returns its OrderMonitor."""
    client = ws.connect(args.host, args.verbose)
    router = None
    try:
        ws.logon(client, args.user, args.password)
        ids = ws.request_ids()
        cl_order_id = ws.new_cl_order_id('O')
        monitor = ws.OrderMonitor(cl_order_id, print_tca=print_tca)
        router = ws.MessageRouter(client)
        router.add_listener(monitor.process)
        router.start()

        contract = ws.resolve_symbol(router, args.symbol, next(ids))
        ws.subscribe_to_orders(router, next(ids))
        side, order_type = SIDES[args.side], ORDER_TYPES[args.order_type]
        price = None
        if order_type == Order.ORDER_TYPE_LMT:
            price = limit_price(router, contract, side, args.limit_offset_ticks, ids)
        order = ws.new_order_message(next(ids), args.account_id, contract.contract_id, cl_order_id, side, args.qty,
                                     order_type, scaled_limit_price=price, algo_strategy=algo_strategy,
                                     extra_attributes=extra_attributes)
        return ws.place_order(router, monitor, order, ids, args.account_id, args.cancel_after)
    finally:
        ws.close(client, router)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Places an order and follows it until it is final.")
    add_order_arguments(parser)
    args = parser.parse_args(argv)
    ws.check_connection_arguments(parser, args, need_account=True)
    return run(args)


if __name__ == "__main__":
    main()
