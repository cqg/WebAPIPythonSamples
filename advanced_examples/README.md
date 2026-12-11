# Advanced examples for CQG WebAPI Python Samples

These samples build on the [CQG WebAPI Python Samples](https://github.com/cqg/WebAPIPythonSamples) in the parent
folder:

1. **CQG ALGOBUILDER** orders, the order type the CQG Desktop *Algo Builder* widget sends, with copies of every algo
   parameter message on the algo server for composing algo blocks.
2. `_new` versions of the samples with the worst threading problems, built on a shared, threading-safe helper.
3. **Multileg algo orders** (`CQG ROLL`), with each leg tracked separately.
4. **Managed orders**: an order manager executing a managed order with a linked CQG TWAP or limit order.
5. Offline tests, and online tests that run against the demo server when credentials are provided.

The folder is self-contained: it can be copied or unzipped into the root of any WebAPIPythonSamples checkout. The
samples use the checkout's `WebAPI`, `common` and `google` packages and `proto/protoc.exe`, and need WebAPI protocol
2.303 or later there; with an older checkout they stop at once with a message saying so (`repo_root.py`). Run them
from the repository root or from this folder:

```
python advanced_examples/algo_builder_orders.py --help
cd advanced_examples
python algo_builder_orders.py --help
```

**Python version:** the same as WebAPIPythonSamples. Note that its `WebAPI/websocket.py` (since the January 2025
update) calls `int.to_bytes()` without arguments, which only Python 3.11 and later accept; on older versions every
send fails, starting with logon, with `to_bytes() missing required argument 'length'`. Use Python 3.11 or later, or
change that call in `websocket.py` to `to_bytes(1, 'big')`.

## Files

| File | Description |
|------|-------------|
| `algo_builder_orders.py` | Places a CQG ALGOBUILDER order composed of `UniformSlicer -> Peg -> Iceberg -> Limit` and follows it until it is final. |
| `AlgoBuilder/algo_definition.py` | Helpers that turn algo parameter messages into the Algo Builder JSON definition. |
| `proto/AlgoParams/*.proto` | Copies of the algo server's parameter messages (`UniformSlicer`, `Peg`, `Iceberg`, `Offset`, `Join`, `Sniper`, `TrailingStop`, `VWAP` and so on), plus the enums and types they use. |
| `AlgoParams/*_pb2.py` | Python code generated from `proto/AlgoParams` with protoc 29.2, matching the bundled protobuf 5.29 runtime. |
| `proto/generate_algo_params.cmd` | Regenerates `AlgoParams/*_pb2.py` with the checkout's `proto/protoc.exe`; can be run from any folder. |
| `proto/google/protobuf/struct.proto` | Needed to regenerate `AlgoParams`; the checkout ships only `timestamp.proto`. |
| `orders_new.py` | Replaces `orders.py`: places an order (LMT away from the market by default, or MKT) and follows it; Ctrl+C or `--cancel-after` cancels it. |
| `algo_orders_new.py` | Replaces `algo_orders.py` and `algo_orders_with_tca.py`: places an algo order (`CQG ARRIVALPRICE` by default) with `--param NAME=VALUE` algo parameters and prints TCA values. |
| `real_time_new.py` | Replaces `real_time.py`: subscribes to market data for a few seconds, prints quotes, unsubscribes. |
| `repo_root.py` | Makes the checkout's packages importable from this folder and checks their protocol version. |
| `webapi_session.py` | Shared helpers: connection (with HTTP proxy support), logon, the message router thread, order tracking, command line options. |
| `multileg_algo_order.py` | Places a multileg algo order (`CQG ROLL` by default: buy `--symbol1`, sell `--symbol2`) as one compound order of leg orders linked by `ALGO_CQG_group_id`, `ALGO_CQG_leg_index` and `ALGO_CQG_number_of_legs`. Each leg is tracked separately: the order counts as accepted only when every leg is WORKING (or filled) and none is rejected, because the algo server reports leg statuses only after it has built the algo. A leg in another open status (`SUSPENDED`, `ACTIVEAT`, `DISCONNECTED`) is reported by that status, with its meaning from WebAPI's `order_statuses_2.proto`, and not as accepted, since the algo server can still reject it. If a leg is rejected, any leg still working is cancelled. By default the sample exits once every leg is acknowledged and leaves the order open; `--cancel-after` or Ctrl+C cancels it. |
| `managed_orders.py` | Places a managed order (or takes an existing one) and executes it with a linked executing order: MKT `CQG TWAP`, or LMT at a better price than the managed order's limit. Reports the fills copied to the managed order and the links on both orders. See [Managed orders](#managed-orders). |
| `tests/` | Offline and online tests, see [Tests](#tests). |

## Connection settings

All the new samples take these options, which default to the settings at the top of each file and then to
environment variables:

| Option | Environment variable | Description |
|--------|----------------------|-------------|
| `--host` | `CQG_WEBAPI_HOST` | WebAPI server URL, default `wss://demoapi.cqg.com:443`. |
| `-u`, `--user` | `CQG_WEBAPI_USER` | WebAPI user name. |
| `-p`, `--password` | `CQG_WEBAPI_PASSWORD` | Password; prompted for if not set, so it stays out of shell history. |
| `-a`, `--account-id` | `CQG_WEBAPI_ACCOUNT_ID` | Account for orders, from your user's accounts report (see `account.py`). |
| `-m`, `--managed-account-id` | `CQG_WEBAPI_MANAGED_ACCOUNT_ID` | `managed_orders.py` only: the managed account. |
| `-s`, `--symbol` | | Symbol, default `ZUC`. `multileg_algo_order.py` takes `--symbol1` and `--symbol2` instead. |
| `-v`, `--verbose` | | Print every WebAPI message; the password is masked. |
| `--cancel-after SECONDS` | | Order samples: cancel the order this long after it is acknowledged. |

If `HTTPS_PROXY` is set, the connection is tunnelled through that HTTP proxy. Run any sample with `--help` for
all its options.

## Threading in the original samples

| Sample | Problem |
|--------|---------|
| `orders.py`, `algo_orders.py`, `algo_orders_with_tca.py` | `Thread(target=f(...))` calls `f` immediately on the main thread and starts a thread that does nothing; the order loop is `while True` and never exits, so the sample never logs off and only Ctrl+C ends it (which doesn't cancel the order). `algo_orders*.py` also use protocol version 2.87. |
| `real_time.py` | The subscribe function loops on receive forever, so the unsubscribe after "5 seconds" is never reached. |
| `trade_subscription.py` | `trade_snapshot_completions is not None` is always true, so it returns after the second message whether or not the snapshot is complete. |
| `meta.py`, `account.py`, `entitlements.py`, `session_info.py`, `algo_strategy.py` | Take the first message received as the reply; any other message arriving first is misread. |
| `bar_time.py`, `time_and_sales.py` | Stop after the first message instead of waiting for `is_report_complete`. |
| `logon.py` | `logoff()` concatenates the integer `logoff_reason` to a string, which raises `TypeError` when the server sends a text message. |

The `_new` samples replace the first two rows, where a sample hangs or never does what it says. They share
`webapi_session.py`, where one background thread, the `MessageRouter`, owns the connection:

- It is the only thread that reads from or writes to the WebSocket; the main thread queues messages and waits for
  the replies routed back to it.
- Replies are matched by request ID, subscription ID or order chain, so unrelated messages in between are skipped.
- Every wait for a reply has a timeout: a missing reply raises `TimeoutError` and a dropped connection raises
  `ConnectionError` instead of hanging. That includes connecting and logging on, which run on the main thread before
  the router starts: a server or proxy that accepts the connection but never answers raises `TimeoutError` after 30
  seconds. Following an order until it is filled has no time limit unless you pass `--cancel-after`; Ctrl+C cancels
  it.
- After logon the main thread never blocks in a socket read, so Ctrl+C works, also on Windows; the order samples
  cancel the order on Ctrl+C and wait for the cancel to be confirmed. If the cancel is rejected, interrupted by a
  second Ctrl+C, or the connection is lost while an order is live, they stop with a message that says the order may
  still be working.

## CQG ALGOBUILDER orders

Most CQG algos take a fixed list of `ALGO_CQG_*` parameters. An Algo Builder order works differently: it carries
the whole algo as a JSON definition, which is a tree of algo blocks. The algo server turns this tree into a running
algo order. `algo_builder_orders.py` composes:

```
UniformSlicer -> Peg -> Iceberg -> Limit
```

| Block         | What it does |
|---------------|--------------|
| UniformSlicer | Every `interval_in_seconds`, launches a slice of `order_size_override` contracts until the whole order is working, filled, or the duration ends. |
| Peg           | Works each slice `tick_offset` ticks from the best price and keeps that distance as the market moves away (but not toward). |
| Iceberg       | Shows at most `show_quantity` contracts of the pegged slice at a time. |
| Limit         | Native exchange limit order. Its price is set by the blocks above. |

Adjust the order and block settings (`order_qty`, `SLICE_*`, `PEG_*`, `ICEBERG_*`) at the top of the script, then:

```
python algo_builder_orders.py --user <user> --account-id <account_id> --symbol EP
```

Without a user name the sample only prints the JSON definition, so a composition can be checked without placing an
order. `-n`, `--name` sets the algo display name, shown as `CQG ALGOBUILDER(<name>)`.

### How the order is sent

| WebAPI `Order` field | Value |
|----------------------|-------|
| `algo_strategy`      | `CQG ALGOBUILDER` |
| `extra_attributes`   | One attribute: name `ALGO_CQG_json_definition`, value is the JSON definition string. |
| `order_type`         | `1` (MKT). CQG ALGOBUILDER orders must be MKT DAY because the algo blocks manage the prices. |
| `duration`           | `1` (DAY) |

The JSON definition sent with the sample's defaults:

```json
{"@type":"UniformSlicer","duration":{"max_duration_in_minutes":10.0},"interval_in_seconds":30,
 "order_size_override":5,"single_working_child_allowed":true,
 "child":{"@type":"Peg","tick_offset":2,"dont_retreat_with_market":true,
  "child":{"@type":"Iceberg","show_quantity":1,"pause_between_orders_ms":0,
   "child":{"@type":"Limit"}}},
 "@algo_template_name":"UniformSlicer -> Peg -> Iceberg"}
```

### JSON definition format

- Every node is a JSON object. `"@type"` is the algo name, which is the name of its parameters message
  (`UniformSlicer`, `Peg`, `Iceberg`).
- Parameters use the field names from the `.proto` files.
- Values use the protobuf JSON encoding. For example, timestamps are RFC 3339 UTC strings such as
  `"2026-10-28T14:30:00Z"`.
- Optional parameters can be left out; the server then uses its defaults. Required parameters must be set.
  For example, `Iceberg.show_quantity` is required.
- `"child"` holds the next block. In the protos it is typed as `google.protobuf.Struct`, meaning an arbitrary JSON
  object.
- The last block must be a native order. Here that is `{"@type": "Limit"}`.
- An optional top-level `"@algo_template_name"` gives the algo a display name. CQG front ends show it as
  `CQG ALGOBUILDER(<name>)`. The sample sets it to the block names, e.g. `UniformSlicer -> Peg -> Iceberg`;
  override it with `ALGO_NAME` or `--name`.

`AlgoBuilder.algo_definition.algo_node(params, child)` converts a filled parameters message into a node and
attaches the child node. It also rejects messages that are missing required parameters. Build the tree from the
leaf upwards:

```python
definition = native_order('Limit')
definition = algo_node(iceberg, definition)
definition = algo_node(peg, definition)
definition = algo_node(slicer, definition)
json_definition = to_json(definition, "My algo")  # name is optional, defaults to the block names
```

### Using other algo blocks

`AlgoParams` has a parameters message for every algo on the algo server. Any block whose message has a `child`
field can be used the same way. For example, `UniformSlicer -> Join -> Offset -> Limit`:

```python
from AlgoParams import JoinAlgo_pb2, OffsetAlgo_pb2

offset = OffsetAlgo_pb2.Offset()
offset.tick_offset = 1
join = JoinAlgo_pb2.Join()
join.join_threshold.absolute = 50  # QuantityMeasure: absolute or ratio

definition = algo_node(slicer, algo_node(join, algo_node(offset, native_order('Limit'))))
```

The comments in each `.proto` file describe its parameters, limits and requirements. Algos marked
`requires: multileg` work on multileg orders and can't be used as a block in a single-leg chain.

### Notes

- The protos are copies of the server definitions. Message names, field names and field numbers must stay identical
  to the server's; server-only annotations were removed.
- UniformSlicer does not support order modification, so cancel the order and place a new one instead.
- `order_size_override` (child size) must not exceed the order quantity, and `interval_in_seconds` must be greater
  than zero. Otherwise the order is rejected.

## Managed orders

Orders placed on a *managed account* are not sent to an exchange. They get the `MANAGED` order status and wait for
an order manager, who executes them with ordinary orders (outrights, algos, spreaders) on an execution account. The
legs of an executing order are *linked* to managed orders; the fills of a linked leg are copied to its managed order.

Managed orders were added in WebAPI protocol 2.303:

| WebAPI field | Meaning |
|--------------|---------|
| `Account.is_managed_account` | Orders placed on the account automatically get the `MANAGED` status. |
| `OrderStatus.Status.MANAGED` | A managed order, not sent to any exchange; it may be executed via other orders. |
| `Order.managed_order_link` | Set when placing an executing order: one `ManagedOrderLeg` per leg, with the leg's `node_path` (`/1` for an outright order), the managed order's `account_id` and its `managed_chain_order_id`. The server reports it on the executing order (`managed_order_legs`) and on the managed order (`executing_orders`, one per executing order). |
| `OrderStatus.remaining_qty_without_exec_orders` | Managed orders only: quantity not filled and not being worked by executing orders. |

Linking an outright executing order to a managed order:

```python
order.managed_order_link.managed_order_legs.add(node_path='/1', account_id=managed_account_id,
                                                managed_chain_order_id=managed_order_status.chain_order_id)
```

```
python managed_orders.py --user <user> --account-id <execution account> --managed-account-id <managed account> --symbol EP
python managed_orders.py ... --execution limit                 # LMT at the best price instead of CQG TWAP
python managed_orders.py ... --list                            # the MANAGED orders of the managed account
python managed_orders.py ... --managed-order-id <chain_order_id>   # execute an existing managed order
```

The server rejects a link to an unknown managed order with `Cannot set managed order link: invalid chain order ID.`
It does not check the executing order's price against the managed order's limit: on the demo server a MKT CQG TWAP
linked to a buy managed order with limit 7075 filled at 7077.75, and the fills were copied to the managed order. The
order manager is responsible for respecting the limit; the sample prints a note before placing a MKT executing order
and reports whether the managed order's average fill price is within its limit. Use `--execution limit` (or an algo
with a limit price) to stay within it.
The managed order the sample places is priced through the market (it is the worst price the managed order accepts),
so on an ordinary account it would fill at once. The sample therefore checks in the accounts report that
`--managed-account-id` is a managed account before placing anything. A managed order placed by the sample is
cancelled at the end if it isn't filled, unless `--keep-managed-order` is given.

## Tests

The tests use only the standard library. Run them from this folder:

```
python -m unittest discover -s tests -t .
```

- **Offline** (`test_algo_definition.py`, `test_algo_params.py`, `test_samples_offline.py`): check the JSON
  definitions and the `AlgoParams` messages, and run every new sample against a scripted fake server, covering
  fills, rejects, rejected cancels, Ctrl+C before and after the order is acknowledged, `--cancel-after`, a missing
  reply, a lost connection, a server or proxy that never answers the connection, a cleared best bid, unrelated
  messages arriving before a reply, an unknown symbol, and that `--verbose` never prints the password. For the
  multileg sample they also cover both legs' statuses in one message, a leg rejected after the other works, `ACTIVEAT`
  legs (not reported as accepted), a rejection while `--cancel-after` is waiting, a second Ctrl+C while cancelling,
  and legs filled or cancelled by the server. For managed orders they cover the link on the wire, the protocol
  version check, status names, TWAP and limit executions with fills copied to the managed order, an existing
  managed order, `--list`, an account that isn't managed (no order is placed), an existing order on another account,
  a rejected link, fills that are never copied, `--cancel-after`, `--keep-managed-order` and Ctrl+C. They take about
  a minute and a half.
- **Online** (`test_online.py`): run against a real server only when credentials are provided in environment
  variables; nothing is stored in the files. Without them these tests are skipped.

| Environment variable | Needed for |
|----------------------|------------|
| `CQG_WEBAPI_USER`, `CQG_WEBAPI_PASSWORD` | All online tests: logon, symbol resolution, CQG ALGOBUILDER definition, market data. |
| `CQG_WEBAPI_ACCOUNT_ID` | Account and CQG ALGOBUILDER entitlement checks, and order tests. |
| `CQG_WEBAPI_SYMBOL` | Symbol to use, default `EP`; CQG ALGOBUILDER must be enabled on it for the account. |
| `CQG_WEBAPI_HOST` | Server, default the demo server. |
| `CQG_WEBAPI_ALLOW_ORDERS=1` | Places a LMT order, a `CQG ARRIVALPRICE` LMT order and a CQG ALGOBUILDER order, all resting 40 ticks from the market, and cancels each of them. |
| `CQG_WEBAPI_ALLOW_FILLS=1` | Also places a 2-lot CQG ALGOBUILDER order that joins the market and checks that it fills, and a 1-lot `CQG ROLL` multileg order (buy `EPZ26`, sell `EPH27` unless `CQG_WEBAPI_ROLL_SYMBOLS=FRONT,BACK` is set) that is cancelled after 5 seconds if it hasn't filled. |
| `CQG_WEBAPI_MANAGED_ACCOUNT_ID` | A managed account: checks that the user sees it as managed. With `CQG_WEBAPI_ALLOW_FILLS=1`, also places managed buy orders on it and executes them from `CQG_WEBAPI_ACCOUNT_ID`: 2 lots with a 1-minute MKT `CQG TWAP`, and 1 lot (limit 4 ticks above the best ask) with a LMT order at the best ask; checks that the fills are copied to the managed order, at a better price than its limit for the second, and that both orders report the link. |

For example, in PowerShell:

```
$env:CQG_WEBAPI_USER = '<user>'; $env:CQG_WEBAPI_PASSWORD = '<password>'
$env:CQG_WEBAPI_ACCOUNT_ID = '<account_id>'; $env:CQG_WEBAPI_ALLOW_ORDERS = '1'
python -m unittest tests.test_online -v
```

Order tests need the market to be open. Outside trading hours an order may stay in a status other than `WORKING`
(such as `ACTIVEAT` or `SUSPENDED`); it is still cancelled. The fill tests leave positions on the accounts, and the
managed order tests buy on the managed account every run, so on a demo account with a daily loss limit new managed
orders are eventually rejected (`Delta daily loss limit has been reached`) until the position is closed or the limit
is reset.
The server limits how often a user can log on, and every sample logs on separately, so the online tests space their
logons out and retry when the server reports too frequent logons; a full run takes a minute or two.
