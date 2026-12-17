"""Soft sensors (inferential measurements) trained on sparse lab or analyzer samples.

A lab sample (RVP, BS&W, H2S, density, a well test...) arrives a few times a day, hours late. The soft sensor
predicts it continuously from process tags, so the gap between samples is covered and a bad sample, a drifting
analyzer or a process change shows up as a growing residual.

:class:`SoftSensor` handles the parts that usually go wrong:

* **Alignment** - each sample is matched to process data averaged over ``window`` ending ``delay`` before the
  sample time (sample point to lab), with the optimal per-feature lag searched over ``lags``.
* **Small data** - ridge or PLS by default (a few dozen samples is normal); GBM optional.
* **Honest skill** - time-ordered cross-validation (``cv_r2``, ``cv_rmse``), not in-sample fit.
* **Bias update** - :meth:`update` folds each new sample's residual into an exponentially weighted bias
  (the classic refinery soft-sensor correction), and keeps the residual history for drift checks.
* **Validity** - every prediction carries ``extrapolating`` (Mahalanobis distance of the inputs vs the training
  domain above its 99th percentile), so a prediction outside what the model has seen is never silently trusted.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from .preprocessing import resample


class SoftSensor:
    """Inferential model of a sparsely sampled quality from continuous process tags.

    Parameters
    ----------
    features:  process tags to use (``None`` = all columns passed to :meth:`fit` except the target).
    model:     ``"ridge"`` | ``"pls"`` | ``"gbm"``.
    window:    averaging window of process data per sample (e.g. ``"1h"``).
    delay:     fixed time from process to sample (sample line / lab), e.g. ``"30min"``.
    lags:      candidate extra lags searched per feature (e.g. ``["0min", "30min", "1h", "2h"]``).
    bias_alpha: weight of each new sample in the running bias correction.
    freq:      grid the process data is resampled to.
    """

    def __init__(self, features: list[str] | None = None, model: str = "ridge", window: str = "1h",
                 delay: str = "0min", lags: list[str] | None = None, bias_alpha: float = 0.3, freq: str = "5min",
                 alpha: float = 1.0, n_components: int = 3):
        self.features = features
        self.model_name = model
        self.window = window
        self.delay = delay
        self.lags = lags or ["0min"]
        self.bias_alpha = bias_alpha
        self.freq = freq
        self.alpha = alpha
        self.n_components = n_components
        self.bias = 0.0
        self.residuals: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ helpers
    def _grid(self, process: pd.DataFrame) -> pd.DataFrame:
        x = resample(process[self.features], self.freq, method="time_weighted")
        return x.rolling(self.window, min_periods=1).mean()

    def _at(self, grid: pd.DataFrame, times: pd.DatetimeIndex, lag_map: dict[str, str]) -> pd.DataFrame:
        cols = {}
        for f in self.features:
            t = times - pd.Timedelta(self.delay) - pd.Timedelta(lag_map.get(f, "0min"))
            cols[f] = grid[f].reindex(grid.index.union(t)).interpolate("time").reindex(t).to_numpy()
        return pd.DataFrame(cols, index=times)

    def _new_model(self):
        if self.model_name == "pls":
            from sklearn.cross_decomposition import PLSRegression

            return PLSRegression(n_components=min(self.n_components, len(self.features)))
        if self.model_name == "gbm":
            from sklearn.ensemble import GradientBoostingRegressor

            return GradientBoostingRegressor(n_estimators=150, max_depth=2, learning_rate=0.05, subsample=0.8)
        from sklearn.linear_model import Ridge

        return Ridge(alpha=self.alpha)

    # ------------------------------------------------------------------ API
    def fit(self, process: pd.DataFrame, samples: pd.Series, n_splits: int = 5) -> SoftSensor:
        """Fit on ``process`` (wide, continuous) and ``samples`` (Series indexed by sample time)."""
        y = samples.dropna()
        if self.features is None:
            self.features = [c for c in process.columns if c != samples.name]
        grid = self._grid(process)
        # per-feature lag: the one with the highest |corr| to the samples
        self.lag_map = {}
        for f in self.features:
            best, bc = "0min", -1.0
            for lg in self.lags:
                t = y.index - pd.Timedelta(self.delay) - pd.Timedelta(lg)
                v = grid[f].reindex(grid.index.union(t)).interpolate("time").reindex(t).to_numpy()
                ok = np.isfinite(v)
                if ok.sum() > 5 and np.std(v[ok]) > 0:
                    c = abs(np.corrcoef(v[ok], y.to_numpy()[ok])[0, 1])
                    if c > bc:
                        best, bc = lg, c
            self.lag_map[f] = best
        X = self._at(grid, y.index, self.lag_map)
        ok = X.notna().all(axis=1)
        X, yv = X[ok], y[ok]
        if len(yv) < 8:
            raise ValueError(f"only {len(yv)} usable samples; need at least 8")
        self.mu_, self.sd_ = X.mean(), X.std().replace(0, 1)
        Z = ((X - self.mu_) / self.sd_).to_numpy()
        # time-ordered CV
        preds = np.full(len(yv), np.nan)
        folds = np.array_split(np.arange(len(yv)), n_splits + 1)
        for k in range(1, len(folds)):
            tr = np.concatenate(folds[:k])
            te = folds[k]
            if len(tr) < 5:
                continue
            m = self._new_model().fit(Z[tr], yv.to_numpy()[tr])
            preds[te] = np.ravel(m.predict(Z[te]))
        okp = np.isfinite(preds)
        res = yv.to_numpy()[okp] - preds[okp]
        ss = np.sum((yv.to_numpy()[okp] - yv.to_numpy()[okp].mean()) ** 2)
        self.cv_r2 = float(1 - np.sum(res**2) / ss) if ss > 0 else float("nan")
        self.cv_rmse = float(np.sqrt(np.mean(res**2))) if len(res) else float("nan")
        self.model_ = self._new_model().fit(Z, yv.to_numpy())
        fit = np.ravel(self.model_.predict(Z))
        self.resid_sd_ = float(np.std(yv.to_numpy() - fit, ddof=1)) if len(yv) > 2 else float("nan")
        # input domain: all of the training period's process data, not just the sample instants
        dom = pd.DataFrame({f: grid[f].shift(freq=pd.Timedelta(self.delay) + pd.Timedelta(self.lag_map[f]))
                            for f in self.features}).reindex(grid.index).dropna()
        Zd = ((dom - self.mu_) / self.sd_).to_numpy() if len(dom) > Z.shape[1] * 5 else Z
        mu_d = Zd.mean(axis=0)
        cov = np.cov(Zd, rowvar=False) + 1e-6 * np.eye(Z.shape[1])
        self.icov_ = np.linalg.pinv(cov)
        self.dom_center_ = mu_d
        dd = Zd - mu_d
        d = np.einsum("ij,jk,ik->i", dd, self.icov_, dd)
        self.d_limit_ = float(np.quantile(d, 0.995) * 1.2)
        self.n_samples_ = len(yv)
        self.target_ = samples.name
        coefs = getattr(self.model_, "coef_", None)
        self.importance_ = pd.Series(np.abs(np.ravel(coefs))[: len(self.features)] if coefs is not None else
                                     getattr(self.model_, "feature_importances_", np.zeros(len(self.features))),
                                     index=self.features).sort_values(ascending=False)
        return self

    def predict(self, process: pd.DataFrame) -> pd.DataFrame:
        """Continuous prediction on the ``freq`` grid: ``prediction`` (bias-corrected), ``raw``, ``extrapolating``."""
        grid = self._grid(process)
        shifted = pd.DataFrame({f: grid[f].shift(freq=pd.Timedelta(self.delay) + pd.Timedelta(self.lag_map[f]))
                                for f in self.features}).reindex(grid.index)
        ok = shifted.notna().all(axis=1)
        Z = ((shifted[ok] - self.mu_) / self.sd_).to_numpy()
        raw = pd.Series(np.nan, index=grid.index)
        raw[ok] = np.ravel(self.model_.predict(Z))
        d = pd.Series(np.nan, index=grid.index)
        dz = Z - self.dom_center_
        d[ok] = np.einsum("ij,jk,ik->i", dz, self.icov_, dz)
        return pd.DataFrame({"prediction": raw + self.bias, "raw": raw, "distance": d,
                             "extrapolating": d > self.d_limit_})

    def update(self, process: pd.DataFrame, samples: pd.Series, z_reject: float = 4.0) -> pd.DataFrame:
        """Score new lab samples against the model and update the bias with the accepted ones.

        Returns one row per sample: ``sample, predicted, residual, z, accepted, bias``. A sample with ``|z| >
        z_reject`` (vs the model's residual spread) is *not* used for the bias - it is flagged: a bad sample, a
        lab error, or a real process change worth a look.
        """
        grid = self._grid(process)
        X = self._at(grid, samples.dropna().index, self.lag_map)
        rows = []
        for t, xv in X.iterrows():
            y = float(samples.loc[t])
            if xv.isna().any():
                continue
            z_in = ((xv - self.mu_) / self.sd_).to_numpy()[None, :]
            pred = float(np.ravel(self.model_.predict(z_in))[0]) + self.bias
            r = y - pred
            z = r / self.resid_sd_ if self.resid_sd_ and np.isfinite(self.resid_sd_) else 0.0
            acc = abs(z) <= z_reject
            if acc:
                self.bias += self.bias_alpha * r
            rows.append({"time": t, "sample": y, "predicted": pred, "residual": r, "z": z, "accepted": acc,
                         "bias": self.bias})
        out = pd.DataFrame(rows)
        self.residuals.extend(out.to_dict("records"))
        return out

    def report(self) -> dict[str, Any]:
        return {"target": self.target_, "model": self.model_name, "n_samples": self.n_samples_,
                "cv_r2": round(self.cv_r2, 3), "cv_rmse": round(self.cv_rmse, 4), "bias": self.bias,
                "lags": self.lag_map, "top_features": self.importance_.head(5).round(3).to_dict()}
