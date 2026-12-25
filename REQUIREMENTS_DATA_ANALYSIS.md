# FT8 Antenna Comparison — Data Analysis Requirements

## 1. Objective

Determine which antenna (ANT1 or ANT2) provides better weak-signal reception. Treat both antennas equally and allow either antenna to win, or the result to be inconclusive.

## 2. Inputs and scope

Prepare a self-contained dataset in the project `data/` directory:

- One or more `ANT_SW_<date>[_N].TXT` files — antenna selection timestamps and session end markers (`END`). The collection app already writes them with distinct filenames, e.g. `ANT_SW_2026-12-24.TXT`; files copied from another PC keep these names.
- `ALL_FILTERED.TXT` — a snapshot containing only the corresponding measurement portions of the original WSJT-X `ALL.TXT`.

The copied antenna logs and the snapshot must be stored in the same project directory. They are the **only source data used by the analysis**. Do not query external databases, callsign services, propagation data or the live WSJT-X log during analysis. Do not modify the source data. Use the logical antenna identifiers ANT1 and ANT2 internally. Accept the two distinct antenna labels recorded in the switch log (e.g. DBZ and LOG), map them consistently to ANT1 and ANT2, and display the actual labels and mapping in the report. Never assume that either label identifies a better antenna.

```mermaid
flowchart TD
    A[Original WSJT-X ALL.TXT] --> B[Prepare snapshot]
    C[Copy ANT_SW.TXT files to project] --> B
    B --> D[ALL_FILTERED.TXT in project]
    C --> E[Offline analysis]
    D --> E
    E --> F[HTML report]
```

## 3. Data preparation

### Locate the original WSJT-X log

- If an explicit `all_txt_path` is configured, use that path. Otherwise use the Windows default: `%LOCALAPPDATA%\WSJT-X\ALL.TXT`.
- Named WSJT-X instances may use a different directory (e.g. `%LOCALAPPDATA%\WSJT-X - FT710\ALL.TXT`); specify its full path in the configuration.
- If the file cannot be located, log an error and stop preparation. Do not search the entire filesystem.
- Read the original log only during explicit snapshot preparation. Never modify it.

```yaml
analysis:
  all_txt_path: auto
```

The original WSJT-X log may be outside the project directory. Permit read-only access to this specific file for snapshot preparation; keep all copied data, generated files and reports within the project directory. This is a narrow exception to the project-directory access restriction. Reference: [WSJT-X User Guide — Platform Dependencies](https://wsjt.sourceforge.io/wsjtx-main_en.html).

### Create the measurement snapshot

1. Place the selected `ANT_SW_<date>[_N].TXT` file or files in `data/` before starting preparation. Preserve the contents; use unique filenames for multiple sessions.
2. Determine each completed measurement session's UTC start and end times from the copied logs (first antenna selection and `END`). Do not assume reception continued after an incomplete log.
3. Read the original `ALL.TXT` line by line, without loading the complete file into memory.
4. Copy records relevant to all selected session intervals into a single `ALL_FILTERED.TXT` snapshot in the same directory as the copied antenna logs. Preserve original timestamps and necessary band/frequency context records. Include candidate reception slots overlapping session boundaries so that subsequent validation can exclude incomplete slots. Do not duplicate source records when session intervals overlap.
5. Use full UTC dates and times, including sessions crossing midnight. Preserve the original `ALL.TXT` unchanged.
6. Run analysis using only the prepared snapshot and the copied antenna logs. Do not silently refresh the snapshot; recreate it only when requested.

Example project data:

```text
data/
├── ANT_SW_2026-12-24.TXT
├── ANT_SW_2026-12-25.TXT
└── ALL_FILTERED.TXT
```

The saved dataset can be analyzed repeatedly or transferred to another PC without access to the original WSJT-X log.

### Prepare measurement data

- Parse UTC reception-slot timestamps, SNR (dB), audio frequency (Hz), message and transmitting callsign from WSJT-X decodes. Include only FT8 reception records, not transmitted messages. Use band/frequency information from the log where available; do not combine different bands or frequencies.
- Assign each decode to the antenna selected during its reception interval, using `ANT_SW.TXT` rather than the time at which a decode appeared on screen.
- A valid FT8 reception slot must have its entire nominal signal interval (0.50–13.14 seconds after the UTC slot start) within one antenna's stable interval. Use logged antenna-selection timestamps as the start of stable reception; for the planned switches at UTC seconds :29 and :59, conservatively end the preceding stable interval at the scheduled switch start. Exclude boundary slots and slots containing recorded local transmission. Where a decode has a DT value, shift its nominal signal interval by DT and exclude that decode if the interval could overlap an antenna transition or session boundary. Keep the nominal valid-slot denominator unchanged for such individual decode exclusions.
- Analyze only recorded measurement sessions. Exclude ambiguous, interrupted or out-of-session frames, and do not extrapolate beyond a missing session end.
- Deduplicate repeated entries with the same reception slot, dial frequency, audio frequency and decoded message. Exclude ambiguous transmitting callsigns from station-based and paired analysis; retain otherwise valid distinct decodes for overall decode counts.
- Count valid reception slots for each antenna from the switch log, assuming continuous WSJT-X reception during the session. Report this assumption and any observable gaps or invalid slots. The two files cannot distinguish every receiver interruption from a slot with no decodes.

## 4. Paired SNR comparison — primary metric

### Matching rules

Match two decodes only if:

- They identify the same transmitting station unambiguously.
- Their UTC reception slots are exactly 30 seconds apart.
- They were received on different antennas during the same measurement session and at the same operating frequency (where known).
- Their audio frequencies differ by no more than 10 Hz (default matching tolerance).
- The match is unique; exclude ambiguous candidates.

Use non-overlapping pairs so that each observation is used at most once in a comparison. For the primary analysis, use UTC slots :00/:30 and :15/:45 within each minute. As a sensitivity check, repeat the analysis across minute boundaries (:30/:00 and :45/:15), without pooling or double-counting the two results. This checks whether reception order affects the conclusion.

### Calculations

Define the signed SNR difference consistently:

$$\Delta SNR = SNR_{ANT2} - SNR_{ANT1}$$

| Difference | Result |
|---|---|
| Negative | ANT1 wins |
| Zero | Equal SNR |
| Positive | ANT2 wins |

Calculate the number of pairs, ANT1 wins, ties, ANT2 wins (counts and percentages of all valid pairs, including ties), mean and median SNR difference, and sample standard deviation. Report the number of distinct matched stations. Report no result when there are no valid pairs and no standard deviation when fewer than two pairs exist.

### All signals and weak signals

Produce the same comparison for two datasets:

| Dataset | Selection |
|---|---|
| All signals | All valid pairs |
| Weak signals | Pairs with average reported SNR ≤ −15 dB |

Use the arithmetic mean of the two reported SNR values in dB solely as a symmetric classification criterion:

$$SNR_{reference} = \frac{SNR_{ANT1} + SNR_{ANT2}}{2}$$

The weak-signal threshold is a configurable analysis parameter, with −15 dB as the default. Do not change the threshold based on which antenna wins. These results apply only to signals decoded on both antennas; they are not a complete measure of weak-signal detection capability.

### Required visualization

For each dataset, display three horizontal bars using the same 0–100% scale, with counts and percentages. Show sample size, matched station count, mean, median and standard deviation of the SNR difference alongside the bars.

```text
Example only — 100 pairs

ANT1 wins   ████████████                    31% (31)
Equal       ████████                        21% (21)
ANT2 wins   ███████████████████             48% (48)

Median ANT2 − ANT1:  0.0 dB
Mean ANT2 − ANT1:   +0.8 dB
```

Use consistent colors for the two antennas and a neutral color for equal results. Do not use a histogram as the primary visualization.

## 5. Decoded signals

Compare successful decodes per valid reception slot for each antenna:

$$Decode\ rate = \frac{Distinct\ successful\ decodes}{Valid\ reception\ slots}$$

Display a two-bar comparison of normalized decode rates on a common zero-based scale, together with raw decode counts and valid slot counts. Show the absolute difference in decodes per slot and the percentage advantage of the higher rate relative to the lower rate. Do not compare raw counts alone when reception exposure differs. This is a rate of observed decodes, not a probability of decoding a transmitted message.

## 6. Unique stations received

Count distinct, unambiguously identified transmitting callsigns in three categories:

- ANT1 only.
- Both antennas.
- ANT2 only.

Display a Venn diagram with the three counts (ANT1 only, both, ANT2 only). Report the total number of unique stations per antenna, their absolute difference and the percentage advantage relative to the lower count. An exclusive decode does not establish that the station transmitted in the other antenna's reception slot; interpret the result accordingly.

## 7. Per-station comparison

Provide a table for stations with valid measurement pairs:

| Callsign | ANT1 median SNR | ANT2 median SNR | Median paired difference | Pairs |
|---|---:|---:|---:|---:|
| Example | −19 dB | −15 dB | +4 dB | 12 |

Calculate the median of each station's paired SNR differences directly, not the difference of the two antenna medians. Show only samples in the report, one table for all signals and one for weak signals: the stations with the most primary pairs and, separately, the stations with the most weak primary pairs (configurable `per_station_sample_size`, default 10 per table; ties ordered by callsign). In the weak-signal table, calculate the medians from weak pairs only. State how many matched stations exist in total for each category. Write the complete tables for both categories to `reports/per_station.csv`, with a `category` column (`all` / `weak`). Also report the number of matched stations and the median of their per-station medians separately for all primary pairs and weak primary pairs, giving each station equal weight. This avoids letting a few active stations dominate the overall result.

## 8. Performance over time

Display a two-line chart showing normalized decodes per valid reception slot, grouped into UTC hourly intervals. Use a common axis, UTC dates when the session spans midnight, and consistent antenna colors. Provide a table with hourly decode rates and valid slot counts per antenna. Flag partial or sparsely sampled hours; mark periods with no valid exposure as missing, not zero. A valid interval with zero decodes has a rate of zero.

## 9. Interpretation and unbiased comparison

- Apply identical matching, filtering and aggregation rules to both antennas.
- Include both even and odd FT8 reception slots.
- Do not invent SNR values for undecoded signals or treat them as losses in the paired comparison.
- Report the primary and reverse-order paired comparisons separately in a four-row table (all primary, all reverse, weak primary, weak reverse). Include pairs, ANT1 wins, ties, ANT2 wins, mean and median signed SNR difference. State whether the direction of the advantage changes.
- Report sample sizes and distinguish paired SNR results from decode counts and unique-station results.
- Treat the weak-signal paired comparison as the primary evidence, supported by overall decode rate and unique-station results.
- Summarize evidence for ANT1, ANT2 or an inconclusive outcome. If results conflict, the order check reverses the result, or the data are insufficient, report the limitation rather than forcing a winner.
- Overall verdict rule: the median ΔSNR of the weak-signal primary pairs decides. The result is **Inconclusive** if there are fewer weak primary pairs than the configurable minimum (`min_weak_pairs`, default 10), if that median is zero, or if the reverse-order weak median or the equal-station weak median points to the other antenna. Otherwise the antenna favoured by the median wins. Contradicting decode-rate or unique-station results are reported explicitly but do not change the verdict.
- Do not calculate an arbitrary composite antenna score. Sequential measurements can be affected by fading and transmitter activity; the two files alone cannot eliminate these effects or establish absolute antenna sensitivity.

### Quantified conclusion

Start the report with a short, neutral conclusion: **ANT1 wins**, **ANT2 wins**, or **Inconclusive** for the measured session. Use the actual antenna labels. Quantify the advantage rather than simply identifying the winner:

| Metric | Required conclusion |
|---|---|
| Weak-signal paired SNR (primary) | Winning antenna's median and mean advantage in dB; wins as count and percentage of matched weak pairs; number of pairs and stations. |
| All-signal paired SNR | Median and mean advantage in dB; wins as count and percentage of all matched pairs. |
| Normalized decode rate | Both rates, absolute difference in decodes/slot and relative percentage advantage. |
| Unique stations | Both totals, absolute and relative percentage difference, and exclusive counts. |
| Robustness checks | Reverse-order weak and all-signal median differences and equal-station median differences for weak and all-signal pairs; state whether these support the conclusion. |

Use the signed ANT2 − ANT1 convention in detailed comparisons. In the conclusion, express the magnitude of an advantage relative to the worse-performing antenna for that metric: `(higher − lower) / lower × 100%` for decode rates and station counts. If the lower value is zero, report the absolute difference and mark percentage advantage as undefined. Do not express SNR differences as percentages. Report ties, contradictory metrics and unavailable results explicitly; never force all metrics to favor the same antenna. If evidence is insufficient, report the observed differences without declaring a winner. Do not claim statistical significance or generalize beyond the measured data.

### Executive summary — winner and advantage

Include a mandatory three-column table at the beginning of the HTML report, immediately before the overall conclusion. Use the following metric rows and format:

| Comparison metric | Winner | Advantage |
|---|---|---:|
| Weak-signal median SNR | LoG | +4.0 dB |
| Weak-signal mean SNR | LoG | +4.74 dB |
| Overall median SNR | LoG | +6.0 dB |
| Overall mean SNR | LoG | +5.84 dB |
| Normalized decode rate | LoG | +16.9% |
| Unique stations received | LoG | +21.0% (25 stations) |
| Exclusively received stations | LoG | 27 vs 2 stations |
| Weak-signal SNR — reverse-order check | LoG | +5.0 dB |
| Weak-signal SNR — equal station weighting | LoG | +5.0 dB |

The table above is an example, not a predefined result. Calculate the winner independently for each metric using the unrounded values, and show its positive advantage over the other antenna. Use the actual antenna labels. For equal values, show **Tie** with zero advantage; for unavailable comparisons, show **Insufficient data** and no numerical advantage. The reverse-order row uses the median weak-pair difference; the equal-station row uses the median of the weak per-station median paired differences. Show the winner's exclusive station count first and the other antenna's count second.

Immediately below the table, state the overall winner (or **Inconclusive**) and its quantified median weak-signal SNR advantage for the measured session. Determine the overall result using the interpretation rules above, not by counting the number of winning table rows.

Example conclusion format (illustrative values, not expected outcomes):

> ANT2 wins this session. Its weak-signal median advantage is 4.0 dB (55/58 wins; 94.8%), compared with 6.0 dB across all signals (894/967 wins; 92.5%). It produces 18.16 versus 15.54 decodes per slot (+2.62; +16.9%) and receives 144 versus 119 unique stations (+25; +21.0%). The conclusion is limited to this session and the available matched decodes.

## 10. HTML report structure

Generate one self-contained HTML report with charts and tables in the following order:

1. **Session and conclusion:** UTC start/end, duration, operating band/frequency, antenna labels, the winner-and-advantage summary table, quantified overall conclusion and four prominent values: weak median SNR difference, all-signal median SNR difference, primary matched pairs and normalized decode-rate advantage.
2. **Paired SNR — all signals:** three horizontal win/equal/win bars, counts, percentages and SNR statistics.
3. **Paired SNR — weak signals:** same format, showing the applied threshold.
4. **Decode rate:** two horizontal bars, raw counts, valid slots and normalized advantage.
5. **Unique stations:** Venn diagram, totals and quantified difference.
6. **Performance over time:** two-line UTC hourly chart and supporting table.
7. **Reception-order sensitivity check:** four-row comparison table and interpretation.
8. **Per-station results:** equal-station summary and samples of the matched-station tables for all and weak signals (complete tables in `per_station.csv`).
9. **Method, data quality and limitations:** matching rules, assumptions, filters and a concise table of antenna selections, valid slots per antenna, accepted decodes, excluded boundary decodes, DT-overlap exclusions, TX slots, duplicates, ambiguous transmitter identities and ambiguous pair candidates. Show zero counts where applicable and distinguish unavailable data from zero.

Use consistent colors for the two antennas throughout, a neutral color for ties, readable labels, explicit units and sensible precision (one decimal place for percentages and two for rates and mean SNR differences). Derive all plotted values, labels and conclusions from the supplied data; no hardcoded session results or winner.

## 11. Software and output

Implement a simple standalone Python script (`analyze.py`) following `CODING_STANDARDS.md`.

- Support explicit snapshot preparation and independent offline analysis of the prepared project dataset.
- Generate `ALL_FILTERED.TXT` in the same project directory as the copied `ANT_SW.TXT` file(s).
- Generate `reports/report.html` containing the comparisons, charts, tables, sample sizes and limitations described above.
- Write `reports/measurements.csv` (accepted decodes), `reports/paired_measurements.csv` (matched pairs) and `reports/per_station.csv` (all matched stations) by default; CSV output can be disabled in `config.yaml`.
- No database, external data sources or real-time integration with WSJT-X are required.

Use simple unit tests covering timestamp attribution (including DT and session boundaries), paired matching, weak-signal selection, wins/ties/losses, slot normalization, relative advantage (including zero denominators), and antenna symmetry (swapping ANT1 and ANT2 reverses signed differences, exchanges win counts and leaves advantage magnitudes unchanged). Verify the HTML report contains every required section and that displayed figures agree with the computed results. Verify the application against the real sample data in `tests/sample_data` (`ALL.TXT` and the corresponding `ANT_SW.TXT`).
