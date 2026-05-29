# Mesh Network Simulator — Test Suite
## By: Malik Quamrus Samawat

A test suite for a Wirepas-style IoT mesh network simulator, covering node
lifecycle, message routing, log parsing, and end-to-end integration scenarios.
The tests are designed to expose intentional bugs in the simulator source code.

---

## Project structure

```
scaffold/
├── demo.py                        # Run this first to see the simulator in action
│
├── mesh_simulator/                # Simulator source package (contains bugs)
│   ├── __init__.py
│   ├── message.py                 # MeshMessage, MessageType — message data model
│   ├── node.py                    # MeshNode — device lifecycle, battery, send/receive
│   ├── network.py                 # MeshNetwork — routing, BFS path-finding, stats
│   └── log_parser.py              # LogParser — serial log ingestion and analysis
│
├── logs/
│   └── network_test_run_001.log   # Sample serial log output from a test run
│
├── tests/                         # All test files live here
│   ├── test_node.py               # Unit tests — MeshNode          (69 tests)
│   ├── test_message.py            # Unit tests — MeshMessage       (66 tests)
│   ├── test_network.py            # Unit tests — MeshNetwork       (76 tests)
│   ├── test_log_parser.py         # Unit tests — LogParser         (60 tests)
│   └── test_integration.py        # Integration — cross-component  (38 tests)
│
├── log_analysis/                  # (Bonus) Log analysis script and output
│   ├── analyse_log.py             # Script that parses logs/network_test_run_001.log
│   └── analysis_report.txt        # Generated report from the sample log file
│
├── BUG_REPORT.md                  # Full report of all 14 bugs found by the tests
├── requirements.txt               # Python dependencies
└── README.md
```

---

## Environment setup

### Requirements

| Dependency | Version | Purpose |
|---|---|---|
| Python | ≥ 3.10 | `list[X]` type hints in the simulator source require 3.10+ |
| pytest | ≥ 7.0 | Test runner |

No third-party runtime libraries are required — the simulator uses only the
Python standard library (`re`, `dataclasses`, `datetime`, `enum`, `time`,
`logging`).

### 1 — Clone the repository and enter the project root

```bash
git clone https://github.com/malikqsamawat-1513/WirepasOyAssignment.git
cd WirepasOyAssignment/scaffold
```

All commands in this guide must be run from `scaffold/` — the directory that
contains `mesh_simulator/` and `tests/`. pytest needs to see `mesh_simulator/`
as a package on the import path.

### 2 — Create and activate a virtual environment

```bash
python3 -m venv .venv
# or
python -m venv .venv

# macOS / Linux
source .venv/bin/activate

# Windows (PowerShell)
.venv\Scripts\Activate.ps1
```

### 3 — Install dependencies

```bash
pip install -r requirements.txt
```

`requirements.txt` contains:

```
pytest>=7.0
```

To pin the exact version used during development:

```bash
pip install "pytest==9.0.3"
```

### 4 — Verify the setup

```bash
python -m pytest --version
# pytest 9.0.3

python -c "from mesh_simulator import MeshNode, MeshNetwork, MeshMessage, LogParser; print('OK')"
# OK
```

---

## Running the demo (optional)

Before running the tests, `demo.py` gives a quick visual tour of the simulator
in action. It does not depend on pytest:

```bash
# From scaffold/
python demo.py
```

The demo intentionally surfaces some of the simulator bugs — unexpected outputs
are expected and are documented in the script's comments.

---

## Running the tests

All pytest commands are run from `scaffold/` so that `mesh_simulator/` is on
the Python path. pytest discovers tests inside `tests/` automatically.

### Full test suite

```bash
# From scaffold/
python -m pytest tests/ -v
```

Expected outcome against the **unpatched** simulator:

```
309 tests collected
268 passed
 41 failed     ← each failure maps to a documented bug in BUG_REPORT.md
```

For a compact summary without full tracebacks:

```bash
python -m pytest tests/ --tb=short
python -m pytest tests/ --tb=no -q
```

---

### Individual test files

```bash
python -m pytest tests/test_node.py -v
python -m pytest tests/test_message.py -v
python -m pytest tests/test_network.py -v
python -m pytest tests/test_log_parser.py -v
python -m pytest tests/test_integration.py -v
```

Per-file breakdown against the unpatched simulator:

| File | Tests | Passing | Failing |
|---|---|---|---|
| `tests/test_node.py` | 69 | 63 | 6 |
| `tests/test_message.py` | 66 | 56 | 10 |
| `tests/test_network.py` | 76 | 61 | 15 |
| `tests/test_log_parser.py` | 60 | 58 | 2 |
| `tests/test_integration.py` | 38 | 30 | 8 |
| **Total** | **309** | **268** | **41** |

---

### Individual test classes

```bash
python -m pytest tests/test_node.py::TestBootLifecycle -v
python -m pytest tests/test_node.py::TestBatteryBehavior -v
python -m pytest tests/test_network.py::TestNetworkStats -v
python -m pytest tests/test_network.py::TestHopTracking -v
python -m pytest tests/test_log_parser.py::TestDetectRebootLoops -v
```

---

### Individual test functions

```bash
# Unit test inside a class
python -m pytest tests/test_node.py::TestBootLifecycle::test_boot_fails_when_battery_empty -v
python -m pytest tests/test_node.py::TestQueueDepth::test_queue_depth_matches_message_queue -v
python -m pytest tests/test_network.py::TestNodeManagement::test_remove_node_cleans_routing -v

# Integration test — top-level function (no wrapping class)
python -m pytest tests/test_integration.py::test_remove_relay_node_then_route_does_not_crash -v
python -m pytest tests/test_integration.py::test_hop_count_incremented_after_multihop_routing -v
```

---

### Filtering by name keyword

`-k` matches against any part of the test name, class name, or file name:

```bash
# All tests whose name contains "battery"
python -m pytest tests/ -k "battery" -v

# All hop-count related tests
python -m pytest tests/ -k "hop" -v

# All tests for a specific bug area
python -m pytest tests/ -k "TestQueueDepth or TestHopTracking or TestNetworkStats" -v

# Skip a failing group while working on an unrelated fix
python -m pytest tests/test_network.py -k "not TestNetworkStats" -v
```

---

### Useful flags

| Flag | Effect |
|---|---|
| `-v` | Verbose — print each test name with PASSED / FAILED |
| `-x` | Stop immediately after the first failure |
| `--maxfail=N` | Stop after N failures |
| `--tb=short` | Compact tracebacks (recommended default) |
| `--tb=no` | Pass/fail summary only — no tracebacks |
| `--lf` | Re-run only the tests that failed in the last run |
| `-q` | Quiet mode — minimal output |
| `--durations=10` | Show the 10 slowest tests |

Recommended workflow while fixing a bug:

```bash
# 1. Run only the previously-failing tests; stop on the first new failure
python -m pytest tests/ --lf -x --tb=short

# 2. Once the targeted tests pass, run the full suite to check for regressions
python -m pytest tests/ --tb=short
```

---

### Running the log analysis script (bonus)

`log_analysis/analyse_log.py` reads the sample log file at
`logs/network_test_run_001.log`, runs it through `LogParser`, and writes a
structured report to `log_analysis/analysis_report.txt`.

#### Run the script

```bash
# From scaffold/
python log_analysis/analyse_log.py
```

The script prints a summary to the terminal and writes the full report to disk:

```
Parsed 142 log entries from logs/network_test_run_001.log
Report written to log_analysis/analysis_report.txt
```

#### What the report contains

The generated `analysis_report.txt` covers four sections:

| Section | What it shows |
|---|---|
| **Entry summary** | Total lines parsed, breakdown by log level (INFO / WARN / ERROR / DEBUG) |
| **Error summary** | All ERROR-level entries grouped by node ID and component |
| **Reboot loop detection** | Any node that booted 3+ times within a 60-second window |
| **Per-node digest** | For every node seen in the log: first seen, last seen, message count, unique components |

#### Re-generating the report

The script overwrites `analysis_report.txt` on every run, so you can safely
re-run it after editing the log file or patching `LogParser`:

```bash
python log_analysis/analyse_log.py
cat log_analysis/analysis_report.txt
```

#### Running against a different log file

Pass a path as the first argument to analyse any log file that follows the
same format:

```bash
python log_analysis/analyse_log.py path/to/other.log
```

The report is written to `log_analysis/analysis_report.txt` regardless of the
input path. If the input file does not exist the script exits with a clear
error message rather than producing an empty report.

---

## Assumptions and design decisions

### Tests live in `tests/`, imports target `mesh_simulator/`

All test files import from `mesh_simulator` (e.g.,
`from mesh_simulator.node import MeshNode`). Running pytest from `scaffold/`
puts `mesh_simulator/` on the Python path without any additional configuration.
If you move the working directory, the imports will break — always run from
`scaffold/`.

### One test file per module, one integration file for cross-module scenarios

Tests are split into four unit files (one per module) and one integration file,
rather than a single large file. This means:

- A failure in `tests/test_network.py` immediately points to `network.py`
  without needing to read the test name.
- `tests/test_integration.py` owns all scenarios that exercise more than one
  module together. No cross-component scenario is duplicated into a unit file.
- During deduplication, any test that appeared in both a unit file and the
  integration file was consolidated into `test_integration.py`. Unit files
  retain only tests that exercise a single component in isolation.

### Bug-detection tests are plain assertions, not `xfail`

Tests that are expected to fail against the current (buggy) simulator are
written as normal `assert` statements, not marked `@pytest.mark.xfail`. The
test suite is a specification of correct behaviour, not a description of the
current (broken) implementation. A red test means the bug is present; a green
test means it is fixed. Using `xfail` would make it easy to ship a suite that
reports "all passed" against a broken codebase.

### Boundary conditions use literal values

Where a test exercises a boundary (e.g., `battery_level == 30.0` for the
flash guard, `hop_count == max_hops` for expiry), the literal value appears
in the test rather than an expression like `MeshNode.LOW_BATTERY_THRESHOLD - epsilon`.
This makes the intent readable at a glance and causes the test to fail loudly
if the constant is changed without updating the boundary logic to match.

### `LOW_BATTERY` state is tested from both sides

`receive_message` permits nodes in `LOW_BATTERY` state; `send_message` does
not. Both sides are tested explicitly because the two state guards live in
different methods and could regress independently.

### Log-parser integration tests use `tmp_path`

Integration tests that need real files on disk use pytest's built-in
`tmp_path` fixture rather than hardcoded paths or manual `tempfile` calls.
This keeps the working directory clean across runs and is safe for parallel
execution.

### No `conftest.py`

Shared helpers (`build_network`, `make_msg`, `make_entry`, etc.) are defined
at the top of each test file rather than in a `conftest.py`. This keeps each
file fully self-contained — readable and runnable in isolation — at the cost
of some repetition. The helpers are small enough that the clarity trade-off
is worthwhile.
