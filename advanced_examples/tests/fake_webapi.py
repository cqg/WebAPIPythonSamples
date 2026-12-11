"""A scripted, in-process stand-in for the WebAPI server, used by the offline tests.

FakeWebApiClient replaces WebAPI.webapi_client.WebApiClient. Messages the samples send are answered by
FakeExchange according to its settings; answers are queued and handed out by receive_server_message(), which
honours the read timeout set with websocket_client.settimeout() just like the real client does.
"""
import socket
import threading

import repo_root  # noqa: F401
from WebAPI.market_data_2_pb2 import MarketDataSubscription, Quote
from WebAPI.order_2_pb2 import ExecutingOrder, Order
from WebAPI.order_side_2_pb2 import OrderSide
from WebAPI.order_statuses_2_pb2 import OrderStatus, TransactionStatus
from WebAPI.webapi_2_pb2 import ServerMsg
from WebAPI.user_session_2_pb2 import LogonResult


class FakeExchange:
    def __init__(self):
        self.logon_ok = True
        self.noise_before_logon = False  # send an unrelated message before the logon result
        self.contracts = {'ZUC': (1, 'ZUCZ26'), 'EP': (2, 'EPZ26'), 'EPZ26': (2, 'EPZ26'), 'EPH27': (3, 'EPH27')}
        self.correct_price_scale = 0.01
        self.tick_size = 0.25
        self.best_bid = 776250  # scaled: 7762.50
        self.best_ask = 776275
        self.bid_cleared = False  # send the best bid as cleared (zero volume), e.g. no bids in the book
        self.answer_symbol_resolution = True
        # How new orders are handled: 'work', 'fill', 'reject', 'reject_request', 'activeat', 'slow_ack', 'drop'
        self.order_behavior = 'work'
        # How cancels are handled: 'cancel', 'reject_request' (OrderRequestReject), 'reject' (REJECT_CANCEL status),
        # 'drop' (connection lost before the cancel is answered)
        self.cancel_behavior = 'cancel'
        # How compound (multileg) orders are handled, like the algo server: 'work', 'fill', 'cancelled' (server cancels
        # both legs), 'leg_rejected_late' (leg 0 works, then leg 1 is rejected), 'reject_request', 'slow' (leg 1
        # acknowledged after 1 s), 'activeat' (both legs ACTIVEAT: the algo server hasn't accepted them),
        # 'activeat_then_rejected' (then both legs REJECTED), 'work_then_leg_rejected' (both WORKING, then leg 1 REJECTED)
        self.compound_behavior = 'work'
        self.compound_cancel_delay = 0.1  # seconds before the legs of a cancelled compound order are CANCELLED
        self.new_compounds = []
        self._legs = {}  # leg cl_order_id -> {'chain', 'status', 'group' (cl_order_ids of all legs), 'qty'}
        self.tca = None  # TCAValues JSON reported with fills
        # Managed orders (protocol 2.303): orders on these accounts get the MANAGED status; orders linked to a managed
        # order (Order.managed_order_link) are executing orders, whose fills are copied to the managed order.
        self.managed_accounts = set()
        # How executing orders are handled: 'fill' (two fills, copied to the managed order), 'work' (stays WORKING),
        # 'no_copy' (fills, but they are never copied to the managed order), 'reject' (the link is rejected)
        self.executing_behavior = 'fill'
        self.executing_fill_price = None  # scaled; None means the best ask for a buy, the best bid for a sell
        self._linked = {}  # cl_order_id of a managed or executing order -> its record, see _new_managed_or_executing
        self._managed_chains = {}  # chain_order_id -> record of a managed order
        self.on_new_order = None  # callback(order) run when a new order arrives
        self.on_market_data = None  # callback(subscription) run when market data is subscribed
        self.sent = []  # every ClientMsg received, in order
        self.new_orders = []
        self.cancels = []
        self.market_data_requests = []
        self.client = None

    def sent_kinds(self):
        kinds = []
        for msg in self.sent:
            if msg.HasField('logon'):
                kinds.append('logon')
            elif msg.HasField('logoff'):
                kinds.append('logoff')
            for r in msg.information_requests:
                kinds.append('symbol' if r.HasField('symbol_resolution_request') else 'information')
            kinds += ['trade_subscription'] * len(msg.trade_subscriptions)
            kinds += ['market_data'] * len(msg.market_data_subscriptions)
            for r in msg.order_requests:
                if r.HasField('new_compound_order'):
                    kinds.append('compound_order')
                else:
                    kinds.append('cancel' if r.HasField('cancel_order') else 'new_order')
        return kinds

    def respond(self, client, msg):
        self.sent.append(msg)
        if msg.HasField('logon'):
            if self.noise_before_logon:
                noise = ServerMsg()
                noise.user_messages.add()
                client.push(noise)
            reply = ServerMsg()
            result = reply.logon_result
            result.result_code = (LogonResult.ResultCode.RESULT_CODE_SUCCESS if self.logon_ok
                                  else LogonResult.ResultCode.RESULT_CODE_FAILURE)
            result.base_time = '2026-10-29T00:00:00'
            if not self.logon_ok:
                result.text_message = 'Username or password is incorrect.'
            client.push(reply)
        if msg.HasField('logoff'):
            reply = ServerMsg()
            reply.logged_off.logoff_reason = 1
            client.push(reply)
        for request in msg.information_requests:
            self._information(client, request)
        for subscription in msg.trade_subscriptions:
            unrelated = ServerMsg()
            unrelated.trade_snapshot_completions.add().subscription_id = subscription.id + 1000
            client.push(unrelated)
            if self._managed_chains:  # the snapshot: current status of every existing order
                snapshot = ServerMsg()
                for record in self._managed_chains.values():
                    snapshot.order_statuses.add().CopyFrom(self._linked_status(record))
                client.push(snapshot)
            reply = ServerMsg()
            status = reply.trade_subscription_statuses.add()
            status.id = subscription.id
            status.status_code = 0
            reply.trade_snapshot_completions.add().subscription_id = subscription.id
            client.push(reply)
        for subscription in msg.market_data_subscriptions:
            self._market_data(client, subscription)
        for request in msg.order_requests:
            if request.HasField('new_order'):
                self._new_order(client, request)
            elif request.HasField('new_compound_order'):
                self._new_compound(client, request)
            elif request.HasField('cancel_order'):
                self._cancel(client, request)

    def _information(self, client, request):
        if request.HasField('accounts_request'):
            self._accounts(client, request)
            return
        if not request.HasField('symbol_resolution_request') or not self.answer_symbol_resolution:
            return
        noise = ServerMsg()
        noise.user_messages.add()
        client.push(noise)
        reply = ServerMsg()
        report = reply.information_reports.add()
        report.id = request.id
        symbol = request.symbol_resolution_request.symbol
        if symbol not in self.contracts:
            report.status_code = 101
            report.text_message = f'Unknown symbol {symbol}'
        else:
            report.status_code = 0
            metadata = report.symbol_resolution_report.contract_metadata
            metadata.contract_id, metadata.title = self.contracts[symbol]
            metadata.correct_price_scale = self.correct_price_scale
            metadata.tick_size = self.tick_size
        client.push(reply)

    def _accounts(self, client, request):
        """Accounts report: 12345, 54321 and the managed accounts (is_managed_account)."""
        reply = ServerMsg()
        report = reply.information_reports.add()
        report.id = request.id
        report.status_code = 0
        series = report.accounts_report.brokerages.add(name='Fake brokerage').sales_series.add(name='Fake series')
        for account_id in sorted({12345, 54321} | self.managed_accounts):
            series.accounts.add(account_id=account_id, brokerage_account_number=f'FAKE{account_id}',
                                name=f'Fake {account_id}', is_managed_account=account_id in self.managed_accounts)
        client.push(reply)

    def _market_data(self, client, subscription):
        self.market_data_requests.append(subscription)
        reply = ServerMsg()
        status = reply.market_data_subscription_statuses.add()
        status.contract_id = subscription.contract_id
        status.status_code = 0
        status.level = subscription.level
        client.push(reply)
        if subscription.level == MarketDataSubscription.LEVEL_NONE:
            return
        if self.on_market_data:
            self.on_market_data(subscription)
        snapshot = ServerMsg()
        data = snapshot.real_time_market_data.add()
        data.contract_id = subscription.contract_id
        data.is_snapshot = True
        for quote_type, price in ((Quote.TYPE_BESTBID, self.best_bid), (Quote.TYPE_BESTASK, self.best_ask)):
            quote = data.quotes.add()
            quote.type = quote_type
            quote.scaled_price = price
            quote.volume.significand = 0 if (quote_type == Quote.TYPE_BESTBID and self.bid_cleared) else 5
        client.push(snapshot)
        update = ServerMsg()
        data = update.real_time_market_data.add()
        data.contract_id = subscription.contract_id
        trade = data.quotes.add()
        trade.type = Quote.TYPE_TRADE
        trade.scaled_price = self.best_ask
        trade.volume.significand = 1
        client.push(update, delay=0.1)

    def _status(self, cl_order_id, status, order_id, fill=0, text=None, tca=None, with_order=True,
                transaction_status=None):
        msg = ServerMsg()
        unrelated = msg.order_statuses.add()
        unrelated.status = OrderStatus.FILLED
        unrelated.order_id = 'X'
        unrelated.chain_order_id = 'OTHER'
        unrelated.order.cl_order_id = 'someone-else'
        order_status = msg.order_statuses.add()
        order_status.status = status
        order_status.order_id = order_id
        order_status.chain_order_id = 'CHAIN1'
        if with_order:  # the server sends 'order' only when order attributes changed
            order_status.order.cl_order_id = cl_order_id
        order_status.fill_qty.significand = fill
        if text:
            transaction = order_status.transaction_statuses.add()
            transaction.status = transaction_status or (TransactionStatus.ACK_CANCEL if status == OrderStatus.CANCELLED
                                                        else TransactionStatus.REJECTED)
            transaction.text_message = text
        if tca:
            attribute = order_status.exchange_extra_attributes.add()
            attribute.name = 'TCAValues'
            attribute.value = tca
        return msg

    def _new_order(self, client, request):
        order = request.new_order.order
        self.new_orders.append(request)
        if self.on_new_order:
            self.on_new_order(order)
        cl, qty, behavior = order.cl_order_id, order.qty.significand, self.order_behavior
        if order.account_id in self.managed_accounts or order.managed_order_link.managed_order_legs:
            self._new_managed_or_executing(client, request)
            return
        if behavior == 'reject_request':
            reply = ServerMsg()
            reject = reply.order_request_rejects.add()
            reject.request_id = request.request_id
            reject.reject_code = 101
            reject.details.text = 'Algo strategy is not allowed'
            client.push(reply)
        elif behavior == 'reject':
            client.push(self._status(cl, OrderStatus.REJECTED, 'O1', text='Account is incorrect'))
        elif behavior == 'activeat':
            client.push(self._status(cl, OrderStatus.ACTIVEAT, 'O1'))
        elif behavior == 'slow_ack':
            client.push(self._status(cl, OrderStatus.IN_TRANSIT, 'O1'), delay=1.0)
            client.push(self._status(cl, OrderStatus.WORKING, 'O2'), delay=1.1)
        else:
            client.push(self._status(cl, OrderStatus.IN_TRANSIT, 'O1'))
            client.push(self._status(cl, OrderStatus.WORKING, 'O2'), delay=0.1)
            # A partial fill update without the 'order' field, as the server sends when only fills changed
            client.push(self._status(cl, OrderStatus.WORKING, 'O2', with_order=False), delay=0.15)
            if behavior == 'fill':
                client.push(self._status(cl, OrderStatus.WORKING, 'O2', fill=qty // 2 or 1, tca=self.tca), delay=0.2)
                client.push(self._status(cl, OrderStatus.FILLED, 'O3', fill=qty, tca=self.tca), delay=0.3)
            elif behavior == 'drop':
                timer = threading.Timer(0.3, client.drop_connection)
                timer.daemon = True
                timer.start()

    def _cancel(self, client, request):
        self.cancels.append(request)
        cancel = request.cancel_order
        if cancel.orig_cl_order_id in self._linked:
            record = self._linked[cancel.orig_cl_order_id]
            record['status'] = OrderStatus.CANCELLED
            client.push(self._linked_message(record, text='Cancelled by user'), delay=0.1)
            managed = self._managed_chains.get(record.get('managed_chain'))
            if managed is not None:  # its quantity is no longer being executed
                managed['executing_qty'] -= record['qty'] - record['filled']
                client.push(self._linked_message(managed), delay=0.1)
            return
        if cancel.orig_cl_order_id in self._legs:
            # Like the algo server, cancelling one leg of a multileg algo cancels the whole algo.
            group = self._legs[cancel.orig_cl_order_id]['group']
            live = [(cl, OrderStatus.CANCELLED, 'Cancelled by user') for cl in group
                    if self._legs[cl]['status'] not in (OrderStatus.CANCELLED, OrderStatus.FILLED,
                                                        OrderStatus.REJECTED, OrderStatus.EXPIRED)]
            self._push_legs(client, live, delay=self.compound_cancel_delay)
            return
        if self.cancel_behavior == 'reject_request':
            reply = ServerMsg()
            reject = reply.order_request_rejects.add()
            reject.request_id = request.request_id
            reject.reject_code = 102
            reject.details.text = 'Too late to cancel'
            client.push(reply, delay=0.1)
        elif self.cancel_behavior == 'reject':
            client.push(self._status(cancel.orig_cl_order_id, OrderStatus.WORKING, 'O2', text='Too late to cancel',
                                     transaction_status=TransactionStatus.REJECT_CANCEL), delay=0.1)
        elif self.cancel_behavior == 'drop':
            timer = threading.Timer(0.1, client.drop_connection)
            timer.daemon = True
            timer.start()
        else:
            client.push(self._status(cancel.cl_order_id, OrderStatus.CANCELLED, 'O4', text='Cancelled by user'),
                        delay=0.1)

    def add_managed_order(self, chain_order_id, account_id, contract_id, side, qty, scaled_limit_price, filled=0):
        """An existing MANAGED order, sent in the trade subscription snapshot (e.g. placed by a client)."""
        order = Order(account_id=account_id, contract_id=contract_id, cl_order_id=f'CLIENT-{chain_order_id}', side=side,
                      order_type=Order.ORDER_TYPE_LMT, duration=Order.DURATION_DAY,
                      scaled_limit_price=scaled_limit_price)
        order.qty.significand = qty
        record = {'chain': chain_order_id, 'order': order, 'qty': qty, 'filled': filled, 'avg': 0.0,
                  'status': OrderStatus.MANAGED, 'executing': [], 'executing_qty': 0}
        self._linked[order.cl_order_id] = record
        self._managed_chains[chain_order_id] = record
        return record

    def _new_managed_or_executing(self, client, request):
        order = request.new_order.order
        legs = order.managed_order_link.managed_order_legs
        record = {'chain': f'{"EXEC" if legs else "MANAGED"}{len(self._linked) + 1}', 'order': Order(), 'qty':
                  order.qty.significand, 'filled': 0, 'avg': 0.0, 'status': OrderStatus.IN_TRANSIT, 'executing': [],
                  'executing_qty': 0}
        record['order'].CopyFrom(order)
        if not legs:
            record['status'] = OrderStatus.MANAGED
            self._linked[order.cl_order_id] = record
            self._managed_chains[record['chain']] = record
            client.push(self._linked_message(record), delay=0.05)
            return
        managed = self._managed_chains.get(legs[0].managed_chain_order_id)
        if (managed is None or legs[0].account_id != managed['order'].account_id or legs[0].node_path != '/1'
                or self.executing_behavior == 'reject'):
            reply = ServerMsg()
            reject = reply.order_request_rejects.add()
            reject.request_id = request.request_id
            reject.reject_code = 73
            reject.details.text = 'Cannot set managed order link: invalid chain order ID.'
            client.push(reply)
            return
        record['managed_chain'] = managed['chain']
        self._linked[order.cl_order_id] = record
        managed['executing'].append(ExecutingOrder(node_path='/1', account_id=order.account_id,
                                                   executing_chain_order_id=record['chain']))
        managed['executing_qty'] += record['qty']
        client.push(self._linked_message(record))
        record['status'] = OrderStatus.WORKING
        client.push(self._linked_message(record, managed), delay=0.1)
        if self.executing_behavior == 'work':
            return
        price = self.executing_fill_price
        if price is None:
            price = self.best_ask if order.side == OrderSide.ORDER_SIDE_BUY else self.best_bid
        for delay, fill in ((0.3, record['qty'] // 2 or record['qty']), (0.5, record['qty'])):
            if fill <= record['filled']:
                continue
            new_fill = fill - record['filled']
            record['avg'] = price * self.correct_price_scale
            record['filled'] = fill
            record['status'] = OrderStatus.FILLED if fill == record['qty'] else OrderStatus.WORKING
            if self.executing_behavior == 'no_copy':
                client.push(self._linked_message(record), delay=delay)
                continue
            managed['avg'] = ((managed['avg'] * managed['filled'] + record['avg'] * new_fill)
                              / (managed['filled'] + new_fill))
            managed['filled'] += new_fill
            managed['executing_qty'] -= new_fill
            if managed['filled'] >= managed['qty']:
                managed['status'] = OrderStatus.FILLED
            client.push(self._linked_message(record, managed), delay=delay)

    def _linked_status(self, record):
        """OrderStatus of a managed or executing order, with its link like the server reports it."""
        status = ServerMsg().order_statuses.add()
        status.status = record['status']
        status.order_id = status.chain_order_id = record['chain']
        status.order.CopyFrom(record['order'])
        status.order.managed_order_link.executing_orders.extend(record['executing'])
        status.fill_qty.significand = record['filled']
        status.avg_fill_price_correct = record['avg']
        if record['chain'] in self._managed_chains:
            status.remaining_qty_without_exec_orders.significand = (record['qty'] - record['filled']
                                                                    - record['executing_qty'])
        return status

    def _linked_message(self, *records, text=None):
        msg = ServerMsg()
        for record in records:
            status = msg.order_statuses.add()
            status.CopyFrom(self._linked_status(record))
            if text:
                transaction = status.transaction_statuses.add()
                transaction.status = TransactionStatus.ACK_CANCEL
                transaction.text_message = text
        return msg

    def _new_compound(self, client, request):
        self.new_compounds.append(request)
        orders = [entry.order for entry in request.new_compound_order.compound_order.compound_order_entries]
        group = [order.cl_order_id for order in orders]
        for index, order in enumerate(orders):
            self._legs[order.cl_order_id] = {'chain': f'LEG{index}', 'status': None, 'group': group,
                                             'qty': order.qty.significand}
        behavior = self.compound_behavior
        if behavior == 'reject_request':
            reply = ServerMsg()
            reject = reply.order_request_rejects.add()
            reject.request_id = request.request_id
            reject.reject_code = 101
            reject.details.text = 'Algo strategy is not allowed'  # text_message is deprecated, details is filled
            client.push(reply)
            return
        # Both legs' first statuses arrive in one message.
        self._push_legs(client, [(cl, OrderStatus.IN_TRANSIT, None) for cl in group])
        if behavior == 'work':
            self._push_legs(client, [(cl, OrderStatus.WORKING, None) for cl in group], delay=0.1)
        elif behavior == 'fill':
            self._push_legs(client, [(cl, OrderStatus.WORKING, None) for cl in group], delay=0.1)
            self._push_legs(client, [(cl, OrderStatus.FILLED, None) for cl in group], delay=0.3)
        elif behavior == 'cancelled':
            self._push_legs(client, [(cl, OrderStatus.CANCELLED, 'Cancelled by algo') for cl in group], delay=0.1)
        elif behavior == 'leg_rejected_late':
            self._push_legs(client, [(group[0], OrderStatus.WORKING, None)], delay=0.1)
            self._push_legs(client, [(group[1], OrderStatus.REJECTED, 'Algo strategy is not allowed for this leg')],
                            delay=0.4)
        elif behavior == 'slow':
            self._push_legs(client, [(group[0], OrderStatus.WORKING, None)], delay=0.1)
            self._push_legs(client, [(group[1], OrderStatus.WORKING, None)], delay=1.0)
        elif behavior == 'activeat':
            self._push_legs(client, [(cl, OrderStatus.ACTIVEAT, None) for cl in group], delay=0.1)
        elif behavior == 'activeat_then_rejected':
            self._push_legs(client, [(cl, OrderStatus.ACTIVEAT, None) for cl in group], delay=0.1)
            self._push_legs(client, [(cl, OrderStatus.REJECTED, 'Algo composition failed') for cl in group], delay=0.5)
        elif behavior == 'work_then_leg_rejected':
            self._push_legs(client, [(cl, OrderStatus.WORKING, None) for cl in group], delay=0.1)
            self._push_legs(client, [(group[1], OrderStatus.REJECTED, 'Leg rejected')], delay=0.5)

    def _push_legs(self, client, entries, delay=0):
        """Sends one ServerMsg with a status for each (leg cl_order_id, status, transaction text)."""
        if not entries:
            return
        msg = ServerMsg()
        unrelated = msg.order_statuses.add()
        unrelated.status = OrderStatus.WORKING
        unrelated.order_id = 'X'
        unrelated.chain_order_id = 'OTHER'
        unrelated.order.cl_order_id = 'someone-else'
        for cl_order_id, status, text in entries:
            leg = self._legs[cl_order_id]
            leg['status'] = status
            order_status = msg.order_statuses.add()
            order_status.status = status
            order_status.order_id = leg['chain']
            order_status.chain_order_id = leg['chain']
            order_status.order.cl_order_id = cl_order_id
            order_status.fill_qty.significand = leg['qty'] if status == OrderStatus.FILLED else 0
            if text:
                transaction = order_status.transaction_statuses.add()
                transaction.status = {OrderStatus.CANCELLED: TransactionStatus.ACK_CANCEL,
                                      OrderStatus.REJECTED: TransactionStatus.REJECTED}.get(status, TransactionStatus.UPDATE)
                transaction.text_message = text
        client.push(msg, delay=delay)


class FakeWebApiClient:
    """Same interface as WebAPI.webapi_client.WebApiClient, backed by a FakeExchange."""

    def __init__(self, exchange, need_to_log=True, connected=False):
        self.exchange = exchange
        exchange.client = self
        self._need_to_log = need_to_log
        self.websocket_client = self
        self.socket = object()
        self.url = None
        self.connected = False
        self._queue = []
        self._cv = threading.Condition()
        self._timeout = None
        self._dropped = False

    def settimeout(self, timeout):  # WebSocket method, websocket_client is self
        self._timeout = timeout

    def connect(self, url):
        self.url = url
        self.connected = True

    def disconnect(self):
        if self.socket is None:
            # Like the upstream WebSocket: close() after the server closed the connection fails.
            raise AttributeError("'NoneType' object has no attribute 'close'")
        self.connected = False
        with self._cv:
            self._cv.notify_all()

    def send_client_message(self, client_msg):
        client_msg.SerializeToString()  # raises if a required field is missing, like the real client
        if self._need_to_log:
            print("Client message sent:\n" + str(client_msg))
        self.exchange.respond(self, client_msg)

    def receive_server_message(self):
        with self._cv:
            if not self._cv.wait_for(lambda: self._queue or self._dropped or not self.connected, self._timeout):
                raise socket.timeout('timed out')
            if not self._queue:
                raise ConnectionError('Connection closed: 1006 Connection closed abnormally')
            msg = self._queue.pop(0)
        if self._need_to_log:
            print("Server message received:\n" + str(msg))
        return msg

    def push(self, server_msg, delay=0):
        def deliver():
            with self._cv:
                self._queue.append(server_msg)
                self._cv.notify_all()
        if delay:
            timer = threading.Timer(delay, deliver)
            timer.daemon = True
            timer.start()
        else:
            deliver()

    def drop_connection(self):
        with self._cv:
            self._dropped = True
            self.socket = None  # the upstream WebSocket drops its socket when the connection is closed
            self._cv.notify_all()
