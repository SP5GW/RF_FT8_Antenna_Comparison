# Agent Instructions

## Coding standards
- Follow the coding standards defined in `./CODING_STANDARDS.md`.

## Requirements
- When designing or implementing the antenna
  data collection app, follow the requirements defined
  in `./REQUIREMENTS_DATA_COLLECTION.md`.
- When designing or implementing the antenna data analysis app, 
  follow the requirements defined
  in `./REQUIREMENTS_DATA_ANALYSIS.md`.
- Do not introduce functionality beyond the specified
  requirements without user approval.

## Application independence

- Treat the data collection and data analysis applications
  as independent components.
- When creating or modifying one application, do not modify,
  regenerate or refactor the other unless explicitly requested.
- If a change requires modifications to both applications,
  explain the dependency and obtain user approval before proceeding.

## Development workflow
- Present an implementation plan and wait for explicit
  user approval before writing or modifying any code.
- Keep the implementation simple and avoid overengineering.

## Filesystem access
- Restrict filesystem access to the project root directory
  and its subdirectories.
- Do not read, create, modify or delete files outside
  the project directory.

## Testing
- Implement and run unit tests before completing the task.
- Report test results and any known limitations.
- Do not consider the task complete if unit tests fail.

## Project structure
antenna_comparison/
├── CLAUDE.md
├── CODING_STANDARDS.md
├── REQUIREMENTS_DATA_COLLECTION.md
├── REQUIREMENTS_DATA_ANALYSIS.md
├── README.md
├── requirements.txt
│
├── antenna_data_collection_app/
│   ├── antenna_switch.py
│   ├── config.yaml
│   └── tests/
│
├── antenna_data_analysis_app/
│   ├── analyze.py
│   ├── config.yaml
│   └── tests/
│
├── data/
│   ├── ANT_SW_2026-12-24.TXT          # written by the collection app, one file per session
│   ├── ANT_SW_2026-12-24_config.yaml  # copy of the collection config used for that session
│   ├── ANT_SW_2026-12-25.TXT
│   ├── ANT_SW_2026-12-25_config.yaml
│   └── ALL_FILTERED.TXT               # written by the analysis app ("prepare")
│
├── reports/                           # written by the analysis app ("analyze")
│   ├── report.html
│   ├── measurements.csv               # written by default
│   ├── paired_measurements.csv        # written by default
│   └── per_station.csv                # written by default (complete per-station table)
│
└── tests/
    └── sample_data/                   # real WSJT-X ALL.TXT + matching ANT_SW.TXT,
        ├── ALL.TXT                    # used to verify the applications
        └── ANT_SW.TXT
```

## Project decisions

- The collection app writes `data/ANT_SW_<local start date>.TXT` directly
  (suffix `_2`, `_3`, ... for restarted sessions) together with
  `ANT_SW_<local start date>[_N]_config.yaml`; no session subdirectories.
- The analysis app reads `data/ANT_SW_*.TXT`, writes `data/ALL_FILTERED.TXT`
  and writes the report and CSV files to `reports/`.
- CSV output (`measurements.csv`, `paired_measurements.csv`, `per_station.csv`) is on by default.
- The report shows two per-station samples of 10 stations each (all signals and
  weak signals); the complete tables are in `per_station.csv` (`category` column).
- Overall verdict rule: see `REQUIREMENTS_DATA_ANALYSIS.md` section 9.
- Use `tests/sample_data` to verify the applications with real data.