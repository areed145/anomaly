"""A live ESP pad behind a simulated PI Web API (or a drop folder), with faults injected a few minutes in.

    python examples/32_live_feed.py setup live/              # history, the plan ahead, the AF tree, the fault timeline
    python examples/32_live_feed.py serve live/              # PI Web API at http://127.0.0.1:8440/piwebapi
    sigint tui --state sqlite:///live/state.db               # n: source pi+http://127.0.0.1:8440/piwebapi,
                                                             #    AF \\\\SIGINT-AF\\Demo; then p to schedule

``serve`` runs two simulated historians on one port, holding the same values:

* a PI Web API (:mod:`sigint.connectors.pi_sim`) with an AF asset server (database ``Demo``: North Field > Pad A >
  ESP-01..08, element template ``ESP Well``, attributes referencing PI points) and a PI data server (``SIGINT-DA``):
  source ``pi+http://127.0.0.1:8440/piwebapi``, AF ``\\\\SIGINT-AF\\Demo``
* an ADX / Fabric Eventhouse (:mod:`sigint.connectors.kusto_sim`) with a ``TimeSeries`` and an ``AssetHierarchy``
  table: source ``adxsim://127.0.0.1:8440/Demo``, the hierarchy read from the AF table

Each releases a value once the wall clock passes its timestamp. Onboarding reads the hierarchy and the history from
either, and the scheduler reads new values from it, exactly as from a real server.

``setup --naming`` chooses what AF looks like:

* ``roles`` (default): attributes are named as Sigint's ``esp`` template names its roles (``intake_p`` ...), so
  every well matches the template.
* ``af``: attributes are named as an AF database names them (``Intake Pressure``) on PI tags like
  ``ESP01_PIT102.PV``. No template matches those names, so onboarding falls back to the monitors discovery suggests.

Without a server, ``feed`` streams the same rows into ``live/feed/`` for a folder source (with ``live/af.csv``).

The session is generated in advance from the ``esp_wells`` scenario at 30-second resolution (example 14's physics),
with its fault schedule moved to minutes after ``setup``. ``truth.csv`` says what is injected and when.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import pandas as pd

from sigint.scenarios import esp_wells

# minutes after setup: (start, end); ramps persist after their end, windows stop
TIMELINE = {
    "esp01_hz_increase": (4, 6),         # operational: VSD frequency raised 4 Hz
    "esp04_pump_wear": (6, 75),          # fault, slow: rate falls, intake pressure rises
    "esp08_frozen_gauge": (10, 40),      # data: intake gauge flatlines
    "esp02_gas_interference": (14, 34),  # fault: erratic amps, intake dips, rate drops
    "esp07_motor_cooling": (20, 30),     # fault: motor temperature climbs
    "esp06_tubing_leak": (26, 29),       # fault: discharge and tubing pressure fall
    "esp03_shutin": (36, 50),            # operational: shut in, then restarted
}
# role -> (AF attribute name, instrument code) for --naming af
AF_NAMES = {"frequency": ("VSD Frequency", "SI"), "motor_amps": ("Motor Current", "II"),
            "intake_p": ("Intake Pressure", "PIT"), "discharge_p": ("Discharge Pressure", "PIT"),
            "motor_t": ("Motor Temperature", "TIT"), "intake_t": ("Intake Temperature", "TIT"),
            "vibration": ("Vibration", "VIT"), "tubing_p": ("Tubing Pressure", "PIT"), "rate": ("Liquid Rate", "FIT")}
AF_SERVER, AF_DB, DATA_SERVER = "SIGINT-AF", "Demo", "SIGINT-DA"


def setup(out: Path, history: str, live: str, freq: str, seed: int, naming: str) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "feed").mkdir(exist_ok=True)
    for old in (out / "feed").glob("live-*.csv"):
        old.unlink()
    now = pd.Timestamp.now(tz="UTC").floor(freq)
    h_days = pd.Timedelta(history) / pd.Timedelta("1D")
    total = h_days + pd.Timedelta(live) / pd.Timedelta("1D")
    sched = {k: (h_days + a / 1440, h_days + b / 1440) for k, (a, b) in TIMELINE.items()}
    sc = esp_wells(days_=total, freq=freq, seed=seed, start=str((now - pd.Timedelta(history)).tz_localize(None)),
                   schedule=sched)
    d = sc.data
    d.index.name = "timestamp"
    d = d.set_axis(d.index.tz_localize("UTC"))
    h = sc.hierarchy().assign(template="ESP Well")
    if naming == "af":  # AF attribute names and PI tag names, as a site would have them
        ren = {}
        for i, (role, (_name, code)) in enumerate(AF_NAMES.items()):
            for el in h["element"].unique():
                ren[f"{el}.{role}"] = f"{el.replace('-', '')}_{code}{101 + i}.PV"
        h = h.assign(attribute=h["attribute"].map(lambda r: AF_NAMES[r][0]), tag=h["tag"].map(ren))
        d = d.rename(columns=ren)
    d.index.name = "timestamp"
    d.loc[:now].to_csv(out / "feed" / "history.csv")
    d.loc[now + pd.Timedelta("1ns"):].to_csv(out / "plan.csv.gz")
    h.to_csv(out / "af.csv", index=False)
    (out / "meta.json").write_text(json.dumps({"naming": naming, "parents": {e: "North Field\\Pad A"
                                                                            for e in h["element"].unique()}}))
    truth = sc.truth[["id", "kind", "type", "start", "end", "description"]].copy()
    for c in ("start", "end"):
        truth[c] = pd.to_datetime(truth[c]).dt.tz_localize("UTC")
    truth.to_csv(out / "truth.csv", index=False)
    tz = datetime.now().astimezone().tzinfo
    print(f"wrote {out}: {d.shape[1]} tags on {h['element'].nunique()} wells ({naming} naming), {history} of history "
          f"at {freq}, {live} to stream\n")
    print("injected (local time):")
    for _, e in truth.sort_values("start").iterrows():
        print(f"  {e['start'].tz_convert(tz):%H:%M}  {e['kind']:<12} {e['description']}")
    url = f"sqlite:///{out}/state.db"
    print(f"""
next, PI Web API or ADX (serve runs both):
  python {sys.argv[0]} serve {out}
  sigint tui --state {url}
      n  ->  source  pi+http://127.0.0.1:8440/piwebapi   AF  \\\\{AF_SERVER}\\{AF_DB}   history  {history}
         or  source  adxsim://127.0.0.1:8440/{AF_DB}     AF  (empty: read from the AF table)
      p  ->  every 1min

or a drop folder:
  python {sys.argv[0]} feed {out}
  sigint tui --state {url}      (n -> source {out}/feed, AF {out}/af.csv)""")


def _all_rows(out: Path) -> pd.DataFrame:
    h = pd.read_csv(out / "feed" / "history.csv", index_col=0, parse_dates=True)
    p = pd.read_csv(out / "plan.csv.gz", index_col=0, parse_dates=True)
    d = pd.concat([h, p])
    return d.set_axis(d.index.tz_localize("UTC") if d.index.tz is None else d.index.tz_convert("UTC"))


def simulator(out: Path):
    """The PI Web API simulator for a session written by ``setup``."""
    from sigint.connectors.pi_sim import PISimulator

    meta = json.loads((out / "meta.json").read_text())
    return PISimulator(_all_rows(out), pd.read_csv(out / "af.csv"), af_server=AF_SERVER, database=AF_DB,
                       data_server=DATA_SERVER, parents=meta["parents"])


def adx_simulator(out: Path):
    """The ADX simulator for a session: the same values in a time-series table, the AF elements (by name, so the
    asset ids match the PI route) in an AF table."""
    from sigint.connectors.kusto_sim import KustoSimulator

    return KustoSimulator(_all_rows(out), pd.read_csv(out / "af.csv"), database=AF_DB)


def serve(out: Path, host: str, port: int) -> None:
    import uvicorn

    sim, adx = simulator(out), adx_simulator(out)
    app = sim.app()
    app.mount("/kusto", adx.app(prefix=""))
    print(f"PI Web API simulator on http://{host}:{port}/piwebapi  ·  AF \\\\{AF_SERVER}\\{AF_DB}  ·  data server "
          f"{DATA_SERVER}  ·  {len(sim.points)} points", flush=True)
    print(f"ADX simulator on adxsim://{host}:{port}/{AF_DB}  ·  tables TimeSeries and AssetHierarchy  ·  "
          "Ctrl-C stops both", flush=True)
    _announce(out)
    uvicorn.run(app, host=host, port=port, log_level="warning")


def _announce(out: Path) -> None:
    """Print each injected event as the clock reaches it (in a background thread)."""
    import threading

    truth = pd.read_csv(out / "truth.csv", parse_dates=["start"])

    def run():
        done: set[str] = set()
        while len(done) < len(truth):
            now = pd.Timestamp.now(tz="UTC")
            for _, e in truth.iterrows():
                if e["id"] not in done and pd.Timestamp(e["start"]) <= now:
                    done.add(e["id"])
                    print(f"{now:%H:%M:%S}  >>> {e['kind']}: {e['description']}", flush=True)
            time.sleep(5)

    threading.Thread(target=run, daemon=True).start()


def feed(out: Path, tick: float) -> None:
    plan = pd.read_csv(out / "plan.csv.gz", index_col=0, parse_dates=True)
    if plan.index.tz is None:
        plan.index = plan.index.tz_localize("UTC")
    _announce(out)
    sent = 0
    print(f"streaming {len(plan)} rows to {out}/feed until {plan.index[-1]:%H:%M} UTC  (Ctrl-C stops)")
    while sent < len(plan):
        now = pd.Timestamp.now(tz="UTC")
        upto = int(plan.index.searchsorted(now, side="right"))
        if upto > sent:
            rows = plan.iloc[:upto]
            for hour in plan.index[sent:upto].floor("h").unique():  # rewrite only the hourly files that grew
                path = out / "feed" / f"live-{hour:%Y%m%d%H}.csv"
                tmp = path.with_suffix(".tmp")  # not .csv, so the reader skips it
                rows.loc[(rows.index >= hour) & (rows.index < hour + pd.Timedelta("1h"))].to_csv(tmp)
                os.replace(tmp, path)
            print(f"{now:%H:%M:%S}  +{upto - sent} rows  (last {plan.index[upto - 1]:%H:%M:%S})", flush=True)
            sent = upto
        time.sleep(tick)
    print("plan finished")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("setup", help="write the history, the plan ahead, the AF tree and the fault timeline")
    s.add_argument("dir", type=Path)
    s.add_argument("--history", default="2D", help="history to onboard from (default 2D)")
    s.add_argument("--live", default="3h", help="how long the session runs (default 3h)")
    s.add_argument("--freq", default="30s", help="sample interval (default 30s)")
    s.add_argument("--seed", type=int, default=3)
    s.add_argument("--naming", choices=["roles", "af"], default="roles",
                   help="roles: attributes named as the esp template's roles; af: AF names on PI tags (discovery)")
    v = sub.add_parser("serve", help="serve the session as a PI Web API (AF + data archive)")
    v.add_argument("dir", type=Path)
    v.add_argument("--host", default="127.0.0.1")
    v.add_argument("--port", type=int, default=8440)
    f = sub.add_parser("feed", help="stream the plan into the drop folder on the wall clock")
    f.add_argument("dir", type=Path)
    f.add_argument("--tick", type=float, default=10.0, help="seconds between writes (default 10)")
    a = ap.parse_args()
    if a.cmd == "setup":
        setup(a.dir.resolve(), a.history, a.live, a.freq, a.seed, a.naming)
    elif a.cmd == "serve":
        serve(a.dir.resolve(), a.host, a.port)
    else:
        feed(a.dir.resolve(), a.tick)


if __name__ == "__main__":
    main()
