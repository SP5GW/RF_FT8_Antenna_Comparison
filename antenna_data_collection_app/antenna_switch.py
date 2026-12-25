"""FT8 antenna comparison - data collection application.

Alternates two antennas (ANT1 / ANT2) on a CH340 LCUS-4 USB relay module
every 30 seconds at UTC :29 and :59, inside a configurable daily local time
window. Each switch is appended to data/ANT_SW_<local start date>.TXT (one
file per session) so that WSJT-X decodes (ALL.TXT) can later be assigned to
the active antenna.

Components:
    * configuration loading and validation (config.yaml)
    * UTC scheduler (pure functions, unit tested)
    * RelayController - serial protocol of the LCUS-4 relay board
    * EventLogger - per-session ANT_SW_<date>.TXT and config copy
    * DataCollector - measurement loop running in a worker thread
    * CollectorApp - tkinter GUI

Author: Andrzej Mazur, SP5GW, December 2026
"""

import logging
import shutil
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from datetime import time as dt_time
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import serial
import yaml

APP_TITLE = "FT8 Antenna Comparison - Data Collection"
BRANDING = "Andrzej Mazur, SP5GW <December 2026>"
CONFIG_FILE = Path(__file__).with_name("config.yaml")
LOG_FILE = Path(__file__).with_name("application.log")
EVENT_FILE_PREFIX = "ANT_SW_"

# Relay board serial protocol (same as SP5GW RF_1x4_Antenna_Selector).
RELAY_BAUDRATE = 9600
RELAY_PORT_OPEN_DELAY_S = 0.2  # The board needs a moment after the port opens
RELAY_COUNT = 4

SWITCH_SECONDS = (29, 59)  # UTC seconds of every minute when antennas switch

logger = logging.getLogger("antenna_switch")


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def parse_hhmm(text: str) -> dt_time:
    """Parse a "HH:MM" string into a time object; raise ValueError if invalid."""
    try:
        return datetime.strptime(str(text), "%H:%M").time()
    except ValueError:
        raise ValueError(f"invalid time '{text}', expected HH:MM") from None


def _require(section: dict, key: str, where: str):
    """Return section[key] or raise ValueError naming the missing key."""
    if not isinstance(section, dict) or key not in section:
        raise ValueError(f"missing '{where}.{key}' in configuration")
    return section[key]


def validate_config(config: dict) -> None:
    """Check all configuration values; raise ValueError on the first problem."""
    if not isinstance(config, dict):
        raise ValueError("configuration file is empty or not a mapping")

    measurement = _require(config, "measurement", "root")
    start = parse_hhmm(_require(measurement, "start_time", "measurement"))
    stop = parse_hhmm(_require(measurement, "stop_time", "measurement"))
    if start == stop:
        raise ValueError("measurement start_time and stop_time must differ")
    tz_name = _require(measurement, "timezone", "measurement")
    try:
        ZoneInfo(str(tz_name))
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"unknown timezone '{tz_name}'") from None

    relay = _require(config, "relay", "root")
    com_port = _require(relay, "com_port", "relay")
    if not isinstance(com_port, str) or not com_port.strip():
        raise ValueError("relay.com_port must be a non-empty string")

    antennas = _require(relay, "antennas", "relay")
    positions = []
    for key in ("ANT1", "ANT2"):
        antenna = _require(antennas, key, "relay.antennas")
        name = _require(antenna, "name", f"relay.antennas.{key}")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"relay.antennas.{key}.name must be non-empty")
        if name.strip().upper() == "END":
            raise ValueError(f"relay.antennas.{key}.name must not be 'END'")
        position = _require(antenna, "relay_position", f"relay.antennas.{key}")
        if not isinstance(position, int) or not 1 <= position <= RELAY_COUNT:
            raise ValueError(
                f"relay.antennas.{key}.relay_position must be 1..{RELAY_COUNT}")
        positions.append(position)
    if positions[0] == positions[1]:
        raise ValueError("ANT1 and ANT2 must use distinct relay positions")
    names = [antennas[key]["name"] for key in ("ANT1", "ANT2")]
    if names[0] == names[1]:
        raise ValueError("ANT1 and ANT2 must have distinct names")

    timing = _require(relay, "timing", "relay")
    for key in ("command_gap_s", "break_before_make_s", "settle_s"):
        value = _require(timing, key, "relay.timing")
        if not isinstance(value, (int, float)) or value < 0:
            raise ValueError(f"relay.timing.{key} must be a number >= 0")
    tolerance = _require(relay, "late_tolerance_s", "relay")
    if not isinstance(tolerance, (int, float)) or tolerance <= 0:
        raise ValueError("relay.late_tolerance_s must be a number > 0")

    level = _require(config.get("logging", {}), "level", "logging")
    if not isinstance(logging.getLevelName(str(level).upper()), int):
        raise ValueError(f"invalid logging.level '{level}'")

    data_dir = _require(config, "data_dir", "root")
    if not isinstance(data_dir, str) or not data_dir.strip():
        raise ValueError("data_dir must be a non-empty string")


def load_config(path: Path) -> dict:
    """Load and validate config.yaml. Raises OSError, yaml.YAMLError or ValueError."""
    with open(path, encoding="utf-8") as file:
        config = yaml.safe_load(file)
    validate_config(config)
    return config


# ---------------------------------------------------------------------------
# Logging and timestamps
# ---------------------------------------------------------------------------

def format_utc(moment: datetime) -> str:
    """Format a datetime as UTC ISO 8601 with milliseconds, e.g. 2026-12-24T21:29:59.124Z."""
    moment = moment.astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def utc_now() -> datetime:
    """Return the current time as an aware UTC datetime."""
    return datetime.now(timezone.utc)


def setup_logging(level_name: str = "INFO") -> None:
    """Send application traces with UTC timestamps to the console and application.log."""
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


# ---------------------------------------------------------------------------
# UTC scheduler
# ---------------------------------------------------------------------------

def next_deadline(now_utc: datetime) -> datetime:
    """Return the first switching deadline (UTC :29 or :59) strictly after now_utc."""
    minute_start = now_utc.replace(second=0, microsecond=0)
    for second in SWITCH_SECONDS:
        candidate = minute_start + timedelta(seconds=second)
        if candidate > now_utc:
            return candidate
    return minute_start + timedelta(minutes=1, seconds=SWITCH_SECONDS[0])


def antenna_for_deadline(deadline_utc: datetime) -> str:
    """Return the antenna key selected at a deadline.

    The switch at :29 serves the :30 and :45 slots (ANT2); the switch at :59
    serves the :00 and :15 slots of the next minute (ANT1).
    """
    return "ANT2" if deadline_utc.second == 29 else "ANT1"


def is_in_window(now_utc: datetime, start: dt_time, stop: dt_time, tz: ZoneInfo) -> bool:
    """Return True if the local time of now_utc lies within [start, stop).

    A window with stop earlier than start crosses midnight (e.g. 22:00-06:00).
    """
    local_time = now_utc.astimezone(tz).time()
    if start < stop:
        return start <= local_time < stop
    return local_time >= start or local_time < stop


def next_window_start(now_utc: datetime, start: dt_time, tz: ZoneInfo) -> datetime:
    """Return the next local window start after now_utc, as UTC."""
    local_now = now_utc.astimezone(tz)
    candidate = datetime.combine(local_now.date(), start, tzinfo=tz)
    if candidate <= local_now:
        candidate = datetime.combine(local_now.date() + timedelta(days=1), start, tzinfo=tz)
    return candidate.astimezone(timezone.utc)


def window_stop_utc(now_utc: datetime, stop: dt_time, tz: ZoneInfo) -> datetime:
    """Return the next local window stop after now_utc, as UTC (DST aware)."""
    local_now = now_utc.astimezone(tz)
    candidate = datetime.combine(local_now.date(), stop, tzinfo=tz)
    if candidate <= local_now:
        candidate = datetime.combine(local_now.date() + timedelta(days=1), stop, tzinfo=tz)
    return candidate.astimezone(timezone.utc)


def session_end_deadline(stop_utc: datetime) -> datetime:
    """Return the deadline at which the session ends (END is logged).

    This is the first deadline at or after stop - 1 s, i.e. 05:59:59 for a
    06:00 stop, so the last ANT2 pair is complete and no slot is cut.
    """
    return next_deadline(stop_utc - timedelta(seconds=1, microseconds=1))


# ---------------------------------------------------------------------------
# Relay control (CH340 LCUS-4)
# ---------------------------------------------------------------------------

def relay_command(relay: int, state: int) -> bytes:
    """Build the 4-byte LCUS-4 command: A0, relay, state, checksum."""
    if not 1 <= relay <= RELAY_COUNT or state not in (0, 1):
        raise ValueError(f"invalid relay command: relay={relay} state={state}")
    checksum = (0xA0 + relay + state) & 0xFF
    return bytes([0xA0, relay, state, checksum])


def open_relay_port(com_port: str) -> serial.Serial:
    """Open the relay COM port with the board's settings (9600 8N1).

    Windows grants a COM port to one process only, so access is exclusive.
    The write timeout prevents a hang if the USB adapter stops responding.
    """
    port = serial.Serial(
        port=com_port, baudrate=RELAY_BAUDRATE, bytesize=8, parity="N",
        stopbits=1, timeout=1, write_timeout=1)
    time.sleep(RELAY_PORT_OPEN_DELAY_S)
    return port


class RelayController:
    """Select one relay at a time using break-before-make switching.

    The board has no reliable read-back, so the selected relay is inferred
    from successful writes only.
    """

    def __init__(self, port, command_gap_s: float, break_before_make_s: float,
                 settle_s: float):
        self.port = port
        self.command_gap_s = command_gap_s
        self.break_before_make_s = break_before_make_s
        self.settle_s = settle_s

    def _send(self, relay: int, state: int) -> None:
        command = relay_command(relay, state)
        written = self.port.write(command)
        self.port.flush()
        if written != len(command):
            raise serial.SerialException(
                f"incomplete write to relay board ({written} of {len(command)} bytes)")
        logger.debug("Relay command %s", command.hex(" ").upper())
        time.sleep(self.command_gap_s)

    def select(self, relay: int) -> None:
        """All relays OFF, pause, selected relay ON, wait for settling."""
        for other in range(1, RELAY_COUNT + 1):
            self._send(other, 0)
        time.sleep(self.break_before_make_s)
        self._send(relay, 1)
        time.sleep(self.settle_s)

    def close(self) -> None:
        """Release the COM port."""
        self.port.close()


# ---------------------------------------------------------------------------
# Event logger (ANT_SW.TXT)
# ---------------------------------------------------------------------------

def session_file_stem(data_dir: Path, local_date: str) -> str:
    """Return a free file stem: ANT_SW_<local_date>, or ..._2, _3 for restarts."""
    stem = f"{EVENT_FILE_PREFIX}{local_date}"
    suffix = 2
    while ((data_dir / f"{stem}.TXT").exists()
           or (data_dir / f"{stem}_config.yaml").exists()):
        stem = f"{EVENT_FILE_PREFIX}{local_date}_{suffix}"
        suffix += 1
    return stem


class EventLogger:
    """Write antenna switching events of one session to ANT_SW_<date>[_N].TXT.

    A copy of the active configuration is saved next to it as
    ANT_SW_<date>[_N]_config.yaml for the offline analysis.
    """

    def __init__(self, data_dir: Path, local_date: str, config_path: Path):
        data_dir.mkdir(parents=True, exist_ok=True)
        stem = session_file_stem(data_dir, local_date)
        self.config_copy = data_dir / f"{stem}_config.yaml"
        shutil.copy2(config_path, self.config_copy)
        self.path = data_dir / f"{stem}.TXT"
        # Mode "x" never overwrites an existing measurement file.
        self._file = open(self.path, "x", encoding="utf-8", newline="")
        self._file.write("timestamp_utc,antenna\n")
        self._file.flush()

    def log(self, moment: datetime, label: str) -> None:
        """Append one event line and flush it to disk immediately."""
        self._file.write(f"{format_utc(moment)},{label}\n")
        self._file.flush()

    @property
    def is_open(self) -> bool:
        return not self._file.closed

    def close(self) -> None:
        if self.is_open:
            self._file.close()


# ---------------------------------------------------------------------------
# Data collection loop
# ---------------------------------------------------------------------------

@dataclass
class CollectorStatus:
    """Snapshot shown by the GUI; written by the worker thread only."""
    stage: str = "STARTING"
    detail: str = ""
    antenna: str = "-"
    last_switch: str = "-"
    next_event: str = "-"
    data_file: str = "-"


class DataCollector:
    """Run daily measurement sessions; intended to run in a worker thread."""

    def __init__(self, config: dict, config_path: Path, relay: RelayController):
        measurement = config["measurement"]
        self.start = parse_hhmm(measurement["start_time"])
        self.stop = parse_hhmm(measurement["stop_time"])
        self.tz = ZoneInfo(measurement["timezone"])
        self.antennas = config["relay"]["antennas"]
        self.late_tolerance_s = float(config["relay"]["late_tolerance_s"])
        data_dir = Path(config["data_dir"])
        self.data_dir = data_dir if data_dir.is_absolute() else config_path.parent / data_dir
        self.config_path = config_path
        self.relay = relay
        self.stop_event = threading.Event()
        self.status = CollectorStatus()
        self.event_log = None

    def request_stop(self) -> None:
        """Ask the worker to end the session safely and finish."""
        self.stop_event.set()

    # -- helpers -----------------------------------------------------------

    def _describe(self, key: str) -> str:
        antenna = self.antennas[key]
        return f"{key} {antenna['name']} (relay {antenna['relay_position']})"

    def _set_error(self, message: str) -> None:
        self.status.stage = "ERROR"
        self.status.detail = message
        self.status.next_event = "-"

    def _wait_until(self, target_utc: datetime) -> bool:
        """Sleep until target_utc; return False if a stop was requested.

        Waits in chunks of at most 1 s so that clock corrections (NTP) are
        followed, and finishes with short sleeps for millisecond accuracy.
        """
        while True:
            remaining = (target_utc - utc_now()).total_seconds()
            if remaining <= 0:
                return not self.stop_event.is_set()
            if remaining > 0.05:
                if self.stop_event.wait(min(remaining - 0.05, 1.0)):
                    return False
            else:
                time.sleep(0.001)

    def _select(self, key: str) -> None:
        """Select an antenna; serial errors propagate to the caller."""
        self.relay.select(self.antennas[key]["relay_position"])
        self.status.antenna = f"{key} - {self.antennas[key]['name']}"

    def _restore_ant1(self) -> bool:
        """Restore normal operation (ANT1); return False on failure."""
        try:
            self._select("ANT1")
            logger.info("Restored %s", self._describe("ANT1"))
            return True
        except (serial.SerialException, OSError) as exc:
            logger.error("Failed to restore ANT1: %s", exc)
            self.status.antenna = "UNKNOWN"
            return False

    # -- session handling --------------------------------------------------

    def _start_session(self, now_utc: datetime) -> None:
        local_date = now_utc.astimezone(self.tz).strftime("%Y-%m-%d")
        self.event_log = EventLogger(self.data_dir, local_date, self.config_path)
        self.status.data_file = str(self.event_log.path)
        self.status.stage = "MEASURING"
        logger.info("Measurement session started, writing %s", self.event_log.path)

    def _end_session(self, end_utc: datetime) -> bool:
        """Log END, close ANT_SW.TXT and restore ANT1; return False on failure."""
        self.event_log.log(end_utc, "END")
        self.event_log.close()
        logger.info("Measurement session ended, END logged at %s", format_utc(end_utc))
        self.status.last_switch = f"{format_utc(end_utc)} END"
        return self._restore_ant1()

    def _switch(self, deadline_utc: datetime) -> bool:
        """Switch at a deadline. Return False if the session failed."""
        switch_start = utc_now()
        lateness = (switch_start - deadline_utc).total_seconds()
        if lateness > self.late_tolerance_s:
            logger.warning("Missed deadline %s by %.3f s, switch skipped",
                           format_utc(deadline_utc), lateness)
            return True

        key = antenna_for_deadline(deadline_utc)
        try:
            self._select(key)
        except (serial.SerialException, OSError) as exc:
            logger.error("Switching to %s failed: %s", self._describe(key), exc)
            self.event_log.log(switch_start, "END")
            self.event_log.close()
            self._restore_ant1()
            self._set_error(f"Switching to {key} failed: {exc}")
            return False

        switched_at = utc_now()
        self.event_log.log(switched_at, self.antennas[key]["name"])
        self.status.last_switch = f"{format_utc(switched_at)} {key}"
        logger.info("Selected %s", self._describe(key))
        logger.debug("Switch took %.3f s after deadline %s",
                     (switched_at - deadline_utc).total_seconds(), format_utc(deadline_utc))
        return True

    def _run_session(self, stop_utc: datetime) -> bool:
        """Run one measurement session until stop_utc or quit; False on failure."""
        end_deadline = session_end_deadline(stop_utc)
        if next_deadline(utc_now()) >= end_deadline:
            return True  # Too close to the window end for a useful session
        self._start_session(utc_now())
        while True:
            deadline = min(next_deadline(utc_now()), end_deadline)
            self.status.next_event = (
                f"END at {format_utc(deadline)}" if deadline == end_deadline
                else f"{antenna_for_deadline(deadline)} at {format_utc(deadline)}")
            if not self._wait_until(deadline) or deadline == end_deadline:
                if not self._end_session(utc_now()):
                    self._set_error("Session ended, but restoring ANT1 failed")
                    return False
                return True
            if not self._switch(deadline):
                return False

    def run(self) -> None:
        """Main loop: wait for the window, run sessions, until stop or failure."""
        try:
            try:
                self._select("ANT1")
                logger.info("Selected %s at startup", self._describe("ANT1"))
            except (serial.SerialException, OSError) as exc:
                logger.error("Initial selection of ANT1 failed: %s", exc)
                self._set_error(f"Initial selection of ANT1 failed: {exc}")
                return

            while not self.stop_event.is_set():
                now = utc_now()
                if is_in_window(now, self.start, self.stop, self.tz):
                    stop_utc = window_stop_utc(now, self.stop, self.tz)
                    if not self._run_session(stop_utc):
                        return
                    if self.stop_event.is_set():
                        break
                    self.status.stage = "WAITING"
                    self.status.detail = "Session finished, waiting for window end"
                    self.status.next_event = f"Window end at {format_utc(stop_utc)}"
                    self._wait_until(stop_utc)
                else:
                    start_utc = next_window_start(now, self.start, self.tz)
                    local_start = start_utc.astimezone(self.tz).strftime("%Y-%m-%d %H:%M %Z")
                    self.status.stage = "WAITING"
                    self.status.detail = f"Next window starts {local_start}"
                    self.status.next_event = f"Session start at {format_utc(start_utc)}"
                    logger.info("Waiting for measurement window starting %s", local_start)
                    self._wait_until(start_utc)
            self.status.stage = "STOPPED"
            self.status.detail = "Data collection stopped by user"
            self.status.next_event = "-"
        except Exception as exc:  # Last resort: report instead of dying silently
            logger.critical("Unexpected error in data collection", exc_info=True)
            self._set_error(f"Unexpected error: {exc}")
            if self.event_log is not None and self.event_log.is_open:
                self.event_log.log(utc_now(), "END")
                self.event_log.close()
            self._restore_ant1()
        finally:
            try:
                self.relay.close()
                logger.info("Relay COM port released")
            except (serial.SerialException, OSError) as exc:
                logger.error("Closing relay COM port failed: %s", exc)


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

STAGE_COLOURS = {
    "STARTING": "#6b7280",
    "WAITING": "#2563eb",
    "MEASURING": "#16a34a",
    "STOPPING": "#d97706",
    "STOPPED": "#6b7280",
    "ERROR": "#dc2626",
}


class CollectorApp:
    """tkinter window showing collection stage, antenna and data file; Quit button."""

    REFRESH_MS = 250

    def __init__(self, root, collector: DataCollector, worker: threading.Thread):
        import tkinter as tk

        self.root = root
        self.collector = collector
        self.worker = worker
        self.stopping = False

        root.title(APP_TITLE)
        root.minsize(560, 0)
        root.protocol("WM_DELETE_WINDOW", self.on_quit)

        tk.Label(root, text=APP_TITLE, font=("Segoe UI", 13, "bold")).pack(
            padx=16, pady=(12, 4))
        self.stage_label = tk.Label(root, font=("Segoe UI", 26, "bold"), fg="white",
                                    width=14)
        self.stage_label.pack(padx=16, pady=6)
        self.detail_label = tk.Label(root, font=("Segoe UI", 10))
        self.detail_label.pack(padx=16)

        grid = tk.Frame(root)
        grid.pack(padx=16, pady=10, fill="x")
        self.values = {}
        rows = [("antenna", "Current antenna:"), ("last_switch", "Last event (UTC):"),
                ("next_event", "Next event (UTC):"), ("data_file", "Data file:")]
        for row, (key, caption) in enumerate(rows):
            tk.Label(grid, text=caption, anchor="w").grid(row=row, column=0, sticky="w")
            var = tk.StringVar(value="-")
            # Read-only entry so the data file path can be selected and copied.
            entry = tk.Entry(grid, textvariable=var, state="readonly", width=60)
            entry.grid(row=row, column=1, sticky="we", padx=(8, 0), pady=2)
            self.values[key] = var
        grid.columnconfigure(1, weight=1)

        self.quit_button = tk.Button(root, text="Quit data collection", width=22,
                                     command=self.on_quit)
        self.quit_button.pack(pady=(4, 8))
        tk.Label(root, text=BRANDING, font=("Segoe UI", 9), fg="#6b7280").pack(
            pady=(0, 8))
        self.refresh()

    def refresh(self) -> None:
        status = self.collector.status
        stage = "STOPPING" if self.stopping and self.worker.is_alive() else status.stage
        self.stage_label.config(text=stage, bg=STAGE_COLOURS.get(stage, "#6b7280"))
        self.detail_label.config(text=status.detail)
        for key, var in self.values.items():
            var.set(getattr(status, key))
        if self.stopping and not self.worker.is_alive():
            self.root.destroy()
            return
        self.root.after(self.REFRESH_MS, self.refresh)

    def on_quit(self) -> None:
        """Stop collection safely; the window closes when the worker has finished."""
        if not self.stopping:
            logger.info("Quit requested from GUI")
            self.stopping = True
            self.quit_button.config(state="disabled")
            self.collector.request_stop()


def show_startup_error(message: str) -> None:
    """Show a fatal startup error in a message box (the app may run without console)."""
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(APP_TITLE, message)
        root.destroy()
    except Exception:  # No display available; the error is in the log anyway
        pass


def main() -> int:
    """Load configuration, open the relay port, run the worker thread and GUI."""
    import tkinter as tk

    setup_logging("INFO")
    logger.info("Application started")
    try:
        config = load_config(CONFIG_FILE)
    except (OSError, yaml.YAMLError, ValueError) as exc:
        logger.error("Invalid configuration %s: %s", CONFIG_FILE, exc)
        show_startup_error(f"Invalid configuration:\n{exc}")
        return 1
    logger.setLevel(str(config["logging"]["level"]).upper())

    com_port = config["relay"]["com_port"]
    try:
        port = open_relay_port(com_port)
    except (serial.SerialException, OSError) as exc:
        logger.critical("Cannot open relay port %s: %s", com_port, exc)
        show_startup_error(f"Cannot open relay port {com_port}:\n{exc}")
        return 1
    logger.info("Relay port %s opened", com_port)

    timing = config["relay"]["timing"]
    relay = RelayController(port, timing["command_gap_s"],
                            timing["break_before_make_s"], timing["settle_s"])
    collector = DataCollector(config, CONFIG_FILE, relay)
    worker = threading.Thread(target=collector.run, name="collector", daemon=True)
    worker.start()

    root = tk.Tk()
    CollectorApp(root, collector, worker)
    root.mainloop()
    if worker.is_alive():  # Window closed abnormally; still end the session safely
        collector.request_stop()
        worker.join(timeout=5)
    logger.info("Application stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
