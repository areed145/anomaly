# Benchmarks

## What decides the defaults

Public benchmarks decide defaults and gate changes. The library's own oil and gas simulators are written alongside
the code, so they can't tell us whether a method works on someone else's data. They are smoke tests, reported
last and never used to choose a default.

| Role | Univariate | Multivariate |
|---|---|---|
| Choose defaults | TSB-AD-U tuning split | TSB-AD-M tuning split; the odd-numbered Tennessee Eastman faults and SKAB `valve1` |
| Report | TSB-AD-U evaluation split, UCR archive, NAB | TSB-AD-M evaluation split, Tennessee Eastman, SKAB |
| Gate every pull request | 8 NAB series | 8 SKAB runs and 8 Tennessee Eastman faults |
| Smoke test only | | `synthetic` (the library's compressor simulator) |

NAB stays a secondary check because its labels are wide windows around loosely defined events. TSB-AD is the
curated benchmark from Liu and Paparrizos (NeurIPS 2024). It includes 70 cleaned UCR series and fixed tuning and
evaluation splits.

## Datasets

| Name | Series | Source |
|---|---|---|
| `tsbad_u`, `tsbad_u_tuning` | 350 + 48 univariate | [TSB-AD](https://github.com/TheDatumOrg/TSB-AD), data from thedatum.org |
| `tsbad_m`, `tsbad_m_tuning` | 180 + 20 multivariate | TSB-AD |
| `ucr` | 250 univariate, one anomaly each | [UCR Anomaly Archive 2021](https://www.cs.ucr.edu/~eamonn/time_series_data_2018/) |
| `tep` | 21 faults, 52 variables | Tennessee Eastman (Braatz group data) |
| `skab` | 34 runs, 8 variables | [SKAB](https://github.com/waico/SKAB) |
| `nab` | 52 univariate | [NAB](https://github.com/numenta/NAB) |
| `synthetic` | 3 | the library's compressor simulator |

Data downloads on first use into `~/.cache/sigint` (or `SIGINT_CACHE`). The TSB-AD and UCR archives are large; to
use copies you already have, set `SIGINT_TSBAD_DIR` (a folder holding `TSB-AD-U/` and `TSB-AD-M/`) or
`SIGINT_UCR_ZIP`. Each case is fitted on its training prefix and scored after it. TSB-AD's own leaderboard scores
the whole series, so numbers here are close to it but not identical.

## Metrics

| Metric | What it says |
|---|---|
| `vus_pr` | Volume under the range-based precision-recall surface, averaged over buffers from 0 to the series' dominant period. TSB-AD found it the most reliable single measure. It gives partial credit for alarms just before or after an event. This is a vectorised port of TSB-AD's code and matches it to six decimals. |
| `auc_pr`, `auc_roc` | Point-wise, threshold-free. |
| `event_recall`, `event_precision` | At the threshold calibrated on the training part to the default alert budget (one a week). |
| `false_alerts_per_day` | Predicted events that overlap no label, per day of label-free data. Series without timestamps get a nominal one-minute index, so for TSB-AD and UCR this means "per 1,440 samples". SKAB runs are about 20 minutes long, so one false alert is already about 70 a day. |
| `random` row | Uniform noise scored the same way: the floor each dataset gives for free. On Tennessee Eastman most of each run is faulty, so even random scores reach VUS-PR 0.86. |

Point-adjusted F1 (`best_f1_pa`) is still in `results.csv` for comparison with older papers, but it is not
summarised: it counts a whole event as found if any one point in it is flagged, which scores random noise above 0.9.

## Running TSB-AD and UCR

```bash
python benchmarks/tune_tsbad.py --jobs 4                                  # tuning split only
python -m sigint.benchmarks --datasets tsbad_u,tsbad_m,ucr --tuned --jobs 4          # evaluation split and UCR
python benchmarks/compare_tsbad.py benchmark_results/results.csv          # place on the published leaderboard
```

`--tuned` adds the settings chosen on the tuning split (rows ending `_tuned`); `--jobs` scores series in parallel
processes. Two extra columns appear for these datasets. `vus_pr_full` scores the whole series, training prefix
included, as TSB-AD's own leaderboard does, so it can be compared file by file with the published baselines.
`ucr_hit` is UCR accuracy: 1 when the single highest score falls within 100 samples of the labelled anomaly. When a
TSB-AD file has an anomaly inside its training prefix (63 of 598), detectors are fitted on the clean part before
it, or, with under 100 clean samples, on the prefix with the whole series scored. The matrix profile is skipped
above 200,000 samples when `stumpy` is installed and above 25,000 without it. The full run takes about two and a
half hours on four cores. Results: [TSB-AD and UCR results](#tsb-ad-and-ucr-results).

## Root-cause ranking

`benchmarks/rca.py` scores how often the tag where a fault entered is ranked first, as PyRCA does (PR@k). It
compares the order `diagnose` lists first movers in, the largest raw deviation, and `CauseModel` (each tag
predicted from the tags that lead it; see `sigint.diagnose`). The faults come from the library's own simulators: random
process networks from `make_causal_process`, and the scenario faults whose truth names a measured `cause`. That
makes this a smoke test under the rules above. The `CauseModel` defaults have not been checked on a public
root-cause benchmark yet.

```bash
python benchmarks/rca.py --seeds 20
```

Results are at the end of this page.

## The CI gate

The `benchmark-gate` job runs

```bash
python -m sigint.benchmarks --datasets skab,tep,nab --limit 8 --check benchmarks/ci_baseline.json
```

and fails when, for any dataset and detector, VUS-PR or AUC-PR drops by more than 0.02, false alerts per day rise
by more than 25% plus 0.1, or a dataset/detector pair is missing. After an intended change, refresh the baseline
with `--write-baseline benchmarks/ci_baseline.json` and say why in the pull request.

## Latest results

--8<-- "benchmarks/RESULTS.md"

--8<-- "benchmarks/PUBLIC_RESULTS.md"

--8<-- "benchmarks/RCA.md"
