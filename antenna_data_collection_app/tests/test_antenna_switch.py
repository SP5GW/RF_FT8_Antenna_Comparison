"""Unit tests for antenna_switch.py (no relay hardware required)."""

import copy
import shutil
import sys
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone
from datetime import time as dt_time
from pathlib import Path
from zoneinfo import ZoneInfo

import serial
import yaml

# The application module is in the parent directory of this tests folder.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import antenna_switch as app  # noqa: E402

PROJECT_CONFIG = Path(app.__file__).with_name("config.yaml")
WARSAW = ZoneInfo("Europe/Warsaw")
# Temporary files stay inside the project directory.
TEMP_ROOT = Path(__file__).parent


def utc(year, month, day, hour, minute, second=0, microsecond=0):
    return datetime(year, month, day, hour, minute, second, microsecond, tzinfo=timezone.utc)


class FakeSerial:
    """Records written commands; can fail on chosen write numbers."""

    def __init__(self, fail_on_writes=()):
        self.writes = []
        self.fail_on_writes = set(fail_on_writes)
        self.write_count = 0
        self.closed = False

    def write(self, data):
        self.write_count += 1
        if self.write_count in self.fail_on_writes:
            raise serial.SerialException("simulated failure")
        self.writes.append(bytes(data))
        return len(data)

    def flush(self):
        pass

    def close(self):
        self.closed = True


def make_relay(fake):
    return app.RelayController(fake, command_gap_s=0, break_before_make_s=0, settle_s=0)


def load_default_config():
    with open(PROJECT_CONFIG, encoding="utf-8") as file:
        return yaml.safe_load(file)


class TestRelayCommand(unittest.TestCase):
    def test_on_commands_match_selector_project(self):
        self.assertEqual(app.relay_command(1, 1), bytes.fromhex("A00101A2"))
        self.assertEqual(app.relay_command(2, 1), bytes.fromhex("A00201A3"))
        self.assertEqual(app.relay_command(3, 1), bytes.fromhex("A00301A4"))
        self.assertEqual(app.relay_command(4, 1), bytes.fromhex("A00401A5"))

    def test_off_commands_match_selector_project(self):
        self.assertEqual(app.relay_command(1, 0), bytes.fromhex("A00100A1"))
        self.assertEqual(app.relay_command(4, 0), bytes.fromhex("A00400A4"))

    def test_invalid_command_rejected(self):
        for relay, state in ((0, 1), (5, 1), (1, 2)):
            with self.assertRaises(ValueError):
                app.relay_command(relay, state)

    def test_select_is_break_before_make(self):
        fake = FakeSerial()
        make_relay(fake).select(4)
        expected = [app.relay_command(r, 0) for r in (1, 2, 3, 4)] + [app.relay_command(4, 1)]
        self.assertEqual(fake.writes, expected)

    def test_incomplete_write_raises(self):
        fake = FakeSerial()
        fake.write = lambda data: 2
        with self.assertRaises(serial.SerialException):
            make_relay(fake).select(1)


class TestScheduler(unittest.TestCase):
    def test_next_deadline_within_minute(self):
        self.assertEqual(app.next_deadline(utc(2026, 12, 24, 21, 30, 0)),
                         utc(2026, 12, 24, 21, 30, 29))
        self.assertEqual(app.next_deadline(utc(2026, 12, 24, 21, 30, 29)),
                         utc(2026, 12, 24, 21, 30, 59))
        self.assertEqual(app.next_deadline(utc(2026, 12, 24, 21, 30, 40)),
                         utc(2026, 12, 24, 21, 30, 59))

    def test_next_deadline_rolls_over_hour_and_day(self):
        self.assertEqual(app.next_deadline(utc(2026, 12, 24, 21, 59, 59, 1)),
                         utc(2026, 12, 24, 22, 0, 29))
        self.assertEqual(app.next_deadline(utc(2026, 12, 31, 23, 59, 59)),
                         utc(2027, 1, 1, 0, 0, 29))

    def test_antenna_mapping(self):
        self.assertEqual(app.antenna_for_deadline(utc(2026, 12, 24, 21, 30, 29)), "ANT2")
        self.assertEqual(app.antenna_for_deadline(utc(2026, 12, 24, 21, 30, 59)), "ANT1")

    def test_window_across_midnight_winter(self):
        start, stop = dt_time(22, 0), dt_time(6, 0)
        # CET = UTC+1
        self.assertFalse(app.is_in_window(utc(2026, 12, 24, 20, 59, 59), start, stop, WARSAW))
        self.assertTrue(app.is_in_window(utc(2026, 12, 24, 21, 0, 0), start, stop, WARSAW))
        self.assertTrue(app.is_in_window(utc(2026, 12, 25, 4, 59, 59), start, stop, WARSAW))
        self.assertFalse(app.is_in_window(utc(2026, 12, 25, 5, 0, 0), start, stop, WARSAW))

    def test_window_same_day(self):
        start, stop = dt_time(8, 0), dt_time(10, 0)
        self.assertTrue(app.is_in_window(utc(2026, 12, 24, 7, 30), start, stop, WARSAW))
        self.assertFalse(app.is_in_window(utc(2026, 12, 24, 9, 30), start, stop, WARSAW))

    def test_window_stop_on_spring_dst_change(self):
        # 2026-03-29: Poland changes CET -> CEST; 22:00 CET = 21:00Z, 06:00 CEST = 04:00Z.
        stop_utc = app.window_stop_utc(utc(2026, 3, 28, 21, 0, 30), dt_time(6, 0), WARSAW)
        self.assertEqual(stop_utc, utc(2026, 3, 29, 4, 0))
        self.assertTrue(app.is_in_window(utc(2026, 3, 29, 3, 59), dt_time(22, 0),
                                         dt_time(6, 0), WARSAW))

    def test_window_stop_on_autumn_dst_change(self):
        # 2026-10-25: CEST -> CET; 22:00 CEST = 20:00Z, 06:00 CET = 05:00Z.
        stop_utc = app.window_stop_utc(utc(2026, 10, 24, 20, 0, 30), dt_time(6, 0), WARSAW)
        self.assertEqual(stop_utc, utc(2026, 10, 25, 5, 0))

    def test_next_window_start(self):
        start = dt_time(22, 0)
        self.assertEqual(app.next_window_start(utc(2026, 12, 24, 12, 0), start, WARSAW),
                         utc(2026, 12, 24, 21, 0))
        self.assertEqual(app.next_window_start(utc(2026, 12, 24, 21, 0, 1), start, WARSAW),
                         utc(2026, 12, 25, 21, 0))
        # Summer time: 22:00 CEST = 20:00Z
        self.assertEqual(app.next_window_start(utc(2026, 7, 1, 12, 0), start, WARSAW),
                         utc(2026, 7, 1, 20, 0))

    def test_session_end_deadline(self):
        self.assertEqual(app.session_end_deadline(utc(2026, 12, 25, 5, 0)),
                         utc(2026, 12, 25, 4, 59, 59))
        self.assertEqual(app.session_end_deadline(utc(2026, 12, 25, 5, 0, 10)),
                         utc(2026, 12, 25, 5, 0, 29))


class TestConfig(unittest.TestCase):
    def test_project_config_is_valid(self):
        config = app.load_config(PROJECT_CONFIG)
        self.assertEqual(config["relay"]["antennas"]["ANT1"]["name"], "DBZ")
        self.assertEqual(config["relay"]["antennas"]["ANT2"]["relay_position"], 4)

    def assert_invalid(self, change):
        config = load_default_config()
        change(config)
        with self.assertRaises(ValueError):
            app.validate_config(config)

    def test_duplicate_relay_positions(self):
        self.assert_invalid(lambda c: c["relay"]["antennas"]["ANT2"].update(relay_position=1))

    def test_relay_position_out_of_range(self):
        self.assert_invalid(lambda c: c["relay"]["antennas"]["ANT1"].update(relay_position=5))

    def test_bad_time(self):
        self.assert_invalid(lambda c: c["measurement"].update(start_time="25:00"))

    def test_bad_timezone(self):
        self.assert_invalid(lambda c: c["measurement"].update(timezone="Mars/Olympus"))

    def test_missing_section(self):
        self.assert_invalid(lambda c: c.pop("relay"))

    def test_empty_antenna_name(self):
        self.assert_invalid(lambda c: c["relay"]["antennas"]["ANT1"].update(name=""))

    def test_negative_timing(self):
        self.assert_invalid(lambda c: c["relay"]["timing"].update(settle_s=-1))

    def test_bad_log_level(self):
        self.assert_invalid(lambda c: c["logging"].update(level="LOUD"))

    def test_empty_file(self):
        with self.assertRaises(ValueError):
            app.validate_config(None)


class TestEventLogger(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tmp_", dir=TEMP_ROOT))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_format_utc(self):
        moment = utc(2026, 12, 24, 21, 29, 59, 124999)
        self.assertEqual(app.format_utc(moment), "2026-12-24T21:29:59.124Z")
        local = moment.astimezone(WARSAW)
        self.assertEqual(app.format_utc(local), "2026-12-24T21:29:59.124Z")

    def test_restarted_sessions_get_suffix(self):
        names = []
        for _ in range(3):
            event_log = app.EventLogger(self.tmp, "2026-12-24", PROJECT_CONFIG)
            event_log.close()
            names.append((event_log.path.name, event_log.config_copy.name))
        self.assertEqual(names, [
            ("ANT_SW_2026-12-24.TXT", "ANT_SW_2026-12-24_config.yaml"),
            ("ANT_SW_2026-12-24_2.TXT", "ANT_SW_2026-12-24_2_config.yaml"),
            ("ANT_SW_2026-12-24_3.TXT", "ANT_SW_2026-12-24_3_config.yaml"),
        ])

    def test_log_file_content_and_config_copy(self):
        event_log = app.EventLogger(self.tmp / "data", "2026-12-24", PROJECT_CONFIG)
        event_log.log(utc(2026, 12, 24, 21, 29, 59, 124000), "DBZ")
        event_log.log(utc(2026, 12, 24, 21, 30, 29, 135000), "LOG")
        event_log.log(utc(2026, 12, 24, 21, 30, 59), "END")
        event_log.close()
        self.assertEqual(event_log.path.read_text(encoding="utf-8"),
                         "timestamp_utc,antenna\n"
                         "2026-12-24T21:29:59.124Z,DBZ\n"
                         "2026-12-24T21:30:29.135Z,LOG\n"
                         "2026-12-24T21:30:59.000Z,END\n")
        self.assertEqual(event_log.path, self.tmp / "data" / "ANT_SW_2026-12-24.TXT")
        self.assertEqual(event_log.config_copy.read_bytes(), PROJECT_CONFIG.read_bytes())


class TestDataCollector(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tmp_", dir=TEMP_ROOT))
        config_path = self.tmp / "config.yaml"
        shutil.copy(PROJECT_CONFIG, config_path)
        self.config = copy.deepcopy(app.load_config(config_path))
        self.config["data_dir"] = "data"  # Keep test output inside the temp directory
        self.config_path = config_path
        self.collectors = []

    def tearDown(self):
        for collector in self.collectors:
            if collector.event_log is not None:
                collector.event_log.close()
        shutil.rmtree(self.tmp)

    def make_collector(self, fake):
        collector = app.DataCollector(self.config, self.config_path, make_relay(fake))
        collector._start_session(app.utc_now())
        self.collectors.append(collector)
        return collector

    def read_events(self, collector):
        return collector.event_log.path.read_text(encoding="utf-8").splitlines()

    def test_data_dir_relative_to_config(self):
        collector = app.DataCollector(self.config, self.config_path, make_relay(FakeSerial()))
        self.assertEqual(collector.data_dir, self.tmp / "data")

    def test_successful_switch_logs_antenna_name(self):
        fake = FakeSerial()
        collector = self.make_collector(fake)
        deadline = app.utc_now().replace(second=29)
        with unittest.mock.patch.object(app, "utc_now", return_value=deadline):
            self.assertTrue(collector._switch(deadline))
        lines = self.read_events(collector)
        self.assertEqual(lines[1], f"{app.format_utc(deadline)},LOG")
        self.assertEqual(fake.writes[-1], app.relay_command(4, 1))
        self.assertEqual(collector.status.stage, "MEASURING")

    def test_late_deadline_is_skipped(self):
        fake = FakeSerial()
        collector = self.make_collector(fake)
        deadline = app.utc_now() - timedelta(seconds=5)
        self.assertTrue(collector._switch(deadline))
        self.assertEqual(fake.writes, [])
        self.assertEqual(self.read_events(collector), ["timestamp_utc,antenna"])

    def test_failed_switch_ends_session_and_restores_ant1(self):
        fake = FakeSerial(fail_on_writes={3})
        collector = self.make_collector(fake)
        switch_start = app.utc_now().replace(second=59, microsecond=10000)
        with unittest.mock.patch.object(app, "utc_now", return_value=switch_start):
            self.assertFalse(collector._switch(switch_start))
        lines = self.read_events(collector)
        self.assertEqual(lines[-1], f"{app.format_utc(switch_start)},END")
        self.assertEqual(len(lines), 2)
        self.assertFalse(collector.event_log.is_open)
        self.assertEqual(fake.writes[-1], app.relay_command(1, 1))
        self.assertEqual(collector.status.stage, "ERROR")

    def test_end_session_logs_end_and_restores_ant1(self):
        fake = FakeSerial()
        collector = self.make_collector(fake)
        end = utc(2026, 12, 25, 4, 59, 59, 3000)
        self.assertTrue(collector._end_session(end))
        self.assertEqual(self.read_events(collector)[-1], "2026-12-25T04:59:59.003Z,END")
        self.assertEqual(fake.writes[-1], app.relay_command(1, 1))

    def test_quit_during_session(self):
        fake = FakeSerial()
        collector = app.DataCollector(self.config, self.config_path, make_relay(fake))
        collector.request_stop()
        stop_utc = app.utc_now() + timedelta(hours=1)
        self.assertTrue(collector._run_session(stop_utc))
        lines = collector.event_log.path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[1].endswith(",END"))
        self.assertEqual(fake.writes[-1], app.relay_command(1, 1))

    def test_run_stops_on_request_and_releases_port(self):
        fake = FakeSerial()
        collector = app.DataCollector(self.config, self.config_path, make_relay(fake))
        collector.request_stop()
        collector.run()
        self.assertTrue(fake.closed)
        self.assertEqual(fake.writes[-1], app.relay_command(1, 1))
        self.assertEqual(collector.status.stage, "STOPPED")

    def test_run_reports_error_when_initial_selection_fails(self):
        fake = FakeSerial(fail_on_writes={1})
        collector = app.DataCollector(self.config, self.config_path, make_relay(fake))
        collector.run()
        self.assertEqual(collector.status.stage, "ERROR")
        self.assertTrue(fake.closed)


if __name__ == "__main__":
    unittest.main()
