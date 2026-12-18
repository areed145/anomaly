# Detectors

Every detector can be named in a pipeline config (`{"name": ..., "params": {...}}`), over REST and from MCP. Generated from the registry by `tools/docs_reference.py`.

| Name | Kind | Tags | What it finds |
|---|---|---|---|
| `bocpd` | streaming | one | Online Bayesian change point detection (Gaussian with unknown mean and variance). |
| `changepoint` | batch | one | Offline change points (PELT). Score is the size of each change at its first sample, 0 elsewhere. |
| `correlation_break` | batch | multi | Detect when tags that normally move together stop doing so (or start to). |
| `cusum` | batch | one | Two-sided tabular CUSUM for small persistent shifts and drifts. |
| `ensemble` | batch | multi | Run several detectors and combine their scores. |
| `ewma` | batch | one | Time-aware EWMA control chart. |
| `flatline` | batch | one | Stuck / frozen sensor: value unchanged (within ``tolerance``) for too long. |
| `isolation_forest` | batch | multi | Isolation Forest on the tags (optionally plus lagged copies for temporal context). |
| `kalman` | streaming | one | Univariate Kalman filter (local level, or level + trend) with innovation scoring. |
| `mahalanobis` | batch | multi | Robust Mahalanobis distance (Minimum Covariance Determinant). |
| `matrix_profile` | batch | one | Shape anomalies (discords): subsequences unlike anything else in the series. |
| `pca` | batch | multi | PCA process monitoring with Hotelling T^2 and SPE (Q) statistics. |
| `proxy` | batch | multi | Residual of a learned (or physics) model of ``target`` from ``features``. |
| `range` | batch | one | Engineering limits: hard low/high bounds and a maximum rate of change (units/second). |
| `rate_of_change` | batch | one | Spikes / steps: robust z-score of the rate of change (per second on a DatetimeIndex). |
| `regime_aware` | batch | multi | Fit a separate copy of ``detector`` for each operating regime. |
| `rls_proxy` | streaming | multi | Online proxy model via recursive least squares with exponential forgetting. |
| `robust_z` | batch | one | Deviation from a rolling median in units of rolling robust sigma (IQR). |
| `seasonal` | batch | one | Compare each point with the typical value for its phase in a cycle. |
| `sensor_fusion` | streaming | multi | Fuse redundant sensors into one estimate and score each sensor against it. |
| `setpoint_forecast` | streaming | one | Probability that a tag crosses its alarm setpoints within ``horizon``. |
| `spectral` | batch | one | Detect changes in a signal's cycle structure, on irregular timestamps. |
| `streaming_cusum` | streaming | one | Online two-sided CUSUM against a reference learned during ``warmup`` (or ``fit``). |
| `streaming_ewma` | streaming | one | Online EWMA mean/variance control chart with time-based half-life. |
| `streaming_flatline` | streaming | one | Online stuck-sensor detector. Score = time (or samples) since the value last changed / min_duration. |
| `streaming_mahalanobis` | streaming | multi | Online multivariate detector: exponentially weighted mean and covariance. |
| `streaming_robust_z` | streaming | one | Online rolling median / IQR z-score over the last ``window`` samples (O(window) per update). |
| `sub_iforest` | batch | one | Isolation forest on sliding windows (Sub-IForest). |
| `sub_pca` | batch | one | PCA reconstruction error of sliding windows (Sub-PCA). |

## Parameters

### `bocpd`

Online Bayesian change point detection (Gaussian with unknown mean and variance).

Parameters: `hazard=250.0`, `recent=5`, `max_run=300`, `warmup=30`, `kappa0=1.0`, `alpha0=1.0`, `beta0=1.0`

### `changepoint`

Offline change points (PELT). Score is the size of each change at its first sample, 0 elsewhere.

Parameters: `penalty=None`, `model='meanvar'`, `min_size=10`

### `correlation_break`

Detect when tags that normally move together stop doing so (or start to).

Parameters: `window=60`, `min_abs_corr=0.5`, `min_periods=None`, `pairs=None`, `min_rel_std=0.2`, `direction='both'`, `diff=False`, `combine='max'`, `top_frac=0.1`, `max_pairs=2000`

### `cusum`

Two-sided tabular CUSUM for small persistent shifts and drifts.

Parameters: `k=0.5`, `h=8.0`, `warmup=0.2`, `reset=True`

### `ensemble`

Run several detectors and combine their scores.

Parameters: `detectors=None`, `combine='max'`, `weights=None`, `thresholds=None`, `scale='calibrated'`, `scale_quantile=0.995`

### `ewma`

Time-aware EWMA control chart.

Parameters: `halflife=50`, `direction='both'`, `min_periods=10`, `scale_floor=0.05`

### `flatline`

Stuck / frozen sensor: value unchanged (within ``tolerance``) for too long.

Parameters: `min_duration='2h'`, `tolerance=0.0`, `relative=False`

### `isolation_forest`

Isolation Forest on the tags (optionally plus lagged copies for temporal context).

Parameters: `n_estimators=200`, `lags=0`, `limit_quantile=0.995`, `max_samples='auto'`, `random_state=0`

### `kalman`

Univariate Kalman filter (local level, or level + trend) with innovation scoring.

Parameters: `trend=False`, `q=None`, `r=None`, `warmup=50`, `gate=6.0`, `max_reject=5`, `direction='both'`, `slope_timescale=None`

### `mahalanobis`

Robust Mahalanobis distance (Minimum Covariance Determinant).

Parameters: `robust=True`, `limit_quantile=0.995`, `support_fraction=None`

### `matrix_profile`

Shape anomalies (discords): subsequences unlike anything else in the series.

Parameters: `m=50`

### `pca`

PCA process monitoring with Hotelling T^2 and SPE (Q) statistics.

Parameters: `n_components=0.9`, `limit_quantile=0.995`, `robust=True`, `statistic='both'`

### `proxy`

Residual of a learned (or physics) model of ``target`` from ``features``.

Parameters: `target=None`, `features=None`, `model='ridge'`, `alpha=1.0`, `lags=0`, `expected=None`, `direction='both'`

### `range`

Engineering limits: hard low/high bounds and a maximum rate of change (units/second).

Parameters: `low=None`, `high=None`, `max_rate=None`

### `rate_of_change`

Spikes / steps: robust z-score of the rate of change (per second on a DatetimeIndex).

Parameters: `per_time=True`, `window=None`, `direction='both'`

### `regime_aware`

Fit a separate copy of ``detector`` for each operating regime.

Parameters: `detector='robust_z'`, `regime_columns=None`, `columns=None`, `n_regimes='auto'`, `max_regimes=6`, `min_dwell=1`, `min_samples=100`, `offline=None`, `novelty=False`, `novelty_threshold=8.0`

### `rls_proxy`

Online proxy model via recursive least squares with exponential forgetting.

Parameters: `target=None`, `columns=None`, `forgetting=0.9999`, `warmup=50`, `clip=5.0`, `delta=1000.0`

### `robust_z`

Deviation from a rolling median in units of rolling robust sigma (IQR).

Parameters: `window=100`, `min_periods=None`, `center=False`, `direction='both'`, `scale_floor=0.05`

### `seasonal`

Compare each point with the typical value for its phase in a cycle.

Parameters: `period='1D'`, `bucket='1h'`, `detrend_window=None`, `direction='both'`, `scale_floor=0.1`

### `sensor_fusion`

Fuse redundant sensors into one estimate and score each sensor against it.

Parameters: `columns=None`, `reference=None`, `q=None`, `warmup=200`, `gate=5.0`, `max_reject=10`

### `setpoint_forecast`

Probability that a tag crosses its alarm setpoints within ``horizon``.

Parameters: `high=None`, `high_high=None`, `low=None`, `low_low=None`, `horizon='24h'`, `q=None`, `r=None`, `warmup=50`, `gate=6.0`, `max_reject=5`, `n_eval=12`, `slope_timescale=None`

### `spectral`

Detect changes in a signal's cycle structure, on irregular timestamps.

Parameters: `window='12h'`, `step='1h'`, `min_period='5min'`, `max_period='4h'`, `n_periods=200`, `js_scale=0.5`, `period_tol=0.3`, `amp_tol=0.5`, `min_points=20`

### `streaming_cusum`

Online two-sided CUSUM against a reference learned during ``warmup`` (or ``fit``).

Parameters: `k=0.5`, `h=8.0`, `warmup=100`, `reset_on_alarm=True`

### `streaming_ewma`

Online EWMA mean/variance control chart with time-based half-life.

Parameters: `halflife=50`, `warmup=20`, `direction='both'`, `clip=5.0`, `scale_floor=0.05`

### `streaming_flatline`

Online stuck-sensor detector. Score = time (or samples) since the value last changed / min_duration.

Parameters: `min_duration='2h'`, `tolerance=0.0`

### `streaming_mahalanobis`

Online multivariate detector: exponentially weighted mean and covariance.

Parameters: `halflife=200`, `warmup=50`, `columns=None`, `clip=6.0`, `ridge=1e-06`

### `streaming_robust_z`

Online rolling median / IQR z-score over the last ``window`` samples (O(window) per update).

Parameters: `window=100`, `min_periods=20`, `direction='both'`, `scale_floor=1e-09`

### `sub_iforest`

Isolation forest on sliding windows (Sub-IForest).

Parameters: `window=None`, `n_estimators=100`, `align='end'`, `limit_quantile=0.995`, `random_state=0`, `max_samples='auto'`

### `sub_pca`

PCA reconstruction error of sliding windows (Sub-PCA).

Parameters: `window=None`, `n_components=0.95`, `align='end'`, `limit_quantile=0.995`

