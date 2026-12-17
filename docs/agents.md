# Using anomaly from agents

The MCP server gives an agent these tools:

* **Detection:** profile data, detect anomalies, and forecast time to setpoint.
* **Analysis:** discover the process, infer running condition, QC a tag mapping, run virtual well tests, assess a
  control loop, compute alarm KPIs, analyse alarm floods, project remaining life, and account for deferment.
* **Persistent monitors:** create, process, info, drift, label, maintenance, list and delete.

A typical loop for an autonomous monitoring agent:

1. **Onboard an asset.** Call `discover_process` on a week of data with some movement in it, and
   `qc_tag_mapping` on its AF mapping. Report the problems found, and create monitors from `suggested_monitors`.
2. **Every cycle.** Call `process_monitor` with the new data. Open alerts include the top contributing tags.
3. **On an alert.**
   - Pull a wider window and call `detect_anomalies` or `assess_control_loop` on the suspects.
   - Check `forecast_setpoint` for time to alarm.
   - Write a short note for the operator.
4. **Feedback.** Use `label_event` when an operator confirms or rejects an alert, and `add_maintenance_window` for
   planned work. Thresholds can then be re-tuned.

Tool results are structured JSON with explicit uncertainty fields, such as `informed`, `p_within_horizon` and
`confidence`. An agent should pass these on rather than present estimates as facts.
