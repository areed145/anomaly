"""File loaders for historian exports (PI DataLink / SMT / generic CSV & Parquet)."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from ..preprocessing import clean_pi_values, long_to_wide


def read_timeseries(path: str | Path, time_col: str | None = None, tag_col: str | None = None,
                    value_col: str | None = None, tz: str | None = "UTC") -> pd.DataFrame:
    """Read CSV/Parquet in *wide* (timestamp + one column per tag) or *long* (timestamp, tag, value) form.

    Long form is detected when ``tag_col`` is given or the file has exactly
    timestamp/tag/value-like columns. PI system-state strings become NaN.
    """
    path = Path(path)
    df = pd.read_parquet(path) if path.suffix in (".parquet", ".pq") else pd.read_csv(path)
    cols_lower = {c.lower(): c for c in df.columns}
    time_col = time_col or next((cols_lower[c] for c in ("timestamp", "time", "datetime", "date", "ts")
                                 if c in cols_lower), df.columns[0])
    if tag_col is None and {"tag", "value"} <= set(cols_lower):
        tag_col, value_col = cols_lower["tag"], cols_lower["value"]
    if tag_col is not None:
        wide = long_to_wide(df, time_col, tag_col, value_col or "value")
    else:
        wide = df.set_index(time_col)
        wide.index = pd.to_datetime(wide.index, utc=tz is not None, format="mixed")
        wide = clean_pi_values(wide).sort_index()
    if tz and wide.index.tz is not None and tz != "UTC":
        wide.index = wide.index.tz_convert(tz)
    return wide
