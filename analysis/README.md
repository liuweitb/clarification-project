# Data analysis

```bash
uv run --script analysis/analyze_study.py                  # main study only
uv run --script analysis/analyze_study.py --include-pilot  # check: does adding pilots change anything?
```

The script reads every `study_data/*.json`, so re-run it after adding sessions. Results go to
`analysis_results/` (or `analysis_results/with_pilot/`). Git ignores that folder because it
contains participants' words. The session "notes" field, PINs and consent records are never exported.

**Start with `report.md`**: verdicts for H1-H3, then every table and how it was calculated.

| File | Shows |
| --- | --- |
| `fig1_ratings.png` | The five ratings by condition (RQ1) |
| `fig2_performance.png` | Success, clarifications and instruction difficulty by condition |
| `fig3_h1_h2_effects.png` | H1 and H2 differences with confidence intervals |
| `fig4_h3_success.png` | Success rate against trust and satisfaction (H3) |
| `fig5_rq2_clarifications.png` | Number of clarifications against ratings (RQ2) |
| `fig6_reasons.png` | Themes in the reasons participants gave |
| `coded_instructions.csv`, `coded_reasons.csv` | How each instruction and reason was coded; check these by hand |
| `condition_summary.csv`, `statistics.csv` | Data behind the figures and tables |

## Which sessions are used

- A participant code starting with `pilot` is a pilot; any other code is the main study.
- Withdrawn and empty sessions are skipped. Sessions still marked *In progress* are used if they have data.
- Blank values are treated as missing, never as zero.

## Adjusting the rules

- Keyword rules for difficulty, themes and reduced weights are at the top of `analyze_study.py`. New
  participants may use words the rules miss, so check the two `coded_*.csv` files after adding data.
- To set a participant's weight yourself, create `study_data/analysis_weights.csv` with the columns
  `participant,weight,reason`. Decide weights from the notes, not from whether the ratings fit a hypothesis.

## Tests

```bash
uv run --no-project --with matplotlib,numpy,pandas,scipy python -m unittest discover -s tests -p "test_analysis.py" -v
```
