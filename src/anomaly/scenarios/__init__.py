"""Realistic oil & gas / process scenario simulators with ground truth.

Each function returns a :class:`Scenario` (``data`` wide frame, ``truth`` events,
``tags``, ``meta``). They are for demos, examples, tuning and regression tests -
physics is simplified but tags move together the way plant data does, faults
show up in the tags they would in the field, and every scenario includes
*operational* changes (setpoint moves, shutdowns, APC on/off) that a good monitor
must not alarm on.
"""

from ._base import Scenario, corrupt_metadata
from .alarms_journal import alarm_journal
from .allocation import allocation
from .batch import batch_reactor
from .compression import three_stage_compressor
from .compressor_types import compressor_fleet
from .midstream import pipeline_linepack
from .network import gathering_network
from .process import column_unit, multi_facility
from .rotating import pump_train
from .station import compressor_station
from .utility_air import instrument_air
from .wells import arps, esp_wells, gas_lift_field, well_decline

SCENARIOS = {
    "three_stage_compressor": three_stage_compressor,
    "well_decline": well_decline,
    "gas_lift_field": gas_lift_field,
    "pump_train": pump_train,
    "esp_wells": esp_wells,
    "allocation": allocation,
    "column_unit": column_unit,
    "multi_facility": multi_facility,
    "pipeline_linepack": pipeline_linepack,
    "compressor_station": compressor_station,
    "gathering_network": gathering_network,
    "alarm_journal": alarm_journal,
    "instrument_air": instrument_air,
    "compressor_fleet": compressor_fleet,
    "batch_reactor": batch_reactor,
}

__all__ = ["SCENARIOS", "Scenario", "corrupt_metadata", "alarm_journal", "allocation", "batch_reactor",
           "compressor_fleet", "compressor_station", "instrument_air",
           "gathering_network", "arps", "column_unit", "esp_wells", "gas_lift_field",
           "multi_facility", "pipeline_linepack", "pump_train", "three_stage_compressor", "well_decline"]
