"""FT8 antenna comparison - offline data analysis.

Usage:
    python analyze.py prepare   Copy the measurement portions of the WSJT-X
                                ALL.TXT into data/ALL_FILTERED.TXT. This is the
                                only step that reads the original ALL.TXT (read
                                only).
    python analyze.py analyze   Analyse data/ANT_SW_*.TXT + data/ALL_FILTERED.TXT
                                and write reports/report.html and CSV files.

Conventions:
    * ANT1 / ANT2 are logical antennas; config.yaml maps them to the labels
      recorded in the switch logs (e.g. DBZ / LOG).
    * The signed SNR difference is always ANT2 - ANT1.
    * All times are UTC. An FT8 slot is 15 s; its nominal signal occupies
      0.50-13.14 s after the slot start.
"""

import argparse
import csv
import html
import logging
import os
import re
import statistics
import sys
import time
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

APP_DIR = Path(__file__).resolve().parent
CONFIG_FILE = APP_DIR / "config.yaml"
LOG_FILE = APP_DIR / "analysis.log"

SWITCH_LOG_GLOB = "ANT_SW_*.TXT"
SNAPSHOT_NAME = "ALL_FILTERED.TXT"
REPORT_NAME = "report.html"
MEASUREMENTS_CSV = "measurements.csv"
PAIRS_CSV = "paired_measurements.csv"
STATIONS_CSV = "per_station.csv"

ANTENNAS = ("ANT1", "ANT2")
END_LABEL = "END"
SLOT = timedelta(seconds=15)
PAIR_OFFSET = timedelta(seconds=30)
SIGNAL_START = timedelta(seconds=0.50)
SIGNAL_END = timedelta(seconds=13.14)
SWITCH_SECONDS = (29, 59)            # Planned switches of the collection app
SLOTS_PER_ANTENNA_HOUR = 120         # 240 slots per hour, half per antenna
FREQUENCY_MATCH_MHZ = 0.0005

COLOURS = {"ANT1": "#2563eb", "ANT2": "#16a34a", "TIE": "#9ca3af"}

logger = logging.getLogger("analyze")


# ---------------------------------------------------------------------------
# Configuration and logging
# ---------------------------------------------------------------------------

def _require(section, key: str, where: str):
    if not isinstance(section, dict) or key not in section:
        raise ValueError(f"missing '{where}.{key}' in configuration")
    return section[key]


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate_config(config: dict) -> None:
    """Check all configuration values; raise ValueError on the first problem."""
    if not isinstance(config, dict):
        raise ValueError("configuration file is empty or not a mapping")
    analysis = _require(config, "analysis", "root")
    for key in ("all_txt_path", "data_dir", "report_dir"):
        value = _require(analysis, key, "analysis")
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"analysis.{key} must be a non-empty string")
    if not _is_number(_require(analysis, "dial_frequency_mhz", "analysis")) \
            or analysis["dial_frequency_mhz"] <= 0:
        raise ValueError("analysis.dial_frequency_mhz must be a number > 0")
    if not _is_number(_require(analysis, "weak_snr_threshold_db", "analysis")):
        raise ValueError("analysis.weak_snr_threshold_db must be a number")
    if not _is_number(_require(analysis, "audio_tolerance_hz", "analysis")) \
            or analysis["audio_tolerance_hz"] < 0:
        raise ValueError("analysis.audio_tolerance_hz must be a number >= 0")
    for key in ("min_weak_pairs", "per_station_sample_size"):
        value = _require(analysis, key, "analysis")
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise ValueError(f"analysis.{key} must be an integer >= 1")
    if not isinstance(_require(analysis, "write_csv", "analysis"), bool):
        raise ValueError("analysis.write_csv must be true or false")

    antennas = _require(config, "antennas", "root")
    labels = []
    for key in ANTENNAS:
        label = _require(antennas, key, "antennas")
        if not isinstance(label, str) or not label.strip() or "," in label:
            raise ValueError(f"antennas.{key} must be a non-empty label without commas")
        if label.strip().upper() == END_LABEL:
            raise ValueError(f"antennas.{key} must not be '{END_LABEL}'")
        labels.append(label.strip())
    if labels[0] == labels[1]:
        raise ValueError("antennas.ANT1 and antennas.ANT2 must differ")

    level = _require(config.get("logging", {}), "level", "logging")
    if not isinstance(logging.getLevelName(str(level).upper()), int):
        raise ValueError(f"invalid logging.level '{level}'")


def load_config(path: Path) -> dict:
    """Load and validate config.yaml. Raises OSError, yaml.YAMLError or ValueError."""
    with open(path, encoding="utf-8") as file:
        config = yaml.safe_load(file)
    validate_config(config)
    return config


def setup_logging(level_name: str = "INFO") -> None:
    """Send traces with UTC timestamps to the console and analysis.log."""
    formatter = logging.Formatter(
        "%(asctime)s.%(msecs)03dZ %(levelname)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S")
    formatter.converter = time.gmtime
    console = logging.StreamHandler()
    console.setFormatter(formatter)
    log_file = logging.FileHandler(LOG_FILE, encoding="utf-8")
    log_file.setFormatter(formatter)
    logger.handlers = [console, log_file]
    logger.setLevel(level_name.upper())


def resolve_path(value: str) -> Path:
    """Resolve a configured directory relative to the application directory."""
    path = Path(os.path.expandvars(value))
    return path if path.is_absolute() else (APP_DIR / path).resolve()


def locate_all_txt(setting: str) -> Path:
    """Return the WSJT-X ALL.TXT path; raise FileNotFoundError if it does not exist.

    "auto" uses the Windows default %LOCALAPPDATA%\\WSJT-X\\ALL.TXT. The
    filesystem is never searched.
    """
    if setting.strip().lower() == "auto":
        local_app_data = os.environ.get("LOCALAPPDATA")
        if not local_app_data:
            raise FileNotFoundError("LOCALAPPDATA is not set; configure all_txt_path")
        path = Path(local_app_data) / "WSJT-X" / "ALL.TXT"
    else:
        path = Path(os.path.expandvars(setting))
    if not path.is_file():
        raise FileNotFoundError(f"WSJT-X log not found: {path}")
    return path


# ---------------------------------------------------------------------------
# Switch logs (ANT_SW_*.TXT)
# ---------------------------------------------------------------------------

@dataclass
class StableInterval:
    """Time during which one antenna was selected and stable."""
    antenna: str
    start: datetime
    end: datetime


@dataclass
class Session:
    """One measurement session: first selection until END (or last entry)."""
    source: str
    start: datetime
    end: datetime
    complete: bool
    intervals: list
    selections: Counter


def parse_utc(text: str) -> datetime:
    """Parse '2026-12-24T21:29:59.124Z' into an aware UTC datetime."""
    return datetime.strptime(text.strip(), "%Y-%m-%dT%H:%M:%S.%fZ").replace(
        tzinfo=timezone.utc)


def scheduled_switch_start(logged: datetime) -> datetime:
    """Return the conservative end of the preceding stable interval.

    Planned switches start at UTC :29.000 / :59.000 and are logged after the
    relay has settled, so the stable interval before them ends at the whole
    second. Other events (quit, failure) end the interval at the logged time.
    """
    if logged.second in SWITCH_SECONDS:
        return logged.replace(microsecond=0)
    return logged


def build_sessions(source: str, events: list, label_to_key: dict) -> list:
    """Split (timestamp, label) events into sessions at END markers."""
    sessions = []
    selections = []
    for stamp, label in events:
        if label == END_LABEL:
            if selections:
                sessions.append(_make_session(source, selections, stamp))
            selections = []
        else:
            selections.append((stamp, label_to_key[label]))
    if selections:
        sessions.append(_make_session(source, selections, None))
    return sessions


def _make_session(source: str, selections: list, end_stamp) -> Session:
    intervals = []
    boundaries = [stamp for stamp, _ in selections[1:]]
    if end_stamp is not None:
        boundaries.append(end_stamp)
    for (start, antenna), next_stamp in zip(selections, boundaries):
        end = scheduled_switch_start(next_stamp)
        if end > start:
            intervals.append(StableInterval(antenna, start, end))
    # Without END the last antenna's stable period has no known end:
    # do not extrapolate beyond the last logged entry.
    session_end = end_stamp if end_stamp is not None else selections[-1][0]
    counts = Counter(antenna for _, antenna in selections)
    return Session(source, selections[0][0], session_end, end_stamp is not None,
                   intervals, counts)


def read_switch_log(path: Path, label_to_key: dict) -> list:
    """Read one ANT_SW file into sessions; raise ValueError on invalid content."""
    events = []
    with open(path, encoding="utf-8", newline="") as file:
        reader = csv.reader(file)
        header = next(reader, None)
        if header != ["timestamp_utc", "antenna"]:
            raise ValueError(f"{path.name}: unexpected header {header}")
        for line_number, row in enumerate(reader, start=2):
            if not row:
                continue
            if len(row) != 2:
                raise ValueError(f"{path.name}:{line_number}: expected 2 columns")
            try:
                stamp = parse_utc(row[0])
            except ValueError:
                raise ValueError(f"{path.name}:{line_number}: bad timestamp '{row[0]}'") from None
            label = row[1].strip()
            if label != END_LABEL and label not in label_to_key:
                raise ValueError(
                    f"{path.name}:{line_number}: antenna label '{label}' is not "
                    f"configured (expected {', '.join(label_to_key)})")
            if events and stamp < events[-1][0]:
                raise ValueError(f"{path.name}:{line_number}: timestamps not in order")
            events.append((stamp, label))
    return build_sessions(path.name, events, label_to_key)


def load_sessions(data_dir: Path, label_to_key: dict) -> list:
    """Read all data_dir/ANT_SW_*.TXT files; raise FileNotFoundError if none."""
    paths = sorted(data_dir.glob(SWITCH_LOG_GLOB))
    if not paths:
        raise FileNotFoundError(f"no {SWITCH_LOG_GLOB} files in {data_dir}")
    sessions = []
    for path in paths:
        file_sessions = read_switch_log(path, label_to_key)
        if not file_sessions:
            logger.warning("%s contains no antenna selections", path.name)
        for session in file_sessions:
            if not session.complete:
                logger.warning("%s: session without END; analysis stops at %s",
                               path.name, format_utc(session.end))
        sessions.extend(file_sessions)
    sessions.sort(key=lambda s: s.start)
    for earlier, later in zip(sessions, sessions[1:]):
        if later.start < earlier.end:
            raise ValueError(f"sessions overlap: {earlier.source} and {later.source}")
    return sessions


# ---------------------------------------------------------------------------
# WSJT-X ALL.TXT records
# ---------------------------------------------------------------------------

# WSJT-X 2.x line: 261224_213000     1.840 Rx FT8    -12  0.2 1234 CQ SP5GW KO02
ALL_LINE_RE = re.compile(
    r"^(\d{6}_\d{6})\s+(\d+\.\d+)\s+(Rx|Tx)\s+(\S+)\s+(-?\d+)\s+(-?\d+\.\d+)"
    r"\s+(\d+)\s+(\S.*?)\s*$")
DECODER_FLAG_RE = re.compile(r"^(a\d+|\?)$")   # AP decoding / low-confidence marks
CALLSIGN_RE = re.compile(
    r"^(?:[A-Z0-9]{1,4}/)?(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-Z0-9]{3,7}"
    r"(?:/[A-Z0-9]{1,4})?$")
GRID_RE = re.compile(r"^[A-R]{2}\d{2}$")
# Third part of a standard two-callsign message: grid, report, R+report, RRR, RR73, 73.
STANDARD_ENDING_RE = re.compile(r"^([A-R]{2}\d{2}|R?[+-]\d{2}|RRR|RR73|73)$")


@dataclass(frozen=True)
class Record:
    """One parsed ALL.TXT line."""
    slot: datetime
    dial_mhz: float
    direction: str
    mode: str
    snr: int
    dt: float
    audio_hz: int
    message: str


def parse_all_line(line: str):
    """Parse a WSJT-X 2.x ALL.TXT line; return a Record or None if malformed."""
    match = ALL_LINE_RE.match(line)
    if not match:
        return None
    try:
        slot = datetime.strptime(match[1], "%y%m%d_%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    tokens = match[8].split()
    while len(tokens) > 1 and DECODER_FLAG_RE.match(tokens[-1]):
        tokens.pop()
    return Record(slot, float(match[2]), match[3], match[4], int(match[5]),
                  float(match[6]), int(match[7]), " ".join(tokens))


def is_callsign(token: str) -> bool:
    """Return True if the token looks like a callsign (not a grid or RR73)."""
    return (bool(CALLSIGN_RE.match(token)) and not GRID_RE.match(token)
            and token != "RR73")


def _plain_callsign(token: str):
    """Return the callsign in a token, resolving <CALL> hashes; None if unknown."""
    if token.startswith("<") and token.endswith(">"):
        token = token[1:-1]
    return token if is_callsign(token) else None


def transmitting_callsign(message: str):
    """Return the transmitting station of an FT8 message, or None if ambiguous.

    "CQ [modifier] CALL ..." -> CALL; "CALL1 CALL2 [grid|report|RRR|RR73|73]"
    -> CALL2. Unresolved hashes (<...>), free text, non-standard endings and
    multi-part (Fox ';') messages are ambiguous.
    """
    if ";" in message:
        return None
    tokens = message.split()
    if not tokens:
        return None
    if tokens[0] == "CQ":
        for token in tokens[1:3]:   # Skip one modifier such as DX, POTA or CQ
            if token.startswith("<") or is_callsign(token):
                return _plain_callsign(token)
        return None
    if len(tokens) < 2 or len(tokens) > 3:
        return None
    # Non-standard endings (contest exchanges, free text) are often false
    # decodes with random callsigns, so the sender is treated as ambiguous.
    if len(tokens) == 3 and not STANDARD_ENDING_RE.match(tokens[2]):
        return None
    return _plain_callsign(tokens[1])


def read_snapshot(path: Path) -> tuple:
    """Read ALL_FILTERED.TXT; return (records, number of unparsed lines)."""
    if not path.is_file():
        raise FileNotFoundError(f"{path} not found; run 'analyze.py prepare' first")
    records = []
    unparsed = 0
    with open(path, encoding="utf-8", errors="replace") as file:
        for line in file:
            record = parse_all_line(line)
            if record is None:
                if line.strip():
                    unparsed += 1
            else:
                records.append(record)
    return records, unparsed


# ---------------------------------------------------------------------------
# Snapshot preparation
# ---------------------------------------------------------------------------

def _session_days(sessions: list) -> set:
    """Return the ALL.TXT date prefixes (YYMMDD) touched by the sessions."""
    days = set()
    for session in sessions:
        day = (session.start - SLOT).date()
        while day <= session.end.date():
            days.add(day.strftime("%y%m%d"))
            day += timedelta(days=1)
    return days


def write_snapshot(all_txt: Path, sessions: list, snapshot: Path) -> dict:
    """Copy ALL.TXT lines whose slot overlaps a session into the snapshot.

    The source is read line by line in binary mode so lines are copied byte
    for byte. Each source line is written at most once, so overlapping
    session intervals cannot duplicate records. Slots overlapping a session
    boundary are included; validation excludes them later.
    """
    if all_txt.resolve() == snapshot.resolve():
        raise ValueError("snapshot must not overwrite the original ALL.TXT")
    days = _session_days(sessions)
    ranges = [(s.start, s.end) for s in sessions]
    counts = Counter()
    with open(all_txt, "rb") as source, open(snapshot, "wb") as target:
        for raw_line in source:
            counts["scanned"] += 1
            prefix = raw_line[:13]
            if prefix[:6].decode("ascii", "replace") not in days:
                continue
            try:
                slot = datetime.strptime(prefix.decode("ascii"), "%y%m%d_%H%M%S").replace(
                    tzinfo=timezone.utc)
            except (UnicodeDecodeError, ValueError):
                counts["unreadable"] += 1
                continue
            if any(slot < end and slot + SLOT > start for start, end in ranges):
                target.write(raw_line)
                counts["copied"] += 1
    return counts


# ---------------------------------------------------------------------------
# Attribution of decodes to antennas
# ---------------------------------------------------------------------------

@dataclass
class Decode:
    """An accepted FT8 decode attributed to an antenna."""
    slot: datetime
    antenna: str
    session: int
    snr: int
    dt: float
    audio_hz: int
    message: str
    callsign: object   # str, or None when the transmitter is ambiguous


@dataclass
class Attribution:
    """Valid slots, accepted decodes and data-quality counters."""
    valid_slots: dict                  # slot -> (antenna, session index)
    decodes: list
    quality: Counter
    tx_slots: int


def _find_interval(intervals: list, starts: list, slot: datetime):
    """Return the stable interval containing the slot's whole signal, or None."""
    index = bisect_right(starts, slot + SIGNAL_START) - 1
    if index < 0:
        return None
    interval = intervals[index]
    return interval if slot + SIGNAL_END <= interval.end else None


def _floor_to_slot(moment: datetime) -> datetime:
    moment = moment.replace(microsecond=0)
    return moment - timedelta(seconds=moment.second % 15)


def find_valid_slots(sessions: list) -> tuple:
    """Return ({slot: (antenna, session, interval)}, set of boundary slots)."""
    valid = {}
    boundary = set()
    for index, session in enumerate(sessions):
        starts = [interval.start for interval in session.intervals]
        slot = _floor_to_slot(session.start)
        while slot < session.end:
            if slot + SLOT > session.start:
                interval = _find_interval(session.intervals, starts, slot)
                if interval is None:
                    boundary.add(slot)
                else:
                    valid[slot] = (interval.antenna, index, interval)
            slot += SLOT
    return valid, boundary


def attribute_decodes(sessions: list, records: list, dial_mhz: float) -> Attribution:
    """Assign FT8 decodes to antennas and apply all exclusion rules."""
    valid, boundary = find_valid_slots(sessions)
    quality = Counter()

    tx_in_session = {r.slot for r in records if r.direction == "Tx"} & (set(valid) | boundary)
    for slot in tx_in_session:
        valid.pop(slot, None)       # A slot with local transmission is not valid
        boundary.discard(slot)

    decodes = []
    seen = set()
    for record in records:
        if record.direction != "Rx":
            continue
        if record.mode != "FT8" or abs(record.dial_mhz - dial_mhz) > FREQUENCY_MATCH_MHZ:
            quality["other_mode_or_frequency"] += 1
            continue
        key = (record.slot, record.dial_mhz, record.audio_hz, record.message)
        if key in seen:
            quality["duplicates"] += 1
            continue
        seen.add(key)
        if record.slot in tx_in_session:
            quality["tx_slot_decodes"] += 1
            continue
        info = valid.get(record.slot)
        if info is None:
            quality["boundary" if record.slot in boundary else "out_of_session"] += 1
            continue
        antenna, session_index, interval = info
        shift = timedelta(seconds=record.dt)
        if (record.slot + SIGNAL_START + shift < interval.start
                or record.slot + SIGNAL_END + shift > interval.end):
            quality["dt_overlap"] += 1   # Slot stays valid in the denominator
            continue
        callsign = transmitting_callsign(record.message)
        if callsign is None:
            quality["ambiguous_callsign"] += 1
        decodes.append(Decode(record.slot, antenna, session_index, record.snr,
                              record.dt, record.audio_hz, record.message, callsign))
    valid_slots = {slot: (info[0], info[1]) for slot, info in valid.items()}
    return Attribution(valid_slots, decodes, quality, len(tx_in_session))


# ---------------------------------------------------------------------------
# Paired comparison
# ---------------------------------------------------------------------------

@dataclass
class Pair:
    """Two decodes of the same station 30 s apart on different antennas."""
    order: str            # "primary" (:00/:30, :15/:45) or "reverse"
    callsign: str
    session: int
    slot_ant1: datetime
    slot_ant2: datetime
    snr_ant1: int
    snr_ant2: int
    audio_ant1: int
    audio_ant2: int

    @property
    def difference(self) -> int:
        """Signed SNR difference ANT2 - ANT1 in dB."""
        return self.snr_ant2 - self.snr_ant1

    @property
    def reference(self) -> float:
        """Mean of both SNR values, used only to classify weak signals."""
        return (self.snr_ant1 + self.snr_ant2) / 2


def match_pairs(decodes: list, order: str, tolerance_hz: float) -> tuple:
    """Return (pairs, ambiguous candidate count) for "primary" or "reverse".

    Primary pairs start at :00 or :15, reverse pairs at :30 or :45; each
    slot is used in at most one pair per order, so pairs do not overlap.
    """
    first_seconds = (0, 15) if order == "primary" else (30, 45)
    groups = defaultdict(list)
    for decode in decodes:
        if decode.callsign is not None:
            groups[(decode.session, decode.slot, decode.callsign)].append(decode)

    pairs = []
    ambiguous = 0
    for (session, slot, callsign) in sorted(groups):
        if slot.second not in first_seconds:
            continue
        firsts = groups[(session, slot, callsign)]
        seconds = groups.get((session, slot + PAIR_OFFSET, callsign), [])
        candidates = [(a, b) for a in firsts for b in seconds
                      if a.antenna != b.antenna
                      and abs(a.audio_hz - b.audio_hz) <= tolerance_hz]
        if not candidates:
            continue
        if len(candidates) > 1 or len(firsts) > 1 or len(seconds) > 1:
            ambiguous += 1
            continue
        first, second = candidates[0]
        ant1, ant2 = (first, second) if first.antenna == "ANT1" else (second, first)
        pairs.append(Pair(order, callsign, session, ant1.slot, ant2.slot,
                          ant1.snr, ant2.snr, ant1.audio_hz, ant2.audio_hz))
    return pairs, ambiguous


@dataclass
class PairStats:
    """Win/tie counts and statistics of the ANT2 - ANT1 differences."""
    pairs: int
    ant1_wins: int
    ties: int
    ant2_wins: int
    mean: object
    median: object
    stdev: object
    stations: int

    def percent(self, count: int):
        return 100.0 * count / self.pairs if self.pairs else None


def summarize_pairs(pairs: list) -> PairStats:
    """Compute wins, ties, mean, median and sample standard deviation."""
    differences = [pair.difference for pair in pairs]
    return PairStats(
        pairs=len(differences),
        ant1_wins=sum(1 for d in differences if d < 0),
        ties=sum(1 for d in differences if d == 0),
        ant2_wins=sum(1 for d in differences if d > 0),
        mean=statistics.mean(differences) if differences else None,
        median=statistics.median(differences) if differences else None,
        stdev=statistics.stdev(differences) if len(differences) >= 2 else None,
        stations=len({pair.callsign for pair in pairs}))


def weak_pairs(pairs: list, threshold_db: float) -> list:
    """Return pairs whose average SNR is at or below the threshold."""
    return [pair for pair in pairs if pair.reference <= threshold_db]


def per_station(pairs: list) -> list:
    """Return per-station rows (callsign, ANT1 median, ANT2 median, median diff, n)."""
    by_station = defaultdict(list)
    for pair in pairs:
        by_station[pair.callsign].append(pair)
    rows = []
    for callsign in sorted(by_station):
        station_pairs = by_station[callsign]
        rows.append((callsign,
                     statistics.median(p.snr_ant1 for p in station_pairs),
                     statistics.median(p.snr_ant2 for p in station_pairs),
                     statistics.median(p.difference for p in station_pairs),
                     len(station_pairs)))
    return rows


def station_sample(rows: list, size: int) -> list:
    """Return the per-station rows with the most pairs (ties by callsign)."""
    return sorted(rows, key=lambda row: (-row[4], row[0]))[:size]


def equal_station_median(pairs: list):
    """Median of per-station median differences (each station weighted equally)."""
    rows = per_station(pairs)
    return statistics.median(row[3] for row in rows) if rows else None


# ---------------------------------------------------------------------------
# Comparisons and verdict
# ---------------------------------------------------------------------------

def sign_winner(difference):
    """Winner of a signed ANT2 - ANT1 value: "ANT1", "ANT2", "TIE" or None."""
    if difference is None:
        return None
    if difference > 0:
        return "ANT2"
    if difference < 0:
        return "ANT1"
    return "TIE"


@dataclass
class ValueComparison:
    """Comparison of two non-negative values such as decode rates."""
    winner: object          # "ANT1", "ANT2", "TIE" or None (unavailable)
    absolute: object        # higher - lower
    relative_pct: object    # (higher - lower) / lower * 100, None if undefined


def compare_values(ant1_value, ant2_value) -> ValueComparison:
    """Compare two values; the percentage is relative to the lower value."""
    if ant1_value is None or ant2_value is None:
        return ValueComparison(None, None, None)
    if ant1_value == ant2_value:
        return ValueComparison("TIE", 0, 0.0 if ant1_value > 0 else None)
    winner = "ANT2" if ant2_value > ant1_value else "ANT1"
    higher, lower = max(ant1_value, ant2_value), min(ant1_value, ant2_value)
    relative = (higher - lower) / lower * 100 if lower > 0 else None
    return ValueComparison(winner, higher - lower, relative)


def overall_verdict(weak_primary: PairStats, weak_reverse_median, weak_equal_median,
                    min_weak_pairs: int) -> tuple:
    """Apply the verdict rule; return (winner or None, list of reasons)."""
    if weak_primary.pairs < min_weak_pairs:
        return None, [f"only {weak_primary.pairs} weak-signal primary pairs "
                      f"(minimum {min_weak_pairs})"]
    winner = sign_winner(weak_primary.median)
    if winner == "TIE":
        return None, ["the weak-signal median SNR difference is zero"]
    reasons = []
    if sign_winner(weak_reverse_median) not in (winner, "TIE", None):
        reasons.append("the reverse-order check reverses the weak-signal result")
    if sign_winner(weak_equal_median) not in (winner, "TIE", None):
        reasons.append("equal station weighting reverses the weak-signal result")
    return (None, reasons) if reasons else (winner, [])


# ---------------------------------------------------------------------------
# Complete analysis
# ---------------------------------------------------------------------------

@dataclass
class Settings:
    dial_mhz: float
    weak_threshold_db: float
    tolerance_hz: float
    min_weak_pairs: int
    station_sample_size: int = 10      # Stations shown in the report table


@dataclass
class Results:
    """Everything shown in the report; all values derive from the input data."""
    labels: dict
    settings: Settings
    sessions: list
    attribution: Attribution
    unparsed_lines: int
    valid_slots: dict
    decode_counts: dict
    rates: dict
    rate_comparison: ValueComparison
    stations: dict
    station_comparison: ValueComparison
    pairs: dict                 # "primary"/"reverse" -> list of Pair
    ambiguous_pairs: dict
    stats: dict                 # ("all"|"weak", "primary"|"reverse") -> PairStats
    station_rows: list          # per-station rows from all primary pairs
    weak_station_rows: list     # per-station rows from weak primary pairs only
    equal_station: dict         # "all"/"weak" -> median or None
    hourly: list
    verdict: object
    verdict_reasons: list
    summary_rows: list = field(default_factory=list)


def hourly_rates(sessions: list, valid_slots: dict, decodes: list) -> list:
    """Return hourly rows: (hour, {antenna: slots}, {antenna: decodes}, {antenna: rate}, partial)."""
    if not sessions:
        return []
    slots = defaultdict(Counter)
    counts = defaultdict(Counter)
    for slot, (antenna, _) in valid_slots.items():
        slots[slot.replace(minute=0, second=0)][antenna] += 1
    for decode in decodes:
        counts[decode.slot.replace(minute=0, second=0)][decode.antenna] += 1
    hour = sessions[0].start.replace(minute=0, second=0, microsecond=0)
    last = max(s.end for s in sessions)
    rows = []
    while hour < last:
        rates = {a: (counts[hour][a] / slots[hour][a] if slots[hour][a] else None)
                 for a in ANTENNAS}
        partial = any(0 < slots[hour][a] < SLOTS_PER_ANTENNA_HOUR for a in ANTENNAS)
        rows.append((hour, dict(slots[hour]), dict(counts[hour]), rates, partial))
        hour += timedelta(hours=1)
    return rows


def analyze_dataset(sessions: list, records: list, unparsed: int, labels: dict,
                    settings: Settings) -> Results:
    """Run all comparisons on parsed sessions and snapshot records."""
    attribution = attribute_decodes(sessions, records, settings.dial_mhz)
    decodes = attribution.decodes
    valid_counts = Counter(antenna for antenna, _ in attribution.valid_slots.values())
    decode_counts = Counter(decode.antenna for decode in decodes)
    rates = {a: (decode_counts[a] / valid_counts[a] if valid_counts[a] else None)
             for a in ANTENNAS}
    stations = {a: {d.callsign for d in decodes if d.antenna == a and d.callsign}
                for a in ANTENNAS}

    pairs, ambiguous, stats = {}, {}, {}
    for order in ("primary", "reverse"):
        pairs[order], ambiguous[order] = match_pairs(decodes, order, settings.tolerance_hz)
        stats[("all", order)] = summarize_pairs(pairs[order])
        stats[("weak", order)] = summarize_pairs(
            weak_pairs(pairs[order], settings.weak_threshold_db))

    primary_weak = weak_pairs(pairs["primary"], settings.weak_threshold_db)
    equal_station = {"all": equal_station_median(pairs["primary"]),
                     "weak": equal_station_median(primary_weak)}
    verdict, reasons = overall_verdict(stats[("weak", "primary")],
                                       stats[("weak", "reverse")].median,
                                       equal_station["weak"], settings.min_weak_pairs)
    results = Results(
        labels=labels, settings=settings, sessions=sessions, attribution=attribution,
        unparsed_lines=unparsed,
        valid_slots={a: valid_counts[a] for a in ANTENNAS},
        decode_counts={a: decode_counts[a] for a in ANTENNAS},
        rates=rates, rate_comparison=compare_values(rates["ANT1"], rates["ANT2"]),
        stations=stations,
        station_comparison=compare_values(len(stations["ANT1"]), len(stations["ANT2"])),
        pairs=pairs, ambiguous_pairs=ambiguous, stats=stats,
        station_rows=per_station(pairs["primary"]),
        weak_station_rows=per_station(primary_weak), equal_station=equal_station,
        hourly=hourly_rates(sessions, attribution.valid_slots, decodes),
        verdict=verdict, verdict_reasons=reasons)
    results.summary_rows = summary_rows(results)
    return results


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------

def format_utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def fmt_db(value, decimals: int = 1, signed: bool = True) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.{decimals}f} dB" if signed else f"{value:.{decimals}f} dB"


def fmt_pct(value) -> str:
    return "n/a" if value is None else f"{value:.1f}%"


def fmt_rate(value) -> str:
    return "n/a" if value is None else f"{value:.2f}"


def esc(text) -> str:
    return html.escape(str(text))


def winner_label(results: Results, winner) -> str:
    if winner is None:
        return "Insufficient data"
    if winner == "TIE":
        return "Tie"
    return results.labels[winner]


def _snr_row(results: Results, name: str, value, decimals: int) -> tuple:
    winner = sign_winner(value)
    if winner is None:
        return name, winner, "Insufficient data", "–"
    return name, winner, winner_label(results, winner), f"+{abs(value):.{decimals}f} dB"


def summary_rows(results: Results) -> list:
    """Executive summary rows: (metric, winner key, winner text, advantage text)."""
    weak = results.stats[("weak", "primary")]
    all_pairs = results.stats[("all", "primary")]
    rows = [
        _snr_row(results, "Weak-signal median SNR", weak.median, 1),
        _snr_row(results, "Weak-signal mean SNR", weak.mean, 2),
        _snr_row(results, "Overall median SNR", all_pairs.median, 1),
        _snr_row(results, "Overall mean SNR", all_pairs.mean, 2),
    ]
    rate = results.rate_comparison
    if rate.winner is None:
        rows.append(("Normalized decode rate", None, "Insufficient data", "–"))
    elif rate.relative_pct is None:
        rows.append(("Normalized decode rate", rate.winner, winner_label(results, rate.winner),
                     f"+{rate.absolute:.2f} decodes/slot (% undefined)"))
    else:
        rows.append(("Normalized decode rate", rate.winner, winner_label(results, rate.winner),
                     f"+{rate.relative_pct:.1f}%"))

    count1, count2 = len(results.stations["ANT1"]), len(results.stations["ANT2"])
    stations = results.station_comparison
    if count1 == 0 and count2 == 0:
        rows.append(("Unique stations received", None, "Insufficient data", "–"))
    else:
        pct = "% undefined" if stations.relative_pct is None else f"+{stations.relative_pct:.1f}%"
        rows.append(("Unique stations received", stations.winner,
                     winner_label(results, stations.winner),
                     f"{pct} ({stations.absolute} stations)"))

    only1 = len(results.stations["ANT1"] - results.stations["ANT2"])
    only2 = len(results.stations["ANT2"] - results.stations["ANT1"])
    exclusive = compare_values(only1, only2)
    if count1 == 0 and count2 == 0:
        rows.append(("Exclusively received stations", None, "Insufficient data", "–"))
    else:
        first, second = (only2, only1) if exclusive.winner == "ANT2" else (only1, only2)
        rows.append(("Exclusively received stations", exclusive.winner,
                     winner_label(results, exclusive.winner),
                     f"{first} vs {second} stations"))
    rows.append(_snr_row(results, "Weak-signal SNR — reverse-order check",
                         results.stats[("weak", "reverse")].median, 1))
    rows.append(_snr_row(results, "Weak-signal SNR — equal station weighting",
                         results.equal_station["weak"], 1))
    return rows


def conclusion_text(results: Results) -> str:
    """Quantified, neutral conclusion derived from the results."""
    labels = results.labels
    weak = results.stats[("weak", "primary")]
    all_pairs = results.stats[("all", "primary")]
    rates = results.rates
    rate = results.rate_comparison
    count1, count2 = len(results.stations["ANT1"]), len(results.stations["ANT2"])
    parts = []
    if results.verdict is not None:
        winner = results.verdict
        wins = weak.ant1_wins if winner == "ANT1" else weak.ant2_wins
        all_wins = all_pairs.ant1_wins if winner == "ANT1" else all_pairs.ant2_wins
        parts.append(f"{labels[winner]} wins this session. Its weak-signal median "
                     f"advantage is {abs(weak.median):.1f} dB ({wins}/{weak.pairs} wins; "
                     f"{fmt_pct(weak.percent(wins))}; {weak.stations} stations)")
        if all_pairs.median is not None:
            parts[-1] += (f", compared with {abs(all_pairs.median):.1f} dB median "
                          f"({all_pairs.median:+.1f} dB ANT2 − ANT1) across all signals "
                          f"({all_wins}/{all_pairs.pairs} wins; "
                          f"{fmt_pct(all_pairs.percent(all_wins))})")
        parts[-1] += "."
    else:
        reasons = "; ".join(results.verdict_reasons)
        parts.append(f"Inconclusive: {reasons}. Observed weak-signal median ANT2 − ANT1 "
                     f"is {fmt_db(weak.median)} over {weak.pairs} pairs; all-signal median "
                     f"is {fmt_db(all_pairs.median)} over {all_pairs.pairs} pairs.")
    if rate.winner is not None:
        rel = "undefined %" if rate.relative_pct is None else f"{rate.relative_pct:+.1f}%"
        parts.append(f"Decode rate: {labels['ANT1']} {fmt_rate(rates['ANT1'])} vs "
                     f"{labels['ANT2']} {fmt_rate(rates['ANT2'])} decodes per slot "
                     f"(difference {rate.absolute:.2f}; {rel} for "
                     f"{winner_label(results, rate.winner)}).")
    if count1 or count2:
        stations = results.station_comparison
        rel = ("undefined %" if stations.relative_pct is None
               else f"{stations.relative_pct:+.1f}%")
        parts.append(f"Unique stations: {labels['ANT1']} {count1} vs {labels['ANT2']} "
                     f"{count2} (difference {stations.absolute}; {rel} for "
                     f"{winner_label(results, stations.winner)}).")
    if results.verdict is not None:
        contradicting = [name for name, winner, _, _ in results.summary_rows
                         if winner not in (results.verdict, "TIE", None)]
        if contradicting:
            parts.append("Contradicting metrics: " + ", ".join(contradicting) + ".")
        else:
            parts.append("No metric contradicts this result.")
    parts.append("The conclusion is limited to the measured session(s) and the "
                 "available matched decodes; no statistical significance is claimed.")
    return " ".join(parts)


# ---------------------------------------------------------------------------
# SVG charts
# ---------------------------------------------------------------------------

def svg_hbars(rows: list, max_value: float, ticks: list) -> str:
    """Horizontal bars: rows of (label, value, colour, text) on a common scale."""
    label_w, bar_w, text_w, row_h = 120, 330, 170, 34
    height = len(rows) * row_h + 26
    parts = [f'<svg class="chart" viewBox="0 0 {label_w + bar_w + text_w} {height}" '
             f'role="img" xmlns="http://www.w3.org/2000/svg">']
    for index, (label, value, colour, text) in enumerate(rows):
        y = index * row_h + 6
        width = 0 if not value or not max_value else bar_w * value / max_value
        parts.append(f'<text x="{label_w - 8}" y="{y + 17}" text-anchor="end">{esc(label)}</text>')
        parts.append(f'<rect x="{label_w}" y="{y}" width="{bar_w}" height="24" fill="#f3f4f6"/>')
        parts.append(f'<rect x="{label_w}" y="{y}" width="{width:.1f}" height="24" '
                     f'fill="{colour}"/>')
        parts.append(f'<text x="{label_w + bar_w + 8}" y="{y + 17}">{esc(text)}</text>')
    axis_y = len(rows) * row_h + 4
    for value, text in ticks:
        x = label_w + (bar_w * value / max_value if max_value else 0)
        parts.append(f'<line x1="{x:.1f}" y1="4" x2="{x:.1f}" y2="{axis_y}" '
                     f'stroke="#d1d5db" stroke-dasharray="2,3"/>')
        parts.append(f'<text x="{x:.1f}" y="{axis_y + 16}" text-anchor="middle" '
                     f'class="tick">{esc(text)}</text>')
    parts.append("</svg>")
    return "".join(parts)


def svg_venn(results: Results) -> str:
    """Two-circle Venn diagram: ANT1 only, both, ANT2 only."""
    set1, set2 = results.stations["ANT1"], results.stations["ANT2"]
    only1, both, only2 = len(set1 - set2), len(set1 & set2), len(set2 - set1)
    l1, l2 = esc(results.labels["ANT1"]), esc(results.labels["ANT2"])
    return (
        '<svg class="chart venn" viewBox="0 0 460 250" role="img" '
        'xmlns="http://www.w3.org/2000/svg">'
        f'<circle cx="175" cy="135" r="100" fill="{COLOURS["ANT1"]}" fill-opacity="0.25" '
        f'stroke="{COLOURS["ANT1"]}" stroke-width="2"/>'
        f'<circle cx="285" cy="135" r="100" fill="{COLOURS["ANT2"]}" fill-opacity="0.25" '
        f'stroke="{COLOURS["ANT2"]}" stroke-width="2"/>'
        f'<text x="120" y="22" text-anchor="middle" class="strong">{l1} only</text>'
        f'<text x="230" y="22" text-anchor="middle" class="strong">Both</text>'
        f'<text x="340" y="22" text-anchor="middle" class="strong">{l2} only</text>'
        f'<text x="125" y="143" text-anchor="middle" class="big">{only1}</text>'
        f'<text x="230" y="143" text-anchor="middle" class="big">{both}</text>'
        f'<text x="335" y="143" text-anchor="middle" class="big">{only2}</text>'
        '</svg>')


def svg_hourly(results: Results) -> str:
    """Two-line chart of hourly decodes per valid slot; gaps where no exposure."""
    rows = results.hourly
    if not rows:
        return "<p>No hourly data.</p>"
    width, height, left, right, top, bottom = 680, 280, 52, 20, 20, 52
    values = [r[3][a] for r in rows for a in ANTENNAS if r[3][a] is not None]
    max_value = max(values) * 1.15 if values and max(values) > 0 else 1.0
    plot_w, plot_h = width - left - right, height - top - bottom
    step = plot_w / max(len(rows) - 1, 1)
    multi_day = len({r[0].date() for r in rows}) > 1

    def xy(index, value):
        return left + index * step, top + plot_h - plot_h * value / max_value

    parts = [f'<svg class="chart" viewBox="0 0 {width} {height}" role="img" '
             f'xmlns="http://www.w3.org/2000/svg">']
    for tick in range(5):
        value = max_value * tick / 4
        _, y = xy(0, value)
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{width - right}" y2="{y:.1f}" '
                     f'stroke="#e5e7eb"/>')
        parts.append(f'<text x="{left - 6}" y="{y + 4:.1f}" text-anchor="end" '
                     f'class="tick">{value:.1f}</text>')
    for index, row in enumerate(rows):
        x, _ = xy(index, 0)
        label = row[0].strftime("%m-%d %H:00" if multi_day else "%H:00")
        parts.append(f'<text x="{x:.1f}" y="{height - bottom + 18}" text-anchor="middle" '
                     f'class="tick">{label}{" *" if row[4] else ""}</text>')
    for antenna in ANTENNAS:
        segment = []
        for index, row in enumerate(rows + [None]):
            value = row[3][antenna] if row is not None else None
            if value is not None:
                segment.append(xy(index, value))
                continue
            if len(segment) > 1:
                points = " ".join(f"{x:.1f},{y:.1f}" for x, y in segment)
                parts.append(f'<polyline points="{points}" fill="none" '
                             f'stroke="{COLOURS[antenna]}" stroke-width="2.5"/>')
            for x, y in segment:
                parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.5" '
                             f'fill="{COLOURS[antenna]}"/>')
            segment = []
    legend_y = height - 12
    for index, antenna in enumerate(ANTENNAS):
        x = left + index * 160
        parts.append(f'<rect x="{x}" y="{legend_y - 9}" width="14" height="10" '
                     f'fill="{COLOURS[antenna]}"/>')
        parts.append(f'<text x="{x + 20}" y="{legend_y}">{esc(results.labels[antenna])} '
                     f'({antenna})</text>')
    parts.append(f'<text x="{left + 340}" y="{legend_y}" class="tick">'
                 f'Decodes per valid slot; * partial hour</text>')
    parts.append("</svg>")
    return "".join(parts)


# ---------------------------------------------------------------------------
# HTML report
# ---------------------------------------------------------------------------

REPORT_CSS = """
body{font-family:Segoe UI,Arial,sans-serif;margin:0;background:#fff;color:#111827}
main{max-width:980px;margin:0 auto;padding:16px}
h1{font-size:1.6em;margin:.4em 0} h2{border-bottom:2px solid #e5e7eb;padding-bottom:4px;margin-top:1.8em}
table{border-collapse:collapse;margin:8px 0;font-size:.92em}
th,td{border:1px solid #d1d5db;padding:4px 8px;text-align:left}
td.num,th.num{text-align:right} th{background:#f3f4f6}
.conclusion{font-size:1.05em;background:#f9fafb;border-left:4px solid #6b7280;padding:10px 14px}
.cards{display:flex;flex-wrap:wrap;gap:10px;margin:12px 0}
.card{border:1px solid #d1d5db;border-radius:6px;padding:8px 14px;min-width:190px}
.card .value{font-size:1.5em;font-weight:600}
.chart{width:100%;max-width:640px;height:auto;font-size:13px}
.chart .tick{font-size:11px;fill:#6b7280} .chart .big{font-size:26px;font-weight:600}
.chart .strong{font-weight:600} .venn{max-width:460px}
.ant1{color:#2563eb;font-weight:600} .ant2{color:#16a34a;font-weight:600}
.note{color:#4b5563;font-size:.9em}
.table-wrap{overflow-x:auto}
"""


def _table(headers: list, rows: list, numeric_from: int = 1) -> str:
    """HTML table; columns from index numeric_from on are right-aligned."""
    def cell(tag: str, index: int, value) -> str:
        css = ' class="num"' if index >= numeric_from else ""
        return f"<{tag}{css}>{esc(value)}</{tag}>"

    head = "".join(cell("th", i, h) for i, h in enumerate(headers))
    body = "".join("<tr>" + "".join(cell("td", i, c) for i, c in enumerate(row)) + "</tr>"
                   for row in rows)
    return f'<div class="table-wrap"><table><tr>{head}</tr>{body}</table></div>'


def _pair_section(results: Results, kind: str) -> str:
    stats = results.stats[(kind, "primary")]
    labels = results.labels
    rows = [
        (f"{labels['ANT1']} wins", stats.percent(stats.ant1_wins) or 0, COLOURS["ANT1"],
         f"{fmt_pct(stats.percent(stats.ant1_wins))} ({stats.ant1_wins})"),
        ("Equal", stats.percent(stats.ties) or 0, COLOURS["TIE"],
         f"{fmt_pct(stats.percent(stats.ties))} ({stats.ties})"),
        (f"{labels['ANT2']} wins", stats.percent(stats.ant2_wins) or 0, COLOURS["ANT2"],
         f"{fmt_pct(stats.percent(stats.ant2_wins))} ({stats.ant2_wins})"),
    ]
    chart = svg_hbars(rows, 100, [(0, "0%"), (50, "50%"), (100, "100%")])
    if stats.pairs == 0:
        chart = "<p><strong>No valid pairs — no result.</strong></p>" + chart
    table = _table(["Statistic (ANT2 − ANT1)", "Value"], [
        ("Pairs", stats.pairs),
        ("Matched stations", stats.stations),
        ("Mean", fmt_db(stats.mean, 2)),
        ("Median", fmt_db(stats.median, 1)),
        ("Standard deviation", fmt_db(stats.stdev, 2, signed=False)),
    ])
    return chart + table


def _station_sample_table(results: Results, rows: list, pair_kind: str) -> str:
    """Note and table with the stations that have the most pairs of one kind."""
    labels = results.labels
    sample = station_sample(rows, results.settings.station_sample_size)
    note = (f"<p>Sample: the {len(sample)} of {len(rows)} matched stations with the "
            f"most {pair_kind}.</p>")
    return note + _table(
        ["Callsign", f"{labels['ANT1']} median SNR", f"{labels['ANT2']} median SNR",
         "Median paired difference", "Pairs"],
        [(call, fmt_db(m1, 1, signed=False), fmt_db(m2, 1, signed=False), fmt_db(diff, 1), n)
         for call, m1, m2, diff, n in sample])


def _session_table(results: Results) -> str:
    rows = []
    for session in results.sessions:
        duration = session.end - session.start
        hours, rest = divmod(int(duration.total_seconds()), 3600)
        rows.append((session.source, format_utc(session.start), format_utc(session.end),
                     f"{hours} h {rest // 60:02d} min",
                     "complete (END)" if session.complete else "incomplete (no END)"))
    return _table(["Switch log", "Start", "End", "Duration", "Status"], rows, numeric_from=9)


def build_report(results: Results) -> str:
    """Return the complete self-contained HTML report."""
    labels = results.labels
    weak = results.stats[("weak", "primary")]
    all_pairs = results.stats[("all", "primary")]
    rate = results.rate_comparison
    settings = results.settings
    first_sentence, _, rest = conclusion_text(results).partition(". ")
    rate_card = ("n/a" if rate.winner is None else
                 ("Tie" if rate.winner == "TIE" else
                  f"{labels[rate.winner]} "
                  + ("% undefined" if rate.relative_pct is None
                     else f"+{rate.relative_pct:.1f}%")))
    antenna_map = (f'<span class="ant1">ANT1 = {esc(labels["ANT1"])}</span>, '
                   f'<span class="ant2">ANT2 = {esc(labels["ANT2"])}</span>')
    q = results.attribution.quality
    out = [
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        "<title>FT8 Antenna Comparison Report</title>",
        f"<style>{REPORT_CSS}</style></head><body><main>",
        "<h1>FT8 Antenna Comparison Report</h1>",
        # 1. Session and conclusion
        '<section id="session-conclusion"><h2>1. Session and conclusion</h2>',
        _session_table(results),
        f"<p>Operating frequency: {settings.dial_mhz:.3f} MHz FT8. Antennas: {antenna_map}. "
        f"Signed differences are ANT2 − ANT1.</p>",
        "<h3>Winner and advantage</h3>",
        _table(["Comparison metric", "Winner", "Advantage"],
               [(name, text, advantage) for name, _, text, advantage in results.summary_rows],
               numeric_from=2),
        f'<p class="conclusion"><strong>{esc(first_sentence)}.</strong> {esc(rest)}</p>',
        '<div class="cards">',
        f'<div class="card">Weak median ANT2 − ANT1<div class="value">{fmt_db(weak.median)}</div></div>',
        f'<div class="card">All-signal median ANT2 − ANT1<div class="value">'
        f'{fmt_db(all_pairs.median)}</div></div>',
        f'<div class="card">Primary matched pairs<div class="value">{all_pairs.pairs}</div></div>',
        f'<div class="card">Decode-rate advantage<div class="value">{esc(rate_card)}</div></div>',
        "</div></section>",
        # 2-3. Paired SNR
        '<section id="paired-all"><h2>2. Paired SNR — all signals</h2>',
        _pair_section(results, "all"), "</section>",
        '<section id="paired-weak"><h2>3. Paired SNR — weak signals</h2>',
        f"<p>Weak pair: average SNR of both decodes ≤ {settings.weak_threshold_db:g} dB. "
        "Results cover only signals decoded on both antennas.</p>",
        _pair_section(results, "weak"), "</section>",
    ]
    # 4. Decode rate
    max_rate = max([r for r in results.rates.values() if r is not None] or [0])
    rate_rows = [(f"{labels[a]}", results.rates[a] or 0, COLOURS[a],
                  f"{fmt_rate(results.rates[a])} ({results.decode_counts[a]} / "
                  f"{results.valid_slots[a]} slots)") for a in ANTENNAS]
    rate_scale = max_rate * 1.1 if max_rate else 1
    rel = ("n/a" if rate.winner is None else
           "undefined" if rate.relative_pct is None else f"{rate.relative_pct:.1f}%")
    out += [
        '<section id="decode-rate"><h2>4. Decode rate</h2>',
        svg_hbars(rate_rows, rate_scale, [(0, "0"), (max_rate, f"{max_rate:.2f}")]),
        _table(["Antenna", "Distinct decodes", "Valid slots", "Decodes per slot"],
               [(labels[a], results.decode_counts[a], results.valid_slots[a],
                 fmt_rate(results.rates[a])) for a in ANTENNAS]),
        f"<p>Higher rate: {esc(winner_label(results, rate.winner))}; absolute difference "
        f"{'n/a' if rate.absolute is None else f'{rate.absolute:.2f}'} decodes per slot; "
        f"relative advantage {rel}. This is a rate of observed decodes, not a probability "
        "of decoding a transmitted message.</p></section>",
    ]
    # 5. Unique stations
    count1, count2 = len(results.stations["ANT1"]), len(results.stations["ANT2"])
    stations = results.station_comparison
    srel = ("undefined" if stations.relative_pct is None else f"{stations.relative_pct:.1f}%")
    out += [
        '<section id="unique-stations"><h2>5. Unique stations</h2>', svg_venn(results),
        _table(["Antenna", "Unique stations"], [(labels["ANT1"], count1),
                                                 (labels["ANT2"], count2)]),
        f"<p>More stations: {esc(winner_label(results, stations.winner))}; difference "
        f"{stations.absolute if stations.absolute is not None else 'n/a'} stations; "
        f"relative advantage {srel}. An exclusive decode does not prove that the station "
        "transmitted during the other antenna's slots.</p></section>",
    ]
    # 6. Performance over time
    hourly_rows = []
    for hour, slots, counts, rates, partial in results.hourly:
        hourly_rows.append((
            hour.strftime("%Y-%m-%d %H:00"),
            slots.get("ANT1", 0), counts.get("ANT1", 0),
            "missing" if rates["ANT1"] is None else fmt_rate(rates["ANT1"]),
            slots.get("ANT2", 0), counts.get("ANT2", 0),
            "missing" if rates["ANT2"] is None else fmt_rate(rates["ANT2"]),
            "partial" if partial else ""))
    out += [
        '<section id="over-time"><h2>6. Performance over time</h2>', svg_hourly(results),
        _table(["Hour (UTC)", f"{labels['ANT1']} slots", f"{labels['ANT1']} decodes",
                f"{labels['ANT1']} rate", f"{labels['ANT2']} slots",
                f"{labels['ANT2']} decodes", f"{labels['ANT2']} rate", "Flag"], hourly_rows),
        f"<p class='note'>Partial: fewer than {SLOTS_PER_ANTENNA_HOUR} valid slots for an "
        "antenna in that hour. Missing: no valid exposure (not zero).</p></section>",
    ]
    # 7. Order sensitivity
    order_rows = []
    for kind, order in (("all", "primary"), ("all", "reverse"),
                        ("weak", "primary"), ("weak", "reverse")):
        s = results.stats[(kind, order)]
        order_rows.append((f"{'All' if kind == 'all' else 'Weak'} — {order}", s.pairs,
                           s.ant1_wins, s.ties, s.ant2_wins, fmt_db(s.mean, 2),
                           fmt_db(s.median, 1)))
    statements = []
    for kind in ("all", "weak"):
        primary = sign_winner(results.stats[(kind, "primary")].median)
        reverse = sign_winner(results.stats[(kind, "reverse")].median)
        name = "All signals" if kind == "all" else "Weak signals"
        if primary is None or reverse is None:
            statements.append(f"{name}: insufficient data for the order check.")
        elif primary == reverse:
            statements.append(f"{name}: the direction of the median advantage does not change.")
        else:
            statements.append(f"{name}: the direction of the median advantage changes "
                               f"({winner_label(results, primary)} primary, "
                               f"{winner_label(results, reverse)} reverse).")
    out += [
        '<section id="order-check"><h2>7. Reception-order sensitivity check</h2>',
        "<p>Primary pairs: :00/:30 and :15/:45. Reverse pairs: :30/:00 and :45/:15 "
        "across minute boundaries. The two sets are not pooled.</p>",
        _table(["Comparison", "Pairs", f"{labels['ANT1']} wins", "Ties",
                f"{labels['ANT2']} wins", "Mean ANT2 − ANT1", "Median ANT2 − ANT1"],
               order_rows),
        "<p>" + " ".join(esc(s) for s in statements) + "</p></section>",
    ]
    # 8. Per-station results
    out += [
        '<section id="per-station"><h2>8. Per-station results</h2>',
        _table(["Equal-station summary (primary pairs)", "Matched stations",
                "Median of per-station medians"],
               [("All signals", len(results.station_rows),
                 fmt_db(results.equal_station["all"], 1)),
                ("Weak signals", len(results.weak_station_rows),
                 fmt_db(results.equal_station["weak"], 1))]),
        f"<p class='note'>The summary uses all stations. The tables below are samples; "
        f"the complete tables are written to {STATIONS_CSV} (when CSV output is "
        "enabled).</p>",
        "<h3>All signals</h3>",
        _station_sample_table(results, results.station_rows, "primary pairs"),
        "<h3>Weak signals</h3>",
        _station_sample_table(results, results.weak_station_rows, "weak primary pairs"),
        "</section>",
    ]
    # 9. Method, data quality and limitations
    selections = Counter()
    for session in results.sessions:
        selections.update(session.selections)
    decoded_slots = Counter(antenna for antenna, _ in
                            {(d.antenna, d.slot) for d in results.attribution.decodes})
    quality_rows = [
        ("Antenna selections", selections["ANT1"], selections["ANT2"]),
        ("Valid reception slots", results.valid_slots["ANT1"], results.valid_slots["ANT2"]),
        ("Valid slots without any accepted decode",
         results.valid_slots["ANT1"] - decoded_slots["ANT1"],
         results.valid_slots["ANT2"] - decoded_slots["ANT2"]),
        ("Accepted decodes", results.decode_counts["ANT1"], results.decode_counts["ANT2"]),
    ]
    common_rows = [
        ("Sessions (complete / incomplete)",
         f"{sum(s.complete for s in results.sessions)} / "
         f"{sum(not s.complete for s in results.sessions)}"),
        ("Excluded boundary-slot decodes", q["boundary"]),
        ("DT-overlap exclusions", q["dt_overlap"]),
        ("TX slots excluded", results.attribution.tx_slots),
        ("Decodes in TX slots", q["tx_slot_decodes"]),
        ("Duplicates removed", q["duplicates"]),
        ("Ambiguous transmitter identities", q["ambiguous_callsign"]),
        ("Ambiguous pair candidates (primary / reverse)",
         f"{results.ambiguous_pairs['primary']} / {results.ambiguous_pairs['reverse']}"),
        ("Out-of-session decodes", q["out_of_session"]),
        ("Other mode or frequency records", q["other_mode_or_frequency"]),
        ("Unparsed snapshot lines", results.unparsed_lines),
    ]
    out += [
        '<section id="method"><h2>9. Method, data quality and limitations</h2>',
        "<ul>",
        "<li>Sources: copied switch logs (ANT_SW_*.TXT) and ALL_FILTERED.TXT only.</li>",
        "<li>A slot is valid when its whole nominal signal (0.50–13.14 s) lies inside one "
        "antenna's stable interval: from the logged selection until the scheduled start of "
        "the next switch (:29.000 / :59.000) or the session END. Boundary slots and slots "
        "with local transmission are excluded.</li>",
        "<li>Decodes whose signal interval shifted by DT could overlap a transition or "
        "session boundary are excluded; their slot remains in the denominator.</li>",
        "<li>Duplicates: same slot, dial frequency, audio frequency and message.</li>",
        "<li>Transmitter: 'CQ [modifier] CALL' → CALL, 'CALL1 CALL2 [grid|report|RRR|"
        "RR73|73]' → CALL2; unresolved hashes, free text, non-standard messages and "
        "multi-part messages are ambiguous and are used only for decode counts.</li>",
        f"<li>Pairs: same station, slots exactly 30 s apart, different antennas, same "
        f"session, {settings.dial_mhz:.3f} MHz, audio difference ≤ "
        f"{settings.tolerance_hz:g} Hz, unique candidate only.</li>",
        f"<li>Verdict: decided by the weak-signal primary median; inconclusive with fewer "
        f"than {settings.min_weak_pairs} weak pairs, a zero median, or a reversal by the "
        "reverse-order or equal-station check.</li>",
        "<li>Assumption: WSJT-X received continuously during each session. The two files "
        "cannot distinguish every receiver interruption from a slot without decodes.</li>",
        "<li>Sequential measurements are affected by fading and transmitter activity; the "
        "data cannot establish absolute antenna sensitivity. Undecoded signals are not "
        "treated as SNR losses.</li>",
        "</ul>",
        _table(["Data quality", labels["ANT1"], labels["ANT2"]], quality_rows),
        _table(["Data quality (both antennas)", "Count"], common_rows),
        "</section>",
        f"<p class='note'>Generated {format_utc(datetime.now(timezone.utc))}.</p>",
        "</main></body></html>",
    ]
    return "\n".join(out)


# ---------------------------------------------------------------------------
# CSV export
# ---------------------------------------------------------------------------

def write_csv_files(results: Results, report_dir: Path) -> None:
    """Write accepted decodes, matched pairs and the per-station table as CSV."""
    labels = results.labels
    with open(report_dir / MEASUREMENTS_CSV, "w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["slot_utc", "antenna", "label", "session", "snr_db", "dt_s",
                         "audio_hz", "callsign", "message"])
        for d in sorted(results.attribution.decodes, key=lambda d: (d.slot, d.audio_hz)):
            writer.writerow([d.slot.strftime("%Y-%m-%dT%H:%M:%SZ"), d.antenna,
                             labels[d.antenna], results.sessions[d.session].source, d.snr,
                             d.dt, d.audio_hz, d.callsign or "", d.message])
    with open(report_dir / PAIRS_CSV, "w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["order", "callsign", "slot_ant1_utc", "slot_ant2_utc",
                         "snr_ant1_db", "snr_ant2_db", "difference_ant2_minus_ant1_db",
                         "reference_snr_db", "weak", "audio_ant1_hz", "audio_ant2_hz"])
        for order in ("primary", "reverse"):
            for p in results.pairs[order]:
                writer.writerow([order, p.callsign, p.slot_ant1.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                 p.slot_ant2.strftime("%Y-%m-%dT%H:%M:%SZ"), p.snr_ant1,
                                 p.snr_ant2, p.difference, p.reference,
                                 p.reference <= results.settings.weak_threshold_db,
                                 p.audio_ant1, p.audio_ant2])
    with open(report_dir / STATIONS_CSV, "w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["category", "callsign", f"{labels['ANT1']}_median_snr_db",
                         f"{labels['ANT2']}_median_snr_db",
                         "median_difference_ant2_minus_ant1_db", "pairs"])
        for category, rows in (("all", results.station_rows),
                               ("weak", results.weak_station_rows)):
            writer.writerows((category,) + tuple(row) for row in rows)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def label_map(config: dict) -> dict:
    """Return {label: "ANT1"/"ANT2"} from the configuration."""
    return {str(config["antennas"][key]).strip(): key for key in ANTENNAS}


def run_prepare(config: dict) -> int:
    """Create data/ALL_FILTERED.TXT from the original ALL.TXT."""
    analysis = config["analysis"]
    data_dir = resolve_path(analysis["data_dir"])
    sessions = load_sessions(data_dir, label_map(config))
    all_txt = locate_all_txt(analysis["all_txt_path"])
    snapshot = data_dir / SNAPSHOT_NAME
    if snapshot.exists():
        logger.info("Recreating existing snapshot %s", snapshot)
    logger.info("Reading %s (read only)", all_txt)
    counts = write_snapshot(all_txt, sessions, snapshot)
    logger.info("Snapshot %s written: %d of %d lines copied for %d session(s)",
                snapshot, counts["copied"], counts["scanned"], len(sessions))
    if counts["unreadable"]:
        logger.warning("%d lines with unreadable timestamps skipped", counts["unreadable"])
    return 0


def run_analysis(config: dict) -> int:
    """Analyse the prepared dataset and write the report (and CSV files)."""
    analysis = config["analysis"]
    data_dir = resolve_path(analysis["data_dir"])
    report_dir = resolve_path(analysis["report_dir"])
    labels = {key: str(config["antennas"][key]).strip() for key in ANTENNAS}
    sessions = load_sessions(data_dir, label_map(config))
    records, unparsed = read_snapshot(data_dir / SNAPSHOT_NAME)
    settings = Settings(float(analysis["dial_frequency_mhz"]),
                        float(analysis["weak_snr_threshold_db"]),
                        float(analysis["audio_tolerance_hz"]),
                        int(analysis["min_weak_pairs"]),
                        int(analysis["per_station_sample_size"]))
    logger.info("Analysing %d session(s) and %d snapshot records", len(sessions), len(records))
    results = analyze_dataset(sessions, records, unparsed, labels, settings)

    report_dir.mkdir(parents=True, exist_ok=True)
    report_path = report_dir / REPORT_NAME
    report_path.write_text(build_report(results), encoding="utf-8")
    logger.info("Report written: %s", report_path)
    if analysis["write_csv"]:
        write_csv_files(results, report_dir)
        logger.info("CSV files written to %s", report_dir)
    verdict = "Inconclusive" if results.verdict is None else f"{labels[results.verdict]} wins"
    logger.info("Result: %s (%d primary pairs, %d weak)", verdict,
                results.stats[("all", "primary")].pairs,
                results.stats[("weak", "primary")].pairs)
    return 0


def main(argv=None) -> int:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description="FT8 antenna comparison - offline analysis")
    parser.add_argument("command", choices=("prepare", "analyze"),
                        help="prepare: create ALL_FILTERED.TXT; analyze: write the report")
    args = parser.parse_args(argv)

    setup_logging("INFO")
    try:
        config = load_config(CONFIG_FILE)
    except (OSError, yaml.YAMLError, ValueError) as exc:
        logger.error("Invalid configuration %s: %s", CONFIG_FILE, exc)
        return 1
    logger.setLevel(str(config["logging"]["level"]).upper())
    logger.info("Command '%s' started", args.command)
    try:
        if args.command == "prepare":
            return run_prepare(config)
        return run_analysis(config)
    except (OSError, ValueError) as exc:
        logger.error("%s failed: %s", args.command, exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
