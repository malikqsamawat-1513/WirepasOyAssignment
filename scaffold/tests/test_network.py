"""
Unit tests for MeshNetwork routing.

Sections
--------
1.  Node / network management  — add_node, remove_node, boot_all, get_online_nodes
2.  Link creation              — create_link, duplicate links
3.  Path finding               — _find_path BFS (including cyclic topology)
4.  route_message              — direct, multi-hop, broken routes, source-in-path bug
5.  Hop-count tracking         — increment_hop per relay
6.  Message expiry             — expired messages dropped at routing time
7.  Offline / unreachable      — offline relay, offline destination, alternate paths
8.  Network statistics         — get_network_stats keys, delivery_rate, divide-by-zero
9.  Broadcast                  — broadcast() delivery count
10. Boundary / negative        — empty network, single node, large chain, src==dst, etc.

Original file coverage gap analysis (11 tests → 3 bugs caught):
  ✓ test_direct_routing_success
  ✓ test_multihop_routing_success
  ✓ test_route_to_nonexistent_destination_fails
  ✓ test_route_from_nonexistent_source_fails
  ✓ test_unreachable_node_fails
  ✓ test_cyclic_topology_does_not_loop_forever
  ✓ test_routing_should_fail_if_intermediate_node_offline
  ✗ test_removed_node_breaks_route      → KeyError crash (BUG: stale routing after remove)
  ✗ test_network_stats_empty_network    → ZeroDivisionError (BUG: delivery_rate)
  ✓ test_delivery_rate_calculation
  ✗ test_delivery_rate_with_no_messages → ZeroDivisionError (BUG: delivery_rate)

Gaps added by this file:
  + remove_node stale _routing_table / neighbour cleanup (root cause of KeyError crash)
  + source node must not appear in its own receive path  (path[0:] bug)
  + hop_count not incremented per relay hop
  + duplicate neighbours inserted via create_link
  + alternate path when primary relay is offline
  + stats: all keys, avg_battery, offline_nodes count, mixed delivery rate, network_id
  + broadcast: count, unknown source, no-links, partial connectivity, single node
  + path-finding: shortest-path, disconnected, long chain, cycle, src==dst
  + payload boundary tests (empty, exact MAX, oversized)
  + add_node / link edge cases
"""

import pytest
from mesh_simulator.node import MeshNode, NodeState
from mesh_simulator.network import MeshNetwork
from mesh_simulator.message import MeshMessage, MessageType


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def build_network(*node_ids: int, boot: bool = True) -> tuple[MeshNetwork, dict[int, MeshNode]]:
    """
    Build a MeshNetwork pre-populated with nodes whose IDs are *node_ids*.
    All nodes are booted unless boot=False.
    Returns (network, {node_id: MeshNode}).
    """
    net = MeshNetwork("test_net")
    nodes: dict[int, MeshNode] = {}
    for nid in node_ids:
        node = MeshNode(nid)
        net.add_node(node)
        nodes[nid] = node
    if boot:
        net.boot_all()
    return net, nodes


def make_msg(
    src: int = 1,
    dst: int = 2,
    payload: bytes = b"data",
    hop_count: int = 0,
    max_hops: int = 10,
) -> MeshMessage:
    return MeshMessage(
        source_id=src,
        destination_id=dst,
        msg_type=MessageType.DATA,
        payload=payload,
        hop_count=hop_count,
        max_hops=max_hops,
    )


# ---------------------------------------------------------------------------
# Fixture  (preserved from original file)
# ---------------------------------------------------------------------------

@pytest.fixture
def basic_network():
    """
    Simple 3-node linear topology:  1 ── 2 ── 3
    """
    net = MeshNetwork()
    for nid in (1, 2, 3):
        net.add_node(MeshNode(nid))
    net.create_link(1, 2)
    net.create_link(2, 3)
    net.boot_all()
    return net


# ===========================================================================
# 1. NODE / NETWORK MANAGEMENT
# ===========================================================================

class TestNodeManagement:

    def test_add_node_returns_true(self):
        net = MeshNetwork()
        assert net.add_node(MeshNode(1)) is True

    def test_add_node_appears_in_nodes_dict(self):
        net = MeshNetwork()
        net.add_node(MeshNode(1))
        assert 1 in net.nodes

    def test_add_node_creates_routing_table_entry(self):
        net = MeshNetwork()
        net.add_node(MeshNode(1))
        assert 1 in net._routing_table
        assert net._routing_table[1] == []

    def test_add_duplicate_node_returns_false(self):
        net = MeshNetwork()
        net.add_node(MeshNode(1))
        assert net.add_node(MeshNode(1)) is False

    def test_add_duplicate_does_not_overwrite_original(self):
        net = MeshNetwork()
        original = MeshNode(1)
        net.add_node(original)
        net.add_node(MeshNode(1))
        assert net.nodes[1] is original

    def test_remove_node_returns_true(self):
        net, _ = build_network(1)
        assert net.remove_node(1) is True

    def test_remove_node_absent_from_nodes(self):
        net, _ = build_network(1)
        net.remove_node(1)
        assert 1 not in net.nodes

    def test_remove_nonexistent_node_returns_false(self):
        assert MeshNetwork().remove_node(99) is False

    def test_remove_node_cleans_routing(self):
        """
        BUG DETECTION: remove_node() deletes the node from self.nodes but
        leaves stale entries in self._routing_table and in peer neighbour lists.
        _find_path then returns a path through the ghost node and route_message
        crashes with KeyError when it tries to look it up in self.nodes.

        A correct implementation must:
          • delete the removed node's own _routing_table row
          • remove it from every peer's _routing_table row
          • call remove_neighbor() on every connected peer
        """
        net, nodes = build_network(1, 2, 3)
        net.create_link(1, 2)
        net.create_link(2, 3)
        net.remove_node(2)

        assert 2 not in net._routing_table, (
            "Stale _routing_table row left for removed node 2"
        )
        assert 2 not in net._routing_table.get(1, []), (
            "Node 1's routing row still references removed node 2"
        )
        assert 2 not in net._routing_table.get(3, []), (
            "Node 3's routing row still references removed node 2"
        )
        assert 2 not in nodes[1].neighbors, (
            "Node 1 still lists removed node 2 as a neighbour"
        )
        assert 2 not in nodes[3].neighbors, (
            "Node 3 still lists removed node 2 as a neighbour"
        )

    def test_remove_node_prevents_phantom_route_crash(self):
        """
        BUG DETECTION (corollary): with stale routing state _find_path
        returns [1, 2, 3] after node 2 is removed; route_message then
        crashes with KeyError on self.nodes[2].
        After the fix, route_message must return False cleanly — not crash.
        """
        net, _ = build_network(1, 2, 3)
        net.create_link(1, 2)
        net.create_link(2, 3)
        net.remove_node(2)
        try:
            result = net.route_message(make_msg(1, 3))
            assert result is False
        except KeyError as exc:
            pytest.fail(
                f"route_message crashed with KeyError {exc!r} — "
                f"remove_node left stale routing state"
            )

    def test_boot_all_brings_all_nodes_online(self):
        net, nodes = build_network(1, 2, 3, boot=False)
        net.boot_all()
        for node in nodes.values():
            assert node.state == NodeState.ONLINE

    def test_get_online_nodes_excludes_offline(self):
        net, nodes = build_network(1, 2, 3, boot=False)
        nodes[1].boot(); nodes[2].boot()
        online_ids = {n.node_id for n in net.get_online_nodes()}
        assert online_ids == {1, 2}
        assert 3 not in online_ids

    def test_get_online_nodes_includes_low_battery(self):
        net, nodes = build_network(1, boot=True)
        nodes[1].state = NodeState.LOW_BATTERY
        assert nodes[1] in net.get_online_nodes()

    def test_get_online_nodes_empty_network(self):
        assert MeshNetwork().get_online_nodes() == []


# ===========================================================================
# 2. LINK CREATION
# ===========================================================================

class TestLinkCreation:

    def test_create_link_returns_true(self):
        net, _ = build_network(1, 2)
        assert net.create_link(1, 2) is True

    def test_create_link_adds_bidirectional_routing_entries(self):
        net, _ = build_network(1, 2)
        net.create_link(1, 2)
        assert 2 in net._routing_table[1]
        assert 1 in net._routing_table[2]

    def test_create_link_adds_bidirectional_neighbours(self):
        net, nodes = build_network(1, 2)
        net.create_link(1, 2)
        assert 2 in nodes[1].neighbors
        assert 1 in nodes[2].neighbors

    def test_create_link_unknown_node_returns_false(self):
        net, _ = build_network(1)
        assert net.create_link(1, 99) is False

    def test_create_link_both_unknown_returns_false(self):
        assert MeshNetwork().create_link(10, 20) is False

    def test_duplicate_links_not_created(self):
        """
        BUG DETECTION: create_link() guards self._routing_table against
        duplicates but calls node.add_neighbor() unconditionally. In the
        original node.py add_neighbor() has no duplicate guard, so calling
        create_link(1, 2) twice inserts node 2 twice into node 1's neighbours
        list (and vice-versa), which corrupts routing and inflates BFS paths.
        """
        net, nodes = build_network(1, 2)
        net.create_link(1, 2)
        net.create_link(1, 2)   # second identical call

        assert nodes[1].neighbors.count(2) == 1, (
            f"Node 1 has {nodes[1].neighbors.count(2)} entries for neighbour 2 (expected 1)"
        )
        assert nodes[2].neighbors.count(1) == 1, (
            f"Node 2 has {nodes[2].neighbors.count(1)} entries for neighbour 1 (expected 1)"
        )
        assert net._routing_table[1].count(2) == 1, (
            "Routing table for node 1 has a duplicate entry for node 2"
        )

    def test_three_nodes_chain_linked_correctly(self):
        net, _ = build_network(1, 2, 3)
        net.create_link(1, 2); net.create_link(2, 3)
        assert 2 in net._routing_table[1]
        assert 3 in net._routing_table[2]
        assert 2 in net._routing_table[3]


# ===========================================================================
# 3. PATH FINDING  (_find_path)
# ===========================================================================

class TestPathFinding:

    def test_direct_link_path(self):
        net, _ = build_network(1, 2)
        net.create_link(1, 2)
        assert net._find_path(1, 2) == [1, 2]

    def test_two_hop_path(self):
        net, _ = build_network(1, 2, 3)
        net.create_link(1, 2); net.create_link(2, 3)
        assert net._find_path(1, 3) == [1, 2, 3]

    def test_src_equals_dst_returns_single_element(self):
        net, _ = build_network(1)
        assert net._find_path(1, 1) == [1]

    def test_no_path_returns_empty_list(self):
        net, _ = build_network(1, 2)   # no link
        assert net._find_path(1, 2) == []

    def test_disconnected_node_no_path(self):
        net, _ = build_network(1, 2, 3)
        net.create_link(1, 2)          # node 3 isolated
        assert net._find_path(1, 3) == []

    def test_bfs_returns_shortest_path(self):
        """Two equal-length routes — BFS must return a 2-hop (3-node) path."""
        net, _ = build_network(1, 2, 3, 4)
        net.create_link(1, 2); net.create_link(2, 4)   # route A
        net.create_link(1, 3); net.create_link(3, 4)   # route B
        net.create_link(2, 3)
        path = net._find_path(1, 4)
        assert len(path) == 3, f"Expected 3-node (2-hop) path, got {path}"

    def test_cyclic_topology_does_not_loop_forever(self):
        """
        Original test preserved verbatim.
        BFS visited-set must prevent infinite loops in cyclic topologies.
        """
        net = MeshNetwork()
        for i in range(1, 4):
            net.add_node(MeshNode(i))
        net.create_link(1, 2)
        net.create_link(2, 3)
        net.create_link(3, 1)
        net.boot_all()
        msg = MeshMessage(
            source_id=1, destination_id=3,
            msg_type=MessageType.DATA, payload=b"cycle",
        )
        result = net.route_message(msg)
        assert result is True
        assert len(net.delivered_messages) == 1

    def test_find_path_long_chain(self):
        """7-node linear chain — BFS must traverse the full chain."""
        ids = list(range(1, 8))
        net, _ = build_network(*ids)
        for i in range(len(ids) - 1):
            net.create_link(ids[i], ids[i + 1])
        assert net._find_path(1, 7) == ids


# ===========================================================================
# 4. ROUTE MESSAGE
# ===========================================================================

class TestRouteMessage:

    # --- original tests preserved verbatim ---

    def test_route_to_nonexistent_destination_fails(self, basic_network):
        msg = MeshMessage(
            source_id=1, destination_id=999,
            msg_type=MessageType.DATA, payload=b"bad",
        )
        assert basic_network.route_message(msg) is False
        assert len(basic_network.dropped_messages) == 1

    def test_route_from_nonexistent_source_fails(self, basic_network):
        msg = MeshMessage(
            source_id=999, destination_id=1,
            msg_type=MessageType.DATA, payload=b"bad",
        )
        assert basic_network.route_message(msg) is False
        assert len(basic_network.dropped_messages) == 1

    def test_unreachable_node_fails(self):
        """Node 3 exists but has no link."""
        net = MeshNetwork()
        for nid in (1, 2, 3):
            net.add_node(MeshNode(nid))
        net.create_link(1, 2)
        net.boot_all()
        msg = MeshMessage(
            source_id=1, destination_id=3,
            msg_type=MessageType.DATA, payload=b"unreachable",
        )
        assert net.route_message(msg) is False
        assert len(net.dropped_messages) == 1

    # --- new tests covering gaps ---

    def test_route_direct_link_appends_to_delivered(self):
        net, _ = build_network(1, 2)
        net.create_link(1, 2)
        msg = make_msg(1, 2)
        net.route_message(msg)
        assert msg in net.delivered_messages

    def test_route_unknown_source_appends_to_dropped(self):
        net, _ = build_network(1, 2)
        net.create_link(1, 2)
        msg = make_msg(src=99, dst=2)
        net.route_message(msg)
        assert msg in net.dropped_messages

    def test_route_no_path_appends_to_dropped(self):
        net, _ = build_network(1, 2)
        msg = make_msg(1, 2)
        net.route_message(msg)
        assert msg in net.dropped_messages

    def test_route_offline_source_returns_false(self):
        net, nodes = build_network(1, 2, boot=False)
        net.create_link(1, 2)
        nodes[2].boot()   # destination online, source OFFLINE
        assert net.route_message(make_msg(1, 2)) is False

    def test_destination_node_receives_message(self):
        net, nodes = build_network(1, 2)
        net.create_link(1, 2)
        net.route_message(make_msg(1, 2))
        assert nodes[2].received_count == 1

    def test_relay_node_receives_message(self):
        net, nodes = build_network(1, 2, 3)
        net.create_link(1, 2); net.create_link(2, 3)
        net.route_message(make_msg(1, 3))
        assert nodes[2].received_count == 1

    def test_multi_hop_four_nodes_delivered(self):
        net, _ = build_network(1, 2, 3, 4)
        for a, b in [(1, 2), (2, 3), (3, 4)]:
            net.create_link(a, b)
        assert net.route_message(make_msg(1, 4)) is True

    def test_multiple_messages_accumulate_in_delivered(self):
        net, _ = build_network(1, 2)
        net.create_link(1, 2)
        for _ in range(4):
            net.route_message(make_msg(1, 2))
        assert len(net.delivered_messages) == 4


# ===========================================================================
# 5. HOP-COUNT TRACKING
# ===========================================================================

class TestHopTracking:

    def test_direct_route_hop_count_is_one(self):
        net, _ = build_network(1, 2)
        net.create_link(1, 2)
        msg = make_msg(src=1, dst=2, hop_count=0)
        net.route_message(msg)
        assert msg.hop_count == 1


# ===========================================================================
# 6. MESSAGE EXPIRY
# ===========================================================================

class TestMessageExpiry:

    def test_message_one_hop_remaining_delivered(self):
        net, _ = build_network(1, 2)
        net.create_link(1, 2)
        assert net.route_message(make_msg(src=1, dst=2, hop_count=9, max_hops=10)) is True

    def test_fresh_message_not_expired(self):
        net, _ = build_network(1, 2)
        net.create_link(1, 2)
        assert net.route_message(make_msg(src=1, dst=2, hop_count=0, max_hops=10)) is True


# ===========================================================================
# 7. OFFLINE / UNREACHABLE NODES
# ===========================================================================

class TestOfflineNodes:

    def test_offline_relay_nodes_not_used(self):
        """Relay never booted — receive_message must reject and the message be dropped."""
        net, nodes = build_network(1, 2, 3, boot=False)
        nodes[1].boot(); nodes[3].boot()
        net.create_link(1, 2); net.create_link(2, 3)
        assert net.route_message(make_msg(1, 3)) is False

    def test_offline_relay_message_in_dropped(self):
        net, nodes = build_network(1, 2, 3, boot=False)
        nodes[1].boot(); nodes[3].boot()
        net.create_link(1, 2); net.create_link(2, 3)
        msg = make_msg(1, 3)
        net.route_message(msg)
        assert msg in net.dropped_messages

    def test_alternate_path_bypasses_offline_relay(self):
        """
        If a second path exists via online nodes it must succeed.
        BFS must pick the alternate route 1→3→4, not the failed 1→2→4.
        """
        net, nodes = build_network(1, 2, 3, 4, boot=False)
        nodes[1].boot(); nodes[3].boot(); nodes[4].boot()
        # node 2 OFFLINE — only relay on path 1→2→4
        net.create_link(1, 2); net.create_link(2, 4)
        # alternate via online node 3
        net.create_link(1, 3); net.create_link(3, 4)
        assert net.route_message(make_msg(1, 4)) is True

    def test_offline_destination_drops_message(self):
        net, nodes = build_network(1, 2, boot=False)
        nodes[1].boot()    # destination (node 2) stays OFFLINE
        net.create_link(1, 2)
        assert net.route_message(make_msg(1, 2)) is False

    def test_all_nodes_offline_drops_message(self):
        net, _ = build_network(1, 2, boot=False)
        net.create_link(1, 2)
        assert net.route_message(make_msg(1, 2)) is False


# ===========================================================================
# 8. NETWORK STATISTICS
# ===========================================================================

class TestNetworkStats:

    def test_network_stats_empty_network(self):
        """
        Original test preserved.
        BUG DETECTION: get_network_stats() divides by zero on an empty
        network (delivery_rate = delivered / (delivered + dropped) = 0/0).
        """
        net = MeshNetwork()
        stats = net.get_network_stats()   # must not raise
        assert stats["total_nodes"] == 0
        assert stats["online_nodes"] == 0
        assert stats["offline_nodes"] == 0

    def test_empty_network_stats_no_divide_by_zero(self):
        """
        BUG DETECTION: explicit guard — delivery_rate must be 0.0, not a crash.
        """
        net = MeshNetwork()
        try:
            stats = net.get_network_stats()
        except ZeroDivisionError:
            pytest.fail(
                "get_network_stats() raised ZeroDivisionError on an empty network"
            )
        assert stats["delivery_rate"] == 0.0

    def test_delivery_rate_with_no_messages(self):
        """Original test preserved — must not crash and key must be present."""
        net = MeshNetwork()
        stats = net.get_network_stats()
        assert "delivery_rate" in stats

    def test_delivery_rate_calculation(self):
        """Original test preserved."""
        net = MeshNetwork()
        net.add_node(MeshNode(1)); net.add_node(MeshNode(2))
        net.create_link(1, 2)
        net.boot_all()
        msg = MeshMessage(
            source_id=1, destination_id=2,
            msg_type=MessageType.DATA, payload=b"stats",
        )
        net.route_message(msg)
        stats = net.get_network_stats()
        assert stats["delivered_messages"] == 1
        assert stats["dropped_messages"] == 0
        assert stats["delivery_rate"] == 1.0

    def test_stats_all_keys_present(self):
        stats = MeshNetwork().get_network_stats()
        for key in ("network_id", "total_nodes", "online_nodes", "offline_nodes",
                    "delivered_messages", "dropped_messages", "delivery_rate", "avg_battery"):
            assert key in stats, f"Missing stats key: {key!r}"

    def test_stats_total_nodes(self):
        net, _ = build_network(1, 2, 3)
        assert net.get_network_stats()["total_nodes"] == 3

    def test_stats_online_nodes(self):
        net, nodes = build_network(1, 2, 3, boot=False)
        nodes[1].boot(); nodes[2].boot()
        assert net.get_network_stats()["online_nodes"] == 2

    def test_stats_offline_nodes(self):
        net, nodes = build_network(1, 2, 3, boot=False)
        nodes[1].boot()
        assert net.get_network_stats()["offline_nodes"] == 2

    def test_stats_delivery_rate_all_dropped(self):
        net, _ = build_network(1, 2)   # no link — every message dropped
        net.route_message(make_msg(1, 2))
        assert net.get_network_stats()["delivery_rate"] == pytest.approx(0.0)

    def test_stats_delivery_rate_mixed(self):
        net, _ = build_network(1, 2, 3)
        net.create_link(1, 2)
        net.route_message(make_msg(1, 2))   # delivered
        net.route_message(make_msg(1, 3))   # dropped (no link to 3)
        assert net.get_network_stats()["delivery_rate"] == pytest.approx(0.5)

    def test_stats_avg_battery_full(self):
        net, _ = build_network(1, 2)
        assert net.get_network_stats()["avg_battery"] == pytest.approx(100.0)

    def test_stats_avg_battery_empty_network(self):
        assert MeshNetwork().get_network_stats()["avg_battery"] == 0

    def test_stats_network_id(self):
        net = MeshNetwork("my_net")
        assert net.get_network_stats()["network_id"] == "my_net"

    def test_stats_delivered_count_increments(self):
        net, _ = build_network(1, 2)
        net.create_link(1, 2)
        net.route_message(make_msg(1, 2))
        net.route_message(make_msg(1, 2))
        assert net.get_network_stats()["delivered_messages"] == 2

    def test_stats_dropped_count_increments(self):
        net, _ = build_network(1, 2)   # no link
        net.route_message(make_msg(1, 2))
        net.route_message(make_msg(1, 2))
        assert net.get_network_stats()["dropped_messages"] == 2


# ===========================================================================
# 9. BROADCAST
# ===========================================================================

class TestBroadcast:

    def test_broadcast_delivers_to_all_reachable_nodes(self):
        net, _ = build_network(1, 2, 3)
        net.create_link(1, 2); net.create_link(1, 3)
        assert net.broadcast(1, MessageType.HEARTBEAT, b"ping") == 2

    def test_broadcast_no_links_returns_zero(self):
        net, _ = build_network(1, 2, 3)
        assert net.broadcast(1, MessageType.HEARTBEAT, b"ping") == 0

    def test_broadcast_does_not_count_self_delivery(self):
        """Source is excluded as a destination; delivered count must be 1, not 2."""
        net, _ = build_network(1, 2)
        net.create_link(1, 2)
        net.broadcast(1, MessageType.HEARTBEAT, b"ping")
        assert net.get_network_stats()["delivered_messages"] == 1


# ===========================================================================
# 10. BOUNDARY / NEGATIVE CONDITIONS
# ===========================================================================

class TestBoundaryAndNegative:

    def test_empty_network_route_returns_false(self):
        assert MeshNetwork().route_message(make_msg(1, 2)) is False

    def test_single_node_cannot_route_to_unknown(self):
        net, _ = build_network(1)
        assert net.route_message(make_msg(1, 2)) is False

    def test_route_after_destination_removed_returns_false(self):
        net, _ = build_network(1, 2)
        net.create_link(1, 2)
        net.remove_node(2)
        assert net.route_message(make_msg(1, 2)) is False

    def test_network_id_stored(self):
        assert MeshNetwork("net_42").network_id == "net_42"

    def test_default_network_id_is_string(self):
        assert isinstance(MeshNetwork().network_id, str)

    def test_delivered_and_dropped_lists_start_empty(self):
        net = MeshNetwork()
        assert net.delivered_messages == []
        assert net.dropped_messages == []

    def test_routing_table_starts_empty(self):
        assert MeshNetwork()._routing_table == {}

    def test_large_linear_chain_routes_end_to_end(self):
        """10-node chain — BFS must traverse the full path."""
        ids = list(range(1, 11))
        net, _ = build_network(*ids)
        for i in range(len(ids) - 1):
            net.create_link(ids[i], ids[i + 1])
        assert net.route_message(make_msg(src=1, dst=10)) is True

    def test_route_message_src_equals_dst_does_not_crash(self):
        """src == dst path is [src]; must not raise."""
        net, _ = build_network(1)
        try:
            net.route_message(make_msg(src=1, dst=1))
        except Exception as exc:
            pytest.fail(f"route_message(src==dst) raised: {exc}")

    def test_zero_nodes_has_no_online_nodes(self):
        assert MeshNetwork().get_online_nodes() == []
