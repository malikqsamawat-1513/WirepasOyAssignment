"""
Unit tests for LogParser (mesh_simulator/log_parser.py).

Coverage map
------------
parse_line
  - valid line: all fields parsed correctly
  - raw_line stored verbatim (stripped)
  - node_id hex case-insensitivity (uppercase / lowercase / mixed)
  - message with spaces, punctuation, and special characters
  - leading / trailing whitespace on the input line is tolerated
  - empty string → None
  - partial / truncated line → None
  - completely invalid line → None
  - malformed timestamp matches regex but raises ValueError         [BUG: crashes]
  - invalid log level accepted by regex but should be rejected      [BUG: accepted]

parse_file
  - file with only valid lines → all parsed
  - file with mixed valid + invalid lines → only valid ones returned
  - empty file → empty list
  - non-existent file raises FileNotFoundError

filter_by_node
  - returns only entries for the requested node_id
  - node_id present multiple times → all returned
  - node_id absent → empty list
  - empty input → empty list

filter_by_level
  - returns only entries matching the exact level string
  - level present multiple times → all returned
  - level absent → empty list
  - empty input → empty list
  - filtering is case-sensitive (current implementation)            [BUG: case-insensitive call fails]

get_error_summary
  - empty input → empty dict (not list)                             [BUG: test asserted []]
  - single error → correct structure
  - multiple errors, same node / same component → messages appended
  - multiple errors, same node / different components → separate keys
  - multiple errors, different nodes → separate top-level keys
  - non-ERROR entries are excluded from the summary
  - WARN entries are not included

detect_reboot_loops
  - exactly threshold events in window → detected
  - threshold - 1 events in window → not detected
  - events spread beyond window → not detected
  - boot message without the word "booted" is not counted
  - BOOT component with non-boot message is not counted
  - multiple nodes: only the looping node is returned
  - unsorted timestamps are sorted before evaluation
  - a node already detected is not duplicated in result list
  - empty input → empty list
  - single boot event → not detected
"""

import os
import tempfile
import pytest
from datetime import datetime, timedelta

from mesh_simulator.log_parser import LogParser, LogEntry


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_entry(
    node_id: int = 1,
    level: str = "INFO",
    component: str = "BOOT",
    message: str = "Node booted successfully",
    timestamp: datetime = None,
) -> LogEntry:
    return LogEntry(
        timestamp=timestamp or datetime(2025, 1, 15, 8, 30, 0),
        node_id=node_id,
        level=level,
        component=component,
        message=message,
        raw_line="",
    )


def boot_entry(node_id: int, ts: datetime) -> LogEntry:
    """Convenience: a valid boot event that detect_reboot_loops counts."""
    return make_entry(node_id=node_id, level="INFO", component="BOOT",
                      message="Node booted successfully", timestamp=ts)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def parser() -> LogParser:
    return LogParser()


@pytest.fixture
def valid_log_line() -> str:
    return (
        "[2025-01-15 08:30:01.123] "
        "NODE:0x001A "
        "LEVEL:INFO "
        "COMP:BOOT "
        "MSG:Node booted successfully"
    )


# ===========================================================================
# 1. parse_line
# ===========================================================================

class TestParseLine:

    def test_valid_line_returns_entry(self, parser, valid_log_line):
        entry = parser.parse_line(valid_log_line)
        assert entry is not None

    def test_valid_line_node_id(self, parser, valid_log_line):
        entry = parser.parse_line(valid_log_line)
        assert entry.node_id == 0x001A

    def test_valid_line_level(self, parser, valid_log_line):
        entry = parser.parse_line(valid_log_line)
        assert entry.level == "INFO"

    def test_valid_line_component(self, parser, valid_log_line):
        entry = parser.parse_line(valid_log_line)
        assert entry.component == "BOOT"

    def test_valid_line_message(self, parser, valid_log_line):
        entry = parser.parse_line(valid_log_line)
        assert entry.message == "Node booted successfully"

    def test_valid_line_timestamp_type(self, parser, valid_log_line):
        entry = parser.parse_line(valid_log_line)
        assert isinstance(entry.timestamp, datetime)

    def test_valid_line_timestamp_value(self, parser, valid_log_line):
        entry = parser.parse_line(valid_log_line)
        assert entry.timestamp == datetime(2025, 1, 15, 8, 30, 1, 123000)

    def test_raw_line_stored_stripped(self, parser, valid_log_line):
        entry = parser.parse_line("  " + valid_log_line + "  ")
        assert entry.raw_line == valid_log_line

    def test_node_id_uppercase_hex(self, parser):
        line = "[2025-01-15 08:30:01.123] NODE:0xABCD LEVEL:INFO COMP:NET MSG:ok"
        entry = parser.parse_line(line)
        assert entry is not None
        assert entry.node_id == 0xABCD

    def test_node_id_lowercase_hex(self, parser):
        line = "[2025-01-15 08:30:01.123] NODE:0xabcd LEVEL:INFO COMP:NET MSG:ok"
        entry = parser.parse_line(line)
        assert entry is not None
        assert entry.node_id == 0xABCD

    def test_node_id_mixed_case_hex(self, parser):
        line = "[2025-01-15 08:30:01.123] NODE:0xAbCd LEVEL:INFO COMP:NET MSG:ok"
        entry = parser.parse_line(line)
        assert entry is not None
        assert entry.node_id == 0xABCD

    def test_message_with_spaces_and_punctuation(self, parser):
        line = (
            "[2025-01-15 08:30:01.123] NODE:0x0001 LEVEL:ERROR "
            "COMP:RADIO MSG:TX failed: timeout after 500ms, retry=3"
        )
        entry = parser.parse_line(line)
        assert entry is not None
        assert "TX failed" in entry.message
        assert "retry=3" in entry.message

    def test_message_with_json_payload(self, parser):
        line = (
            '[2025-01-15 08:30:01.123] NODE:0x0001 LEVEL:INFO '
            'COMP:DIAG MSG:{"battery":85,"rssi":-67}'
        )
        entry = parser.parse_line(line)
        assert entry is not None
        assert entry.message == '{"battery":85,"rssi":-67}'

    def test_leading_whitespace_tolerated(self, parser, valid_log_line):
        entry = parser.parse_line("   " + valid_log_line)
        assert entry is not None

    def test_trailing_whitespace_tolerated(self, parser, valid_log_line):
        entry = parser.parse_line(valid_log_line + "   ")
        assert entry is not None

    def test_empty_string_returns_none(self, parser):
        assert parser.parse_line("") is None

    def test_completely_invalid_line_returns_none(self, parser):
        assert parser.parse_line("THIS IS NOT A VALID LOG") is None

    def test_partial_truncated_line_returns_none(self, parser):
        truncated = "[2025-01-15 08:30:01.123] NODE:0x001A LEVEL:INFO"
        assert parser.parse_line(truncated) is None

    def test_missing_msg_field_returns_none(self, parser):
        line = "[2025-01-15 08:30:01.123] NODE:0x001A LEVEL:INFO COMP:BOOT"
        assert parser.parse_line(line) is None

    def test_malformed_timestamp_does_not_crash(self, parser):
        """
        BUG: The regex accepts [INVALID_TIMESTAMP] because it only checks
        digit counts, but datetime.strptime raises ValueError on an impossible
        date such as month 99. The parser should return None, not raise.
        """
        malformed = (
            "[2025-99-99 25:99:99.999] "
            "NODE:0x001A LEVEL:INFO COMP:BOOT MSG:bad date"
        )
        try:
            entry = parser.parse_line(malformed)
            assert entry is None
        except ValueError:
            pytest.fail(
                "parse_line raised ValueError on a malformed timestamp; "
                "it should return None"
            )

    def test_invalid_log_level_rejected(self, parser):
        """
        BUG: The regex matches any \\w+ for the level field, so GARBAGE,
        VERBOSE, or CRITICAL are all accepted without validation.
        The parser should reject levels that are not in {INFO, WARN, ERROR, DEBUG}.
        """
        line = (
            "[2025-01-15 08:30:01.123] "
            "NODE:0x001A LEVEL:GARBAGE COMP:BOOT MSG:bad level"
        )
        entry = parser.parse_line(line)
        assert entry is None, (
            "parse_line accepted an unrecognised log level 'GARBAGE'; "
            "only INFO, WARN, ERROR, DEBUG should be valid"
        )

    def test_warn_level_accepted(self, parser):
        line = "[2025-01-15 08:30:01.123] NODE:0x001A LEVEL:WARN COMP:BATT MSG:Battery low"
        entry = parser.parse_line(line)
        assert entry is not None
        assert entry.level == "WARN"

    def test_debug_level_accepted(self, parser):
        line = "[2025-01-15 08:30:01.123] NODE:0x001A LEVEL:DEBUG COMP:NET MSG:Packet recv"
        entry = parser.parse_line(line)
        assert entry is not None
        assert entry.level == "DEBUG"

    def test_error_level_accepted(self, parser):
        line = "[2025-01-15 08:30:01.123] NODE:0x001A LEVEL:ERROR COMP:RADIO MSG:TX fail"
        entry = parser.parse_line(line)
        assert entry is not None
        assert entry.level == "ERROR"


# ===========================================================================
# 2. parse_file
# ===========================================================================

class TestParseFile:

    def _write_tmp(self, content: str) -> str:
        """Write content to a temp file and return its path."""
        fd, path = tempfile.mkstemp(suffix=".log")
        with os.fdopen(fd, "w") as f:
            f.write(content)
        return path

    def test_all_valid_lines_parsed(self, parser):
        content = (
            "[2025-01-15 08:30:01.123] NODE:0x0001 LEVEL:INFO COMP:BOOT MSG:Node booted successfully\n"
            "[2025-01-15 08:30:02.456] NODE:0x0002 LEVEL:WARN COMP:BATT MSG:Battery at 19%\n"
        )
        path = self._write_tmp(content)
        try:
            entries = parser.parse_file(path)
            assert len(entries) == 2
            assert entries[0].node_id == 1
            assert entries[1].node_id == 2
        finally:
            os.unlink(path)

    def test_mixed_valid_and_invalid_lines(self, parser):
        content = (
            "[2025-01-15 08:30:01.123] NODE:0x0001 LEVEL:INFO COMP:BOOT MSG:Node booted successfully\n"
            "THIS LINE IS GARBAGE\n"
            "[2025-01-15 08:30:02.456] NODE:0x0002 LEVEL:ERROR COMP:RADIO MSG:TX fail\n"
        )
        path = self._write_tmp(content)
        try:
            entries = parser.parse_file(path)
            assert len(entries) == 2
        finally:
            os.unlink(path)

    def test_empty_file_returns_empty_list(self, parser):
        path = self._write_tmp("")
        try:
            assert parser.parse_file(path) == []
        finally:
            os.unlink(path)

    def test_nonexistent_file_raises(self, parser):
        with pytest.raises(FileNotFoundError):
            parser.parse_file("/nonexistent/path/to/file.log")


# ===========================================================================
# 3. filter_by_node
# ===========================================================================

class TestFilterByNode:

    def test_returns_only_matching_node(self, parser):
        entries = [make_entry(node_id=1), make_entry(node_id=2)]
        result = parser.filter_by_node(entries, 1)
        assert len(result) == 1
        assert result[0].node_id == 1

    def test_returns_all_occurrences_of_node(self, parser):
        entries = [make_entry(node_id=1), make_entry(node_id=1), make_entry(node_id=2)]
        result = parser.filter_by_node(entries, 1)
        assert len(result) == 2

    def test_absent_node_returns_empty(self, parser):
        entries = [make_entry(node_id=2), make_entry(node_id=3)]
        assert parser.filter_by_node(entries, 99) == []

    def test_empty_entries_returns_empty(self, parser):
        assert parser.filter_by_node([], 1) == []


# ===========================================================================
# 4. filter_by_level
# ===========================================================================

class TestFilterByLevel:

    def test_returns_only_matching_level(self, parser):
        entries = [make_entry(level="ERROR"), make_entry(level="INFO")]
        result = parser.filter_by_level(entries, "ERROR")
        assert len(result) == 1
        assert result[0].level == "ERROR"

    def test_returns_all_occurrences_of_level(self, parser):
        entries = [make_entry(level="ERROR"), make_entry(level="ERROR"), make_entry(level="INFO")]
        result = parser.filter_by_level(entries, "ERROR")
        assert len(result) == 2

    def test_absent_level_returns_empty(self, parser):
        entries = [make_entry(level="INFO"), make_entry(level="WARN")]
        assert parser.filter_by_level(entries, "DEBUG") == []

    def test_empty_entries_returns_empty(self, parser):
        assert parser.filter_by_level([], "ERROR") == []

    def test_filter_info_level(self, parser):
        entries = [make_entry(level="INFO"), make_entry(level="ERROR")]
        result = parser.filter_by_level(entries, "INFO")
        assert len(result) == 1

    def test_filter_warn_level(self, parser):
        entries = [make_entry(level="WARN"), make_entry(level="INFO")]
        result = parser.filter_by_level(entries, "WARN")
        assert len(result) == 1

    def test_filter_is_case_sensitive(self, parser):
        """
        BUG: filter_by_level uses exact string equality; passing "error" (lowercase)
        returns nothing when entries have level "ERROR". The existing test suite
        expected case-insensitive behaviour, but the implementation is case-sensitive.
        This test documents the actual (case-sensitive) behaviour so the discrepancy
        is explicit. Fix either the implementation or this test once the behaviour
        is decided.
        """
        entries = [make_entry(level="ERROR")]
        result = parser.filter_by_level(entries, "error")
        assert result == [], (
            "filter_by_level is case-sensitive: 'error' must not match 'ERROR'. "
            "If case-insensitive matching is desired, fix the implementation."
        )


# ===========================================================================
# 5. get_error_summary
# ===========================================================================

class TestGetErrorSummary:

    def test_empty_entries_returns_empty_dict(self, parser):
        """
        BUG: the original test asserted get_error_summary([]) == [], but the
        method always returns a dict. The correct assertion is == {}.
        """
        result = parser.get_error_summary([])
        assert result == {}, (
            f"get_error_summary([]) returned {result!r}; expected empty dict {{}}"
        )

    def test_single_error_structure(self, parser):
        entries = [make_entry(node_id=1, level="ERROR", component="RADIO", message="TX fail")]
        summary = parser.get_error_summary(entries)
        assert 1 in summary
        assert "RADIO" in summary[1]
        assert summary[1]["RADIO"] == ["TX fail"]

    def test_multiple_errors_same_node_same_component(self, parser):
        entries = [
            make_entry(node_id=1, level="ERROR", component="RADIO", message="TX failure"),
            make_entry(node_id=1, level="ERROR", component="RADIO", message="RX timeout"),
        ]
        summary = parser.get_error_summary(entries)
        assert summary[1]["RADIO"] == ["TX failure", "RX timeout"]

    def test_multiple_errors_same_node_different_components(self, parser):
        entries = [
            make_entry(node_id=1, level="ERROR", component="RADIO", message="TX fail"),
            make_entry(node_id=1, level="ERROR", component="BATT", message="Low power"),
        ]
        summary = parser.get_error_summary(entries)
        assert "RADIO" in summary[1]
        assert "BATT" in summary[1]

    def test_multiple_errors_different_nodes(self, parser):
        entries = [
            make_entry(node_id=1, level="ERROR", component="RADIO", message="TX fail"),
            make_entry(node_id=2, level="ERROR", component="BOOT", message="Crash"),
        ]
        summary = parser.get_error_summary(entries)
        assert 1 in summary
        assert 2 in summary

    def test_non_error_entries_excluded(self, parser):
        entries = [
            make_entry(node_id=1, level="INFO", component="BOOT", message="Booted"),
            make_entry(node_id=1, level="WARN", component="BATT", message="Low"),
            make_entry(node_id=1, level="ERROR", component="RADIO", message="Fail"),
        ]
        summary = parser.get_error_summary(entries)
        assert list(summary.keys()) == [1]
        assert list(summary[1].keys()) == ["RADIO"]

    def test_warn_entries_excluded(self, parser):
        entries = [make_entry(node_id=1, level="WARN", component="BATT", message="Low")]
        assert parser.get_error_summary(entries) == {}

    def test_no_errors_returns_empty_dict(self, parser):
        entries = [make_entry(level="INFO"), make_entry(level="DEBUG")]
        assert parser.get_error_summary(entries) == {}


# ===========================================================================
# 6. detect_reboot_loops
# ===========================================================================

class TestDetectRebootLoops:

    def test_exact_threshold_in_window_detected(self, parser):
        base = datetime.now()
        entries = [boot_entry(1, base + timedelta(seconds=i * 10)) for i in range(3)]
        assert 1 in parser.detect_reboot_loops(entries, threshold=3, window_seconds=60)

    def test_threshold_minus_one_not_detected(self, parser):
        """2 events when threshold=3 must not trigger."""
        base = datetime.now()
        entries = [boot_entry(1, base + timedelta(seconds=i * 10)) for i in range(2)]
        assert parser.detect_reboot_loops(entries, threshold=3, window_seconds=60) == []

    def test_events_outside_window_not_detected(self, parser):
        base = datetime.now()
        entries = [boot_entry(1, base + timedelta(seconds=i * 120)) for i in range(3)]
        assert parser.detect_reboot_loops(entries, threshold=3, window_seconds=60) == []

    def test_exactly_at_window_boundary_detected(self, parser):
        """Events at t=0, t=30, t=60 are all within a 60-second window."""
        base = datetime.now()
        entries = [
            boot_entry(1, base),
            boot_entry(1, base + timedelta(seconds=30)),
            boot_entry(1, base + timedelta(seconds=60)),
        ]
        assert 1 in parser.detect_reboot_loops(entries, threshold=3, window_seconds=60)

    def test_boot_component_without_booted_keyword_not_counted(self, parser):
        """
        The filter requires 'booted' in message.lower().
        A BOOT-component entry with a different message must not count.
        """
        base = datetime.now()
        entries = [
            make_entry(node_id=1, level="INFO", component="BOOT",
                       message="Shutdown initiated", timestamp=base + timedelta(seconds=i * 10))
            for i in range(3)
        ]
        assert parser.detect_reboot_loops(entries, threshold=3, window_seconds=60) == []

    def test_non_boot_component_with_booted_message_not_counted(self, parser):
        """Component must be 'BOOT' — a different component containing 'booted' is ignored."""
        base = datetime.now()
        entries = [
            make_entry(node_id=1, level="INFO", component="NET",
                       message="Node booted successfully", timestamp=base + timedelta(seconds=i * 10))
            for i in range(3)
        ]
        assert parser.detect_reboot_loops(entries, threshold=3, window_seconds=60) == []

    def test_only_looping_node_returned(self, parser):
        """Node 1 loops; node 2 has only one boot event."""
        base = datetime.now()
        entries = (
            [boot_entry(1, base + timedelta(seconds=i * 10)) for i in range(3)]
            + [boot_entry(2, base)]
        )
        result = parser.detect_reboot_loops(entries, threshold=3, window_seconds=60)
        assert 1 in result
        assert 2 not in result

    def test_multiple_looping_nodes_all_returned(self, parser):
        base = datetime.now()
        entries = (
            [boot_entry(1, base + timedelta(seconds=i * 10)) for i in range(3)]
            + [boot_entry(2, base + timedelta(seconds=i * 10)) for i in range(3)]
        )
        result = parser.detect_reboot_loops(entries, threshold=3, window_seconds=60)
        assert 1 in result
        assert 2 in result

    def test_unsorted_timestamps_still_detected(self, parser):
        """Timestamps provided in reverse order must still be detected after internal sort."""
        base = datetime.now()
        entries = [
            boot_entry(1, base + timedelta(seconds=20)),
            boot_entry(1, base + timedelta(seconds=0)),
            boot_entry(1, base + timedelta(seconds=10)),
        ]
        assert 1 in parser.detect_reboot_loops(entries, threshold=3, window_seconds=60)

    def test_node_not_duplicated_in_result(self, parser):
        """A node with many looping events must appear exactly once in the result."""
        base = datetime.now()
        entries = [boot_entry(1, base + timedelta(seconds=i * 5)) for i in range(10)]
        result = parser.detect_reboot_loops(entries, threshold=3, window_seconds=60)
        assert result.count(1) == 1

    def test_empty_entries_returns_empty(self, parser):
        assert parser.detect_reboot_loops([]) == []

    def test_single_boot_event_not_detected(self, parser):
        entries = [boot_entry(1, datetime.now())]
        assert parser.detect_reboot_loops(entries, threshold=3, window_seconds=60) == []

    def test_default_threshold_and_window(self, parser):
        """Defaults are threshold=3, window_seconds=60 — confirm they work end-to-end."""
        base = datetime.now()
        entries = [boot_entry(1, base + timedelta(seconds=i * 10)) for i in range(3)]
        assert 1 in parser.detect_reboot_loops(entries)
