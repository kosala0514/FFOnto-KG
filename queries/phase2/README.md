# Phase 2 competency queries

One SPARQL query per question. Change the `VALUES` lines to test other inputs. The questions and their limits are described in `docs/phase_2_questions.md`.

```bash
python3 queries/phase2/run_queries.py     # saves results/*.csv and results/summary.txt
python3 queries/phase2/test_queries.py    # saves results/test_report.txt
```

Both use the `ffonto-kg-phase-2` repository unless you name another one.

| Query | Question | Default input | Data |
| --- | --- | --- | --- |
| `cq1` | Fuel models and their shares inside fire E | Elephant fire | Loaded |
| `cq2` | Modelled wind and gust at site S at time T | 16 July 2026 00:00 UTC | Loaded |
| `cq3` | Dead fuel moisture at fire E, latest day | Elephant fire | Loaded |
| `cq4` | Calculated FWI values and danger class on date D | 16 July 2026 | **FWI not calculated** |
| `cq5` | Fires and burned area within r km, Y1 to Y2 | 20 km, 2016–2025 | Loaded |
| `cq6` | 7-day FWI trend | to 31 July 2026 | **FWI not calculated** |
| `cq7` | Road segments at fire E and within r km | 1 km | Loaded |
| `cq8` | Live fuel moisture at the nearest sites before D | 1 August 2026 | Loaded |
| `cq9` | Forests and protected areas at fire E and within r km | 5 km | Loaded |

In `cq6`, the trend compares the mean of the last 3 days with the mean of the first 3 of the 7-day window. A difference of 2 FWI points or less counts as stable. Both the method and the threshold are provisional.

The test works out the expected answers from `processed_2026_07/phase2/`. It tests `cq4` and `cq6` with made-up FWI values, held in a temporary named graph and removed afterwards.
