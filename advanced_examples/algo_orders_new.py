# Places an algo order (CQG ARRIVALPRICE by default) and follows it until it is final, printing the
# Transaction Cost Analysis (TCA) values the algo reports while it works.
#
# Replacement for algo_orders.py and algo_orders_with_tca.py with working threading: those pass the *result* of
# their functions to Thread(target=...), never leave their order loop and use an old protocol version. This one
# uses the same order flow as orders_new.py.
#
# Algo parameters are sent as order extra attributes named ALGO_<ATDL parameter name>, e.g. ALGO_CQG_cost_model
# (see "Algos over WebAPI.md" and algo_strategy.py for the parameters of each algo). Pass them with
# --param NAME=VALUE; the ALGO_ prefix is added if missing.

import argparse

import orders_new
import webapi_session as ws

ALGO_STRATEGY = 'CQG ARRIVALPRICE'
ALGO_PARAMETERS = ['ALGO_CQG_cost_model=1']


def algo_parameter(text):
    name, sep, value = text.partition('=')
    if not sep or not name:
        raise argparse.ArgumentTypeError(f"expected NAME=VALUE, got {text!r}")
    name = name.strip()
    return (name if name.startswith('ALGO_') else 'ALGO_' + name), value.strip()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Places an algo order and follows it until it is final.")
    orders_new.add_order_arguments(parser)
    parser.add_argument('--algo-strategy', default=ALGO_STRATEGY,
                        help=f"algo strategy abbreviation (default: {ALGO_STRATEGY})")
    parser.add_argument('--param', dest='params', type=algo_parameter, action='append', metavar='NAME=VALUE',
                        help=f"algo parameter, repeatable (default: {' '.join(ALGO_PARAMETERS)})")
    args = parser.parse_args(argv)
    ws.check_connection_arguments(parser, args, need_account=True)
    params = args.params if args.params is not None else [algo_parameter(p) for p in ALGO_PARAMETERS]
    return orders_new.run(args, algo_strategy=args.algo_strategy, extra_attributes=params, print_tca=True)


if __name__ == "__main__":
    main()
