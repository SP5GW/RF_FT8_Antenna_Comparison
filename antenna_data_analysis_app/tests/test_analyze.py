"""Unit tests for analyze.py, using small synthetic datasets."""

import csv
import re
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

# The application module is in the parent directory of this tests folder.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import analyze as app  # noqa: E402

TEMP_ROOT = Path(__file__).parent          # Temporary files stay inside the project
LABELS = {"ANT1": "DBZ", "ANT2": "LOG"}
LABEL_TO_KEY = {"DBZ": "ANT1", "LOG": "ANT2"}
SWAPPED_LABEL_TO_KEY = {"DBZ": "ANT2", "LOG": "ANT1"}
SETTINGS = app.Settings(dial_mhz=1.840, weak_threshold_db=-15, tolerance_hz=10,
                        min_weak_pairs=2)


def utc(hour, minute, second=0, ms=0, day=24):
    return datetime(2026, 12, day, hour, minute, second, ms * 1000, tzinfo=timezone.utc)


def schedule(first_switch, minutes, end=None):
    """Events like the collection app: :29 -> LOG, :59 -> DBZ, then END."""
    events = []
    moment = first_switch
    for _ in range(minutes * 2):
        label = "LOG" if moment.second == 29 else "DBZ"
        events.append((moment + timedelta(milliseconds=120), label))
        moment += timedelta(seconds=30)
    events.append((end or moment, "END"))
    return events


def rx(slot, snr, message, audio=1000, dt=0.1, dial=1.840, mode="FT8"):
    return app.Record(slot, dial, "Rx", mode, snr, dt, audio, message)


def tx(slot, message="CQ SP5GW KO02"):
    return app.Record(slot, 1.840, "Tx", "FT8", 0, 0.0, 1500, message)


class TestParsing(unittest.TestCase):
    def test_parse_rx_line(self):
        record = app.parse_all_line(
            "261224_213000     1.840 Rx FT8    -12  0.2 1234 CQ SP5GW KO02\n")
        self.assertEqual(record, app.Record(utc(21, 30), 1.84, "Rx", "FT8", -12, 0.2, 1234,
                                            "CQ SP5GW KO02"))

    def test_parse_tx_line_and_decoder_flags(self):
        record = app.parse_all_line("261224_223015     1.840 Tx FT8      0  0.0 1350 BD8CS SP5GW KO12")
        self.assertEqual(record.direction, "Tx")
        record = app.parse_all_line("261224_213000  1.840 Rx FT8  -20 0.1 800 CQ SP5GW KO02 a2")
        self.assertEqual(record.message, "CQ SP5GW KO02")

    def test_malformed_lines(self):
        self.assertIsNone(app.parse_all_line("\x00\x00\x00 garbage"))
        self.assertIsNone(app.parse_all_line("260831_182545     3.573 Rx FT8     18  1.6 1940"))

    def test_transmitting_callsign(self):
        cases = {
            "CQ SP5GW KO02": "SP5GW",
            "CQ DX 9A3K JN65": "9A3K",
            "CQ CQ SQ4KDM KO14": "SQ4KDM",
            "CQ SP5KUNA": "SP5KUNA",
            "3V8LL SP3JDZ JO92": "SP3JDZ",
            "G0ACQ DN4TG -06": "DN4TG",
            "OH5KNL <SP5KUNA> R-07": "SP5KUNA",
            "IK6HSM IZ3GNG RR73": "IZ3GNG",
            "<LB0EI> SP5KUNA": "SP5KUNA",
            "SP5GW DL1ABC/P JO31": "DL1ABC/P",
            "3V8LL IDIOT": None,
            "<...> SP5GW": "SP5GW",
            "SP5GW <...> RR73": None,
            "LA9JKA RR73; SQ9V <GW4OGO> -04": None,
            "CB0KZV XF4ZXH 549 1205": None,
            "TNX 73 GL": None,
            "": None,
        }
        for message, expected in cases.items():
            with self.subTest(message=message):
                self.assertEqual(app.transmitting_callsign(message), expected)


class TestSwitchLog(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tmp_", dir=TEMP_ROOT))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def write_log(self, name, lines):
        path = self.tmp / name
        path.write_text("timestamp_utc,antenna\n" + "\n".join(lines) + "\n", encoding="utf-8")
        return path

    def test_scheduled_switch_start(self):
        self.assertEqual(app.scheduled_switch_start(utc(21, 30, 29, 135)), utc(21, 30, 29))
        self.assertEqual(app.scheduled_switch_start(utc(22, 1, 56, 755)), utc(22, 1, 56, 755))

    def test_sessions_split_at_end_and_incomplete_session(self):
        path = self.write_log("ANT_SW_2026-12-24.TXT", [
            "2026-12-24T21:29:59.124Z,DBZ", "2026-12-24T21:30:29.135Z,LOG",
            "2026-12-24T21:30:59.000Z,END",
            "2026-12-24T21:40:29.120Z,LOG", "2026-12-24T21:40:59.120Z,DBZ"])
        first, second = app.read_switch_log(path, LABEL_TO_KEY)
        self.assertTrue(first.complete)
        self.assertEqual(first.end, utc(21, 30, 59))
        self.assertEqual([(i.antenna, i.end) for i in first.intervals],
                         [("ANT1", utc(21, 30, 29)), ("ANT2", utc(21, 30, 59))])
        self.assertFalse(second.complete)
        self.assertEqual(second.end, utc(21, 40, 59, 120))   # No extrapolation
        self.assertEqual(len(second.intervals), 1)

    def test_unknown_label_rejected(self):
        path = self.write_log("ANT_SW_x.TXT", ["2026-12-24T21:29:59.124Z,XYZ"])
        with self.assertRaises(ValueError):
            app.read_switch_log(path, LABEL_TO_KEY)

    def test_no_switch_logs(self):
        with self.assertRaises(FileNotFoundError):
            app.load_sessions(self.tmp, LABEL_TO_KEY)


class TestAttribution(unittest.TestCase):
    """Session LOG 21:21:29.120, DBZ 21:21:59.120, END 21:22:29 -> 4 valid slots."""

    def setUp(self):
        self.sessions = app.build_sessions("test", schedule(utc(21, 21, 29), 1), LABEL_TO_KEY)

    def test_valid_and_boundary_slots(self):
        valid, boundary = app.find_valid_slots(self.sessions)
        self.assertEqual({s: a for s, (a, _, _) in valid.items()}, {
            utc(21, 21, 30): "ANT2", utc(21, 21, 45): "ANT2",
            utc(21, 22, 0): "ANT1", utc(21, 22, 15): "ANT1"})
        self.assertEqual(boundary, {utc(21, 21, 15)})

    def test_quit_end_makes_boundary_slot(self):
        sessions = app.build_sessions("t", [(utc(21, 21, 29, 120), "LOG"),
                                            (utc(21, 21, 40), "END")], LABEL_TO_KEY)
        valid, boundary = app.find_valid_slots(sessions)
        self.assertEqual(valid, {})
        self.assertEqual(boundary, {utc(21, 21, 15), utc(21, 21, 30)})

    def test_dt_shift_near_transition(self):
        records = [
            rx(utc(21, 21, 45), -10, "CQ AA1AA FN42", dt=0.8),    # ends 58.94 <= 59.0
            rx(utc(21, 21, 45), -10, "CQ BB1BB FN42", dt=1.0),    # ends 59.14 > 59.0
            rx(utc(21, 21, 30), -10, "CQ CC1CC FN42", dt=-1.5),   # starts 29.0 < 29.12
        ]
        result = app.attribute_decodes(self.sessions, records, 1.840)
        self.assertEqual([d.callsign for d in result.decodes], ["AA1AA"])
        self.assertEqual(result.quality["dt_overlap"], 2)
        self.assertEqual(len(result.valid_slots), 4)         # Denominator unchanged

    def test_exclusions(self):
        records = [
            rx(utc(21, 22, 0), -10, "CQ AA1AA FN42"),
            rx(utc(21, 22, 0), -10, "CQ AA1AA FN42"),             # duplicate
            rx(utc(21, 21, 15), -10, "CQ BB1BB FN42"),            # boundary slot
            rx(utc(21, 30, 0), -10, "CQ CC1CC FN42"),             # out of session
            rx(utc(21, 21, 30), -10, "CQ DD1DD FN42", dial=3.573),  # other band
            rx(utc(21, 21, 30), -10, "CQ EE1EE FN42", mode="FT4"),  # other mode
            tx(utc(21, 22, 15)),
            rx(utc(21, 22, 15), -10, "CQ FF1FF FN42"),            # TX slot
            rx(utc(21, 21, 45), -10, "3V8LL IDIOT"),              # ambiguous sender
        ]
        result = app.attribute_decodes(self.sessions, records, 1.840)
        self.assertEqual([d.message for d in result.decodes], ["CQ AA1AA FN42", "3V8LL IDIOT"])
        self.assertEqual(result.quality["duplicates"], 1)
        self.assertEqual(result.quality["boundary"], 1)
        self.assertEqual(result.quality["out_of_session"], 1)
        self.assertEqual(result.quality["other_mode_or_frequency"], 2)
        self.assertEqual(result.quality["tx_slot_decodes"], 1)
        self.assertEqual(result.quality["ambiguous_callsign"], 1)
        self.assertEqual(result.tx_slots, 1)
        self.assertEqual(len(result.valid_slots), 3)


def decode(slot, antenna, snr, call, audio=1000, session=0):
    return app.Decode(slot, antenna, session, snr, 0.1, audio, f"CQ {call} FN42", call)


class TestPairing(unittest.TestCase):
    def test_primary_and_reverse_pairs(self):
        decodes = [decode(utc(22, 0, 0), "ANT1", -10, "AA1AA"),
                   decode(utc(22, 0, 30), "ANT2", -6, "AA1AA"),
                   decode(utc(22, 1, 0), "ANT1", -9, "AA1AA")]
        primary, _ = app.match_pairs(decodes, "primary", 10)
        reverse, _ = app.match_pairs(decodes, "reverse", 10)
        self.assertEqual([(p.slot_ant1, p.slot_ant2, p.difference) for p in primary],
                         [(utc(22, 0, 0), utc(22, 0, 30), 4)])
        self.assertEqual([(p.slot_ant1, p.slot_ant2, p.difference) for p in reverse],
                         [(utc(22, 1, 0), utc(22, 0, 30), 3)])

    def test_audio_tolerance_session_and_antenna(self):
        base = decode(utc(22, 0, 15), "ANT1", -10, "AA1AA", audio=1000)
        self.assertEqual(app.match_pairs(
            [base, decode(utc(22, 0, 45), "ANT2", -8, "AA1AA", audio=1010)], "primary", 10)[0][0]
            .difference, 2)
        for other in (decode(utc(22, 0, 45), "ANT2", -8, "AA1AA", audio=1011),
                      decode(utc(22, 0, 45), "ANT2", -8, "AA1AA", session=1),
                      decode(utc(22, 0, 45), "ANT1", -8, "AA1AA")):
            self.assertEqual(app.match_pairs([base, other], "primary", 10), ([], 0))

    def test_ambiguous_candidates_excluded(self):
        decodes = [decode(utc(22, 0, 0), "ANT1", -10, "AA1AA", audio=1000),
                   decode(utc(22, 0, 30), "ANT2", -8, "AA1AA", audio=1002),
                   decode(utc(22, 0, 30), "ANT2", -7, "AA1AA", audio=1005)]
        self.assertEqual(app.match_pairs(decodes, "primary", 10), ([], 1))

    def test_statistics_and_weak_selection(self):
        pairs = [app.Pair("primary", "A", 0, utc(22, 0), utc(22, 0, 30), -20, -16, 0, 0),
                 app.Pair("primary", "B", 0, utc(22, 1), utc(22, 1, 30), -14, -16, 0, 0),
                 app.Pair("primary", "B", 0, utc(22, 2), utc(22, 2, 30), -15, -15, 0, 0),
                 app.Pair("primary", "C", 0, utc(22, 3), utc(22, 3, 30), -5, -3, 0, 0)]
        stats = app.summarize_pairs(pairs)
        self.assertEqual((stats.pairs, stats.ant1_wins, stats.ties, stats.ant2_wins,
                          stats.stations), (4, 1, 1, 2, 3))
        self.assertAlmostEqual(stats.mean, 1.0)
        self.assertEqual(stats.median, 1.0)
        self.assertEqual(stats.percent(stats.ties), 25.0)
        weak = app.weak_pairs(pairs, -15)          # references -18, -15, -15, -4
        self.assertEqual([p.callsign for p in weak], ["A", "B", "B"])
        self.assertIsNone(app.summarize_pairs(pairs[:1]).stdev)
        empty = app.summarize_pairs([])
        self.assertIsNone(empty.median)
        self.assertIsNone(empty.percent(0))
        self.assertEqual(app.per_station(pairs)[1], ("B", -14.5, -15.5, -1.0, 2))
        self.assertEqual(app.equal_station_median(pairs), 2.0)   # medians 4, -1, 2

    def test_station_sample_most_pairs_first(self):
        rows = [("CC1CC", -10, -8, 2, 3), ("AA1AA", -10, -8, 2, 5),
                ("BB1BB", -10, -8, 2, 3), ("DD1DD", -10, -8, 2, 1)]
        self.assertEqual([r[0] for r in app.station_sample(rows, 3)],
                         ["AA1AA", "BB1BB", "CC1CC"])
        self.assertEqual(len(app.station_sample(rows, 10)), 4)


class TestComparisons(unittest.TestCase):
    def test_relative_advantage(self):
        result = app.compare_values(15.54, 18.16)
        self.assertEqual(result.winner, "ANT2")
        self.assertAlmostEqual(result.absolute, 2.62)
        self.assertAlmostEqual(result.relative_pct, 2.62 / 15.54 * 100)
        self.assertEqual(app.compare_values(0, 5), app.ValueComparison("ANT2", 5, None))
        self.assertEqual(app.compare_values(3, 3).winner, "TIE")
        self.assertIsNone(app.compare_values(None, 3).winner)

    def test_verdict_rules(self):
        def stats(n, median):
            return app.PairStats(n, 0, 0, 0, median, median, None, n)
        self.assertEqual(app.overall_verdict(stats(12, 4.0), 5.0, 5.0, 10), ("ANT2", []))
        self.assertEqual(app.overall_verdict(stats(12, -2.0), None, -1.0, 10)[0], "ANT1")
        self.assertIsNone(app.overall_verdict(stats(9, 4.0), 5.0, 5.0, 10)[0])
        self.assertIsNone(app.overall_verdict(stats(12, 0.0), 5.0, 5.0, 10)[0])
        self.assertIsNone(app.overall_verdict(stats(12, 4.0), -1.0, 5.0, 10)[0])
        self.assertIsNone(app.overall_verdict(stats(12, 4.0), 5.0, -1.0, 10)[0])


def synthetic_dataset(label_to_key):
    """Two-minute-plus session with stations stronger on LOG; DBZ has more decodes."""
    sessions = app.build_sessions("ANT_SW_test.TXT", schedule(utc(21, 59, 59), 3),
                                  label_to_key)
    records = []
    valid, _ = app.find_valid_slots(sessions)
    for slot, (antenna, _, _) in sorted(valid.items()):
        label = [k for k, v in label_to_key.items() if v == antenna][0]
        log = label == "LOG"
        records.append(rx(slot, -18 + (3 if log else 0), "CQ AA1AA FN42", audio=800))
        records.append(rx(slot, -8 + (2 if log else 0), "CQ BB1BB FN42", audio=1200))
        if not log:
            records.append(rx(slot, -12, "CQ CC1CC FN42", audio=1600))
            records.append(rx(slot, -12, "3V8LL IDIOT", audio=1900))
    return sessions, records


class TestCompleteAnalysis(unittest.TestCase):
    def setUp(self):
        sessions, records = synthetic_dataset(LABEL_TO_KEY)
        self.results = app.analyze_dataset(sessions, records, 3, LABELS, SETTINGS)

    def test_slot_normalisation_and_stations(self):
        r = self.results
        self.assertEqual(r.valid_slots, {"ANT1": 6, "ANT2": 6})
        self.assertEqual(r.decode_counts, {"ANT1": 24, "ANT2": 12})
        self.assertEqual(r.rates, {"ANT1": 4.0, "ANT2": 2.0})
        self.assertEqual(r.rate_comparison, app.ValueComparison("ANT1", 2.0, 100.0))
        self.assertEqual(r.stations["ANT1"], {"AA1AA", "BB1BB", "CC1CC"})
        self.assertEqual(r.stations["ANT2"], {"AA1AA", "BB1BB"})

    def test_paired_results_and_verdict(self):
        r = self.results
        weak = r.stats[("weak", "primary")]
        self.assertEqual((weak.pairs, weak.ant2_wins, weak.median), (6, 6, 3))
        self.assertEqual(r.stats[("all", "primary")].pairs, 12)
        self.assertEqual(r.stats[("all", "reverse")].pairs, 8)
        self.assertEqual(r.verdict, "ANT2")
        names = [row[0] for row in r.summary_rows if row[1] == "ANT1"]
        self.assertEqual(names, ["Normalized decode rate", "Unique stations received",
                                 "Exclusively received stations"])
        self.assertIn("Contradicting metrics", app.conclusion_text(r))

    def test_antenna_symmetry(self):
        sessions, records = synthetic_dataset(SWAPPED_LABEL_TO_KEY)
        swapped = app.analyze_dataset(sessions, records, 3,
                                      {"ANT1": "LOG", "ANT2": "DBZ"}, SETTINGS)
        for key, stats in self.results.stats.items():
            other = swapped.stats[key]
            self.assertEqual(other.pairs, stats.pairs)
            self.assertEqual((other.ant1_wins, other.ant2_wins), (stats.ant2_wins, stats.ant1_wins))
            self.assertEqual(other.median, -stats.median)
            self.assertEqual(other.mean, -stats.mean)
        self.assertEqual(swapped.rate_comparison.relative_pct,
                         self.results.rate_comparison.relative_pct)
        self.assertEqual(swapped.verdict, "ANT1")
        self.assertEqual(app.winner_label(swapped, swapped.verdict),
                         app.winner_label(self.results, self.results.verdict))
        self.assertEqual([row[2:] for row in swapped.summary_rows],
                         [row[2:] for row in self.results.summary_rows])

    def test_weak_station_rows_use_weak_pairs_only(self):
        self.assertEqual(self.results.weak_station_rows, [("AA1AA", -18, -15, 3, 6)])
        pairs = [app.Pair("primary", "A", 0, utc(22, 0), utc(22, 0, 30), -20, -16, 0, 0),
                 app.Pair("primary", "A", 0, utc(22, 1), utc(22, 1, 30), -5, -7, 0, 0)]
        weak_rows = app.per_station(app.weak_pairs(pairs, -15))
        self.assertEqual(weak_rows, [("A", -20, -16, 4, 1)])   # strong pair ignored

    def test_hourly_rates(self):
        rows = self.results.hourly
        self.assertEqual([row[0] for row in rows], [utc(21, 0), utc(22, 0)])
        self.assertEqual(rows[0][3], {"ANT1": None, "ANT2": None})   # missing, not zero
        self.assertEqual(rows[1][3], {"ANT1": 4.0, "ANT2": 2.0})
        self.assertTrue(rows[1][4])                                     # partial hour

    def test_report_sections_and_figures(self):
        report = app.build_report(self.results)
        for section in ("session-conclusion", "paired-all", "paired-weak", "decode-rate",
                        "unique-stations", "over-time", "order-check", "per-station",
                        "method"):
            self.assertIn(f'id="{section}"', report)
        headings = re.findall(r"<h2>(\d)\. ", report)
        self.assertEqual(headings, [str(i) for i in range(1, 10)])
        for name, _, winner, advantage in self.results.summary_rows:
            self.assertIn(f"<td>{app.esc(name)}</td><td>{app.esc(winner)}</td>"
                          f'<td class="num">{app.esc(advantage)}</td>', report)
        self.assertIn("LOG wins", report)
        self.assertIn("+3.0 dB", report)                 # weak median
        self.assertIn("4.00 (24 / 6 slots)", report)    # decode-rate bar text
        self.assertIn("100.0% (6)", report)              # all weak pairs won by LOG
        self.assertLess(report.index("Winner and advantage"), report.index('class="conclusion"'))
        self.assertNotIn("http://", report.replace("http://www.w3.org/2000/svg", ""))

    def test_report_shows_station_sample_only(self):
        settings = app.Settings(1.840, -15, 10, 2, station_sample_size=1)
        sessions, records = synthetic_dataset(LABEL_TO_KEY)
        results = app.analyze_dataset(sessions, records, 0, LABELS, settings)
        section = app.build_report(results).split('id="per-station"')[1].split("</section>")[0]
        self.assertIn("Sample: the 1 of 2 matched stations with the most primary pairs",
                      section)
        self.assertIn("Sample: the 1 of 1 matched stations with the most weak primary pairs",
                      section)
        self.assertIn(app.STATIONS_CSV, section)
        all_part, weak_part = section.split("<h3>Weak signals</h3>")
        self.assertIn("<td>AA1AA</td>", all_part)      # 6 pairs, ties ordered by callsign
        self.assertNotIn("<td>BB1BB</td>", all_part)
        self.assertIn("<td>AA1AA</td>", weak_part)     # only AA1AA has weak pairs
        self.assertIn("+3.0 dB", weak_part)
        self.assertIn('<td class="num">2</td>', section)  # equal-station summary: all stations

    def test_insufficient_data_report(self):
        sessions = app.build_sessions("t", schedule(utc(21, 59, 59), 1), LABEL_TO_KEY)
        results = app.analyze_dataset(sessions, [], 0, LABELS, SETTINGS)
        self.assertIsNone(results.verdict)
        rows = {row[0]: row[2] for row in results.summary_rows}
        self.assertEqual(rows.pop("Normalized decode rate"), "Tie")   # 0 vs 0 decodes/slot
        self.assertTrue(all(text == "Insufficient data" for text in rows.values()))
        report = app.build_report(results)
        self.assertIn("No valid pairs", report)
        self.assertIn("Inconclusive", report)


class TestFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tmp_", dir=TEMP_ROOT))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_write_snapshot(self):
        all_txt = self.tmp / "ALL.TXT"
        lines = [
            b"261224_212000     1.840 Rx FT8      0  0.0 1925 BEFORE SESSION\n",
            b"261224_212115     1.840 Rx FT8     -3  0.1  751 CQ RA5AD KO85\n",
            b"\x00\x00\x00\x00 corrupt\n",
            b"261224_212130     1.840 Rx FT8     -5  0.0  700 CQ YO3FRI KN34\n",
            b"261224_212245     1.840 Rx FT8     -5  0.0  700 CQ YO3FRI KN34\n",
            b"261224_212300     1.840 Rx FT8     -5  0.0  700 AFTER SESSION\n",
            b"261225_212130     1.840 Rx FT8     -5  0.0  700 NEXT DAY\n",
        ]
        all_txt.write_bytes(b"".join(lines))
        original = all_txt.read_bytes()
        # Two sessions sharing the 21:22:45 slot must not duplicate it.
        sessions = (app.build_sessions("a", [(utc(21, 21, 29, 120), "LOG"),
                                             (utc(21, 22, 50), "END")], LABEL_TO_KEY)
                    + app.build_sessions("b", [(utc(21, 22, 55), "LOG"),
                                               (utc(21, 22, 59), "END")], LABEL_TO_KEY))
        snapshot = self.tmp / "ALL_FILTERED.TXT"
        counts = app.write_snapshot(all_txt, sessions, snapshot)
        self.assertEqual(snapshot.read_bytes(), lines[1] + lines[3] + lines[4])
        self.assertEqual(counts["copied"], 3)
        self.assertEqual(all_txt.read_bytes(), original)
        with self.assertRaises(ValueError):
            app.write_snapshot(all_txt, sessions, all_txt)

    def test_locate_all_txt(self):
        with self.assertRaises(FileNotFoundError):
            app.locate_all_txt(str(self.tmp / "missing" / "ALL.TXT"))
        existing = self.tmp / "ALL.TXT"
        existing.write_text("", encoding="utf-8")
        self.assertEqual(app.locate_all_txt(str(existing)), existing)

    def test_csv_files(self):
        sessions, records = synthetic_dataset(LABEL_TO_KEY)
        results = app.analyze_dataset(sessions, records, 0, LABELS, SETTINGS)
        app.write_csv_files(results, self.tmp)
        with open(self.tmp / app.MEASUREMENTS_CSV, encoding="utf-8") as file:
            self.assertEqual(len(list(csv.DictReader(file))), 36)
        with open(self.tmp / app.PAIRS_CSV, encoding="utf-8") as file:
            rows = list(csv.DictReader(file))
        self.assertEqual(len(rows), 20)
        self.assertEqual(rows[0]["difference_ant2_minus_ant1_db"],
                         str(int(rows[0]["snr_ant2_db"]) - int(rows[0]["snr_ant1_db"])))
        with open(self.tmp / app.STATIONS_CSV, encoding="utf-8") as file:
            stations = list(csv.DictReader(file))
        self.assertEqual([(r["category"], r["callsign"], r["pairs"]) for r in stations],
                         [("all", "AA1AA", "6"), ("all", "BB1BB", "6"),
                          ("weak", "AA1AA", "6")])
        self.assertIn("DBZ_median_snr_db", stations[0])


SAMPLE_DATA = Path(__file__).resolve().parents[2] / "tests" / "sample_data"


@unittest.skipUnless((SAMPLE_DATA / "ALL.TXT").is_file(), "real sample data not available")
class TestRealSampleData(unittest.TestCase):
    """Prepare + analyse the real ALL.TXT / ANT_SW.TXT from tests/sample_data."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="tmp_", dir=TEMP_ROOT))
        data_dir = cls.tmp / "data"
        data_dir.mkdir()
        shutil.copy(SAMPLE_DATA / "ANT_SW.TXT", data_dir / "ANT_SW_2026-12-24.TXT")
        config = app.load_config(app.CONFIG_FILE)
        config["analysis"].update(all_txt_path=str(SAMPLE_DATA / "ALL.TXT"),
                                  data_dir=str(data_dir), report_dir=str(cls.tmp / "reports"))
        cls.prepare_code = app.run_prepare(config)
        cls.analyze_code = app.run_analysis(config)
        sessions = app.load_sessions(data_dir, app.label_map(config))
        records, unparsed = app.read_snapshot(data_dir / app.SNAPSHOT_NAME)
        cls.results = app.analyze_dataset(sessions, records, unparsed, LABELS,
                                          app.Settings(1.840, -15, 10, 10))
        cls.report = (cls.tmp / "reports" / app.REPORT_NAME).read_text(encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def test_commands_succeed_and_write_outputs(self):
        self.assertEqual((self.prepare_code, self.analyze_code), (0, 0))
        for name in (app.REPORT_NAME, app.MEASUREMENTS_CSV, app.PAIRS_CSV, app.STATIONS_CSV):
            self.assertTrue((self.tmp / "reports" / name).is_file())

    def test_known_results(self):
        r = self.results
        weak, all_pairs = r.stats[("weak", "primary")], r.stats[("all", "primary")]
        self.assertEqual((weak.pairs, weak.ant2_wins, weak.median), (58, 55, 4))
        self.assertEqual((all_pairs.pairs, all_pairs.ant2_wins, all_pairs.median), (967, 894, 6))
        self.assertEqual((len(r.stations["ANT1"]), len(r.stations["ANT2"])), (119, 144))
        self.assertEqual(r.verdict, "ANT2")
        self.assertEqual([row[3] for row in r.summary_rows],
                         ["+4.0 dB", "+4.74 dB", "+6.0 dB", "+5.84 dB", "+16.9%",
                          "+21.0% (25 stations)", "27 vs 2 stations", "+5.0 dB", "+5.0 dB"])

    def test_report_shows_computed_figures(self):
        for _, _, winner, advantage in self.results.summary_rows:
            self.assertIn(f"<td>{app.esc(winner)}</td><td class=\"num\">{app.esc(advantage)}</td>",
                          self.report)


class TestConfig(unittest.TestCase):
    def test_project_config_is_valid(self):
        config = app.load_config(app.CONFIG_FILE)
        self.assertEqual(app.label_map(config), LABEL_TO_KEY)
        self.assertTrue(config["analysis"]["write_csv"])

    def test_invalid_values(self):
        changes = [
            lambda c: c["antennas"].update(ANT2="DBZ"),
            lambda c: c["antennas"].update(ANT1="END"),
            lambda c: c["analysis"].update(min_weak_pairs=0),
            lambda c: c["analysis"].update(per_station_sample_size=0),
            lambda c: c["analysis"].pop("per_station_sample_size"),
            lambda c: c["analysis"].update(audio_tolerance_hz=-1),
            lambda c: c["analysis"].update(write_csv="yes"),
            lambda c: c.pop("antennas"),
            lambda c: c["logging"].update(level="LOUD"),
        ]
        for change in changes:
            config = app.load_config(app.CONFIG_FILE)
            change(config)
            with self.assertRaises(ValueError):
                app.validate_config(config)


if __name__ == "__main__":
    unittest.main()
