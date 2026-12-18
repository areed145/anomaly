"""Asset templates: ready-made monitoring recipes for common equipment.

A template names the *roles* an asset type has (``suction_p``, ``discharge_t``
...), derived features, the operating condition, a set of monitors
(pipelines) built from those roles, setpoint forecasts, and fault
*signatures* used for root-cause hints. Bind it to real PI tags with a
``tag_map`` and you get an :class:`AssetMonitor` that is stateful (one
:class:`~sigint.state.Monitor` per sub-monitor), incremental and returns
events, forecasts and diagnosis in one report.

Templates are plain dicts so you can load your own from YAML
(``register_template``) and version them with your AF structure.

Built in: ``compressor`` (generic), ``reciprocating_compressor``, ``screw_compressor`` (oil-flooded),
``oil_free_screw``, ``centrifugal_compressor`` (with surge margin), ``air_compressor`` (instrument air package),
``esp`` (electric submersible pump), ``well_daily``, ``pipeline``, ``separator``, ``heat_exchanger``,
``centrifugal_pump``.
"""

from __future__ import annotations

import copy
from typing import Any

import pandas as pd

from .diagnose import diagnose
from .pipeline import Pipeline
from .state import MemoryStore, Monitor, StateStore

_EV = {"merge_gap": "15min", "min_duration": "2min"}

TEMPLATES: dict[str, dict[str, Any]] = {
    "compressor": {
        "description": "Gas compressor (reciprocating or centrifugal) with driver.",
        "roles": {
            "speed": "driver speed, rpm", "suction_p": "suction pressure, psig", "discharge_p": "discharge pressure, psig",
            "suction_t": "suction temperature", "discharge_t": "discharge temperature", "flow": "gas rate",
            "vibration": "frame/bearing vibration", "discharge_p_b": "redundant discharge pressure transmitter",
            "lube_oil_p": "lube oil pressure",
        },
        "required": ["speed", "suction_p", "discharge_p", "discharge_t"],
        "derived": {"ratio": "(discharge_p + 14.7) / (suction_p + 14.7)"},
        "params": {"min_speed": 100},
        "operating": "speed > {min_speed}",
        "monitors": {
            "discharge_temp_model": {"needs": ["suction_t"], "detector": {"name": "proxy", "params": {
                "target": "discharge_t", "features": ["suction_t", "ratio", "speed"], "model": "ridge"}}},
            "process_pca": {"columns": "available", "detector": {"name": "pca", "params": {"statistic": "spe"}}},
            "vibration": {"needs": ["vibration"], "columns": ["vibration"], "detector": {"name": "ensemble", "detectors": [
                {"name": "robust_z", "params": {"window": "2h"}}, {"name": "cusum"}]}},
            "flow_model": {"needs": ["flow"], "detector": {"name": "proxy", "params": {
                "target": "flow", "features": ["speed", "suction_p", "ratio"], "model": "ridge"}}},
            "pressure_redundancy": {"needs": ["discharge_p_b"], "operating": None, "detector": {
                "name": "sensor_fusion", "params": {"columns": ["discharge_p", "discharge_p_b"]}}},
            "lube_oil": {"needs": ["lube_oil_p"], "columns": ["lube_oil_p"], "detector": {"name": "robust_z",
                                                                                         "params": {"window": "4h"}}},
            "stuck_sensors": {"columns": "available", "operating": None,
                              "detector": {"name": "flatline", "params": {"min_duration": "2h"}}},
        },
        "forecasts": ["discharge_t", "vibration", "lube_oil_p"],
        "signatures": [
            {"name": "Valve or ring leakage / recirculation (discharge temp high for the pressure ratio)",
             "monitors": ["discharge_temp_model"], "up": ["discharge_t"], "steady": ["ratio"],
             "checks": ["Compare cylinder/valve cap temperatures", "Run valve analysis / ultrasonic check",
                        "Check recycle valve position"]},
            {"name": "Aftercooler / interstage cooler fouling or fan failure",
             "up": ["discharge_t", "suction_t"], "checks": ["Cooler approach temperature", "Fan status, louvers"]},
            {"name": "Suction restriction (strainer/filter plugging)", "down": ["suction_p", "flow"],
             "steady": ["speed"], "checks": ["Suction strainer dP", "Upstream valve positions"]},
            {"name": "Mechanical degradation (bearing, misalignment, looseness)", "monitors": ["vibration"],
             "up": ["vibration"], "steady": ["speed"], "checks": ["Vibration spectrum", "Oil analysis", "Bearing temps"]},
            {"name": "Instrument fault: discharge pressure transmitters disagree", "monitors": ["pressure_redundancy"],
             "checks": ["Field-verify both transmitters", "Check impulse lines for plugging/freezing"]},
            {"name": "Frozen / stale instrument or interface", "monitors": ["stuck_sensors"],
             "checks": ["PI interface status", "Transmitter loop power", "Scan class / exception settings"]},
        ],
    },
    "reciprocating_compressor": {
        "description": "Reciprocating gas compressor stage (or one cylinder) with valve cap temperatures and rod load.",
        "roles": {
            "speed": "rpm", "suction_p": "stage suction pressure, psig", "discharge_p": "stage discharge pressure, psig",
            "suction_t": "stage suction temperature", "discharge_t": "stage discharge temperature",
            "valve_cap_t_suction": "suction valve cap temperature (one or the average)",
            "valve_cap_t_discharge": "discharge valve cap temperature (one or the average)",
            "rod_load": "combined rod load, % of rating", "frame_vib": "frame velocity",
            "crosshead_vib": "crosshead acceleration", "packing_vent": "packing vent flow or temperature",
            "lube_oil_p": "frame lube oil pressure",
        },
        "required": ["speed", "suction_p", "discharge_p", "discharge_t"],
        "derived": {"ratio": "(discharge_p + 14.7) / (suction_p + 14.7)",
                    "valve_spread": "valve_cap_t_discharge - discharge_t"},
        "params": {"min_speed": 100, "rod_load_watch": 90},
        "operating": "speed > {min_speed}",
        "monitors": {
            "discharge_temp_model": {"needs": ["suction_t"], "detector": {"name": "proxy", "params": {
                "target": "discharge_t", "features": ["suction_t", "ratio", "speed"], "model": "ridge"}}},
            "valve_caps": {"needs": ["valve_cap_t_discharge"], "columns": ["valve_spread", "valve_cap_t_suction"],
                           "detector": {"name": "robust_z", "params": {"window": "12h"}}},
            "rod_load": {"needs": ["rod_load"], "columns": ["rod_load"], "detector": {"name": "range", "params": {
                "high": "{rod_load_watch}"}}},
            "crosshead": {"needs": ["crosshead_vib"], "columns": ["crosshead_vib", "frame_vib"], "detector": {
                "name": "ensemble", "detectors": [{"name": "robust_z", "params": {"window": "2h"}}, {"name": "cusum", "params": {"k": 1.0, "h": 12}}]}},
            "packing": {"needs": ["packing_vent"], "columns": ["packing_vent"], "detector": {"name": "cusum", "params": {"k": 1.0, "h": 12}}},
            "stuck_sensors": {"columns": "available", "operating": None,
                              "detector": {"name": "flatline", "params": {"min_duration": "2h"}}},
        },
        "forecasts": ["rod_load", "discharge_t", "packing_vent"],
        "signatures": [
            {"name": "Discharge valve leaking (hot discharge valve cap, discharge temperature high for the ratio)",
             "monitors": ["valve_caps", "discharge_temp_model"], "up": ["valve_cap_t_discharge", "discharge_t"],
             "steady": ["ratio"], "checks": ["Valve cap temperature by valve", "P-V card / valve analysis"]},
            {"name": "Suction valve leaking (hot suction valve cap, stage capacity down)", "up": ["valve_cap_t_suction"],
             "checks": ["Suction valve cap temperatures", "Stage capacity vs. curve"]},
            {"name": "Piston ring wear (both caps warm, interstage pressure shifts)", "up": ["discharge_t"],
             "down": ["suction_p"], "checks": ["Ring leak test", "Interstage pressure vs. design"]},
            {"name": "Rod load approaching rating (pressures or ratio drifting)", "monitors": ["rod_load"],
             "up": ["rod_load"], "checks": ["Suction and discharge pressures vs. limits", "Unloader / pocket settings"]},
            {"name": "Packing leak", "monitors": ["packing"], "up": ["packing_vent"],
             "checks": ["Packing vent flow", "Packing case temperature", "Rod runout"]},
            {"name": "Crosshead or running-gear looseness", "monitors": ["crosshead"], "up": ["crosshead_vib"],
             "checks": ["Crosshead clearance", "Pin and bushing", "Bolt torque"]},
        ],
    },
    "screw_compressor": {
        "description": "Oil-flooded rotary screw compressor (gas or air) with oil system and separator.",
        "roles": {
            "load": "loaded (0/1) or slide valve position, %", "motor_amps": "motor current",
            "suction_p": "suction pressure", "discharge_p": "discharge pressure", "discharge_t": "air-end discharge temp",
            "oil_t": "injected oil temperature", "oil_p": "oil pressure", "oil_filter_dp": "oil filter dP",
            "separator_dp": "oil separator element dP", "inlet_filter_dp": "inlet filter dP",
            "vibration": "air-end vibration", "ambient_t": "ambient or cooling medium temperature",
        },
        "required": ["motor_amps", "discharge_p", "discharge_t"],
        "derived": {"oil_rise": "discharge_t - oil_t"},
        "params": {"min_amps": 5},
        "operating": "motor_amps > {min_amps}",
        "monitors": {
            "amps_model": {"needs": ["load"], "detector": {"name": "proxy", "params": {
                "target": "motor_amps", "features": ["load", "discharge_p", "suction_p"], "model": "ridge"}}},
            "oil_temp_model": {"needs": ["oil_t", "ambient_t"], "detector": {"name": "proxy", "params": {
                "target": "oil_t", "features": ["ambient_t", "load"], "model": "ridge"}}},
            "oil_rise": {"needs": ["oil_t"], "columns": ["oil_rise"], "detector": {"name": "cusum", "params": {
                "k": 1.0, "h": 12}}},
            "separator": {"needs": ["separator_dp"], "columns": ["separator_dp"], "detector": {"name": "cusum", "params": {"k": 1.0, "h": 12}}},
            "filters": {"columns": ["oil_filter_dp", "inlet_filter_dp"], "detector": {"name": "cusum", "params": {"k": 1.0, "h": 12}}},
            "vibration": {"needs": ["vibration"], "columns": ["vibration"], "detector": {"name": "ensemble",
                          "detectors": [{"name": "robust_z", "params": {"window": "2h"}}, {"name": "cusum", "params": {"k": 1.0, "h": 12}}]}},
            "stuck_sensors": {"columns": "available", "operating": None,
                              "detector": {"name": "flatline", "params": {"min_duration": "2h"}}},
        },
        "forecasts": ["discharge_t", "separator_dp", "oil_filter_dp", "inlet_filter_dp"],
        "signatures": [
            {"name": "Oil separator element plugging (separator dP and amps up)", "monitors": ["separator"],
             "up": ["separator_dp", "motor_amps"], "checks": ["Element change date", "Oil carryover", "Oil condition"]},
            {"name": "Oil cooler fouling or thermal valve fault (oil and discharge temperatures up)",
             "monitors": ["oil_temp_model"], "up": ["oil_t", "discharge_t"], "checks": ["Cooler approach", "Thermal mixing valve", "Fan / water flow"]},
            {"name": "Low oil flow (discharge temperature up, oil temperature steady)", "monitors": ["oil_rise"],
             "up": ["discharge_t", "oil_rise"],
             "steady": ["oil_t"], "checks": ["Oil level", "Oil filter dP", "Oil stop valve"]},
            {"name": "Inlet restriction or inlet valve not opening (amps down at full load)", "down": ["motor_amps"],
             "steady": ["load"], "checks": ["Inlet filter dP", "Inlet valve actuator", "Control air to the inlet valve"]},
            {"name": "Air-end bearing or rotor wear", "monitors": ["vibration"], "up": ["vibration"],
             "checks": ["Vibration spectrum", "Oil analysis for wear metals"]},
        ],
    },
    "oil_free_screw": {
        "description": "Two-stage oil-free screw compressor with intercooler and aftercooler.",
        "roles": {
            "motor_amps": "motor current", "load": "loaded (0/1)", "inlet_p": "first stage inlet (vacuum when unloaded)",
            "interstage_p": "interstage pressure", "discharge_p": "discharge pressure",
            "lp_discharge_t": "LP element outlet temperature", "intercooler_out_t": "HP element inlet temperature",
            "hp_discharge_t": "HP element outlet temperature", "aftercooler_out_t": "aftercooler outlet temperature",
            "cooling_water_t": "cooling water inlet temperature", "vibration": "gearbox/element vibration",
        },
        "required": ["motor_amps", "interstage_p", "discharge_p", "hp_discharge_t"],
        "derived": {"ic_approach": "intercooler_out_t - cooling_water_t", "stage_split": "interstage_p / discharge_p"},
        "params": {"min_amps": 5},
        "operating": "motor_amps > {min_amps}",
        "monitors": {
            "element_temps": {"columns": ["lp_discharge_t", "hp_discharge_t"], "detector": {"name": "cusum", "params": {"k": 1.0, "h": 12}}},
            "intercooler": {"needs": ["intercooler_out_t", "cooling_water_t"], "columns": ["ic_approach"],
                            "detector": {"name": "cusum", "params": {"k": 1.0, "h": 12}}},
            "stage_split": {"columns": ["stage_split"], "detector": {"name": "robust_z", "params": {"window": "1D"}}},
            "stuck_sensors": {"columns": "available", "operating": None,
                              "detector": {"name": "flatline", "params": {"min_duration": "2h"}}},
        },
        "forecasts": ["hp_discharge_t", "lp_discharge_t"],
        "signatures": [
            {"name": "LP element wear or coating loss (interstage pressure falls, LP outlet hotter)",
             "down": ["interstage_p", "stage_split"], "up": ["lp_discharge_t"],
             "checks": ["Element clearances", "Rotor coating", "Compare with the factory test sheet"]},
            {"name": "HP element wear (interstage pressure rises, HP outlet hotter)", "up": ["interstage_p",
             "hp_discharge_t"], "checks": ["HP element clearances", "Element temperature trend since overhaul"]},
            {"name": "Intercooler fouling (approach rising)", "monitors": ["intercooler"], "up": ["ic_approach"],
             "checks": ["Cooling water flow and temperature", "Cooler tube cleaning", "Condensate drain"]},
        ],
    },
    "centrifugal_compressor": {
        "description": "Centrifugal compressor with anti-surge recycle, dry gas seals and magnetic or oil bearings.",
        "roles": {
            "speed": "rpm", "flow": "inlet flow (actual volume or mass)", "suction_p": "suction pressure, psig",
            "discharge_p": "discharge pressure, psig", "suction_t": "suction temperature",
            "discharge_t": "discharge temperature", "recycle": "anti-surge valve position, %",
            "vib_radial": "radial shaft vibration", "axial_position": "thrust / axial position",
            "thrust_bearing_t": "active thrust bearing temperature", "seal_gas_dp": "primary seal gas dP",
            "seal_vent": "primary seal vent flow",
        },
        "required": ["speed", "flow", "suction_p", "discharge_p"],
        "derived": {"ratio": "(discharge_p + 14.7) / (suction_p + 14.7)",
                    "surge_margin": "flow / ({surge_flow_at_ratio1} + {surge_slope} * ((discharge_p + 14.7) / "
                                    "(suction_p + 14.7) - 1)) - 1"},
        "params": {"min_speed": 1000, "surge_flow_at_ratio1": 0.0, "surge_slope": 1.0},
        "operating": "speed > {min_speed}",
        "monitors": {
            "performance": {"needs": ["discharge_t", "suction_t"], "detector": {"name": "proxy", "params": {
                "target": "discharge_t", "features": ["suction_t", "ratio"], "model": "ridge"}}},
            "surge_margin": {"columns": ["surge_margin"], "detector": {"name": "range", "params": {"low": 0.1}}},
            "recycle": {"needs": ["recycle"], "columns": ["recycle"], "detector": {"name": "cusum", "params": {"k": 1.0, "h": 12}}},
            "rotor": {"needs": ["vib_radial"], "columns": ["vib_radial", "axial_position", "thrust_bearing_t"],
                      "detector": {"name": "pca", "params": {"statistic": "spe"}}},
            "seals": {"needs": ["seal_vent"], "columns": ["seal_vent", "seal_gas_dp"], "detector": {"name": "cusum", "params": {"k": 1.0, "h": 12}}},
            "stuck_sensors": {"columns": "available", "operating": None,
                              "detector": {"name": "flatline", "params": {"min_duration": "2h"}}},
        },
        "forecasts": ["surge_margin", "vib_radial", "thrust_bearing_t", "seal_vent"],
        "signatures": [
            {"name": "Operating toward surge (margin shrinking, recycle opening)", "monitors": ["surge_margin"],
             "down": ["surge_margin", "flow"], "up": ["recycle"],
             "checks": ["Suction pressure and upstream supply", "Anti-surge controller tuning", "Load sharing"]},
            {"name": "Anti-surge valve passing (recycle flow with the valve shut)", "monitors": ["recycle"],
             "up": ["flow", "discharge_t"], "steady": ["ratio"],
             "checks": ["Valve stroke test", "Recycle line temperature"]},
            {"name": "Fouling or wear (more temperature rise for the same ratio)", "monitors": ["performance"],
             "up": ["discharge_t"], "steady": ["ratio", "speed"],
             "checks": ["Polytropic efficiency trend", "Inlet strainer", "Wash schedule"]},
            {"name": "Thrust bearing distress (axial position and bearing temperature move together)",
             "monitors": ["rotor"], "up": ["thrust_bearing_t", "axial_position"],
             "checks": ["Balance piston leakage", "Thrust bearing oil supply"]},
            {"name": "Dry gas seal degradation (primary vent flow rising)", "monitors": ["seals"], "up": ["seal_vent"],
             "checks": ["Seal gas filter dP", "Seal gas supply pressure", "Vent flow trend vs. vendor limit"]},
        ],
    },
    "air_compressor": {
        "description": "Instrument or utility air package: load/unload compressor, receiver, dryer and header.",
        "roles": {
            "load": "loaded (0/1)", "motor_amps": "motor current", "discharge_t": "air-end discharge temperature",
            "receiver_p": "receiver pressure, psig", "header_p": "plant header pressure, psig",
            "dew_point": "pressure dew point", "dryer_dp": "dryer and filter dP", "flow": "header flow",
        },
        "required": ["receiver_p"],
        "derived": {},
        "params": {},
        "operating": None,
        "monitors": {
            "header": {"needs": ["header_p"], "columns": ["header_p"], "detector": {"name": "range", "params": {
                "low": 90}}},
            "dew_point": {"needs": ["dew_point"], "columns": ["dew_point"], "detector": {"name": "range", "params": {
                "high": -40}}},
            "discharge_temp": {"needs": ["discharge_t"], "columns": ["discharge_t"], "detector": {"name": "cusum", "params": {"k": 1.0, "h": 12}}},
            "stuck_sensors": {"columns": "available", "detector": {"name": "flatline", "params": {
                "min_duration": "30min"}}},
        },
        "forecasts": ["header_p", "dew_point", "dryer_dp"],
        "signatures": [
            {"name": "Air demand above supply (leaks, new user, lost capacity)", "monitors": ["header"],
             "down": ["header_p", "receiver_p"], "checks": ["Duty and starts per hour (sigint_domains.air.load_cycles)",
                                                         "Leak survey", "Loaded amps vs. baseline"]},
            {"name": "Dryer not regenerating (dew point rising)", "monitors": ["dew_point"], "up": ["dew_point"],
             "checks": ["Tower switching", "Purge valve", "Pre-filter drain"]},
            {"name": "Dryer or filter restriction (header low, receiver normal)", "down": ["header_p"],
             "steady": ["receiver_p"], "up": ["dryer_dp"], "checks": ["Filter element dP", "Desiccant dusting"]},
        ],
    },
    "esp": {
        "description": "Electric submersible pump well.",
        "roles": {"frequency": "VSD frequency, Hz", "motor_amps": "motor current", "intake_p": "pump intake pressure",
                  "discharge_p": "pump discharge pressure", "motor_t": "motor/winding temperature",
                  "intake_t": "intake temperature", "vibration": "downhole vibration", "rate": "liquid rate",
                  "tubing_p": "wellhead tubing pressure"},
        "required": ["frequency", "motor_amps", "intake_p"],
        "derived": {},
        "params": {"min_frequency": 20},
        "operating": "frequency > {min_frequency}",
        "monitors": {
            "amps_model": {"detector": {"name": "proxy", "params": {"target": "motor_amps", "model": "ridge",
                                                                       "features": ["frequency", "intake_p"]}}},
            "process_pca": {"columns": "available", "detrend": "7D", "detector": {"name": "pca", "params": {"statistic": "spe"}}},
            "motor_temp": {"needs": ["motor_t"], "columns": ["motor_t"], "detector": {
                "name": "kalman", "params": {"trend": True}}},
            "amps_changepoint": {"columns": ["motor_amps"], "operating": None,
                                 "detector": {"name": "bocpd", "params": {"hazard": 2000}}},
            "stuck_sensors": {"columns": "available", "operating": None,
                              "detector": {"name": "flatline", "params": {"min_duration": "6h"}}},
        },
        "forecasts": ["motor_t", "intake_p", "motor_amps"],
        "signatures": [
            {"name": "Gas interference / gas lock (erratic, low amps with falling intake pressure)",
             "down": ["motor_amps", "intake_p"], "checks": ["Amp chart for cycling", "Casing gas venting", "GOR trend"]},
            {"name": "Pumped off / low inflow", "down": ["intake_p", "rate"], "up": ["motor_t"],
             "checks": ["Fluid level", "Reduce frequency", "Inflow performance"]},
            {"name": "Wear or scale (more amps for same lift)", "monitors": ["amps_model"], "up": ["motor_amps"],
             "steady": ["frequency"], "checks": ["Pump curve vs. test", "Scale inhibitor program"]},
            {"name": "Tubing leak / hole (rate falls, discharge pressure falls)", "down": ["discharge_p", "rate"],
             "checks": ["Well test", "Tubing pressure build-up test"]},
            {"name": "Motor cooling problem", "up": ["motor_t"], "steady": ["motor_amps"],
             "checks": ["Flow past motor (rate)", "Shroud / emulsion"]},
        ],
    },
    "well_daily": {
        "description": "Producing well with daily allocated or metered rates.",
        "roles": {"oil": "oil rate", "gas": "gas rate", "water": "water rate", "tubing_p": "tubing pressure",
                  "casing_p": "casing pressure", "choke": "choke size/position", "hours_on": "hours on production"},
        "required": ["oil"],
        "derived": {},
        "params": {"min_rate": 1},
        "operating": "oil > {min_rate}",
        "monitors": {
            "oil_rate": {"columns": ["oil"], "detector": {"name": "robust_z", "params": {"window": "30D",
                                                                                          "direction": "down"}}},
            "oil_changepoint": {"columns": ["oil"], "detector": {"name": "changepoint", "params": {"min_size": 7}}},
            "water_cut": {"needs": ["water"], "columns": ["water"], "detector": {
                "name": "cusum", "params": {"k": 0.5, "h": 6}}},
            "gor": {"needs": ["gas"], "columns": ["gas"], "detector": {"name": "robust_z",
                                                                       "params": {"window": "30D"}}},
            "pressures": {"columns": "available", "detector": {"name": "pca", "params": {"statistic": "spe"}}},
        },
        "forecasts": [],
        "signatures": [
            {"name": "Liquid loading (rate and tubing pressure falling, casing rising)", "down": ["gas", "tubing_p"],
             "up": ["casing_p"], "checks": ["Critical velocity check", "Plunger/soap/compression options"]},
            {"name": "Water breakthrough / coning", "monitors": ["water_cut"], "up": ["water"],
             "checks": ["Water chemistry", "Offset injector activity"]},
            {"name": "Downhole lift failure / restriction", "down": ["oil", "gas", "tubing_p"],
             "checks": ["Lift system diagnostics", "Paraffin/scale/hydrate check"]},
            {"name": "Allocation or test error (rates move, pressures steady)", "down": ["oil"],
             "steady": ["tubing_p", "casing_p"], "checks": ["Re-test the well", "Check meter / allocation factors"]},
        ],
    },
    "pipeline": {
        "description": "Pipeline segment with inlet/outlet measurements.",
        "roles": {"inlet_p": "inlet pressure", "outlet_p": "outlet pressure", "flow_in": "inlet flow",
                  "flow_out": "outlet flow", "temp": "fluid temperature"},
        "required": ["inlet_p", "outlet_p"],
        "derived": {"dp": "inlet_p - outlet_p"},
        "params": {},
        "operating": None,
        "monitors": {
            "mass_balance": {"needs": ["flow_in", "flow_out"], "detector": {"name": "proxy", "params": {
                "target": "flow_out", "features": ["flow_in"], "model": "ridge", "lags": 2}}},
            "hydraulics": {"needs": ["flow_in"], "detector": {"name": "proxy", "params": {
                "target": "dp", "features": ["flow_in"], "model": "gbm"}}},
            "pressure_correlation": {"columns": ["inlet_p", "outlet_p"], "detector": {
                "name": "correlation_break", "params": {"window": "2h"}}},
            "pressure_changepoint": {"columns": ["outlet_p"], "detector": {"name": "bocpd", "params": {"hazard": 1000}}},
        },
        "forecasts": ["dp"],
        "signatures": [
            {"name": "Possible leak / theft (outflow below inflow, outlet pressure drop)", "monitors": ["mass_balance"],
             "down": ["flow_out", "outlet_p"], "checks": ["Line balance over longer window", "Aerial/ground patrol",
                                                          "Meter proving"]},
            {"name": "Restriction (hydrate, wax, debris, partially closed valve)", "monitors": ["hydraulics"],
             "up": ["dp"], "checks": ["Pig schedule", "Hydrate inhibitor rates", "Valve positions"]},
            {"name": "Meter drift (balance off, pressures normal)", "monitors": ["mass_balance"],
             "steady": ["inlet_p", "outlet_p"], "checks": ["Meter calibration", "Compare with check meter"]},
        ],
    },
    "separator": {
        "description": "Two/three-phase separator with level and pressure control.",
        "roles": {"pressure": "vessel pressure", "level": "liquid level", "interface": "oil/water interface",
                  "temp": "temperature", "gas_out": "gas outlet flow", "liquid_out": "liquid outlet flow",
                  "lcv_op": "level control valve output", "pcv_op": "pressure control valve output"},
        "required": ["pressure", "level"],
        "derived": {},
        "params": {},
        "operating": None,
        "monitors": {
            "process_pca": {"columns": "available", "detector": {"name": "pca", "params": {"statistic": "spe"}}},
            "level_valve_model": {"needs": ["lcv_op", "liquid_out"], "detector": {"name": "proxy", "params": {
                "target": "liquid_out", "features": ["lcv_op", "pressure"], "model": "gbm"}}},
            "stuck_sensors": {"columns": "available", "detector": {"name": "flatline", "params": {"min_duration": "1h"}}},
        },
        "forecasts": ["level", "pressure"],
        "signatures": [
            {"name": "Level transmitter fault (level flat or jumping while flows move)", "monitors": ["stuck_sensors"],
             "checks": ["Compare with gauge glass / redundant LT", "Displacer/float condition"]},
            {"name": "Dump valve or outlet restriction (more valve, less flow)", "monitors": ["level_valve_model"],
             "up": ["lcv_op", "level"], "down": ["liquid_out"], "checks": ["Valve trim/stroke test", "Downstream pressure"]},
            {"name": "Slugging / inlet surge", "up": ["level", "pressure"], "checks": ["Inlet flow pattern", "Slug catcher"]},
        ],
    },
    "heat_exchanger": {
        "description": "Shell & tube or air-cooled exchanger.",
        "roles": {"hot_in": "hot side inlet T", "hot_out": "hot side outlet T", "cold_in": "cold side inlet T",
                  "cold_out": "cold side outlet T", "flow": "process flow", "dp": "pressure drop"},
        "required": ["hot_in", "hot_out", "cold_in"],
        "derived": {"approach": "hot_out - cold_in", "effectiveness": "(hot_in - hot_out) / (hot_in - cold_in)"},
        "params": {},
        "operating": "hot_in - cold_in > 2",
        "monitors": {
            "outlet_model": {"detector": {"name": "proxy", "params": {
                "target": "hot_out", "features": ["hot_in", "cold_in"], "model": "ridge"}}},
            "effectiveness_trend": {"columns": ["effectiveness"], "detector": {"name": "cusum"}},
            "dp_trend": {"needs": ["dp"], "columns": ["dp"], "detector": {"name": "kalman", "params": {"trend": True}}},
        },
        "forecasts": ["approach", "dp"],
        "signatures": [
            {"name": "Fouling (effectiveness falling, approach rising)", "down": ["effectiveness"], "up": ["approach"],
             "checks": ["Cleaning history", "Fouling factor calculation", "Water treatment"]},
            {"name": "Tube plugging / restriction", "up": ["dp"], "checks": ["dP trend vs flow", "Strainers"]},
        ],
    },
    "centrifugal_pump": {
        "description": "Centrifugal pump with motor.",
        "roles": {"suction_p": "suction pressure", "discharge_p": "discharge pressure", "flow": "flow rate",
                  "amps": "motor current", "speed": "speed (if VSD)", "vibration": "vibration",
                  "bearing_t": "bearing temperature", "seal_p": "seal pot pressure"},
        "required": ["suction_p", "discharge_p", "flow"],
        "derived": {"head": "discharge_p - suction_p"},
        "params": {"min_flow": 0.0},
        "operating": "flow > {min_flow}",
        "monitors": {
            "pump_curve": {"detector": {"name": "proxy", "params": {"target": "head", "features": ["flow"],
                                                                   "model": "gbm"}}},
            "power_model": {"needs": ["amps"], "detector": {"name": "proxy", "params": {
                "target": "amps", "features": ["flow", "head"], "model": "ridge"}}},
            "vibration": {"needs": ["vibration"], "columns": ["vibration"], "detector": {
                "name": "robust_z", "params": {"window": "4h"}}},
            "bearing_temp": {"needs": ["bearing_t"], "columns": ["bearing_t"], "detector": {
                "name": "kalman", "params": {"trend": True}}},
        },
        "forecasts": ["bearing_t", "vibration"],
        "signatures": [
            {"name": "Impeller wear / internal recirculation (head below curve)", "monitors": ["pump_curve"],
             "down": ["head"], "checks": ["Performance test vs. OEM curve", "Wear ring clearance"]},
            {"name": "Cavitation (low suction, noisy flow/vibration)", "down": ["suction_p"], "up": ["vibration"],
             "checks": ["NPSH available vs required", "Suction strainer"]},
            {"name": "Bearing degradation", "up": ["bearing_t", "vibration"], "checks": ["Lubrication", "Spectrum"]},
        ],
    },
}


def register_template(name: str, template: dict[str, Any]) -> None:
    TEMPLATES[name] = template


def list_templates() -> list[dict[str, Any]]:
    return [{"name": k, "description": v["description"], "roles": v["roles"], "required": v["required"],
             "monitors": list(v["monitors"]), "signatures": [s["name"] for s in v["signatures"]]}
            for k, v in TEMPLATES.items()]


class AssetMonitor:
    """Template + tag map -> stateful set of monitors for one asset.

    Parameters
    ----------
    asset_id:   e.g. ``"COMP-101"``; state keys are ``"{asset_id}:{monitor}"``.
    template:   template name or dict.
    tag_map:    ``{role: column_or_PI_tag}``. Unmapped optional roles disable
                the monitors that need them.
    setpoints:  ``{role: {"high": .., "high_high": .., "low": .., "low_low": ..}}``
                -> setpoint forecasts for those roles (time to alarm).
    params:     overrides for template params (e.g. ``{"min_speed": 300}``).
    resample:   optional resample spec applied before every monitor.
    events:     event grouping (``merge_gap``, ``min_duration``) - set to the data rate, e.g.
                ``{"merge_gap": "2h", "min_duration": "45min"}`` for 15-minute SCADA.
    """

    def __init__(self, asset_id: str, template: str | dict, tag_map: dict[str, str],
                 setpoints: dict[str, dict[str, float]] | None = None, params: dict | None = None,
                 store: StateStore | None = None, resample: dict | None = None, horizon: str = "24h",
                 events: dict | None = None):
        self.asset_id = asset_id
        self.template = copy.deepcopy(TEMPLATES[template] if isinstance(template, str) else template)
        self.tag_map = tag_map
        self.setpoints = setpoints or {}
        self.params = {**self.template.get("params", {}), **(params or {})}
        self.store = store or MemoryStore()
        self.resample = resample
        self.horizon = horizon
        self.events = {**_EV, **(events or {})}
        missing = [r for r in self.template["required"] if r not in tag_map]
        if missing:
            raise ValueError(f"tag_map is missing required roles: {missing}")
        self.roles = [r for r in self.template["roles"] if r in tag_map]
        self.derived = {k: v.format(**self.params) for k, v in self.template.get("derived", {}).items()}
        self.available = self.roles + [d for d, expr in self.derived.items() if _mentions(expr, self.roles)]

    # ------------------------------------------------------------------ frame
    def frame(self, raw: pd.DataFrame) -> pd.DataFrame:
        """Rename tags to roles and add derived features."""
        cols = {r: (self.tag_map[r] if self.tag_map[r] in raw.columns else r) for r in self.roles
                if self.tag_map[r] in raw.columns or r in raw.columns}
        df = pd.DataFrame({r: raw[c] for r, c in cols.items()}, index=raw.index)
        if self.resample:
            from .preprocessing import resample

            df = resample(df, **self.resample)
        for name, expr in self.derived.items():
            if name in self.available:
                try:
                    df[name] = df.eval(expr)
                except Exception:
                    pass
        return df

    def _operating(self, spec: dict) -> str | None:
        op = spec.get("operating", self.template.get("operating"))
        return op.format(**self.params) if op else None

    def pipelines(self) -> dict[str, dict]:
        out = {}
        for name, spec in self.template["monitors"].items():
            if any(n not in self.available for n in spec.get("needs", [])):
                continue
            det = _fill(copy.deepcopy(spec["detector"]), self.params)
            cols = spec.get("columns")
            if cols == "available" or cols is None:
                cols = None if cols is None else list(self.available)
            else:
                cols = [c for c in cols if c in self.available]
                if not cols:
                    continue
            if det["name"] in ("proxy",):
                p = det["params"]
                if p["target"] not in self.available:
                    continue
                p["features"] = [f for f in p["features"] if f in self.available]
                if not p["features"]:
                    continue
                cols = [p["target"], *p["features"]]
            out[name] = {"detector": det, "columns": cols, "operating": self._operating(spec), "events": self.events,
                         **({"detrend": spec["detrend"]} if spec.get("detrend") else {})}
        for role in self.template.get("forecasts", []):
            if role in self.setpoints and role in self.available:
                out[f"forecast:{role}"] = {"detector": {"name": "setpoint_forecast", "params": {
                    **self.setpoints[role], "horizon": self.horizon}}, "columns": [role],
                    "operating": self._operating({})}
        for role, sp in self.setpoints.items():  # hard alarm limits, current excursion
            if role in self.available:
                out[f"limits:{role}"] = {"detector": {"name": "range", "params": {
                    "low": sp.get("low"), "high": sp.get("high")}}, "columns": [role], "events": self.events}
        return out

    def _monitor(self, name: str, cfg: dict, reset: bool = False) -> Monitor:
        return Monitor(f"{self.asset_id}:{name}", Pipeline.from_config(cfg), store=self.store, reset=reset)

    # ------------------------------------------------------------------ api
    def fit(self, raw: pd.DataFrame) -> AssetMonitor:
        """Fit every monitor on known-good history (resets their state)."""
        df = self.frame(raw)
        for name, cfg in self.pipelines().items():
            m = self._monitor(name, cfg, reset=True)
            try:
                m.fit(df)
            except Exception as e:  # keep the asset running if one monitor cannot fit
                m.state["fit_error"] = str(e)
                m.save()
        return self

    def process(self, raw: pd.DataFrame, diagnose_events: bool = True) -> dict[str, Any]:
        """Incrementally process new data; returns events, forecasts and root-cause hints."""
        df = self.frame(raw)
        report: dict[str, Any] = {"asset_id": self.asset_id, "monitors": {}, "forecasts": {}, "findings": []}
        sigs = self.template.get("signatures", [])
        for name, cfg in self.pipelines().items():
            m = self._monitor(name, cfg)
            if m.state.get("fit_error"):
                report["monitors"][name] = {"error": m.state["fit_error"]}
                continue
            res = m.process(df)
            ev = res.details.get("events", res.events())
            report["monitors"][name] = {"n_points": int(len(res.scores)), "n_flagged": int(res.any_flag.sum()),
                                        "n_events": int(len(ev))}
            if name.startswith("forecast:"):
                fc = m.pipeline.detector.forecast()
                report["forecasts"][name.split(":", 1)[1]] = fc
                m.save()
                continue
            if diagnose_events and len(ev):
                # evidence uses context = saved tail + new data
                ctx = pd.concat([m.state["tail"], df]) if m.state.get("tail") is not None else df
                ctx = ctx[~ctx.index.duplicated(keep="last")].sort_index()
                report["findings"] += diagnose(ctx.select_dtypes("number"), ev, res.details.get("explain"),
                                               signatures=sigs, monitor=name)
        report["findings"].sort(key=lambda f: -f["peak_score"])
        report["status"] = _status(report)
        return report


def _fill(obj: Any, params: dict) -> Any:
    """Replace ``"{param}"`` strings in a detector spec with the template parameter's value."""
    if isinstance(obj, dict):
        return {k: _fill(v, params) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_fill(v, params) for v in obj]
    if isinstance(obj, str) and obj.startswith("{") and obj.endswith("}") and obj[1:-1] in params:
        return params[obj[1:-1]]
    return obj


def _mentions(expr: str, roles: list[str]) -> bool:
    import re

    names = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", expr))
    return names <= set(roles)


def _status(report: dict) -> str:
    if any(f.get("status") == "in_alarm" for f in report["forecasts"].values()):
        return "alarm"
    if report["findings"]:
        return "anomaly"
    if any(f.get("status") == "developing" for f in report["forecasts"].values()):
        return "developing"
    if any(f.get("status") == "watch" for f in report["forecasts"].values()):
        return "watch"
    return "normal"
