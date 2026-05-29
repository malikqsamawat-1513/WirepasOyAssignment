"""
analyse_log.py — Mesh Network Log Analyser

Reads a mesh network log file and produces a summary report covering:
  1. Reboot loop detection
  2. Message delivery statistics
  3. Nodes that went offline due to low battery

Usage:
    python analyse_log.py [path/to/logfile.log] [path/to/report.txt]

Defaults:
    log file    -> ../logs/network_test_run_001.log   (relative to this script)
    report file -> analysis_report.txt                (written beside this script)

The report is always written to disk; a short summary is printed to the
terminal on completion.
"""

import sys
import os
import re
from datetime import datetime

# Add scaffold/ to the path so mesh_simulator/ is importable regardless of
# where the script is invoked from.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mesh_simulator.log_parser import LogParser, LogEntry


# ---------------------------------------------------------------------------
# Analysis helpers
# ---------------------------------------------------------------------------

def find_reboot_loops(entries: list[LogEntry]) -> list[dict]:
    """
    Return one record per node stuck in a reboot loop.
    Each record contains:
      node_id, boot_count, first_boot, last_boot, window_seconds
    """
    parser = LogParser()
    looping_ids = parser.detect_reboot_loops(entries, threshold=3, window_seconds=60)

    boot_events = [
        e for e in entries
        if e.component == "BOOT" and "booted" in e.message.lower()
    ]

    records = []
    for node_id in looping_ids:
        node_boots = sorted(
            [e.timestamp for e in boot_events if e.node_id == node_id]
        )
        records.append({
            "node_id": node_id,
            "boot_count": len(node_boots),
            "first_boot": node_boots[0],
            "last_boot": node_boots[-1],
            "window_seconds": round(
                (node_boots[-1] - node_boots[0]).total_seconds(), 1
            ),
        })

    return records


def calc_delivery_stats(entries: list[LogEntry]) -> dict:
    """
    Derive message delivery statistics purely from log entries.

    Counts:
      - messages sent   : TX component INFO lines that mention 'Sent'
      - messages relayed: RX component INFO lines that mention 'Relay'
      - messages delivered: RX component INFO lines that mention 'delivered'
      - messages failed : TX/RX component ERROR lines that mention 'deliver' or 'Failed'

    Also extracts per-message-type breakdown from TX 'Sent' lines.
    """
    sent_entries = [
        e for e in entries
        if e.component == "TX" and e.level == "INFO" and "sent" in e.message.lower()
    ]
    relayed_entries = [
        e for e in entries
        if e.component == "RX" and e.level == "INFO" and "relay" in e.message.lower()
    ]
    delivered_entries = [
        e for e in entries
        if e.component == "RX" and e.level == "INFO" and "delivered" in e.message.lower()
    ]
    failed_entries = [
        e for e in entries
        if e.level == "ERROR" and (
            "failed to deliver" in e.message.lower()
            or "failed to deliver" in e.message.lower()
        )
    ]

    # Extract message types from "Sent <TYPE> ..." lines
    type_pattern = re.compile(r"Sent\s+(\w+)", re.IGNORECASE)
    type_counts: dict[str, int] = {}
    for e in sent_entries:
        m = type_pattern.search(e.message)
        if m:
            msg_type = m.group(1).upper()
            type_counts[msg_type] = type_counts.get(msg_type, 0) + 1

    total_sent = len(sent_entries)
    total_delivered = len(delivered_entries)
    total_failed = len(failed_entries)
    delivery_rate = (
        round(total_delivered / total_sent * 100, 1) if total_sent > 0 else 0.0
    )

    return {
        "total_sent": total_sent,
        "total_relayed": len(relayed_entries),
        "total_delivered": total_delivered,
        "total_failed": total_failed,
        "delivery_rate_pct": delivery_rate,
        "by_type": type_counts,
    }


def find_low_battery_offline_nodes(entries: list[LogEntry]) -> list[dict]:
    """
    Identify nodes that went offline due to battery exhaustion.

    A node qualifies if it has:
      - At least one BATT WARN or BATT ERROR entry, AND
      - A subsequent shutdown / offline event (INFO BOOT 'shutdown' or
        ERROR BATT 'shutting down')

    Returns one record per node with battery timeline and final state.
    """
    all_node_ids = {e.node_id for e in entries}
    records = []

    for node_id in sorted(all_node_ids):
        node_entries = [e for e in entries if e.node_id == node_id]

        batt_warnings = [
            e for e in node_entries
            if e.component == "BATT" and e.level in ("WARN", "ERROR")
        ]
        if not batt_warnings:
            continue

        # Check for a shutdown triggered by battery
        shutdown_entries = [
            e for e in node_entries
            if (
                (e.component == "BATT" and "shutting down" in e.message.lower())
                or (e.component == "BOOT" and "shutdown" in e.message.lower())
            )
        ]
        if not shutdown_entries:
            continue

        # Extract battery percentages from BATT messages
        pct_pattern = re.compile(r"(\d+)%")
        battery_timeline = []
        for e in batt_warnings:
            m = pct_pattern.search(e.message)
            if m:
                battery_timeline.append((e.timestamp, int(m.group(1))))

        records.append({
            "node_id": node_id,
            "battery_timeline": battery_timeline,
            "final_battery_pct": battery_timeline[-1][1] if battery_timeline else None,
            "shutdown_time": shutdown_entries[-1].timestamp,
            "shutdown_message": shutdown_entries[-1].message,
        })

    return records


def get_all_errors(entries: list[LogEntry]) -> dict:
    """Return the full error summary grouped by node and component."""
    parser = LogParser()
    return parser.get_error_summary(entries)


# ---------------------------------------------------------------------------
# Report formatting
# ---------------------------------------------------------------------------

def _hex(node_id: int) -> str:
    return f"0x{node_id:04X}"


def _ts(dt: datetime) -> str:
    return dt.strftime("%H:%M:%S.%f")[:-3]


def format_report(
    log_path: str,
    entries: list[LogEntry],
    reboot_loops: list[dict],
    delivery_stats: dict,
    low_battery_nodes: list[dict],
    error_summary: dict,
) -> str:
    lines = []

    def section(title: str):
        lines.append("")
        lines.append("=" * 60)
        lines.append(f"  {title}")
        lines.append("=" * 60)

    # Header
    lines.append("=" * 60)
    lines.append("  MESH NETWORK LOG ANALYSIS REPORT")
    lines.append("=" * 60)
    lines.append(f"  Log file : {os.path.basename(log_path)}")
    lines.append(f"  Entries  : {len(entries)} parsed")
    first_ts = entries[0].timestamp if entries else None
    last_ts = entries[-1].timestamp if entries else None
    if first_ts and last_ts:
        duration = round((last_ts - first_ts).total_seconds(), 1)
        lines.append(f"  Period   : {_ts(first_ts)} -> {_ts(last_ts)} ({duration}s)")
    node_ids = sorted({e.node_id for e in entries})
    lines.append(f"  Nodes    : {len(node_ids)} seen ({', '.join(_hex(n) for n in node_ids)})")

    # 1. Reboot loops
    section("1. REBOOT LOOP DETECTION")
    if reboot_loops:
        for r in reboot_loops:
            lines.append(f"  [WARNING]  Node {_hex(r['node_id'])} — REBOOT LOOP DETECTED")
            lines.append(f"     Boots in window : {r['boot_count']}")
            lines.append(f"     First boot      : {_ts(r['first_boot'])}")
            lines.append(f"     Last boot       : {_ts(r['last_boot'])}")
            lines.append(f"     Window duration : {r['window_seconds']}s")
    else:
        lines.append("  [OK]  No reboot loops detected.")

    # 2. Delivery stats
    section("2. MESSAGE DELIVERY STATISTICS")
    ds = delivery_stats
    lines.append(f"  Messages sent      : {ds['total_sent']}")
    lines.append(f"  Messages relayed   : {ds['total_relayed']}")
    lines.append(f"  Messages delivered : {ds['total_delivered']}")
    lines.append(f"  Messages failed    : {ds['total_failed']}")
    lines.append(f"  Delivery rate      : {ds['delivery_rate_pct']}%")
    if ds["by_type"]:
        lines.append("  Breakdown by type  :")
        for msg_type, count in sorted(ds["by_type"].items()):
            lines.append(f"    {msg_type:<20} {count}")

    # 3. Low battery / offline nodes
    section("3. NODES OFFLINE DUE TO LOW BATTERY")
    if low_battery_nodes:
        for n in low_battery_nodes:
            lines.append(f"  [WARNING]  Node {_hex(n['node_id'])} — WENT OFFLINE")
            if n["battery_timeline"]:
                for ts, pct in n["battery_timeline"]:
                    marker = "ERROR" if pct <= 10 else "WARN"
                    lines.append(f"     [{marker}] {_ts(ts)} -> battery at {pct}%")
            lines.append(f"     Shutdown at     : {_ts(n['shutdown_time'])}")
            lines.append(f"     Reason          : {n['shutdown_message']}")
    else:
        lines.append("  [OK]  No nodes went offline due to low battery.")

    # 4. Full error summary
    section("4. ALL ERRORS BY NODE")
    if error_summary:
        for node_id in sorted(error_summary):
            lines.append(f"  Node {_hex(node_id)}:")
            for component, messages in sorted(error_summary[node_id].items()):
                for msg in messages:
                    lines.append(f"    [{component}] {msg}")
    else:
        lines.append("  [OK]  No errors recorded.")

    lines.append("")
    lines.append("=" * 60)
    lines.append("  END OF REPORT")
    lines.append("=" * 60)
    lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def analyse(log_path: str, output_path: str = None) -> str:
    if not os.path.exists(log_path):
        raise FileNotFoundError(f"Log file not found: {log_path}")

    parser = LogParser()
    entries = parser.parse_file(log_path)

    if not entries:
        raise ValueError(f"No parseable entries found in: {log_path}")

    reboot_loops    = find_reboot_loops(entries)
    delivery_stats  = calc_delivery_stats(entries)
    low_batt_nodes  = find_low_battery_offline_nodes(entries)
    error_summary   = get_all_errors(entries)

    report = format_report(
        log_path, entries,
        reboot_loops, delivery_stats, low_batt_nodes, error_summary,
    )

    if output_path:
        with open(output_path, "w") as f:
            f.write(report)
        print(f"Parsed {len(entries)} log entries from {os.path.basename(log_path)}")
        print(f"Report written to: {output_path}")
    else:
        print(report)

    return report


def main():
    script_dir = os.path.dirname(os.path.abspath(__file__))

    # scaffold/ is one level above this script (which lives in log_analysis/)
    scaffold_dir = os.path.dirname(script_dir)

    default_log = os.path.join(scaffold_dir, "logs", "network_test_run_001.log")
    default_out = os.path.join(script_dir, "analysis_report.txt")

    log_path    = sys.argv[1] if len(sys.argv) > 1 else default_log
    output_path = sys.argv[2] if len(sys.argv) > 2 else default_out

    try:
        analyse(log_path, output_path)
    except (FileNotFoundError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
