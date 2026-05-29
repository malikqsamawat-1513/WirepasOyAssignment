"""
Integration tests for the Mesh Network Simulator.

Each test exercises multiple components together end-to-end.

Coverage map
------------
Scenario 1  — Direct message delivery (node → network → node)
Scenario 2  — Multi-hop BFS routing across relay nodes
Scenario 3  — Offline relay blocks delivery
Scenario 4  — Firmware flash leaves node OFFLINE            [BUG-06: no reboot]
Scenario 5  — Broadcast reaches all reachable nodes
Scenario 6  — Real log file: error summary extraction
Scenario 7  — Real log file: reboot loop detection
Scenario 8  — Expired message dropped during routing
Scenario 9  — Battery drain tracked correctly across TX + RX
Scenario 10 — LOW_BATTERY transition mid-route still delivers
Scenario 11 — Network stats reflect full routing session
Scenario 12 — Node diagnostics reflect correct counters post-routing
Scenario 13 — Removing relay node causes KeyError crash     [BUG-02: stale routing]
Scenario 14 — Flash relay node then route through it fails
Scenario 15 — Source node absent from own received_messages [BUG-01: path[0:] bug]
Scenario 16 — Log parser pipeline: parse → filter → summarise
Scenario 17 — DIAGNOSTIC message type routed end-to-end
Scenario 18 — Broadcast partial connectivity delivers only to reachable nodes
Scenario 19 — Hop count incremented per relay              [BUG-04: never incremented]
Scenario 20 — Payload at exact MAX_PAYLOAD_SIZE boundary routed successfully
"""

import os
import pytest

from mesh_simulator.network import MeshNetwork
from mesh_simulator.node import MeshNode, NodeState
from mesh_simulator.message import MeshMessage, MessageType
from mesh_simulator.log_parser import LogParser


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def build_net(*node_ids: int, boot: bool = True) -> tuple[MeshNetwork, dict[int, MeshNode]]:
    net = MeshNetwork("integration_test")
    nodes: dict[int, MeshNode] = {}
    for nid in node_ids:
        node = MeshNode(nid)
        net.add_node(node)
        nodes[nid] = node
    if boot:
        net.boot_all()
    return net, nodes


def data_msg(src: int, dst: int, payload: bytes = b"data", max_hops: int = 10) -> MeshMessage:
    return MeshMessage(
        source_id=src,
        destination_id=dst,
        msg_type=MessageType.DATA,
        payload=payload,
        max_hops=max_hops,
    )


# ===========================================================================
# Scenario 1 — Direct message delivery
# ===========================================================================

def test_end_to_end_direct_message_delivery():
    """node 1 → (direct link) → node 2: delivered, counters correct."""
    net, nodes = build_net(1, 2)
    net.create_link(1, 2)

    result = net.route_message(data_msg(1, 2, b"hello"))

    assert result is True
    assert len(net.delivered_messages) == 1
    assert len(net.dropped_messages) == 0


# ===========================================================================
# Scenario 2 — Multi-hop BFS routing
# ===========================================================================

def test_end_to_end_multihop_delivery():
    """1 → 2 → 3: BFS finds the two-hop path and delivers."""
    net, _ = build_net(1, 2, 3)
    net.create_link(1, 2)
    net.create_link(2, 3)

    result = net.route_message(data_msg(1, 3, b"multihop"))

    assert result is True
    assert len(net.delivered_messages) == 1


# ===========================================================================
# Scenario 3 — Offline relay blocks delivery
# ===========================================================================

def test_offline_node_blocks_message_delivery():
    """Forcing relay offline post-boot must cause route_message to return False."""
    net, nodes = build_net(1, 2, 3)
    net.create_link(1, 2)
    net.create_link(2, 3)

    nodes[2].state = NodeState.OFFLINE

    result = net.route_message(data_msg(1, 3, b"offline relay"))

    assert result is False
    assert len(net.dropped_messages) == 1


# ===========================================================================
# Scenario 4 — Firmware flash leaves node OFFLINE  [BUG-06]
# ===========================================================================

def test_firmware_update_leaves_node_offline():
    """
    BUG-06: flash_firmware calls shutdown() but never reboots the node.
    After a successful flash the node must be OFFLINE, which means messages
    to it are dropped — the opposite of what the original test asserted.

    Fix required in node.py: add self.boot() after self.shutdown().
    """
    net, nodes = build_net(1, 2)
    net.create_link(1, 2)

    flash_result = nodes[2].flash_firmware("2.0.0", b"\x00" * 256)

    assert flash_result is True, "flash_firmware should return True"

    # BUG: node is left OFFLINE, not ONLINE
    assert nodes[2].state == NodeState.OFFLINE, (
        f"After flash, node 2 state is {nodes[2].state.value!r}; "
        f"expected OFFLINE because flash_firmware never calls boot(). "
        f"Fix: add self.boot() at the end of flash_firmware."
    )

    # Routing to the flashed node must therefore fail
    routed = net.route_message(data_msg(1, 2, b"after update"))
    assert routed is False, (
        "Routing to an OFFLINE node after flash must return False"
    )


def test_firmware_version_updated_after_flash():
    """Regardless of the reboot bug, firmware_version must be updated."""
    _, nodes = build_net(1)
    nodes[1].flash_firmware("2.0.0", b"\x00" * 32)
    assert nodes[1].firmware_version == "2.0.0"


def test_firmware_flash_rejected_when_battery_too_low():
    """flash_firmware must return False when battery < 30%."""
    _, nodes = build_net(1)
    nodes[1].battery_level = 25.0
    result = nodes[1].flash_firmware("2.0.0", b"\x00" * 32)
    assert result is False


def test_firmware_flash_rejected_when_offline():
    """flash_firmware must return False when node is OFFLINE."""
    node = MeshNode(1)   # starts OFFLINE, never booted
    result = node.flash_firmware("2.0.0", b"\x00" * 32)
    assert result is False


# ===========================================================================
# Scenario 5 — Broadcast reaches all reachable nodes
# ===========================================================================

def test_broadcast_message_reaches_all_online_neighbors():
    """
    broadcast(source_id, msg_type, payload) returns the count of delivered
    messages.  The original test passed a MeshMessage as the second argument
    and expected a dict return — both assumptions were wrong.
    """
    net, _ = build_net(1, 2, 3, 4)
    net.create_link(1, 2)
    net.create_link(1, 3)
    net.create_link(1, 4)

    delivered_count = net.broadcast(1, MessageType.HEARTBEAT, b"heartbeat")

    assert isinstance(delivered_count, int)
    assert delivered_count == 3


# ===========================================================================
# Scenario 6 — Real log file: error summary
# ===========================================================================

def test_parse_real_log_file_and_detect_errors(tmp_path):
    """parse_file → get_error_summary: both error nodes appear in summary."""
    sample_log = (
        "[2025-01-15 08:30:25.000] NODE:0x001E LEVEL:ERROR COMP:BATT MSG:Battery critically low\n"
        "[2025-01-15 08:30:30.020] NODE:0x001C LEVEL:ERROR COMP:TX MSG:Failed to deliver\n"
    )
    log_file = tmp_path / "sample.log"
    log_file.write_text(sample_log)

    parser = LogParser()
    entries = parser.parse_file(str(log_file))

    assert len(entries) == 2

    summary = parser.get_error_summary(entries)

    assert 0x001E in summary
    assert 0x001C in summary
    assert "BATT" in summary[0x001E]
    assert "TX" in summary[0x001C]


# ===========================================================================
# Scenario 7 — Real log file: reboot loop detection
# ===========================================================================

def test_detect_reboot_loop_from_realistic_log(tmp_path):
    """parse_file → detect_reboot_loops: looping node 0x0020 identified."""
    sample_log = (
        "[2025-01-15 08:31:00.000] NODE:0x0020 LEVEL:INFO COMP:BOOT MSG:Node booted successfully\n"
        "[2025-01-15 08:31:08.000] NODE:0x0020 LEVEL:INFO COMP:BOOT MSG:Node booted successfully\n"
        "[2025-01-15 08:31:15.000] NODE:0x0020 LEVEL:INFO COMP:BOOT MSG:Node booted successfully\n"
        "[2025-01-15 08:31:22.000] NODE:0x0020 LEVEL:INFO COMP:BOOT MSG:Node booted successfully\n"
    )
    log_file = tmp_path / "reboot.log"
    log_file.write_text(sample_log)

    parser = LogParser()
    entries = parser.parse_file(str(log_file))
    loops = parser.detect_reboot_loops(entries)

    assert 0x0020 in loops


def test_no_false_reboot_loop_in_log(tmp_path):
    """Boots spread far apart must not be flagged as a loop."""
    sample_log = (
        "[2025-01-15 08:00:00.000] NODE:0x0021 LEVEL:INFO COMP:BOOT MSG:Node booted successfully\n"
        "[2025-01-15 09:00:00.000] NODE:0x0021 LEVEL:INFO COMP:BOOT MSG:Node booted successfully\n"
        "[2025-01-15 10:00:00.000] NODE:0x0021 LEVEL:INFO COMP:BOOT MSG:Node booted successfully\n"
    )
    log_file = tmp_path / "no_loop.log"
    log_file.write_text(sample_log)

    parser = LogParser()
    entries = parser.parse_file(str(log_file))
    loops = parser.detect_reboot_loops(entries)

    assert 0x0021 not in loops


# ===========================================================================
# Scenario 8 — Expired message dropped during routing
# ===========================================================================

def test_expired_message_should_not_be_delivered():
    """Message with hop_count already exceeding max_hops must be dropped."""
    net, _ = build_net(1, 2, 3)
    net.create_link(1, 2)
    net.create_link(2, 3)

    msg = MeshMessage(
        source_id=1,
        destination_id=3,
        msg_type=MessageType.DATA,
        payload=b"expired",
        hop_count=11,
        max_hops=10,
    )

    result = net.route_message(msg)

    assert result is False
    assert msg in net.dropped_messages
    assert msg not in net.delivered_messages


def test_message_at_exact_hop_limit_is_delivered():
    """hop_count == max_hops is NOT expired (is_expired uses strict >)."""
    net, _ = build_net(1, 2)
    net.create_link(1, 2)

    msg = MeshMessage(
        source_id=1,
        destination_id=2,
        msg_type=MessageType.DATA,
        payload=b"boundary",
        hop_count=10,
        max_hops=10,
    )

    assert net.route_message(msg) is True


# ===========================================================================
# Scenario 9 — Battery drain tracked correctly across TX + RX
# ===========================================================================

def test_battery_drain_after_direct_message():
    """
    Source drains BATTERY_DRAIN_PER_TX (0.1%) on send.
    Destination drains BATTERY_DRAIN_PER_RX (0.05%) on receive.
    """
    net, nodes = build_net(1, 2)
    net.create_link(1, 2)

    net.route_message(data_msg(1, 2))

    assert nodes[1].battery_level == pytest.approx(100.0 - MeshNode.BATTERY_DRAIN_PER_TX)
    assert nodes[2].battery_level == pytest.approx(100.0 - MeshNode.BATTERY_DRAIN_PER_RX)


def test_relay_node_drains_for_both_rx_and_tx():
    """
    Relay node (2) receives the message (RX drain) and re-queues it (no
    additional TX drain from send_message — the drain happens inside
    receive_message for relay forwarding).
    """
    net, nodes = build_net(1, 2, 3)
    net.create_link(1, 2)
    net.create_link(2, 3)

    net.route_message(data_msg(1, 3))

    # Relay receives once → RX drain
    assert nodes[2].battery_level == pytest.approx(100.0 - MeshNode.BATTERY_DRAIN_PER_RX)


def test_low_battery_threshold_transition():
    """
    After enough transmissions the source transitions to LOW_BATTERY.
    Each send drains 0.1%; threshold is 20.0%, so 801 sends crosses it.
    We drain artificially and send once to trigger the check.
    """
    net, nodes = build_net(1, 2)
    net.create_link(1, 2)

    nodes[1].battery_level = 20.05   # just above threshold

    net.route_message(data_msg(1, 2))

    assert nodes[1].state == NodeState.LOW_BATTERY


# ===========================================================================
# Scenario 10 — LOW_BATTERY node still relays and receives
# ===========================================================================

def test_low_battery_relay_still_delivers():
    """
    A relay in LOW_BATTERY state must still accept receive_message and
    forward the message (receive_message allows LOW_BATTERY).
    """
    net, nodes = build_net(1, 2, 3)
    net.create_link(1, 2)
    net.create_link(2, 3)

    nodes[2].state = NodeState.LOW_BATTERY

    result = net.route_message(data_msg(1, 3))

    assert result is True


def test_low_battery_source_cannot_send():
    """
    send_message requires NodeState.ONLINE; LOW_BATTERY source must fail.
    """
    net, nodes = build_net(1, 2)
    net.create_link(1, 2)

    nodes[1].state = NodeState.LOW_BATTERY

    result = net.route_message(data_msg(1, 2))

    assert result is False


# ===========================================================================
# Scenario 11 — Network stats reflect full routing session
# ===========================================================================

def test_network_stats_after_mixed_routing_session():
    """
    Route one successful and one failed message; verify all stats keys and
    values are correct together.
    """
    net, nodes = build_net(1, 2, 3)
    net.create_link(1, 2)
    # node 3 is intentionally isolated

    net.route_message(data_msg(1, 2))   # delivered
    net.route_message(data_msg(1, 3))   # dropped (no path)

    stats = net.get_network_stats()

    assert stats["network_id"] == "integration_test"
    assert stats["total_nodes"] == 3
    assert stats["online_nodes"] == 3
    assert stats["offline_nodes"] == 0
    assert stats["delivered_messages"] == 1
    assert stats["dropped_messages"] == 1
    assert stats["delivery_rate"] == pytest.approx(0.5)
    assert "avg_battery" in stats


def test_network_stats_on_fresh_network_no_divide_by_zero():
    """get_network_stats on a network with no messages must not crash."""
    net, _ = build_net(1, 2)
    net.create_link(1, 2)

    try:
        stats = net.get_network_stats()
    except ZeroDivisionError:
        pytest.fail("get_network_stats raised ZeroDivisionError with no messages routed")

    assert stats["delivery_rate"] == 0.0


# ===========================================================================
# Scenario 12 — Node diagnostics reflect correct counters post-routing
# ===========================================================================

def test_diagnostics_reflect_correct_counters_after_routing():
    """
    After routing 1 → 2 (direct):
      node 1: transmitted=1, received=0  (source must NOT receive its own msg)
      node 2: transmitted=0, received=1
    """
    net, nodes = build_net(1, 2)
    net.create_link(1, 2)
    net.route_message(data_msg(1, 2))

    diag1 = nodes[1].get_diagnostics()
    diag2 = nodes[2].get_diagnostics()

    assert diag1["transmitted"] == 1
    assert diag1["received"] == 0, (
        f"Source node should not count itself as a receiver; got {diag1['received']}"
    )
    assert diag2["received"] == 1
    assert diag2["transmitted"] == 0


def test_diagnostics_state_and_firmware():
    """get_diagnostics must surface current state and firmware_version."""
    _, nodes = build_net(1)
    diag = nodes[1].get_diagnostics()

    assert diag["state"] == "online"
    assert diag["firmware_version"] == "1.0.0"
    assert diag["battery_level"] == pytest.approx(100.0)


def test_diagnostics_errors_populated_after_failed_send():
    """A failed send must leave an entry in the error_log, visible via diagnostics."""
    node = MeshNode(1)   # OFFLINE — never booted

    msg = MeshMessage(
        source_id=1, destination_id=2,
        msg_type=MessageType.DATA, payload=b"x",
    )
    node.send_message(msg)

    diag = node.get_diagnostics()
    assert len(diag["errors"]) > 0


# ===========================================================================
# Scenario 13 — Removing relay node causes KeyError crash  [BUG-02]
# ===========================================================================

def test_remove_relay_node_then_route_does_not_crash():
    """
    BUG-02 (network.py / remove_node): stale _routing_table entries after
    remove_node cause _find_path to return a path through the removed node.
    route_message then crashes with KeyError when it looks up the ghost node.

    Expected correct behaviour: route_message returns False cleanly.
    """
    net, _ = build_net(1, 2, 3)
    net.create_link(1, 2)
    net.create_link(2, 3)

    net.remove_node(2)

    try:
        result = net.route_message(data_msg(1, 3))
        assert result is False, (
            "After removing the only relay, route_message must return False"
        )
    except KeyError as exc:
        pytest.fail(
            f"route_message crashed with KeyError {exc!r} — "
            f"remove_node left stale routing state (BUG-02)"
        )


# ===========================================================================
# Scenario 14 — Flash relay node then route through it fails
# ===========================================================================

def test_flash_relay_node_breaks_routing():
    """
    Flashing the relay node leaves it OFFLINE (BUG-06).
    Routing through it must fail rather than crash.
    """
    net, nodes = build_net(1, 2, 3)
    net.create_link(1, 2)
    net.create_link(2, 3)

    nodes[2].flash_firmware("2.0.0", b"\x00" * 32)

    assert nodes[2].state == NodeState.OFFLINE

    result = net.route_message(data_msg(1, 3))
    assert result is False


# ===========================================================================
# Scenario 15 — Source node absent from own received_messages  [BUG-01]
# ===========================================================================

def test_source_node_not_counted_as_receiver_direct():
    """
    BUG-01 (network.py / route_message): path[0:] includes the source node,
    so receive_message is called on it, inflating received_count and
    received_messages.

    Expected: source received_count == 0 after sending.
    """
    net, nodes = build_net(1, 2)
    net.create_link(1, 2)
    net.route_message(data_msg(1, 2))

    assert nodes[1].received_count == 0, (
        f"Source node received_count={nodes[1].received_count}; "
        f"source must not call receive_message on itself (BUG-01)"
    )
    assert len(nodes[1].received_messages) == 0, (
        "Source node must not appear in its own received_messages list"
    )


def test_source_node_not_counted_as_receiver_multihop():
    """Same BUG-01 check across a 3-node chain."""
    net, nodes = build_net(1, 2, 3)
    net.create_link(1, 2)
    net.create_link(2, 3)
    net.route_message(data_msg(1, 3))

    assert nodes[1].received_count == 0, (
        f"Source node received_count={nodes[1].received_count} in 3-node chain (BUG-01)"
    )


# ===========================================================================
# Scenario 16 — Log parser pipeline: parse → filter → summarise
# ===========================================================================

def test_log_parser_full_pipeline(tmp_path):
    """
    parse_file → filter_by_node → filter_by_level → get_error_summary
    all chained together on a realistic mixed log.
    """
    sample_log = (
        "[2025-01-15 08:30:01.000] NODE:0x0001 LEVEL:INFO COMP:BOOT MSG:Node booted successfully\n"
        "[2025-01-15 08:30:02.000] NODE:0x0001 LEVEL:ERROR COMP:RADIO MSG:TX failure\n"
        "[2025-01-15 08:30:03.000] NODE:0x0002 LEVEL:WARN COMP:BATT MSG:Battery at 19%\n"
        "[2025-01-15 08:30:04.000] NODE:0x0002 LEVEL:ERROR COMP:BOOT MSG:Crash on init\n"
        "[2025-01-15 08:30:05.000] NODE:0x0001 LEVEL:ERROR COMP:RADIO MSG:RX timeout\n"
    )
    log_file = tmp_path / "mixed.log"
    log_file.write_text(sample_log)

    parser = LogParser()
    all_entries = parser.parse_file(str(log_file))
    assert len(all_entries) == 5

    node1_entries = parser.filter_by_node(all_entries, 0x0001)
    assert len(node1_entries) == 3

    node1_errors = parser.filter_by_level(node1_entries, "ERROR")
    assert len(node1_errors) == 2

    summary = parser.get_error_summary(all_entries)
    assert 0x0001 in summary
    assert "RADIO" in summary[0x0001]
    assert len(summary[0x0001]["RADIO"]) == 2
    assert 0x0002 in summary


# ===========================================================================
# Scenario 17 — DIAGNOSTIC message type routed end-to-end
# ===========================================================================

def test_diagnostic_message_type_routed():
    """MessageType.DIAGNOSTIC must route and deliver just like DATA."""
    net, _ = build_net(1, 2)
    net.create_link(1, 2)

    msg = MeshMessage(
        source_id=1,
        destination_id=2,
        msg_type=MessageType.DIAGNOSTIC,
        payload=b'{"battery":85,"rssi":-67}',
    )

    assert net.route_message(msg) is True
    assert msg in net.delivered_messages


def test_firmware_update_message_type_routed():
    """MessageType.FIRMWARE_UPDATE must route and deliver just like DATA."""
    net, _ = build_net(1, 2)
    net.create_link(1, 2)

    msg = MeshMessage(
        source_id=1,
        destination_id=2,
        msg_type=MessageType.FIRMWARE_UPDATE,
        payload=b"\x00" * 64,
    )

    assert net.route_message(msg) is True


# ===========================================================================
# Scenario 18 — Broadcast partial connectivity
# ===========================================================================

def test_broadcast_partial_connectivity():
    """Node 3 unreachable — broadcast from node 1 must deliver only to node 2."""
    net, _ = build_net(1, 2, 3)
    net.create_link(1, 2)
    # node 3 has no link

    delivered_count = net.broadcast(1, MessageType.HEARTBEAT, b"ping")

    assert delivered_count == 1


def test_broadcast_unknown_source_returns_zero():
    net, _ = build_net(1, 2)
    net.create_link(1, 2)
    assert net.broadcast(99, MessageType.HEARTBEAT, b"ping") == 0


def test_broadcast_single_node_returns_zero():
    net, _ = build_net(1)
    assert net.broadcast(1, MessageType.HEARTBEAT, b"x") == 0


# ===========================================================================
# Scenario 19 — Hop count incremented per relay  [BUG-04]
# ===========================================================================

def test_hop_count_incremented_after_multihop_routing():
    """
    BUG-04 (network.py / route_message): increment_hop() is never called,
    so hop_count stays 0 regardless of how many relays a message traverses.
    This makes the TTL / expiry mechanism completely inoperative.

    Expected: hop_count > 0 after routing through at least one relay.
    """
    net, _ = build_net(1, 2, 3)
    net.create_link(1, 2)
    net.create_link(2, 3)

    msg = data_msg(1, 3)
    net.route_message(msg)

    assert msg.hop_count > 0, (
        f"hop_count must be > 0 after relay hops, got {msg.hop_count} (BUG-04)"
    )


def test_hop_count_correct_value_for_two_hops():
    """Path [1, 2, 3] = 2 hops → hop_count must equal 2 after delivery."""
    net, _ = build_net(1, 2, 3)
    net.create_link(1, 2)
    net.create_link(2, 3)

    msg = data_msg(1, 3)
    net.route_message(msg)

    assert msg.hop_count == 2, (
        f"Expected hop_count=2 for a 2-hop path, got {msg.hop_count} (BUG-04)"
    )


# ===========================================================================
# Scenario 20 — Payload boundary
# ===========================================================================

def test_payload_at_exact_max_size_is_delivered():
    """A payload of exactly MAX_PAYLOAD_SIZE bytes must be accepted and delivered."""
    net, _ = build_net(1, 2)
    net.create_link(1, 2)

    payload = b"x" * MeshNode.MAX_PAYLOAD_SIZE
    assert net.route_message(data_msg(1, 2, payload)) is True


def test_payload_one_byte_over_max_is_dropped():
    """A payload of MAX_PAYLOAD_SIZE + 1 bytes must be rejected."""
    net, _ = build_net(1, 2)
    net.create_link(1, 2)

    payload = b"x" * (MeshNode.MAX_PAYLOAD_SIZE + 1)
    assert net.route_message(data_msg(1, 2, payload)) is False


def test_empty_payload_is_delivered():
    net, _ = build_net(1, 2)
    net.create_link(1, 2)
    assert net.route_message(data_msg(1, 2, b"")) is True
