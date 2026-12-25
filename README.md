# FT8 Antenna Comparison

Andrzej Mazur, SP5GW - December 2026

## Overview

Both antennas feed one receiver through a relay switch, the
[RF 1x4 Antenna Selector](https://github.com/SP5GW/RF_1x4_Antenna_Selector) [1]. The collection app
alternates them every 30 s (two FT8 slots per antenna), switching in the gap
between FT8 transmissions, and logs the time of each switch. WSJT-X runs
unchanged and writes every decode to its `ALL.TXT` log: UTC time, dial
frequency, SNR, time offset, audio frequency and message (with the
transmitting callsign). The analysis app assigns each decode to the antenna
that was active and compares the SNR of the same station heard on both
antennas 30 s apart. It also compares decode counts. Weak signals decide the
verdict: ANT1, ANT2 or inconclusive.

Two independent Python applications compare the reception of two antennas
(ANT1 / ANT2) on any band with one transceiver (e.g. Yaesu FT-710) and WSJT-X.
The examples and defaults use ANT1 = DBZ, ANT2 = LOG and 160 m FT8 (1.840 MHz):

| Application | Purpose | Requirements |
|---|---|---|
| `antenna_data_collection_app/antenna_switch.py` | Switches the antennas every 30 s via a CH340 USB relay and logs each switch (tkinter GUI) | `REQUIREMENTS_DATA_COLLECTION.md` |
| `antenna_data_analysis_app/analyze.py` | Combines the switch logs with WSJT-X `ALL.TXT` and writes an HTML report | `REQUIREMENTS_DATA_ANALYSIS.md` |

```text
├── antenna_data_collection_app/   antenna_switch.py, config.yaml, tests/
├── antenna_data_analysis_app/     analyze.py, config.yaml, tests/
├── data/                          ANT_SW_<date>.TXT (+ _config.yaml), ALL_FILTERED.TXT
├── reports/                       report.html, measurements.csv, paired_measurements.csv,
│                                  per_station.csv
└── tests/sample_data/             real ALL.TXT + ANT_SW.TXT used for verification
```

## Installation (Windows, Python 3.10+)

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

`requirements.txt`: pyserial, PyYAML and tzdata (timezone database for Windows).

## Data collection

Configure `antenna_data_collection_app/config.yaml`:

| Key | Meaning |
|---|---|
| `measurement.start_time` / `stop_time` / `timezone` | Daily local window (default 22:00-06:00 Europe/Warsaw, DST aware) |
| `relay.com_port` | COM port of the relay module (default `COM8`) |
| `relay.antennas.ANT1/ANT2` | Antenna `name` (written to the log) and `relay_position` 1-4 |
| `relay.timing.*` | Command gap 0.02 s, break-before-make 0.01 s, settle 0.005 s |
| `relay.late_tolerance_s` | A deadline missed by more than this is skipped (0.5 s) |
| `logging.level` | `INFO` by default |
| `data_dir` | Output directory, default `../data` |

Run:

```powershell
.venv\Scripts\python antenna_data_collection_app\antenna_switch.py
```

- ANT1 is selected at start. Inside the window the antennas switch at UTC
  :29 (ANT2) and :59 (ANT1); outside it the application waits.
- Each session writes `data/ANT_SW_<local start date>.TXT` (restarts: `_2`,
  `_3`, ...) and a copy of the configuration `ANT_SW_<date>_config.yaml`.
- The session ends at 05:59:59 for a 06:00 stop: `END` is logged, ANT1 restored.
- The GUI shows the stage (WAITING / MEASURING / STOPPED / ERROR), antenna,
  last and next event and the data file. **Quit data collection** logs `END`,
  restores ANT1 and releases the COM port.
- After a switching failure the GUI shows ERROR; restart the application.
- Traces: `antenna_data_collection_app/application.log`.

## Data analysis

Configure `antenna_data_analysis_app/config.yaml`: `all_txt_path` (`auto` =
`%LOCALAPPDATA%\WSJT-X\ALL.TXT`, or a full path for a named WSJT-X instance),
`antennas` labels (must match the switch logs), `dial_frequency_mhz` (WSJT-X dial frequency of the band, e.g. 1.840 for 160 m),
`weak_snr_threshold_db` (-15), `audio_tolerance_hz` (10), `min_weak_pairs` (10),
`per_station_sample_size` (10) and `write_csv` (true).

1. Put the `ANT_SW_<date>.TXT` files to analyse into `data/`.
2. Create the snapshot (the only step that reads the original `ALL.TXT`, read only):
   ```powershell
   .venv\Scripts\python antenna_data_analysis_app\analyze.py prepare
   ```
3. Analyse (uses only `data/`; can be repeated or run on another PC):
   ```powershell
   .venv\Scripts\python antenna_data_analysis_app\analyze.py analyze
   ```
4. Open `reports/report.html`. CSV files are written next to it; the report's
   per-station chapter shows the 10 stations with the most pairs for all
   signals and for weak signals, the complete tables are in `per_station.csv`.

Traces: `antenna_data_analysis_app/analysis.log`.

## Tests

```powershell
.venv\Scripts\python -m unittest discover -s antenna_data_collection_app\tests
.venv\Scripts\python -m unittest discover -s antenna_data_analysis_app\tests
```

No relay hardware is needed. The analysis tests also process the real data in
`tests/sample_data` when it is present.

## Moving the applications to another PC

1. Install Python 3.10+ on the target PC (tick "Add python.exe to PATH").
2. Copy the project folder **without** `.venv` and `__pycache__` folders
   (e.g. to `C:\antenna_comparison`). Copy `data/` only if you want to analyse
   existing measurements there.
3. In PowerShell in that folder create the environment (needs internet):
   ```powershell
   python -m venv .venv
   .venv\Scripts\python -m pip install -r requirements.txt
   ```
4. Check the relay COM port in Device Manager (USB-SERIAL CH340) and the
   antenna settings in both `config.yaml` files.
5. Start the applications with the commands above, from the project folder.
   Leave the collection application running; it waits for the daily measurement window.

## Limitations

- The relay board has no read-back; logged antenna states are inferred.
- Switching accuracy depends on the PC clock (NTP) and Windows timers.
- The analysis supports the WSJT-X 2.x `ALL.TXT` line format and assumes
  continuous WSJT-X reception during a session.
- Paired results cover only signals decoded on both antennas; sequential
  measurements are affected by fading and transmitter activity.

## References

1. RF 1x4 Antenna Selector (relay box used to switch the antennas):
   https://github.com/SP5GW/RF_1x4_Antenna_Selector
