"""
Unit tests for MeshMessage handling.

Covers:
  - Construction and field defaults
  - message_id generation
  - payload_size() correctness
  - hop counting via increment_hop()
  - expiry logic via is_expired()
  - MessageType validation
  - Boundary and negative conditions throughout
"""

import time
import pytest
from mesh_simulator.message import MeshMessage, MessageType


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_msg(
    src: int = 1,
    dst: int = 2,
    msg_type: MessageType = MessageType.DATA,
    payload: bytes = b"hello",
    hop_count: int = 0,
    max_hops: int = 10,
    message_id: str = "",
) -> MeshMessage:
    """Return a MeshMessage with sensible defaults for each test."""
    return MeshMessage(
        source_id=src,
        destination_id=dst,
        msg_type=msg_type,
        payload=payload,
        hop_count=hop_count,
        max_hops=max_hops,
        message_id=message_id,
    )


# ===========================================================================
# 1. CONSTRUCTION AND FIELD DEFAULTS
# ===========================================================================

class TestConstruction:

    def test_source_id_stored(self):
        msg = make_msg(src=42)
        assert msg.source_id == 42

    def test_destination_id_stored(self):
        msg = make_msg(dst=99)
        assert msg.destination_id == 99

    def test_msg_type_stored(self):
        msg = make_msg(msg_type=MessageType.HEARTBEAT)
        assert msg.msg_type == MessageType.HEARTBEAT

    def test_payload_stored_as_bytes(self):
        msg = make_msg(payload=b"data")
        assert msg.payload == b"data"

    def test_hop_count_defaults_to_zero(self):
        msg = MeshMessage(
            source_id=1, destination_id=2,
            msg_type=MessageType.DATA, payload=b"hi",
        )
        assert msg.hop_count == 0

    def test_max_hops_defaults_to_ten(self):
        msg = MeshMessage(
            source_id=1, destination_id=2,
            msg_type=MessageType.DATA, payload=b"hi",
        )
        assert msg.max_hops == 10

    def test_timestamp_set_automatically(self):
        before = time.time()
        msg = make_msg()
        after = time.time()
        assert before <= msg.timestamp <= after

    def test_timestamp_is_float(self):
        assert isinstance(make_msg().timestamp, float)

    def test_empty_payload_accepted(self):
        msg = make_msg(payload=b"")
        assert msg.payload == b""

    def test_same_source_and_destination_accepted(self):
        """A loopback message (src == dst) is structurally valid."""
        msg = make_msg(src=7, dst=7)
        assert msg.source_id == msg.destination_id == 7

    def test_zero_node_ids_accepted(self):
        msg = make_msg(src=0, dst=0)
        assert msg.source_id == 0
        assert msg.destination_id == 0

    def test_all_message_types_accepted(self):
        """Every defined MessageType must construct without error."""
        for mt in MessageType:
            msg = make_msg(msg_type=mt)
            assert msg.msg_type == mt


# ===========================================================================
# 2. MESSAGE ID GENERATION
# ===========================================================================

class TestMessageId:

    def test_message_id_auto_generated_when_empty(self):
        msg = make_msg()
        assert msg.message_id != ""

    def test_auto_id_contains_source_id(self):
        msg = make_msg(src=3)
        assert "3" in msg.message_id

    def test_auto_id_contains_destination_id(self):
        msg = make_msg(dst=7)
        assert "7" in msg.message_id

    def test_auto_id_format_is_src_dst_timestamp(self):
        msg = make_msg(src=1, dst=2)
        assert msg.message_id.startswith("1-2-")

    def test_custom_message_id_preserved(self):
        msg = make_msg(message_id="my-custom-id")
        assert msg.message_id == "my-custom-id"

    def test_custom_message_id_not_overwritten(self):
        """__post_init__ must not replace a non-empty custom id."""
        msg = make_msg(message_id="keep-me")
        assert msg.message_id == "keep-me"

    def test_two_messages_get_distinct_ids(self):
        """Successive messages created at different instants must differ."""
        msg1 = make_msg()
        time.sleep(0.001)
        msg2 = make_msg()
        assert msg1.message_id != msg2.message_id


# ===========================================================================
# 3. PAYLOAD SIZE
# ===========================================================================

class TestPayloadSize:

    def test_payload_size_matches_byte_length(self):
        """
        BUG DETECTION: payload_size() returns len(str(self.payload)) instead of
        len(self.payload). For b'hello' this is 8 ("b'hello'") not 5.
        The method must return the true byte count.
        """
        msg = make_msg(payload=b"hello")
        assert msg.payload_size() == len(msg.payload), (
            f"payload_size() returned {msg.payload_size()} but "
            f"len(payload) is {len(msg.payload)}"
        )

    def test_payload_size_empty(self):
        """
        BUG DETECTION: payload_size() on b'' returns 3 (len("b''")) not 0.
        """
        msg = make_msg(payload=b"")
        assert msg.payload_size() == 0

    def test_payload_size_single_byte(self):
        msg = make_msg(payload=b"x")
        assert msg.payload_size() == 1

    def test_payload_size_100_bytes(self):
        payload = b"a" * 100
        msg = make_msg(payload=payload)
        assert msg.payload_size() == 100

    def test_payload_size_binary_data(self):
        """
        BUG DETECTION: str(b'\\x00\\x01\\x02') is 15 chars, not 3.
        payload_size() must count raw bytes, not the string representation.
        """
        payload = b"\x00\x01\x02"
        msg = make_msg(payload=payload)
        assert msg.payload_size() == 3

    def test_payload_size_matches_len_for_all_printable_chars(self):
        payload = bytes(range(32, 127))          # 95 printable ASCII bytes
        msg = make_msg(payload=payload)
        assert msg.payload_size() == 95

    def test_payload_size_consistent_with_len_builtin(self):
        """payload_size() must always equal len(message.payload)."""
        for n in (0, 1, 50, 102, 255):
            payload = b"z" * n
            msg = make_msg(payload=payload)
            assert msg.payload_size() == len(payload), (
                f"Failed for payload length {n}: "
                f"payload_size()={msg.payload_size()}"
            )


# ===========================================================================
# 4. HOP COUNTING
# ===========================================================================

class TestHopCounting:

    def test_increment_hop_increases_hop_count(self):
        msg = make_msg(hop_count=0)
        msg.increment_hop()
        assert msg.hop_count == 1

    def test_increment_hop_increases_by_exactly_one(self):
        msg = make_msg(hop_count=5)
        msg.increment_hop()
        assert msg.hop_count == 6

    def test_increment_hop_accumulates_across_calls(self):
        msg = make_msg(hop_count=0)
        for _ in range(5):
            msg.increment_hop()
        assert msg.hop_count == 5

    def test_hop_count_set_at_construction(self):
        msg = make_msg(hop_count=7)
        assert msg.hop_count == 7

    def test_increment_from_zero(self):
        msg = make_msg(hop_count=0)
        msg.increment_hop()
        assert msg.hop_count == 1

    def test_increment_beyond_max_hops(self):
        """Incrementing past max_hops is allowed; expiry is checked separately."""
        msg = make_msg(hop_count=10, max_hops=10)
        msg.increment_hop()
        assert msg.hop_count == 11

    def test_hop_count_does_not_affect_payload(self):
        msg = make_msg(payload=b"safe", hop_count=0)
        msg.increment_hop()
        assert msg.payload == b"safe"

    def test_hop_count_does_not_affect_source_or_destination(self):
        msg = make_msg(src=1, dst=2, hop_count=0)
        msg.increment_hop()
        assert msg.source_id == 1
        assert msg.destination_id == 2


# ===========================================================================
# 5. EXPIRY LOGIC
# ===========================================================================

class TestExpiryLogic:

    def test_message_not_expired_at_zero_hops(self):
        msg = make_msg(hop_count=0, max_hops=10)
        assert not msg.is_expired()

    def test_message_valid_at_exact_max_hops(self):
        """Boundary: hop_count == max_hops uses strict >, so this is NOT expired."""
        msg = make_msg(hop_count=10, max_hops=10)
        assert not msg.is_expired()

    def test_message_expires_above_max_hops(self):
        """hop_count == max_hops + 1 must be expired."""
        msg = make_msg(hop_count=11, max_hops=10)
        assert msg.is_expired()

    def test_message_expires_after_increment_beyond_max(self):
        """A message at max_hops becomes expired after one more increment_hop()."""
        msg = make_msg(hop_count=10, max_hops=10)
        assert not msg.is_expired()
        msg.increment_hop()
        assert msg.is_expired()

    def test_message_not_expired_well_below_max(self):
        msg = make_msg(hop_count=3, max_hops=10)
        assert not msg.is_expired()

    def test_message_expired_far_above_max(self):
        msg = make_msg(hop_count=100, max_hops=10)
        assert msg.is_expired()

    def test_expiry_with_max_hops_one(self):
        """Boundary: max_hops=1 — exactly 1 hop is still valid."""
        msg = make_msg(hop_count=1, max_hops=1)
        assert not msg.is_expired()

    def test_expiry_with_max_hops_one_exceeded(self):
        """Boundary: max_hops=1 — 2 hops is expired."""
        msg = make_msg(hop_count=2, max_hops=1)
        assert msg.is_expired()

    def test_negative_max_hops_handled(self):
        """
        BUG DETECTION / boundary: max_hops=-1 means hop_count=0 (0 > -1) is
        immediately expired. The implementation uses strict > so a message
        with a negative max_hops limit is expired from the moment of creation.
        This test documents the current behaviour so any change is visible.
        """
        msg = make_msg(hop_count=0, max_hops=-1)
        assert msg.is_expired(), (
            "A message with max_hops=-1 should be expired at hop_count=0 "
            "(0 > -1 is True under the current > comparison)"
        )

    def test_zero_max_hops_not_expired_at_creation(self):
        """Boundary: max_hops=0 with hop_count=0 → 0 > 0 is False → not expired."""
        msg = make_msg(hop_count=0, max_hops=0)
        assert not msg.is_expired()

    def test_zero_max_hops_expired_after_one_hop(self):
        """Boundary: max_hops=0 — a single increment pushes hop_count to 1 > 0."""
        msg = make_msg(hop_count=0, max_hops=0)
        msg.increment_hop()
        assert msg.is_expired()

    def test_expiry_does_not_mutate_message(self):
        """is_expired() must be a pure query — it must not change hop_count."""
        msg = make_msg(hop_count=5, max_hops=10)
        _ = msg.is_expired()
        assert msg.hop_count == 5

    def test_expiry_transition_through_increments(self):
        """Walk a message from valid to expired one hop at a time."""
        msg = make_msg(hop_count=0, max_hops=3)
        for expected_expired in [False, False, False, False, True]:
            assert msg.is_expired() == expected_expired
            if not expected_expired:
                msg.increment_hop()


# ===========================================================================
# 6. MESSAGE TYPE VALIDATION
# ===========================================================================

class TestMessageTypeValidation:

    def test_data_type_accepted(self):
        msg = make_msg(msg_type=MessageType.DATA)
        assert msg.msg_type == MessageType.DATA

    def test_diagnostic_type_accepted(self):
        msg = make_msg(msg_type=MessageType.DIAGNOSTIC)
        assert msg.msg_type == MessageType.DIAGNOSTIC

    def test_route_update_type_accepted(self):
        msg = make_msg(msg_type=MessageType.ROUTE_UPDATE)
        assert msg.msg_type == MessageType.ROUTE_UPDATE

    def test_firmware_update_type_accepted(self):
        msg = make_msg(msg_type=MessageType.FIRMWARE_UPDATE)
        assert msg.msg_type == MessageType.FIRMWARE_UPDATE

    def test_heartbeat_type_accepted(self):
        msg = make_msg(msg_type=MessageType.HEARTBEAT)
        assert msg.msg_type == MessageType.HEARTBEAT

    def test_invalid_message_type_rejected(self):
        """
        BUG DETECTION: the dataclass accepts any value for msg_type because
        there is no type guard or validator. Passing a plain string like
        'invalid' silently stores it instead of raising a ValueError.
        A robust implementation should reject non-MessageType values.
        """
        msg = MeshMessage(
            source_id=1, destination_id=2,
            msg_type="invalid",       # type: ignore[arg-type]
            payload=b"hi",
        )
        assert isinstance(msg.msg_type, MessageType), (
            f"msg_type should be a MessageType member, got {type(msg.msg_type)}: {msg.msg_type!r}"
        )

    def test_none_message_type_rejected(self):
        """
        BUG DETECTION (corollary): passing None for msg_type is also silently
        accepted by the bare dataclass. A validated implementation must reject it.
        """
        msg = MeshMessage(
            source_id=1, destination_id=2,
            msg_type=None,            # type: ignore[arg-type]
            payload=b"hi",
        )
        assert isinstance(msg.msg_type, MessageType), (
            f"msg_type should be a MessageType member, got None"
        )

    def test_integer_message_type_rejected(self):
        """
        BUG DETECTION (corollary): passing an integer is also silently
        accepted and must be rejected by a proper implementation.
        """
        msg = MeshMessage(
            source_id=1, destination_id=2,
            msg_type=99,              # type: ignore[arg-type]
            payload=b"hi",
        )
        assert isinstance(msg.msg_type, MessageType), (
            f"msg_type should be a MessageType member, got int: {msg.msg_type!r}"
        )

    def test_message_type_enum_has_five_members(self):
        """Contract: exactly 5 message types are defined."""
        assert len(MessageType) == 5

    def test_message_type_values(self):
        """All enum string values match the protocol specification."""
        expected = {"data", "diagnostic", "route_update", "firmware_update", "heartbeat"}
        actual = {mt.value for mt in MessageType}
        assert actual == expected


# ===========================================================================
# 7. ADDITIONAL EDGE / BOUNDARY CASES
# ===========================================================================

class TestEdgeCases:

    def test_very_large_payload_stored(self):
        """MeshMessage itself does not enforce a size limit — that's MeshNode's job."""
        payload = b"x" * 10_000
        msg = make_msg(payload=payload)
        assert len(msg.payload) == 10_000

    def test_hop_count_can_be_set_above_max_hops_at_construction(self):
        """Construction with hop_count > max_hops is allowed; is_expired() will be True."""
        msg = make_msg(hop_count=20, max_hops=5)
        assert msg.is_expired()

    def test_max_hops_large_value(self):
        msg = make_msg(hop_count=0, max_hops=1_000)
        assert not msg.is_expired()

    def test_message_id_not_empty_after_post_init(self):
        msg = MeshMessage(
            source_id=1, destination_id=2,
            msg_type=MessageType.DATA, payload=b"hi",
        )
        assert msg.message_id != ""

    def test_timestamp_positive(self):
        msg = make_msg()
        assert msg.timestamp > 0

    def test_two_messages_same_args_have_different_timestamps(self):
        """Each message gets its own timestamp via default_factory=time.time."""
        msg1 = make_msg()
        time.sleep(0.001)
        msg2 = make_msg()
        assert msg2.timestamp >= msg1.timestamp

    def test_payload_immutability_across_hops(self):
        """increment_hop must never touch the payload."""
        original = b"important-data"
        msg = make_msg(payload=original, hop_count=0, max_hops=5)
        for _ in range(6):
            msg.increment_hop()
        assert msg.payload == original

    def test_expiry_check_idempotent(self):
        """Calling is_expired() multiple times must return the same result."""
        msg = make_msg(hop_count=11, max_hops=10)
        results = [msg.is_expired() for _ in range(5)]
        assert all(results)

    def test_non_expired_check_idempotent(self):
        msg = make_msg(hop_count=0, max_hops=10)
        results = [msg.is_expired() for _ in range(5)]
        assert not any(results)
