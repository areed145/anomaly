# TSB-AD and UCR results

Run on 2026-12-17 with `python -m sigint.benchmarks --tuned --jobs 4`. Detector settings were chosen on TSB-AD's tuning split
only (48 univariate and 20 multivariate series, [`tsbad_tuning/`](tsbad_tuning/), `benchmarks/tune_tsbad.py`) and
every number below is from the evaluation split or the UCR archive, which tuning never saw. Rows ending in `_tuned`
use those settings; the others are the library defaults. Per-series numbers are in
[`public_results.csv.gz`](https://github.com/areed145/sigint/blob/HEAD/benchmarks/public_results.csv.gz).

## Headlines

- **TSB-AD-U (350 series):** tuned Sub-PCA scores VUS-PR 0.440, first among the 32 methods on TSB-AD's published
  leaderboard (their Sub-PCA 0.423, KShapeAD 0.401, fine-tuned MOMENT 0.386). It beats their Sub-PCA on 56% of
  series. The tuned sub-sequence isolation forest is 4th (0.397). Sigint's point detectors (Kalman 0.27, CUSUM
  0.25, robust z 0.18) sit in the lower half.
- **TSB-AD-M (180 series):** Mahalanobis scores 0.307, behind only three of the 23 published methods and within 0.006 of them (CNN 0.313,
  OmniAnomaly 0.312, PCA 0.310). PCA T²+SPE and lagged isolation forest follow at 0.298.
- **UCR archive (250 series):** the matrix-profile discord with a period-sized window puts its top score on the
  anomaly (±100 samples) in 60% of the 229 series it ran on (55% counting the 21 longest, skipped, as misses).
  Sigint's trained detectors do much worse here: Sub-PCA and Kalman 32%, random 5%.
- **False alerts:** thresholds calibrated on each series' training prefix to one alert a week give about 1 false
  alert per 1,440 samples on TSB-AD-U (tuned Sub-PCA) and 2 to 7 on TSB-AD-M, so the budget is overshot.

## Where Sigint is weak

- **Alert budget on short training prefixes.** Many TSB-AD prefixes are 500 to 2,000 samples, too few to set a
  one-a-week threshold; false alerts per day run 7 to 50 times the budget.
- **Some univariate sources.** Against the best published method per source, tuned Sub-PCA trails badly on
  OPPORTUNITY (0.07 vs 0.91 for TSB-AD's Sub-PCA), Yahoo (0.32 vs 0.81 TimesFM), the ECG sets SVDB, LTDB and MITDB
  (0.24 to 0.42 vs 0.69 to 0.83 KShapeAD), MGAB and SED. TSB-AD's Sub-PCA scores windows by weighted distance to
  all principal axes after per-lag z-scoring, not by reconstruction error; that difference is the likely cause on
  OPPORTUNITY and is worth trying.
- **UCR.** Subtle shape anomalies in long series need discords; Sigint's model-based detectors reach half the
  matrix profile's accuracy. The matrix profile is skipped above 200,000 samples (21 UCR series, 18 TSB-AD-U).
- **Ensembles.** On TSB-AD-M, `multi_ensemble` (0.257) scores below its own best member (Mahalanobis 0.307). On
  TSB-AD-U, `uni_ensemble` (0.377 after the prefix) is no better than default Sub-PCA (0.376), which is not in it.
  Max-of-normalised-scores dilutes the strongest detector.
- **Streaming Mahalanobis** loses 0.05 VUS-PR to the batch version on TSB-AD-M (0.270 vs 0.320).

## Protocol notes

- `vus_pr` scores only the part after each series' training prefix (the library's own protocol). `vus_pr_full`
  scores the whole series with the VUS buffer from the whole series, as TSB-AD does, and is what the leaderboard
  tables use. Sigint detectors are fitted on the training prefix; most published methods are unsupervised and see
  the whole series.
- 63 of the 598 listed TSB-AD files have their first anomaly inside the `_tr_` prefix. Those are now fitted on the
  clean part before it, or, with under 100 clean samples, on the prefix with the whole series scored.
- TSB-AD series have no timestamps, so "per day" means per 1,440 samples.
- UCR accuracy (`ucr_hit`) follows Wu and Keogh (2021): the single highest score after the training prefix must
  fall within 100 samples of the labelled range.

## TSB-AD-U on the published leaderboard
350 files, VUS-PR over the whole series.

|    | method                       |   vus_pr |   files |
|---:|:-----------------------------|---------:|--------:|
|  1 | **sigint sub_pca_tuned**     |    0.44  |     350 |
|  2 | Sub-PCA                      |    0.423 |     350 |
|  3 | KShapeAD                     |    0.401 |     350 |
|  4 | **sigint sub_iforest_tuned** |    0.397 |     350 |
|  5 | POLY                         |    0.39  |     350 |
|  6 | Series2Graph                 |    0.388 |     350 |
|  7 | MOMENT (FT)                  |    0.386 |     350 |
|  8 | MOMENT (ZS)                  |    0.379 |     350 |
|  9 | KMeansAD                     |    0.366 |     350 |
| 10 | **sigint sub_pca**           |    0.362 |     350 |
| 11 | USAD                         |    0.361 |     350 |
| 12 | Sub-KNN                      |    0.35  |     350 |
| 13 | MatrixProfile                |    0.35  |     350 |
| 14 | SAND                         |    0.344 |     350 |
| 15 | CNN                          |    0.343 |     350 |
| 16 | **sigint sub_iforest**       |    0.328 |     350 |
| 17 | LSTMAD                       |    0.325 |     350 |
| 18 | SR                           |    0.324 |     350 |
| 19 | TimesFM                      |    0.3   |     350 |
| 20 | IForest                      |    0.298 |     350 |
| 21 | OmniAnomaly                  |    0.291 |     350 |
| 22 | Lag-Llama                    |    0.273 |     350 |
| 23 | Chronos                      |    0.272 |     350 |
| 24 | **sigint kalman**            |    0.272 |     350 |
| 25 | TimesNet                     |    0.262 |     350 |
| 26 | AutoEncoder                  |    0.261 |     350 |
| 27 | TranAD                       |    0.257 |     350 |
| 28 | **sigint rate_of_change**    |    0.256 |     350 |
| 29 | FITS                         |    0.255 |     350 |
| 30 | Sub-LOF                      |    0.253 |     350 |
| 31 | **sigint cusum**             |    0.248 |     350 |
| 32 | OFA                          |    0.237 |     350 |
| 33 | Sub-MCD                      |    0.237 |     350 |
| 34 | Sub-HBOS                     |    0.228 |     350 |
| 35 | Sub-OCSVM                    |    0.225 |     350 |
| 36 | Sub-IForest                  |    0.223 |     350 |
| 37 | Donut                        |    0.198 |     350 |
| 38 | **sigint robust_z**          |    0.184 |     350 |
| 39 | **sigint streaming_ewma**    |    0.181 |     350 |
| 40 | **sigint ewma**              |    0.175 |     350 |
| 41 | LOF                          |    0.169 |     350 |
| 42 | **sigint ewma_tuned**        |    0.169 |     350 |
| 43 | **sigint bocpd**             |    0.156 |     350 |
| 44 | AnomalyTransformer           |    0.12  |     350 |
| 45 | **sigint random**            |    0.084 |     350 |

Run on a subset of files only (skipped on series longer than the quadratic-cost limit):

- **sigint matrix_profile**: 0.312 on the 332 files it ran on; on those files the best published method is Sub-PCA (0.427), MatrixProfile 0.352.
- **sigint matrix_profile_tuned**: 0.351 on the 332 files it ran on; on those files the best published method is Sub-PCA (0.427), MatrixProfile 0.352.
- **sigint uni_ensemble**: 0.345 on the 332 files it ran on; on those files the best published method is Sub-PCA (0.427), MatrixProfile 0.352.


## TSB-AD-M on the published leaderboard
180 files, VUS-PR over the whole series.

|    | method                           |   vus_pr |   files |
|---:|:---------------------------------|---------:|--------:|
|  1 | CNN                              |    0.313 |     180 |
|  2 | OmniAnomaly                      |    0.312 |     180 |
|  3 | PCA                              |    0.31  |     180 |
|  4 | **sigint mahalanobis**           |    0.307 |     180 |
|  5 | LSTMAD                           |    0.307 |     180 |
|  6 | USAD                             |    0.304 |     180 |
|  7 | **sigint isolation_forest_lag2** |    0.298 |     180 |
|  8 | **sigint pca_t2_spe**            |    0.298 |     180 |
|  9 | **sigint pca_t2_spe_tuned**      |    0.297 |     180 |
| 10 | AutoEncoder                      |    0.295 |     180 |
| 11 | KMeansAD                         |    0.295 |     180 |
| 12 | **sigint isolation_forest**      |    0.293 |     180 |
| 13 | **sigint pca_spe**               |    0.292 |     180 |
| 14 | CBLOF                            |    0.273 |     180 |
| 15 | MCD                              |    0.271 |     180 |
| 16 | **sigint sub_pca_max_tuned**     |    0.265 |     180 |
| 17 | OCSVM                            |    0.265 |     180 |
| 18 | Donut                            |    0.26  |     180 |
| 19 | **sigint multi_ensemble**        |    0.257 |     180 |
| 20 | **sigint sub_pca_max**           |    0.253 |     180 |
| 21 | **sigint streaming_mahalanobis** |    0.246 |     180 |
| 22 | RobustPCA                        |    0.239 |     180 |
| 23 | FITS                             |    0.215 |     180 |
| 24 | OFA                              |    0.211 |     180 |
| 25 | EIF                              |    0.21  |     180 |
| 26 | COPOD                            |    0.203 |     180 |
| 27 | IForest                          |    0.203 |     180 |
| 28 | HBOS                             |    0.19  |     180 |
| 29 | **sigint correlation_break**     |    0.189 |     180 |
| 30 | TimesNet                         |    0.185 |     180 |
| 31 | KNN                              |    0.184 |     180 |
| 32 | TranAD                           |    0.176 |     180 |
| 33 | **sigint robust_z_max**          |    0.166 |     180 |
| 34 | LOF                              |    0.139 |     180 |
| 35 | AnomalyTransformer               |    0.118 |     180 |
| 36 | **sigint random**                |    0.096 |     180 |


## Sigint detectors, all metrics

### tsbad_u (350 series)

| detector             |   vus_pr |   vus_pr_full |   auc_pr |   event_recall |   event_precision |   false_alerts_per_day |   seconds |
|:---------------------|---------:|--------------:|---------:|---------------:|------------------:|-----------------------:|----------:|
| sub_pca_tuned        |    0.452 |         0.44  |    0.354 |          0.711 |             0.434 |                  1.048 |     0.26  |
| sub_iforest_tuned    |    0.412 |         0.397 |    0.357 |          0.618 |             0.392 |                  0.961 |     0.65  |
| matrix_profile_tuned |    0.379 |         0.351 |    0.29  |          0.328 |             0.262 |                  0.466 |     6.039 |
| uni_ensemble         |    0.377 |         0.345 |    0.326 |          0.35  |             0.355 |                  0.6   |     6.439 |
| sub_pca              |    0.376 |         0.362 |    0.293 |          0.613 |             0.337 |                  4.364 |     0.256 |
| sub_iforest          |    0.34  |         0.328 |    0.288 |          0.514 |             0.254 |                  6.099 |     0.642 |
| matrix_profile       |    0.332 |         0.312 |    0.245 |          0.26  |             0.226 |                  0.185 |     6.117 |
| kalman               |    0.294 |         0.272 |    0.284 |          0.478 |             0.44  |                  0.715 |     0.093 |
| rate_of_change       |    0.278 |         0.256 |    0.242 |          0.452 |             0.421 |                  0.734 |     0.008 |
| cusum                |    0.264 |         0.248 |    0.241 |          0.377 |             0.297 |                 10.214 |     0.006 |
| streaming_ewma       |    0.219 |         0.181 |    0.205 |          0.279 |             0.276 |                  0.189 |     0.074 |
| robust_z             |    0.212 |         0.184 |    0.197 |          0.332 |             0.294 |                  0.601 |     0.071 |
| ewma                 |    0.203 |         0.175 |    0.19  |          0.24  |             0.258 |                  0.073 |     0.006 |
| ewma_tuned           |    0.194 |         0.169 |    0.178 |          0.251 |             0.255 |                  0.107 |     0.006 |
| bocpd                |    0.175 |         0.156 |    0.139 |          0.198 |             0.19  |                  0.489 |     3.401 |
| random               |    0.098 |         0.084 |    0.056 |          0.001 |             0     |                  0.097 |     0     |

### tsbad_m (180 series)

| detector              |   vus_pr |   vus_pr_full |   auc_pr |   event_recall |   event_precision |   false_alerts_per_day |   seconds |
|:----------------------|---------:|--------------:|---------:|---------------:|------------------:|-----------------------:|----------:|
| mahalanobis           |    0.32  |         0.307 |    0.318 |          0.393 |             0.257 |                  2.214 |     2.719 |
| pca_t2_spe            |    0.311 |         0.298 |    0.276 |          0.588 |             0.373 |                  7.198 |     0.092 |
| isolation_forest_lag2 |    0.309 |         0.298 |    0.276 |          0.347 |             0.19  |                  3.419 |     1.205 |
| pca_t2_spe_tuned      |    0.309 |         0.297 |    0.274 |          0.637 |             0.371 |                  7.278 |     0.091 |
| isolation_forest      |    0.304 |         0.293 |    0.288 |          0.334 |             0.2   |                  3.844 |     1.13  |
| pca_spe               |    0.304 |         0.292 |    0.268 |          0.547 |             0.348 |                  6.962 |     0.107 |
| sub_pca_max_tuned     |    0.285 |         0.265 |    0.232 |          0.451 |             0.279 |                  3.906 |     3.449 |
| streaming_mahalanobis |    0.27  |         0.246 |    0.257 |          0.315 |             0.365 |                  2.064 |    16.3   |
| sub_pca_max           |    0.269 |         0.253 |    0.211 |          0.446 |             0.273 |                  4.938 |     3.321 |
| multi_ensemble        |    0.269 |         0.257 |    0.267 |          0.49  |             0.31  |                  3.799 |     4.56  |
| correlation_break     |    0.204 |         0.189 |    0.154 |          0.262 |             0.184 |                  0.837 |     1.076 |
| robust_z_max          |    0.181 |         0.166 |    0.173 |          0.315 |             0.286 |                  1.049 |     1.695 |
| random                |    0.108 |         0.096 |    0.06  |          0.004 |             0.001 |                  0.044 |     0.001 |

### ucr (250 series, sorted by UCR accuracy)

| detector             |   vus_pr |   ucr_hit |   auc_pr |   event_recall |   event_precision |   false_alerts_per_day |   seconds |
|:---------------------|---------:|----------:|---------:|---------------:|------------------:|-----------------------:|----------:|
| matrix_profile_tuned |    0.48  |     0.603 |    0.395 |          0.694 |             0.394 |                  0.542 |    15.151 |
| kalman               |    0.052 |     0.324 |    0.071 |          0.248 |             0.188 |                  0.121 |     0.155 |
| sub_pca              |    0.132 |     0.324 |    0.111 |          0.316 |             0.127 |                  0.819 |     0.59  |
| rate_of_change       |    0.055 |     0.304 |    0.078 |          0.264 |             0.209 |                  0.128 |     0.012 |
| sub_pca_tuned        |    0.243 |     0.292 |    0.195 |          0.408 |             0.142 |                  0.422 |     0.601 |
| sub_iforest_tuned    |    0.199 |     0.224 |    0.158 |          0.312 |             0.102 |                  0.412 |     1.051 |
| sub_iforest          |    0.085 |     0.212 |    0.066 |          0.216 |             0.056 |                  2.065 |     1.045 |
| ewma_tuned           |    0.016 |     0.196 |    0.014 |          0.04  |             0.023 |                  0.023 |     0.008 |
| ewma                 |    0.016 |     0.196 |    0.014 |          0.02  |             0.013 |                  0.012 |     0.008 |
| bocpd                |    0.019 |     0.184 |    0.018 |          0.044 |             0.023 |                  0.078 |     5.793 |
| streaming_ewma       |    0.017 |     0.164 |    0.015 |          0.02  |             0.013 |                  0.012 |     0.124 |
| robust_z             |    0.023 |     0.156 |    0.021 |          0.088 |             0.038 |                  0.131 |     0.112 |
| cusum                |    0.017 |     0.088 |    0.015 |          0.068 |             0.036 |                  0.127 |     0.009 |
| random               |    0.013 |     0.048 |    0.009 |          0.004 |             0.001 |                  0.013 |     0.001 |
