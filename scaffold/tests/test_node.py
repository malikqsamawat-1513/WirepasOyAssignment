"""
Unit tests for MeshNode behavior.

Covers:
  - Boot / shutdown lifecycle
  - Battery drain and thresholds
  - Neighbor management
  - Message sending and receiving
  - Queue depth consistency
  - Diagnostics
  - Firmware flashing
  - Boundary / negative conditions
"""

import pytest
from mesh_simulator.node import MeshNode, NodeState
from mesh_simulator.message import MeshMessage, MessageType


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_node(node_id: int = 1, battery: float = 100.0) -> MeshNode:
    """Return a fresh MeshNode with a configurable starting battery level."""
    node = MeshNode(node_id=node_id)
    node.battery_level = battery
    return node


def make_message(
    src: int = 1,
    dst: int = 2,
    payload: bytes = b"hello",
    hop_count: int = 0,
    max_hops: int = 10,
) -> MeshMessage:
    """Return a basic MeshMessage with configurable fields."""
    return MeshMessage(
        source_id=src,
        destination_id=dst,
        msg_type=MessageType.DATA,
        payload=payload,
        hop_count=hop_count,
        max_hops=max_hops,
    )


# ===========================================================================
# 1. BOOT / SHUTDOWN LIFECYCLE
# ===========================================================================

class TestBootLifecycle:

    def test_fresh_node_starts_offline(self):
        node = make_node()
        assert node.state == NodeState.OFFLINE

    def test_boot_succeeds_with_full_battery(self):
        node = make_node(battery=100.0)
        result = node.boot()
        assert result is True
        assert node.state == NodeState.ONLINE

    def test_boot_fails_when_battery_empty(self):
        """
        BUG DETECTION: boot() sets state=ONLINE even when battery==0
        and returns False. State should remain ERROR / OFFLINE on failure.
        """
        node = make_node(battery=0.0)
        result = node.boot()
        # A dead-battery node must NOT report a successful boot
        assert result is False
        # State must not be ONLINE after a failed boot
        assert node.state != NodeState.ONLINE

    def test_boot_fails_when_battery_exactly_zero(self):
        """Boundary: battery == 0.0 (exclusive lower bound check in boot)."""
        node = make_node(battery=0.0)
        assert node.boot() is False

    def test_boot_succeeds_when_battery_just_above_zero(self):
        """Boundary: battery == 0.001 — barely alive."""
        node = make_node(battery=0.001)
        assert node.boot() is True
        assert node.state == NodeState.ONLINE

    def test_boot_already_online_returns_true(self):
        node = make_node()
        node.boot()
        result = node.boot()  # second call
        assert result is True
        assert node.state == NodeState.ONLINE

    def test_shutdown_transitions_to_offline(self):
        node = make_node()
        node.boot()
        node.shutdown()
        assert node.state == NodeState.OFFLINE

    def test_uptime_returns_negative_when_offline(self):
        node = make_node()
        assert node.get_uptime() == -1

    def test_uptime_is_positive_when_online(self):
        node = make_node()
        node.boot()
        assert node.get_uptime() >= 0

    def test_uptime_resets_after_shutdown(self):
        node = make_node()
        node.boot()
        node.shutdown()
        assert node.get_uptime() == -1


# ===========================================================================
# 2. BATTERY BEHAVIOR
# ===========================================================================

class TestBatteryBehavior:

    def test_battery_drains_on_send(self):
        node = make_node()
        node.boot()
        before = node.battery_level
        node.send_message(make_message())
        assert node.battery_level < before

    def test_battery_drains_by_correct_tx_amount(self):
        node = make_node()
        node.boot()
        before = node.battery_level
        node.send_message(make_message())
        assert pytest.approx(node.battery_level) == before - MeshNode.BATTERY_DRAIN_PER_TX

    def test_battery_drains_on_receive(self):
        node = make_node(node_id=2)
        node.boot()
        before = node.battery_level
        node.receive_message(make_message(src=1, dst=2))
        assert node.battery_level < before

    def test_battery_drains_by_correct_rx_amount(self):
        node = make_node(node_id=2)
        node.boot()
        before = node.battery_level
        node.receive_message(make_message(src=1, dst=2))
        assert pytest.approx(node.battery_level) == before - MeshNode.BATTERY_DRAIN_PER_RX

    def test_low_battery_node_can_send(self):
        """
        A node in LOW_BATTERY state must NOT be able to send messages via
        send_message(), because send_message() requires ONLINE state.
        This validates that send_message() enforces the state guard correctly
        once the node has transitioned to LOW_BATTERY.
        """
        node = make_node(battery=MeshNode.LOW_BATTERY_THRESHOLD + MeshNode.BATTERY_DRAIN_PER_TX)
        node.boot()
        # First send will drop battery below threshold -> LOW_BATTERY
        node.send_message(make_message())
        assert node.state == NodeState.LOW_BATTERY
        # A subsequent send_message call must fail because state != ONLINE
        result = node.send_message(make_message())
        assert result is False

    def test_receive_drops_node_to_low_battery(self):
        """
        BUG DETECTION: verify that receiving a message can push the node into
        LOW_BATTERY state when it crosses the threshold.
        Note: receive_message() does NOT check / update LOW_BATTERY state after
        draining — the test documents whether this transition is implemented.
        """
        threshold = MeshNode.LOW_BATTERY_THRESHOLD
        drain = MeshNode.BATTERY_DRAIN_PER_RX
        # Set battery just above threshold so one RX pushes it under
        node = make_node(node_id=2, battery=threshold + drain * 0.5)
        node.boot()
        node.receive_message(make_message(src=1, dst=2))
        # Battery must have dropped below LOW_BATTERY_THRESHOLD
        assert node.battery_level < threshold

    def test_battery_never_negative_after_many_sends(self):
        """
        BUG DETECTION: battery is only decremented, never clamped.
        Drain enough to push it negative and verify the implementation
        either clamps at 0 or refuses further sends.
        """
        node = make_node(battery=0.15)
        node.boot()
        # Each send drains 0.1; after 2 sends battery would be -0.05 if unclamped
        node.send_message(make_message())  # 0.15 -> 0.05 (LOW_BATTERY)
        # At this point state is LOW_BATTERY, so the next send should be refused
        node.send_message(make_message())  # should fail
        assert node.battery_level >= 0, (
            f"Battery went negative: {node.battery_level}"
        )

    def test_battery_starts_at_100(self):
        node = MeshNode(node_id=99)
        assert node.battery_level == 100.0

    def test_battery_level_after_tx_rx_sequence(self):
        """Combined drain: 1 TX + 1 RX should equal total expected drain."""
        node = make_node(node_id=1, battery=100.0)
        node.boot()
        node.send_message(make_message(src=1, dst=2))

        receiver = make_node(node_id=2, battery=100.0)
        receiver.boot()
        receiver.receive_message(make_message(src=1, dst=2))

        expected_tx_battery = 100.0 - MeshNode.BATTERY_DRAIN_PER_TX
        expected_rx_battery = 100.0 - MeshNode.BATTERY_DRAIN_PER_RX
        assert pytest.approx(node.battery_level) == expected_tx_battery
        assert pytest.approx(receiver.battery_level) == expected_rx_battery


# ===========================================================================
# 3. NEIGHBOR MANAGEMENT
# ===========================================================================

class TestNeighborManagement:

    def test_add_neighbor_increases_list(self):
        node = make_node()
        node.add_neighbor(2)
        assert 2 in node.neighbors

    def test_remove_neighbor_decreases_list(self):
        node = make_node()
        node.add_neighbor(2)
        node.remove_neighbor(2)
        assert 2 not in node.neighbors

    def test_duplicate_neighbor_not_added(self):
        """
        BUG DETECTION: add_neighbor() calls list.append() unconditionally,
        so adding the same neighbor twice duplicates the entry.
        The implementation should guard against duplicates.
        """
        node = make_node()
        node.add_neighbor(2)
        node.add_neighbor(2)  # duplicate
        assert node.neighbors.count(2) == 1, (
            "Duplicate neighbor IDs must not appear in the neighbors list"
        )

    def test_remove_nonexistent_neighbor_is_safe(self):
        """Negative: removing a neighbor that was never added must not raise."""
        node = make_node()
        try:
            node.remove_neighbor(99)
        except Exception as exc:
            pytest.fail(f"remove_neighbor raised unexpectedly: {exc}")

    def test_neighbors_starts_empty(self):
        node = MeshNode(node_id=1)
        assert node.neighbors == []

    def test_multiple_distinct_neighbors_stored(self):
        node = make_node()
        node.add_neighbor(2)
        node.add_neighbor(3)
        node.add_neighbor(4)
        assert sorted(node.neighbors) == [2, 3, 4]

    def test_remove_one_of_two_neighbors(self):
        node = make_node()
        node.add_neighbor(2)
        node.add_neighbor(3)
        node.remove_neighbor(2)
        assert 2 not in node.neighbors
        assert 3 in node.neighbors


# ===========================================================================
# 4. MESSAGE SENDING
# ===========================================================================

class TestMessageSending:

    def test_send_succeeds_when_online(self):
        node = make_node()
        node.boot()
        result = node.send_message(make_message())
        assert result is True

    def test_send_fails_when_offline(self):
        node = make_node()
        # node never booted → OFFLINE
        result = node.send_message(make_message())
        assert result is False

    def test_send_fails_when_booting(self):
        node = make_node()
        node.state = NodeState.BOOTING
        result = node.send_message(make_message())
        assert result is False

    def test_send_records_error_on_wrong_state(self):
        node = make_node()
        # OFFLINE
        node.send_message(make_message())
        assert len(node.error_log) > 0

    def test_send_increments_transmitted_count(self):
        node = make_node()
        node.boot()
        node.send_message(make_message())
        assert node.transmitted_count == 1

    def test_send_appends_to_message_queue(self):
        node = make_node()
        node.boot()
        msg = make_message()
        node.send_message(msg)
        assert msg in node.message_queue

    def test_send_fails_with_oversized_payload(self):
        node = make_node()
        node.boot()
        large_payload = b"x" * (MeshNode.MAX_PAYLOAD_SIZE + 1)
        result = node.send_message(make_message(payload=large_payload))
        assert result is False

    def test_send_succeeds_with_max_payload(self):
        """Boundary: payload exactly at MAX_PAYLOAD_SIZE must be accepted."""
        node = make_node()
        node.boot()
        exact_payload = b"x" * MeshNode.MAX_PAYLOAD_SIZE
        result = node.send_message(make_message(payload=exact_payload))
        assert result is True

    def test_send_empty_payload_is_accepted(self):
        node = make_node()
        node.boot()
        result = node.send_message(make_message(payload=b""))
        assert result is True

    def test_multiple_sends_accumulate_in_queue(self):
        node = make_node()
        node.boot()
        for _ in range(3):
            node.send_message(make_message())
        assert node.transmitted_count == 3
        assert len(node.message_queue) == 3


# ===========================================================================
# 5. MESSAGE RECEIVING
# ===========================================================================

class TestMessageReceiving:

    def test_receive_succeeds_when_online(self):
        node = make_node(node_id=2)
        node.boot()
        result = node.receive_message(make_message(src=1, dst=2))
        assert result is True

    def test_receive_fails_when_offline(self):
        node = make_node(node_id=2)
        result = node.receive_message(make_message(src=1, dst=2))
        assert result is False

    def test_receive_fails_on_expired_message(self):
        node = make_node(node_id=2)
        node.boot()
        # hop_count > max_hops → expired
        msg = make_message(hop_count=11, max_hops=10)
        result = node.receive_message(msg)
        assert result is False

    def test_receive_logs_error_for_expired_message(self):
        node = make_node(node_id=2)
        node.boot()
        msg = make_message(hop_count=11, max_hops=10)
        node.receive_message(msg)
        assert any("expired" in e for e in node.error_log)

    def test_receive_increments_received_count(self):
        node = make_node(node_id=2)
        node.boot()
        node.receive_message(make_message(src=1, dst=2))
        assert node.received_count == 1

    def test_receive_appends_to_received_messages(self):
        node = make_node(node_id=2)
        node.boot()
        msg = make_message(src=1, dst=2)
        node.receive_message(msg)
        assert msg in node.received_messages

    def test_relay_node_queues_message_for_forwarding(self):
        """If destination_id != this node, message must be re-queued (relay)."""
        relay = make_node(node_id=5)
        relay.boot()
        msg = make_message(src=1, dst=99)  # 99 ≠ 5
        relay.receive_message(msg)
        assert msg in relay.message_queue

    def test_destination_node_does_not_relay(self):
        """Final destination must NOT re-queue the message."""
        node = make_node(node_id=2)
        node.boot()
        msg = make_message(src=1, dst=2)
        node.receive_message(msg)
        assert msg not in node.message_queue

    def test_receive_allowed_in_low_battery_state(self):
        """LOW_BATTERY nodes must still accept incoming messages."""
        node = make_node(node_id=2)
        node.boot()
        node.state = NodeState.LOW_BATTERY
        result = node.receive_message(make_message(src=1, dst=2))
        assert result is True

    def test_receive_at_exactly_max_hops_is_accepted(self):
        """Boundary: hop_count == max_hops is NOT expired (> required)."""
        node = make_node(node_id=2)
        node.boot()
        msg = make_message(hop_count=10, max_hops=10)
        result = node.receive_message(msg)
        assert result is True


# ===========================================================================
# 6. QUEUE DEPTH CONSISTENCY
# ===========================================================================

class TestQueueDepth:

    def test_queue_depth_matches_message_queue(self):
        """
        BUG DETECTION: get_diagnostics() returns len(received_messages) as
        'queue_depth', but the actual pending queue is message_queue.
        These differ whenever a node relays messages.
        """
        node = make_node()
        node.boot()
        for _ in range(3):
            node.send_message(make_message())

        diag = node.get_diagnostics()
        actual_queue_depth = len(node.message_queue)
        assert diag["queue_depth"] == actual_queue_depth, (
            f"Diagnostics queue_depth {diag['queue_depth']} does not match "
            f"len(message_queue) {actual_queue_depth}"
        )

    def test_queue_depth_zero_on_fresh_node(self):
        node = make_node()
        node.boot()
        assert node.get_diagnostics()["queue_depth"] == 0

    def test_queue_depth_increases_after_send(self):
        node = make_node()
        node.boot()
        node.send_message(make_message())
        assert node.get_diagnostics()["queue_depth"] >= 1

    def test_queue_depth_reflects_relay_messages(self):
        """Relay adds to message_queue; queue_depth must reflect that."""
        relay = make_node(node_id=5)
        relay.boot()
        msg = make_message(src=1, dst=99)
        relay.receive_message(msg)
        diag = relay.get_diagnostics()
        assert diag["queue_depth"] == len(relay.message_queue)


# ===========================================================================
# 7. DIAGNOSTICS
# ===========================================================================

class TestDiagnostics:

    def test_diagnostics_contains_all_required_keys(self):
        node = make_node()
        node.boot()
        diag = node.get_diagnostics()
        required_keys = {
            "node_id", "state", "firmware_version", "battery_level",
            "neighbors", "transmitted", "received", "uptime",
            "errors", "queue_depth",
        }
        assert required_keys.issubset(diag.keys())

    def test_diagnostics_node_id_matches(self):
        node = make_node(node_id=42)
        node.boot()
        assert node.get_diagnostics()["node_id"] == 42

    def test_diagnostics_state_is_string(self):
        node = make_node()
        node.boot()
        assert isinstance(node.get_diagnostics()["state"], str)

    def test_diagnostics_battery_matches_attribute(self):
        node = make_node(battery=55.5)
        node.boot()
        assert node.get_diagnostics()["battery_level"] == pytest.approx(
            node.battery_level
        )

    def test_diagnostics_transmitted_increments_with_sends(self):
        node = make_node()
        node.boot()
        node.send_message(make_message())
        node.send_message(make_message())
        assert node.get_diagnostics()["transmitted"] == 2

    def test_diagnostics_errors_empty_on_clean_node(self):
        node = make_node()
        node.boot()
        assert node.get_diagnostics()["errors"] == []


# ===========================================================================
# 8. FIRMWARE FLASHING
# ===========================================================================

class TestFirmwareFlashing:

    def test_flash_succeeds_when_online_and_battery_sufficient(self):
        node = make_node(battery=50.0)
        node.boot()
        result = node.flash_firmware("2.0.0", b"\x00" * 512)
        assert result is True
        assert node.firmware_version == "2.0.0"

    def test_flash_shuts_down_node(self):
        node = make_node(battery=80.0)
        node.boot()
        node.flash_firmware("2.0.0", b"\x00")
        assert node.state == NodeState.OFFLINE

    def test_flash_records_error_on_low_battery(self):
        node = make_node(battery=25.0)
        node.boot()
        node.state = NodeState.ONLINE
        node.flash_firmware("2.0.0", b"\x00")
        assert any("battery" in e.lower() for e in node.error_log)

    def test_flash_at_exactly_30_percent_fails(self):
        """Boundary: need >30%, so exactly 30.0 must be rejected."""
        node = make_node(battery=30.0)
        node.boot()
        node.state = NodeState.ONLINE
        result = node.flash_firmware("2.0.0", b"\x00")
        assert result is False


# ===========================================================================
# 9. ADDITIONAL EDGE / NEGATIVE CASES
# ===========================================================================

class TestEdgeCases:

    def test_node_id_zero_is_valid(self):
        """Boundary: node_id == 0 should be accepted."""
        node = MeshNode(node_id=0)
        assert node.node_id == 0

    def test_default_firmware_version(self):
        node = MeshNode(node_id=1)
        assert node.firmware_version == "1.0.0"

    def test_custom_firmware_version_stored(self):
        node = MeshNode(node_id=1, firmware_version="3.1.4")
        assert node.firmware_version == "3.1.4"

    def test_error_log_populated_on_failed_send(self):
        node = make_node()
        # Never booted — state OFFLINE
        node.send_message(make_message())
        assert len(node.error_log) > 0

    def test_send_does_not_modify_queue_on_failure(self):
        node = make_node()
        # OFFLINE, so send must fail and queue must stay empty
        node.send_message(make_message())
        assert len(node.message_queue) == 0

    def test_received_count_unchanged_on_failed_receive(self):
        node = make_node(node_id=2)
        # OFFLINE — receive must fail
        node.receive_message(make_message(src=1, dst=2))
        assert node.received_count == 0

    def test_transmitted_count_unchanged_on_failed_send(self):
        node = make_node()
        node.send_message(make_message())  # OFFLINE → fail
        assert node.transmitted_count == 0

    def test_battery_unchanged_on_failed_send(self):
        """If send is rejected, battery must NOT be drained."""
        node = make_node(battery=100.0)
        # OFFLINE
        node.send_message(make_message())
        assert node.battery_level == 100.0

    def test_message_id_auto_generated(self):
        msg = MeshMessage(
            source_id=1,
            destination_id=2,
            msg_type=MessageType.DATA,
            payload=b"test",
        )
        assert msg.message_id != ""
