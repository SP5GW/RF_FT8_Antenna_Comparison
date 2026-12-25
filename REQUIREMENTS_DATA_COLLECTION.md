# FT8 Antenna Comparison — Data Collection

## 1. Objective

The overall objective is to compare reception performance of the two configurable antennas (ANT1 and ANT2) on any band using a single transceiver (e.g. Yaesu FT-710) and WSJT-X. Collect raw data for subsequent offline analysis.

This document specifies the data collection stage requirements only. The offline SNR comparison and reporting are separate tasks.

## 2. Antenna switching method

Alternate antennas every 30 seconds, using two consecutive FT8 slots (even and odd) per antenna. Switch at UTC seconds **:29 and :59** of every minute, during the nominal guard interval.

```mermaid
flowchart LR
    A["00–15 s<br/>ANT1 · Even"] --> B["15–30 s<br/>ANT1 · Odd"]
    B -->|Switch at :29| C["30–45 s<br/>ANT2 · Even"]
    C --> D["45–60 s<br/>ANT2 · Odd"]
    D -->|Switch at :59| E["00–15 s<br/>ANT1 · Even"]
    classDef ant1 fill:#dbeafe,stroke:#2563eb,color:#1e3a8a
    classDef ant2 fill:#dcfce7,stroke:#16a34a,color:#14532d
    class A,B,E ant1
    class C,D ant2
```

| UTC slot start | FT8 parity | Antenna during reception |
|---|---|---|
| 21:30:00 | Even | ANT1 |
| 21:30:15 | Odd | ANT1 |
| 21:30:30 | Even | ANT2 |
| 21:30:45 | Odd | ANT2 |
| 21:31:00 | Even | ANT1 |

Both antennas receive both slot parities, allowing the same station to be compared at 30-second intervals.

### FT8 slot timing

```text
Slot time:  0.00   0.50                         13.14  14.00    15.00 s
              |------|==============================|------^---------|
               Guard       FT8 signal (12.64 s)        Guard   Next slot
                                                           |
                               Switch at slot start + 14 s (UTC :29 / :59)
```

```mermaid
flowchart LR
    G1["Initial guard<br/>0.00–0.50 s"] --> RX["FT8 signal<br/>0.50–13.14 s"] --> G2["Final guard<br/>13.14–15.00 s"]
    G2 -.-> S["Switch at slot start + 14.00 s<br/>UTC :29 and :59"]
    classDef guard fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef rx fill:#dbeafe,stroke:#2563eb,color:#1e3a8a
    class G1,G2,S guard
    class RX rx
```

The nominal switching point leaves 0.86 s after the preceding signal and 1.50 s before the next signal. These margins are not guaranteed: station clock offsets and hardware latency must be considered. Verify relay settling and exclude affected slots.

## 3. Software architecture

```mermaid
flowchart TD
    A[ANT1 / ANT2] --> B[RF antenna switch]
    B --> C[Transceiver, e.g. FT-710]
    C --> D[WSJT-X]
    D --> E[ALL.TXT]
    F[antenna_switch.py] -->|USB relay control| B
    F --> G[ANT_SW.TXT]
```

WSJT-X and the switching application run independently on the remote Windows PC. No database or real-time integration with WSJT-X is required.

GUI framework to be used is `tkinter`. It shall be clearly visible from the GUI in what stage of data collection the application is. 
It shall be possible to quit data collection from the GUI.
It shall be visible to which file data is written to.
Application shall be branded by Andrzej Mazur, SP5GW <December 2026>

## 4. Switching application

`antenna_switch.py` contains three logical components:

| Component | Responsibility |
|---|---|
| UTC scheduler | Calculate absolute switching deadlines (:29 and :59); skip missed deadlines rather than switch mid-signal. |
| Switch controller | Select ANT1 or ANT2 via the CH340 USB relay module; handle errors and allow the relay to settle. |
| Event logger | Append UTC timestamps and antenna states to `ANT_SW.TXT`. |

### USB relay control

Reuse the CH340 LCUS-4 USB relay and serial protocol from the [SP5GW RF 1x4 Antenna Selector](https://github.com/SP5GW/RF_1x4_Antenna_Selector) project (`relay_ctrl.py` / `relay_ctrl_gui.py`).

- Use PySerial and read the COM port, antenna names and distinct relay positions (1–4) from `config.yaml`. Use ANT1 and ANT2 in the logs.
- Switch during the FT8 guard interval: all relays OFF, delay, selected relay ON, settle, log.
- Keep exclusive access to the relay COM port; WSJT-X CAT remains independent.
- On switching failure, end the session at the failed switch's start. Restore ANT1 when safe and release the COM port at session end.
- Maintain independent hardware TX protection. Confirm the serial parameters and relay timing against the existing selector code before implementation.

```mermaid
flowchart TD
    A[Start application] --> B[Select ANT1 and log timestamp]
    B --> C[Wait until UTC :29 or :59]
    C --> D[Switch antenna]
    D --> E[Log antenna and UTC timestamp]
    E --> C
```

### Configurable daily measurement window

Run the measurement automatically within a configurable daily time window, with the following default settings:

```yaml
measurement:
  start_time: "22:00"
  stop_time: "06:00"
  timezone: "Europe/Warsaw"

relay:
  com_port: "COM8"    # Default com port for relay module COM8
  antennas:
    ANT1:
      name: "DBZ"
      relay_position: 1   # Default relay number for DBZ is 1
    ANT2:
      name: "LOG"
      relay_position: 4   # Default relay number for LOG is 4
```

```mermaid
flowchart TD
    A[Wait for local start time] --> B[Start measurement]
    B --> C[Switch at UTC :29 and :59 and log events]
    C --> D{Local stop time reached?}
    D -->|No| C
    D -->|Yes| E[Restore normal antenna operation and close log]
    E --> A
```

- By default, measure every day from 22:00 until 06:00 the following day (local time, including daylight saving adjustments).
- Keep the 30-second switching schedule and all event timestamps in UTC.
- If the script starts within the configured window, begin at the next safe switching opportunity; exclude any incomplete reception slots.
- Write a fresh file `data/ANT_SW_<local start date>.TXT` (e.g. `ANT_SW_2026-12-24.TXT`) for each uninterrupted measurement session, directly in the project `data/` directory (no session subdirectories); use a distinct suffix for restarted sessions (e.g. `ANT_SW_2026-12-24_2.TXT`). Save a copy of the active `config.yaml` next to it as `ANT_SW_<local start date>[_N]_config.yaml` so the antenna names and relay mappings remain available to offline analysis.
- At the end of the window, stop experimental switching, restore normal antenna operation safely, log the `END` event and close the session log.
- Outside the window, the script waits for the next scheduled start without performing experimental antenna switching.

A typical eight-hour session contains 1,920 FT8 slots in total (960 per antenna before exclusions).

## 5. Data collection files

### ALL.TXT

The existing WSJT-X decode log, unmodified. Its FT8 timestamps identify the start of reception slots, not the time at which decoding results appear.

### ANT_SW.TXT

Written as `data/ANT_SW_<local start date>[_N].TXT`. A CSV-compatible text file with UTC timestamps, including milliseconds and antenna names coresponding to ANT1 and ANT2 as per yaml config file. Use a fresh file for each experiment.

```csv
timestamp_utc,antenna
2026-12-24T21:29:59.124Z,DBZ
2026-12-24T21:30:29.135Z,LOG
2026-12-24T21:30:59.112Z,DBZ
2026-12-24T21:31:29.128Z,LOG
2026-12-24T21:31:59.000Z,END
```

Record `ANT1` or `ANT2` after successful switching and settling; without hardware feedback these states are inferred rather than physically verified. `END` marks the end of the experiment, preventing subsequent decodes from being included. The timestamps above are illustrative.

The offline analyzer assigns each decode to the antenna active during its FT8 signal reception interval. Exclude ambiguous, interrupted or out-of-session frames. A missed decode is not an SNR measurement.

## 6. Operating constraints

- Receive-only measurement sessions; hardware TX protection remains independent of software.
- Synchronize the PC clock using NTP - handled at operating system level.
- Keep receiver settings (e.g. AMP1, attenuator, filters), frequency and WSJT-X decoder configuration constant throughout a session.
- Log actual switching times, not only planned deadlines; do not silently assume that a failed command changed the antenna.
- Use equal valid reception time on both antennas and retain the original input files.
- No database or modifications to WSJT-X.

## 7. Project structure

```text
antenna_comparison/
├── antenna_data_collection_app/
│   ├── antenna_switch.py
│   ├── config.yaml
│   └── tests/
├── antenna_data_analysis_app/
│   ├── analyze.py
│   ├── config.yaml
│   └── tests/
└── data/
    ├── ANT_SW_2026-12-24.TXT
    └── ANT_SW_2026-12-24_config.yaml
```

`ALL.TXT` stays in its WSJT-X location; it is not copied by the collection app.
