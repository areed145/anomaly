"""MCP server so AI agents can use the library as tools.

Run over stdio (for Claude Desktop / Claude Code / any MCP client)::

    sigint mcp                      # or: python -m sigint.service.mcp_server
    sigint mcp --transport streamable-http --port 8001

Claude Code: ``claude mcp add sigint -- sigint mcp``

Tools mirror the REST API: list_detectors, profile_data, detect_anomalies,
forecast_setpoint, assess_control_loop, alarm_system_kpis, list_asset_templates,
create_monitor, process_monitor, monitor_info, monitor_drift, label_event,
add_maintenance_window, list_monitors, delete_monitor.
Data uses the same JSON payloads as the REST service (see ``service/core.py``).
State lives in ``SIGINT_STATE_URL`` (default sqlite file), shared with the
REST service if both point at the same store.
"""

from __future__ import annotations

from typing import Any

from . import core

INSTRUCTIONS = """Anomaly detection for industrial time series (PI historian, oil & gas, process plants).
Typical flow: profile_data -> pick detector(s) from list_detectors -> detect_anomalies (one-off)
or create_monitor + process_monitor (stateful, incremental; re-sending overlapping data is safe).
Pipeline config: {"detector": {"name": ..., "params": {...}}, "resample": {"freq": "1min"},
"columns": [...], "operating": "speed > 300", "threshold": ..., "events": {"merge_gap": "10min"}}.
Combine detectors with {"name": "ensemble", "detectors": [...]}. Scores above the threshold are anomalies;
events summarise contiguous anomalies and event_explanations name the tags that contributed most."""


def build_server(service: core.MonitorService | None = None):
    try:
        from mcp.server.mcpserver import MCPServer as Server  # mcp >= 2
    except ImportError:  # pragma: no cover - mcp 1.x
        from mcp.server.fastmcp import FastMCP as Server  # type: ignore

    svc = service or core.MonitorService()
    mcp = Server(name="sigint", instructions=INSTRUCTIONS)

    @mcp.tool()
    def list_detectors() -> list[dict[str, Any]]:
        """List available detectors with their parameters, defaults and when to use them."""
        return core.catalogue()

    @mcp.tool()
    def profile_data(data: dict[str, Any]) -> dict[str, Any]:
        """Profile tags (sampling rate, regularity, gaps, ranges, correlations) and suggest detectors.

        data: {"series": {tag: {"timestamps": [...ISO8601...], "values": [...]}}} or
              {"records": [{"timestamp", "tag", "value"}]} or {"timestamps": [...], "columns": {tag: [...]}}
        """
        return core.profile(core.parse_data(data))

    @mcp.tool()
    def detect_anomalies(data: dict[str, Any], pipeline: dict[str, Any], fit_data: dict[str, Any] | None = None,
                         train_fraction: float | None = None, include_scores: bool = False,
                         max_points: int | None = 500) -> dict[str, Any]:
        """Run a detection pipeline over a batch of data and return anomaly events (and optionally scores).

        pipeline example: {"detector": {"name": "robust_z", "params": {"window": "2h"}}}
        fit_data / train_fraction: known-normal data used to fit detectors that need training (pca, proxy...).
        """
        return core.detect(data, pipeline, fit_data, train_fraction, include_scores, max_points)

    @mcp.tool()
    def create_monitor(series_id: str, pipeline: dict[str, Any], fit_data: dict[str, Any] | None = None,
                       replace: bool = False) -> dict[str, Any]:
        """Create a persistent monitor for a series/asset. Its detector state is saved between calls."""
        return svc.create(series_id, pipeline, fit_data, None, replace)

    @mcp.tool()
    def process_monitor(series_id: str, data: dict[str, Any], include_scores: bool = False) -> dict[str, Any]:
        """Feed new data to a monitor. Only points newer than previously processed ones are scored."""
        return svc.process(series_id, data, include_scores)

    @mcp.tool()
    def monitor_info(series_id: str) -> dict[str, Any]:
        """Show a monitor's detector, fitted status, high-water mark and online state."""
        return svc.info(series_id)

    @mcp.tool()
    def forecast_setpoint(data: dict[str, Any], setpoints: dict[str, float], tag: str | None = None,
                          horizon: str = "24h") -> dict[str, Any]:
        """Forecast when a tag will cross alarm setpoints (keys: high, high_high, low, low_low) from its trend.

        Returns status (ok/watch/developing/in_alarm), level, slope per hour, ETA and probability per setpoint.
        """
        return core.forecast(data, tag, setpoints, horizon)

    @mcp.tool()
    def assess_control_loop(data: dict[str, Any], pv: str, sp: str | float, op: str | None = None,
                            mode: str | None = None) -> dict[str, Any]:
        """Control loop performance: oscillation, stiction, saturation, time in manual, Harris index, diagnosis."""
        return core.assess_loop(data, pv, sp, op, mode)

    @mcp.tool()
    def discover_process(data: dict[str, Any], freq: str | None = None, max_lag: str = "2h") -> dict[str, Any]:
        """Identify the process from data alone: tag kinds, control loops, lead/lag map, process units, key
        variables, FOPDT models, running condition and suggested monitor configs. Use a window with movement."""
        return core.discover_process(data, freq=freq, max_lag=max_lag)

    @mcp.tool()
    def infer_running_condition(data: dict[str, Any]) -> dict[str, Any]:
        """Infer when equipment is running (rule such as 'speed > 310') and its shutdown periods."""
        return core.running_condition(data)

    @mcp.tool()
    def qc_tag_mapping(data: dict[str, Any], mapping: list[dict[str, Any]],
                       required: dict[str, list[str]] | None = None) -> dict[str, Any]:
        """Check an AF-style tag mapping [{element, attribute, tag, template?}] against the data: swapped tags,
        wrong units, wrong element, duplicates, dead tags, time offsets, missing attributes."""
        return core.metadata_qc(data, mapping, required=required)

    @mcp.tool()
    def virtual_well_tests(data: dict[str, Any], facility: str, wells: list[str],
                           status: dict[str, str] | None = None, pressure: dict[str, str] | None = None,
                           drivers: dict[str, dict[str, str]] | None = None,
                           tests: list[dict[str, Any]] | None = None, freq: str = "1h") -> dict[str, Any]:
        """Estimate each well's rate from the facility total, on/off status (or tubing pressure) and drivers
        such as lift-gas injection; ranks wells and flags those far from their last test. Wells with
        'informed' false are set by the prior (test), not the data."""
        return core.virtual_well_tests(data, facility, wells, status=status, pressure=pressure, drivers=drivers,
                                       tests=tests, freq=freq)

    @mcp.tool()
    def remaining_life(data: dict[str, Any], tag: str, limit: float, window: str = "14D", model: str = "linear",
                       direction: str | None = None) -> dict[str, Any]:
        """Project a health index (efficiency, fouling, filter dP at design flow, vibration...) to its limit:
        ETA with an 80% band. model 'exp' for accelerating wear. A projection of the recent trend, not a
        failure model - refresh it each run."""
        return core.remaining_life(data, tag, limit, window=window, model=model, direction=direction)

    @mcp.tool()
    def analyze_alarm_floods(records: list[dict[str, Any]], process: dict[str, Any] | None = None,
                             chatter: str | None = "2min") -> dict[str, Any]:
        """Alarm floods from a journal [{timestamp, tag, priority?, end?}]: flood episodes, root-cause candidates
        (first specific alarms, and process tags that moved or stopped moving beforehand if process data is
        given), recurring flood families and consequential alarm pairs."""
        return core.alarm_floods(records, process=process, chatter=chatter)

    @mcp.tool()
    def deferment_accounting(data: dict[str, Any], rate: str, causes: dict[str, str] | None = None,
                             potential: str | None = None, window: str = "7D") -> dict[str, Any]:
        """Deferred production for a rate tag: events with lost volume, attributed to causes (name -> boolean
        rule over the data, e.g. {"compressor down": "`GLC.speed` < 300"}), Pareto and unexplained share."""
        return core.deferment(data, rate, causes=causes, potential=potential, window=window)

    @mcp.tool()
    def instrument_air(data: dict[str, Any], loads: dict[str, str], capacity: dict[str, float],
                       flow: str | None = None, dew_point: str | None = None, tower: str | None = None,
                       switch_every: str | None = None) -> dict[str, Any]:
        """Instrument/utility air system: duty and starts per hour per load/unload compressor, air made, demand
        floor (leaks), N+1 spare-capacity margin per hour (negative = one trip starves the header) and dryer
        dew point excursions and tower switching stalls."""
        return core.air_system(data, loads, capacity, flow=flow, dew_point=dew_point, tower=tower,
                               switch_every=switch_every)

    @mcp.tool()
    def batch_compare(data: dict[str, Any], batch_tag: str, phase_tag: str | None = None,
                      tags: list[str] | None = None, reference: list[str] | None = None) -> dict[str, Any]:
        """Batch processes: split by batch id/phase tags, align batches on the recipe clock, build a golden
        envelope from reference batches, score each batch (worst tag and phase) and report batch-to-batch drift."""
        return core.batch_compare(data, batch_tag, phase_tag=phase_tag, tags=tags, reference=reference)

    @mcp.tool()
    def entity_health(entities: list[dict[str, Any]], rollups: dict[str, list[str]] | None = None,
                      weights: dict[str, float] | None = None, horizon_days: float = 30.0) -> dict[str, Any]:
        """0-100 health score per entity (equipment, well, facility) with the reasons behind it, from open alerts,
        health indices ({"value","good","bad"}), remaining-life forecasts, data quality and trips/uptime; plus
        roll-ups (parent -> children) that never hide the worst child. Scores are triage aids, not probabilities."""
        return core.entity_health(entities, rollups=rollups, weights=weights, horizon_days=horizon_days)

    @mcp.tool()
    def alarm_system_kpis(records: list[dict[str, Any]], operators: int = 1) -> dict[str, Any]:
        """ISA-18.2 alarm KPIs from alarm journal records [{timestamp, tag, end?, priority?}]."""
        return core.alarm_kpis(records, operators=operators)

    @mcp.tool()
    def list_asset_templates() -> list[dict[str, Any]]:
        """Equipment templates (compressor, esp, well_daily, pipeline, separator, ...) with roles and fault signatures."""
        return core.templates()

    @mcp.tool()
    def monitor_drift(series_id: str) -> dict[str, Any]:
        """Is the monitor's fitted model still valid? Input/score drift and a refit recommendation."""
        return svc.drift(series_id)

    @mcp.tool()
    def label_event(series_id: str, start: str, end: str, label: str, note: str = "") -> dict[str, Any]:
        """Record feedback on an event: label is 'true' (real), 'false' (false alarm) or 'known' (expected)."""
        return svc.label(series_id, start, end, label, note)

    @mcp.tool()
    def shadow_report(series_id: str) -> dict[str, Any]:
        """Compare a monitor's shadow (candidate) model with its live model: events per day, time in alarm,
        shared events and a recommendation (promote / watch / reject). Promoting is left to a person or the API."""
        return svc.shadow_report(series_id)

    @mcp.tool()
    def add_maintenance_window(series_id: str, start: str, end: str, note: str = "") -> dict[str, Any]:
        """Suppress anomaly scoring for a monitor between start and end (planned work, known outages)."""
        return svc.maintenance(series_id, start, end, note)

    @mcp.tool()
    def list_monitors() -> list[str]:
        """List monitor series ids."""
        return svc.list()

    @mcp.tool()
    def delete_monitor(series_id: str) -> str:
        """Delete a monitor and its saved state."""
        svc.delete(series_id)
        return f"deleted {series_id}"

    return mcp


def main(transport: str = "stdio", host: str = "127.0.0.1", port: int = 8001) -> None:
    server = build_server()
    if transport == "stdio":
        server.run("stdio")
    else:
        server.run(transport, host=host, port=port)


if __name__ == "__main__":  # pragma: no cover
    main()
