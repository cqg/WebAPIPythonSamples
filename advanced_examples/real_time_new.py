# Subscribes to real time market data for a few seconds, prints the quotes, then unsubscribes.
#
# Replacement for real_time.py: its request function loops on receive forever, so the unsubscribe and logoff after
# it are never reached. Here the router thread (see webapi_session.py) delivers market data to a listener while the
# main thread waits, then unsubscribes and logs off. Ctrl+C stops early.

import argparse
import threading
import time

import webapi_session as ws
from WebAPI.market_data_2_pb2 import MarketDataSubscription, Quote

host_name = ''  # empty means CQG_WEBAPI_HOST or wss://demoapi.cqg.com:443
user_name = ''
password = ''
symbol_name = 'ZUC'

LEVELS = {name[len('LEVEL_'):].lower(): value
          for name, value in MarketDataSubscription.Level.items() if name != 'LEVEL_NONE'}


class QuotePrinter:
    """Prints real time market data for one contract. Called on the router thread."""

    def __init__(self, contract):
        self.contract = contract
        self.snapshot_received = threading.Event()
        self.messages = 0
        self.quotes = 0

    def process(self, server_msg):
        for data in server_msg.real_time_market_data:
            if data.contract_id != self.contract.contract_id:
                continue
            self.messages += 1
            if data.is_snapshot:
                self.snapshot_received.set()
                print(f"{self.contract.title} snapshot:")
            for quote in data.quotes:
                self.quotes += 1
                volume = quote.volume.significand * 10 ** quote.volume.exponent
                print(f"  {Quote.Type.Name(quote.type):14} {quote.scaled_price * self.contract.correct_price_scale:g}"
                      f"{f' x {volume}' if quote.HasField('volume') else ''}")


def main(argv=None):
    """Runs the sample; returns the QuotePrinter (with counts of what was received)."""
    parser = argparse.ArgumentParser(description="Prints real time market data for a few seconds.")
    ws.add_connection_arguments(parser, host_name, user_name, password, symbol_name=symbol_name)
    parser.add_argument('--level', choices=LEVELS, default='trades_bba', help="market data level (default: trades_bba)")
    parser.add_argument('--seconds', type=float, default=5, help="how long to stay subscribed (default: 5)")
    args = parser.parse_args(argv)
    ws.check_connection_arguments(parser, args)

    client = ws.connect(args.host, args.verbose)
    router = None
    try:
        ws.logon(client, args.user, args.password)
        ids = ws.request_ids()
        router = ws.MessageRouter(client).start()
        contract = ws.resolve_symbol(router, args.symbol, next(ids))
        printer = QuotePrinter(contract)
        router.add_listener(printer.process)

        ws.subscribe_market_data(router, contract.contract_id, LEVELS[args.level], next(ids))
        print(f"Subscribed to {contract.title}, press Ctrl+C to stop.")
        try:
            end = time.monotonic() + args.seconds
            while time.monotonic() < end:
                time.sleep(min(0.5, max(end - time.monotonic(), 0)))  # short steps keep Ctrl+C responsive
                if router.stopped.is_set():
                    raise ConnectionError(f"Connection lost: {router.error}")
        except KeyboardInterrupt:
            print("Stopping...")
        ws.subscribe_market_data(router, contract.contract_id, MarketDataSubscription.LEVEL_NONE, next(ids))
        router.remove_listener(printer.process)
        print(f"Unsubscribed: {printer.messages} market data messages, {printer.quotes} quotes.")
        return printer
    finally:
        ws.close(client, router)


if __name__ == "__main__":
    main()
