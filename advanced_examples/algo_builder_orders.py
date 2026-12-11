# Places a CQG ALGOBUILDER order composed of UniformSlicer -> Peg -> Iceberg -> Limit.
#
# CQG ALGOBUILDER is the algo type used by the CQG Desktop Algo Builder widget. Instead of a fixed list of
# ALGO_CQG_* parameters, the whole algo is passed as a single JSON definition (a tree of algo blocks) in
# the ALGO_CQG_json_definition extra attribute. The algo server inflates the tree into the algo order.
#
# Each block of the tree is described by a parameters message from the AlgoParams package (copies of the
# algo server protos, see proto/AlgoParams). The sample fills those messages, converts them to the JSON
# tree with AlgoBuilder.algo_definition and sends the result with the order.
#
# This sample composes:
#   UniformSlicer - every SLICE_INTERVAL_SECONDS launches a slice of SLICE_SIZE contracts.
#   Peg           - works each slice PEG_TICK_OFFSET ticks from the best price, keeps that distance as the
#                   market moves away (but not toward).
#   Iceberg       - shows at most ICEBERG_SHOW_QTY contracts of the pegged slice at a time.
#   Limit         - native exchange limit order priced by the blocks above.
#
# Connection settings can be set below, passed on the command line or set in CQG_WEBAPI_* environment
# variables; run with --help for details. Without a user name the sample only prints the JSON definition.

import argparse
from datetime import datetime, timedelta, timezone

import webapi_session as ws
from AlgoBuilder.algo_definition import algo_node, native_order, to_json
from AlgoParams import IcebergAlgo_pb2, PegAlgo_pb2, UniformSlicerAlgo_pb2
from WebAPI.order_2_pb2 import Order

host_name = ''  # empty means CQG_WEBAPI_HOST or wss://demoapi.cqg.com:443
user_name = ''
password = ''
account_id = 0  # change the value according to your account_id
symbol_name = 'ZUC'

# CQG ALGOBUILDER orders must be MKT DAY; prices are managed by the algo blocks.
ALGO_STRATEGY = 'CQG ALGOBUILDER'
JSON_DEFINITION_ATTRIBUTE = 'ALGO_CQG_json_definition'
side = ws.SIDE_BUY
order_qty = 10

# Shown by CQG front ends as "CQG ALGOBUILDER(<name>)"; None means the block names, "UniformSlicer -> Peg -> Iceberg".
ALGO_NAME = None

# UniformSlicer parameters
SLICE_INTERVAL_SECONDS = 30  # must be greater than zero
SLICE_SIZE = 5  # 0 means whole order quantity at once; must not exceed order_qty
SINGLE_WORKING_SLICE = True  # cancel unfilled slice before launching the next one
MAX_DURATION_IN_MINUTES = 10  # unfilled quantity is cancelled after this time
START_DELAY_SECONDS = 0  # 0 means start immediately

# Peg parameters
PEG_TICK_OFFSET = 2  # 0 means join best, -1 means one tick through the market, 2 means two ticks behind best
PEG_DONT_RETREAT_WITH_MARKET = True

# Iceberg parameters
ICEBERG_SHOW_QTY = 1  # must be at least 1
ICEBERG_PAUSE_BETWEEN_ORDERS_MS = 0


def build_algo_definition(name=None):
    """Builds the JSON definition for UniformSlicer -> Peg -> Iceberg -> Limit."""
    iceberg = IcebergAlgo_pb2.Iceberg()
    iceberg.show_quantity = ICEBERG_SHOW_QTY
    iceberg.pause_between_orders_ms = ICEBERG_PAUSE_BETWEEN_ORDERS_MS

    peg = PegAlgo_pb2.Peg()
    peg.tick_offset = PEG_TICK_OFFSET
    peg.dont_retreat_with_market = PEG_DONT_RETREAT_WITH_MARKET

    slicer = UniformSlicerAlgo_pb2.UniformSlicer()
    slicer.interval_in_seconds = SLICE_INTERVAL_SECONDS
    slicer.order_size_override = SLICE_SIZE
    slicer.single_working_child_allowed = SINGLE_WORKING_SLICE
    slicer.duration.max_duration_in_minutes = MAX_DURATION_IN_MINUTES
    if START_DELAY_SECONDS > 0:
        slicer.duration.start_time.FromDatetime(datetime.now(timezone.utc) + timedelta(seconds=START_DELAY_SECONDS))

    # Compose from the leaf up: every block gets its child node.
    definition = native_order('Limit')
    definition = algo_node(iceberg, definition)
    definition = algo_node(peg, definition)
    definition = algo_node(slicer, definition)
    return to_json(definition, name or ALGO_NAME)


def parse_command_line(argv=None):
    parser = argparse.ArgumentParser(
        description="Places a CQG ALGOBUILDER order composed of UniformSlicer -> Peg -> Iceberg -> Limit.")
    ws.add_connection_arguments(parser, host_name, user_name, password, account_id, symbol_name)
    parser.add_argument('-n', '--name', default=ALGO_NAME,
                        help="algo display name, shown as 'CQG ALGOBUILDER(<name>)' (default: the block names)")
    parser.add_argument('--cancel-after', type=float, metavar='SECONDS',
                        help="cancel the order this many seconds after it is acknowledged")
    args = parser.parse_args(argv)
    if args.user:
        ws.check_connection_arguments(parser, args, need_account=True)
    return args


def main(argv=None):
    """Runs the sample; returns the OrderMonitor of the placed order (None if only the definition was printed)."""
    args = parse_command_line(argv)
    json_definition = build_algo_definition(args.name)
    print(f"{JSON_DEFINITION_ATTRIBUTE}:\n{json_definition}\n")
    if not args.user:
        print("User name is not set (--user), the order is not sent.")
        return None

    client = ws.connect(args.host, args.verbose)
    router = None
    try:
        ws.logon(client, args.user, args.password)
        ids = ws.request_ids()
        cl_order_id = ws.new_cl_order_id('AB')
        monitor = ws.OrderMonitor(cl_order_id)
        router = ws.MessageRouter(client)
        router.add_listener(monitor.process)
        router.start()

        contract = ws.resolve_symbol(router, args.symbol, next(ids))
        ws.subscribe_to_orders(router, next(ids))
        order = ws.new_order_message(next(ids), args.account_id, contract.contract_id, cl_order_id, side, order_qty,
                                     Order.ORDER_TYPE_MKT, algo_strategy=ALGO_STRATEGY,
                                     extra_attributes=[(JSON_DEFINITION_ATTRIBUTE, json_definition)])
        return ws.place_order(router, monitor, order, ids, args.account_id, args.cancel_after)
    finally:
        ws.close(client, router)


if __name__ == "__main__":
    main()
