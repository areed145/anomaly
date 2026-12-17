# Scale

`python benchmarks/scale.py --tags 200,1000 --monitors 2000 --jobs 4` on a 4-core cloud container (Python 3.13,
no numba). "Before" is the previous release on the same synthetic plant: units of 10 tags that are lagged copies of
one AR(1) driver plus noise, 10,800 one-minute rows per tag.

| Test | Size | Before | Now |
|---|---|---|---|
| `discover()` | 200 tags x 10,800 rows | 23.3 s | 11.4 s |
| `discover()` | 1,000 tags x 10,800 rows | about 420 s* | 28.1 s |
| `Fleet.fit` (4 workers, SQLite store) | 2,000 monitors x 2 weeks at 10 min | n/a | 14.8 s |
| `Fleet.process` (4 workers, SQLite store) | 2,000 monitors x 36 new points | n/a | 4.8 s |

\* Measured while other jobs shared the machine, so treat it as approximate. On a quieter run with fewer related
tag pairs, the previous release took 133 s for 1,000 tags.

`discover()` got faster in two places. Lead-lag cross-correlation now pads only as far as the longest lag, computes
each pair once, and finds peaks with numpy instead of a Python loop. Above 150 tags, a coarse pass on block-averaged
data screens out pairs that can't reach the correlation cut-off, and only the rest are computed at full resolution.
On the 300-tag test plant the screen kept every edge the full computation found. Tag clustering uses numpy's
correlation when the data has no gaps.

`Fleet` with one worker took 49 s to fit and 19 s to process the same 2,000 monitors, so four workers give about
3.5 to 4 times the throughput.
