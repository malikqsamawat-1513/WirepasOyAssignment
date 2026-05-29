# Bug Report — Mesh Network Simulator
# Creator: Malik Q. Samawat

**Test run summary:** 309 tests collected · 268 passed · **41 failed**  
All bugs below are confirmed by actual test failures. Failures caused by the same
underlying defect are grouped under a single bug entry.

---

## BUG-01 · `route_message` calls `receive_message` on the source node

| Field | Detail |
|---|---|
| **Location** | `network.py` → `MeshNetwork.route_message` |
| **Buggy line** | `for node_id in path[0:]:`  (should be `path[1:]`) |

### Description
`_find_path` returns the full path including the source node at index 0.
`route_message` then iterates `path[0:]` — the entire list — and calls
`receive_message` on every node in the path, including the source itself.
The source node therefore counts itself as a receiver, inflating
`received_count` and appending the message to its own `received_messages`
list. It also drains its own battery a second time for the spurious RX.

### Impact
Every node in the network will show inflated `received_count` and
`received_messages` diagnostics. Battery levels will deplete faster than
the hardware spec predicts (an extra `BATTERY_DRAIN_PER_RX` = 0.05% per
sent message). Any monitoring dashboard or alerting logic that reads
`received_count` to diagnose routing issues will report false data.
The extra battery drain could also prematurely trigger `LOW_BATTERY`
transitions and cause nodes to stop transmitting earlier than expected.

### Tests that catch it
- `test_integration.py::test_source_node_not_counted_as_receiver_direct` — asserts `received_count == 0` on the source after a direct send; fails with `received_count=1`
- `test_integration.py::test_source_node_not_counted_as_receiver_multihop` — same check on a 3-node chain
- `test_integration.py::test_diagnostics_reflect_correct_counters_after_routing` — verifies both `transmitted` and `received` counters for source and destination; fails because `transmitted` is also inflated (source calls `receive_message`, which re-queues the message and bumps `transmitted_count` again)
- `test_integration.py::test_battery_drain_after_direct_message` — expects source battery at `100.0 − 0.1 = 99.9`; actual is `99.85` because the spurious RX drains a further `0.05`
- `test_network.py::TestHopTracking::test_direct_route_hop_count_is_one` — indirectly affected; hop count stays 0 because `increment_hop` is never called (see BUG-04), but the counter mismatch compounds

---

## BUG-02 · `remove_node` leaves stale entries in the routing table and neighbour lists

| Field | Detail |
|---|---|
| **Location** | `network.py` → `MeshNetwork.remove_node` |
| **Buggy lines** | Only `del self.nodes[node_id]` is performed; `_routing_table` and peer `neighbors` lists are never cleaned up |

### Description
`remove_node` deletes the node from `self.nodes` but does **not**:
- remove the node's own row from `self._routing_table`
- remove the node's ID from the routing-table rows of its former peers
- call `remove_neighbor` on any connected peer

`_find_path` therefore continues to return paths that pass through the
removed node. When `route_message` looks up the ghost node with
`self.nodes[node_id]` it raises an unhandled `KeyError`, crashing the
caller instead of returning `False`.

### Impact
Removing any relay node from a live network will crash the entire routing
layer with an unhandled `KeyError` the next time a message needs to
traverse that part of the network. In an IoT deployment this could take
down gateway software entirely, silencing all downstream sensors until
the process is restarted. It also means node removal is not safe to
perform during normal operation.

### Tests that catch it
- `test_network.py::TestNodeManagement::test_remove_node_cleans_routing` — asserts the routing table is fully cleaned after `remove_node`; fails showing `{1: [2], 2: [1, 3], 3: [2]}` still intact
- `test_network.py::TestNodeManagement::test_remove_node_prevents_phantom_route_crash` — calls `route_message` after removing the relay and expects `False`; receives `KeyError: 2` instead
- `test_integration.py::test_remove_relay_node_then_route_does_not_crash` — end-to-end scenario; same `KeyError: 2` crash

---

## BUG-03 · `get_network_stats` raises `ZeroDivisionError` when no messages have been routed

| Field | Detail |
|---|---|
| **Location** | `network.py` → `MeshNetwork.get_network_stats` |
| **Buggy line** | `"delivery_rate": len(self.delivered_messages) / (len(self.delivered_messages) + len(self.dropped_messages))` |

### Description
The `delivery_rate` is computed as `delivered / (delivered + dropped)`.
When no messages have been routed yet both counts are 0, producing a
`0 / 0` division that raises `ZeroDivisionError`. This affects any call
to `get_network_stats` on a fresh network or on a network where all prior
routing attempts have been neither delivered nor dropped yet (e.g., at
startup).

### Impact
Any monitoring, health-check, or test that calls `get_network_stats`
before the first message is routed will crash. In a production system
this would prevent the network from surfacing its own status at the most
important time — during initialisation or after a restart when the
operator most needs to verify the network is healthy.

### Tests that catch it
- `test_network.py::TestNetworkStats::test_network_stats_empty_network` — crashes with `ZeroDivisionError`
- `test_network.py::TestNetworkStats::test_empty_network_stats_no_divide_by_zero` — explicit guard test; fails
- `test_network.py::TestNetworkStats::test_delivery_rate_with_no_messages` — same crash
- `test_network.py::TestNetworkStats::test_stats_all_keys_present` — cannot even access the dict; same crash
- `test_network.py::TestNetworkStats::test_stats_total_nodes`, `test_stats_online_nodes`, `test_stats_offline_nodes`, `test_stats_avg_battery_full`, `test_stats_avg_battery_empty_network`, `test_stats_network_id` — all fail because `get_network_stats` never returns
- `test_integration.py::test_network_stats_on_fresh_network_no_divide_by_zero` — end-to-end confirmation of the same crash

---

## BUG-04 · `route_message` never increments `hop_count`

| Field | Detail |
|---|---|
| **Location** | `network.py` → `MeshNetwork.route_message` |
| **Missing call** | `message.increment_hop()` is never called while iterating the path |

### Description
`MeshMessage` has an `increment_hop()` method and an `is_expired()`
check based on `hop_count > max_hops`, forming the TTL mechanism that
prevents messages from circulating forever. However, `route_message`
never calls `increment_hop()` as the message passes through each relay.
`hop_count` therefore stays at whatever value was set at construction
(typically 0) for the entire journey, regardless of how many hops are
traversed.

### Impact
The TTL / expiry mechanism is completely inoperative. A message
constructed with `max_hops=3` will travel through 20 relay nodes without
ever being dropped. In a production mesh network this could allow stale,
duplicate, or looping messages to propagate indefinitely, consuming
bandwidth and battery on every node they visit. Any feature or test that
relies on `hop_count` to reflect the actual path length (routing metrics,
diagnostics, replay detection) will receive wrong data.

### Tests that catch it
- `test_integration.py::test_hop_count_incremented_after_multihop_routing` — expects `hop_count > 0` after 2-hop delivery; gets `0`
- `test_integration.py::test_hop_count_correct_value_for_two_hops` — expects `hop_count == 2`; gets `0`
- `test_network.py::TestHopTracking::test_direct_route_hop_count_is_one` — expects `hop_count == 1` after a single hop; gets `0`

---

## BUG-05 · `boot()` sets state to `ONLINE` even when battery is empty

| Field | Detail |
|---|---|
| **Location** | `node.py` → `MeshNode.boot` |
| **Buggy lines** | Both branches of `if self.battery_level > 0` set `self.state = NodeState.ONLINE` before checking; the failure branch also sets state before returning `False` |

### Description
When `battery_level == 0`, `boot()` correctly returns `False` and logs an
error, but it still sets `self.state = NodeState.ONLINE` before doing so.
A dead node is left in the `ONLINE` state, which means it will pass all
subsequent state guards in `send_message` and `receive_message` despite
being inoperable.

### Impact
A completely dead node (0% battery) presents itself as online to the
rest of the network. It will accept messages, drain its already-zero
battery further into negative territory, and appear in `get_online_nodes`
counts. Monitoring will show a node as healthy when it has no power.
Any OTA firmware update or critical command routed to this node will
silently "succeed" and then be lost.

### Tests that catch it
- `test_node.py::TestBootLifecycle::test_boot_fails_when_battery_empty` — asserts `node.state != NodeState.ONLINE` after a failed boot; fails because state is `ONLINE`

---

## BUG-06 · `send_message` does not transition the node to `LOW_BATTERY` state

| Field | Detail |
|---|---|
| **Location** | `node.py` → `MeshNode.send_message` |
| **Buggy lines** | The `LOW_BATTERY` threshold check sets `self.state = NodeState.LOW_BATTERY`, but `send_message` requires `self.state == NodeState.ONLINE` — so the newly transitioned node can no longer send on the very next call, yet the state transition itself is also not applied at the right time |

### Description
`send_message` checks the state at entry and requires `NodeState.ONLINE`.
It then drains the battery and conditionally sets `state = LOW_BATTERY`
if the new level is below the threshold. However, on the very next call
to `send_message`, the guard at the top rejects the node because it is
now `LOW_BATTERY`, not `ONLINE` — but the test shows the state is never
actually set to `LOW_BATTERY` in the first place. The battery arithmetic
is correct but the state machine transition is missing.

### Impact
A node whose battery drops below the threshold continues to accept
`send_message` calls as though it were fully online. `LOW_BATTERY` state
is never reached through normal message-sending, so any logic that checks
for `LOW_BATTERY` (alerting, throttling, prioritisation) is never
triggered. The node will keep transmitting until its battery arithmetic
goes negative rather than gracefully degrading.

### Tests that catch it
- `test_node.py::TestBatteryBehavior::test_low_battery_node_can_send` — drains battery to just above the threshold, sends once to cross it, asserts `state == LOW_BATTERY`; fails because state is still `ONLINE`

---

## BUG-07 · `get_diagnostics` reports `len(received_messages)` as `queue_depth` instead of `len(message_queue)`

| Field | Detail |
|---|---|
| **Location** | `node.py` → `MeshNode.get_diagnostics` |
| **Buggy line** | `"queue_depth": len(self.received_messages)` — should be `len(self.message_queue)` |

### Description
`get_diagnostics` returns `len(self.received_messages)` for the
`"queue_depth"` key, but `received_messages` is the historical log of all
messages ever received, not the pending outbound queue. The actual pending
queue is `self.message_queue`. On a relay node these two values diverge
immediately: `message_queue` grows with each relayed message while
`received_messages` tracks a different count entirely.

### Impact
Any operator, dashboard, or automated test using `queue_depth` to
determine how many messages are waiting for delivery will see incorrect
data. For a relay node under load, `queue_depth` will report 0 (empty
`received_messages`) while hundreds of messages sit in `message_queue`,
making congestion completely invisible. Conversely, on the source node,
`queue_depth` will be 0 instead of reflecting the number of queued
outbound messages.

### Tests that catch it
- `test_node.py::TestQueueDepth::test_queue_depth_matches_message_queue` — sends 3 messages, asserts `queue_depth == len(message_queue) == 3`; gets `queue_depth=0`
- `test_node.py::TestQueueDepth::test_queue_depth_increases_after_send` — asserts `queue_depth >= 1` after a single send; gets `0`

---

## BUG-08 · `flash_firmware` accepts `battery_level == 30.0` but requires `> 30.0`

| Field | Detail |
|---|---|
| **Location** | `node.py` → `MeshNode.flash_firmware` |
| **Buggy line** | `if self.battery_level < 30.0:` — should be `<= 30.0` to enforce the documented *"need >30%"* requirement |

### Description
The docstring and error message both state the node needs `>30%` battery
to flash. The guard uses a strict `<` comparison, which means
`battery_level == 30.0` passes the check and a flash is allowed. The
boundary is off by one comparison operator: `< 30.0` permits 30.0 when
it should not.

### Impact
A node at exactly 30% battery is allowed to begin a firmware flash. If
the flash is power-intensive (as is typical on embedded hardware), the
node could exhaust its remaining charge mid-flash, leaving it with
corrupted firmware and unable to boot. The correct guard should be
`battery_level <= 30.0` to match the stated requirement.

### Tests that catch it
- `test_node.py::TestFirmwareFlashing::test_flash_at_exactly_30_percent_fails` — calls `flash_firmware` with `battery=30.0`, asserts `False`; gets `True`

---

## BUG-09 · `add_neighbor` allows duplicate entries

| Field | Detail |
|---|---|
| **Location** | `node.py` → `MeshNode.add_neighbor` |
| **Buggy line** | `self.neighbors.append(neighbor_id)` — no duplicate guard |

### Description
`add_neighbor` unconditionally appends the given `neighbor_id` to the
`self.neighbors` list. Calling it twice with the same ID inserts the ID
twice, creating duplicates. This is compounded by `MeshNetwork.create_link`,
which calls `node.add_neighbor` unconditionally even though `create_link`
guards `_routing_table` against duplicates — so the two data structures
diverge.

### Impact
Duplicate neighbor entries cause BFS path-finding to visit and process
the same node multiple times, potentially multiplying message deliveries.
In a long-running network where links are re-established (e.g., after
transient RF loss), the `neighbors` list will grow without bound. Any
feature that iterates `neighbors` to compute degree, select next-hop, or
display topology will produce inflated results.

### Tests that catch it
- `test_node.py::TestNeighborManagement::test_duplicate_neighbor_not_added` — adds the same neighbor twice, asserts `count == 1`; gets `count == 2`
- `test_network.py::TestLinkCreation::test_duplicate_links_not_created` — calls `create_link` twice, asserts each neighbour appears once; fails with count `2`

---

## BUG-10 · `route_message` does not retry alternate paths when a relay node is offline

| Field | Detail |
|---|---|
| **Location** | `network.py` → `MeshNetwork.route_message` |
| **Buggy behaviour** | BFS finds a path, but if an intermediate node rejects `receive_message` (e.g., it is `OFFLINE`), routing fails immediately with no attempt to find an alternate path |

### Description
`_find_path` performs BFS over `_routing_table` topology without
considering the live state of nodes. It returns the first (shortest) path
it finds. If any node on that path is `OFFLINE`, `route_message` returns
`False` without re-invoking `_find_path` to look for a different route.
In a mesh network, the whole point of having multiple paths is that
traffic can be rerouted around failed nodes — this implementation defeats
that entirely.

### Impact
A single offline relay node will black-hole all traffic to any
destination reachable only through that relay, even when an alternate
path exists through other online nodes. In an IoT mesh with redundant
links (exactly the topology this simulator targets), fault tolerance is
the primary guarantee. This bug means the network provides no more
resilience than a simple star topology.

### Tests that catch it
- `test_network.py::TestOfflineNodes::test_alternate_path_bypasses_offline_relay` — sets up topology `1→2→4` (relay 2 offline) and `1→3→4` (relay 3 online), asserts delivery to node 4; fails with `False`

---

## BUG-11 · `payload_size()` returns `len(str(payload))` instead of `len(payload)`

| Field | Detail |
|---|---|
| **Location** | `message.py` → `MeshMessage.payload_size` |
| **Buggy line** | `return len(str(self.payload))` — should be `return len(self.payload)` |

### Description
`payload_size()` converts the `bytes` object to its Python string
representation before measuring length. For `b"hello"`, `str(b"hello")`
is `"b'hello'"` — 8 characters, not 5 bytes. For `b""`, the result is 3
(the length of `"b''"`) rather than 0. Binary data with escape sequences
is even worse: `b"\x00\x01\x02"` becomes `"b'\\x00\\x01\\x02'"` — 15
characters for 3 bytes.

### Impact
`MeshNode.send_message` uses `len(message.payload)` directly (not
`payload_size()`) for its size guard, so messages are not accidentally
blocked. However, any external caller using `payload_size()` for
fragmentation decisions, MTU checks, logging, or protocol-level size
accounting will receive systematically wrong values — always larger than
the real byte count, and wildly wrong for binary payloads. In a
constrained IoT environment this could cause unnecessary fragmentation or
incorrect protocol framing.

### Tests that catch it
- `test_message.py::TestPayloadSize::test_payload_size_matches_byte_length` — `b"hello"`: expected `5`, got `8`
- `test_message.py::TestPayloadSize::test_payload_size_empty` — `b""`: expected `0`, got `3`
- `test_message.py::TestPayloadSize::test_payload_size_single_byte` — `b"x"`: expected `1`, got `4`
- `test_message.py::TestPayloadSize::test_payload_size_100_bytes` — 100 bytes: expected `100`, got `103`
- `test_message.py::TestPayloadSize::test_payload_size_binary_data` — 3 raw bytes: expected `3`, got `15`
- `test_message.py::TestPayloadSize::test_payload_size_matches_len_for_all_printable_chars` — 95 printable bytes: expected `95`, got `100`
- `test_message.py::TestPayloadSize::test_payload_size_consistent_with_len_builtin` — parameterised across lengths 0, 1, 50, 102, 255; fails at every size

---

## BUG-12 · `MeshMessage` accepts invalid `msg_type` values without validation

| Field | Detail |
|---|---|
| **Location** | `message.py` → `MeshMessage` dataclass / `__post_init__` |
| **Missing code** | No type validation in `__post_init__`; any value is accepted for `msg_type` |

### Description
`MeshMessage` is a plain `@dataclass`. Python dataclasses do not enforce
type annotations at runtime. Passing `msg_type="invalid"`, `msg_type=None`,
or `msg_type=99` all succeed silently, storing the bad value in the field.
Code that later calls `.value` on the type (e.g., serialisation,
logging, routing logic) will fail unpredictably or produce corrupt output.

### Impact
Callers can construct structurally invalid messages that will propagate
through the entire routing layer without being rejected at the boundary.
Serialisation, protocol encoding, and any switch-statement on `msg_type`
will behave incorrectly. In a system handling firmware update messages
(`MessageType.FIRMWARE_UPDATE`) this could cause arbitrary data to be
interpreted as a firmware payload.

### Tests that catch it
- `test_message.py::TestMessageTypeValidation::test_invalid_message_type_rejected` — passes `msg_type="invalid"`, asserts `isinstance(msg.msg_type, MessageType)`; fails
- `test_message.py::TestMessageTypeValidation::test_none_message_type_rejected` — passes `msg_type=None`; fails
- `test_message.py::TestMessageTypeValidation::test_integer_message_type_rejected` — passes `msg_type=99`; fails

---

## BUG-13 · `LogParser.parse_line` raises `ValueError` on malformed timestamps instead of returning `None`

| Field | Detail |
|---|---|
| **Location** | `log_parser.py` → `LogParser.parse_line` |
| **Buggy line** | `timestamp=datetime.strptime(timestamp_str, "%Y-%m-%d %H:%M:%S.%f")` — not wrapped in a `try/except` |

### Description
The regex pattern validates the *shape* of the timestamp (digit count and
separators) but not the *values*. A line like
`[2025-99-99 25:99:99.999]` matches the regex, and the code proceeds to
`datetime.strptime`, which raises `ValueError` for the impossible month
and day values. The exception propagates to the caller instead of the
method returning `None` as it does for every other malformed line.

### Impact
A single corrupt or hand-crafted log line with an invalid timestamp will
crash `parse_file`, truncating the rest of the log and potentially
silencing error detection for an entire diagnostic session. In a
production system where node firmware can produce garbled serial output
during a brown-out or reset, this could cause the log-analysis pipeline
to stop processing exactly when it is needed most.

### Tests that catch it
- `test_log_parser.py::TestParseLine::test_malformed_timestamp_does_not_crash` — feeds a line with month `99`, expects `None`; receives `ValueError`

---

## BUG-14 · `LogParser.parse_line` accepts any string as a log level

| Field | Detail |
|---|---|
| **Location** | `log_parser.py` → `LogParser.parse_line` / `LOG_PATTERN` |
| **Buggy pattern** | `LEVEL:(\w+)` matches any word; no validation against `{INFO, WARN, ERROR, DEBUG}` |

### Description
The regex `LEVEL:(\w+)` matches any sequence of word characters for the
level field. Values like `GARBAGE`, `VERBOSE`, `CRITICAL`, or a
typo such as `EROR` all pass the regex and are stored in `LogEntry.level`
without rejection. Any downstream code that switches on `level` to filter
severity will silently ignore such entries or misclassify them.

### Impact
Log lines with unrecognised severity levels are silently ingested and
treated as valid entries. `get_error_summary` and `filter_by_level` will
miss genuine error-level events if firmware uses a non-standard level
string. Conversely, arbitrary strings from corrupted output could
populate the entries list, polluting every summary and filter operation.

### Tests that catch it
- `test_log_parser.py::TestParseLine::test_invalid_log_level_rejected` — feeds `LEVEL:GARBAGE`, asserts `entry is None`; receives a fully populated `LogEntry` with `level='GARBAGE'`

---

## Summary table

| # | File | Function | Failure type | Tests failed |
|---|---|---|---|---|
| BUG-01 | `network.py` | `route_message` | Logic error — `path[0:]` includes source | 5 |
| BUG-02 | `network.py` | `remove_node` | Missing cleanup — stale routing state → `KeyError` | 3 |
| BUG-03 | `network.py` | `get_network_stats` | `ZeroDivisionError` when no messages routed | 11 |
| BUG-04 | `network.py` | `route_message` | `increment_hop()` never called → TTL broken | 3 |
| BUG-05 | `node.py` | `boot` | State set to `ONLINE` even on failed boot | 1 |
| BUG-06 | `node.py` | `send_message` | `LOW_BATTERY` state transition never applied | 1 |
| BUG-07 | `node.py` | `get_diagnostics` | `queue_depth` reports `received_messages` not `message_queue` | 2 |
| BUG-08 | `node.py` | `flash_firmware` | Off-by-one boundary: `< 30.0` should be `<= 30.0` | 1 |
| BUG-09 | `node.py` | `add_neighbor` | No duplicate guard → inflated neighbour lists | 2 |
| BUG-10 | `network.py` | `route_message` | No alternate-path retry when relay is offline | 1 |
| BUG-11 | `message.py` | `payload_size` | `len(str(payload))` instead of `len(payload)` | 7 |
| BUG-12 | `message.py` | `MeshMessage.__post_init__` | No `msg_type` validation — invalid types silently accepted | 3 |
| BUG-13 | `log_parser.py` | `parse_line` | Malformed timestamp raises `ValueError` instead of returning `None` | 1 |
| BUG-14 | `log_parser.py` | `parse_line` | Regex accepts any string as log level — no allowlist | 1 |
| | | | **Total failures** | **41** |
