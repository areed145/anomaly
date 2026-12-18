"""Sigint - time series anomaly detection for industrial historian (PI) data.

Quick start::

    import sigint as sg
    det = sg.RollingRobustZ(window="2h")
    result = det.detect(series)          # scores, flags, events
    result.events()

See README.md for batch / streaming / stateful usage, the REST service and MCP server.
"""

from .alerts import AlertManager
from .base import BaseDetector, DetectionResult, StreamingDetector
from .changepoint import BOCPD, ChangePointDetector, pelt
from .detectors import *  # noqa: F403
from .detectors import __all__ as _det_all
from .discovery import ProcessMap, discover, infer_running
from .drift import DriftMonitor
from .ensemble import Ensemble
from .fleet import Fleet, FleetResult
from .forecast import SetpointForecaster
from .metadata_qc import qc_mapping
from .pipeline import Pipeline
from .preprocessing import clean_pi_values, find_gaps, infer_sampling, long_to_wide, operating_mask, resample
from .regime import RegimeAware, RegimeModel
from .registry import REGISTRY, create_detector, describe_detectors, register
from .spectral import SpectralChange
from .state import FileStore, MemoryStore, Monitor, RedisStore, SQLiteStore, StateStore, make_store, migrate_store
from .thresholds import AlertRateThreshold, POTThreshold, QuantileThreshold, RobustThreshold, StaticThreshold, make_threshold

__version__ = "0.1.0"

__all__ = [
    "AlertManager", "DriftMonitor", "SpectralChange", "BOCPD", "ChangePointDetector", "RegimeAware",
    "RegimeModel", "SetpointForecaster", "pelt",
    "REGISTRY", "BaseDetector", "DetectionResult", "Ensemble", "FileStore", "MemoryStore", "Monitor",
    "POTThreshold", "Pipeline", "QuantileThreshold", "RedisStore", "RobustThreshold", "SQLiteStore",
    "StateStore", "StaticThreshold", "StreamingDetector", "clean_pi_values", "create_detector",
    "describe_detectors", "find_gaps", "infer_sampling", "long_to_wide", "make_store", "make_threshold",
    "operating_mask", "register", "resample", "ProcessMap", "discover", "infer_running", "qc_mapping",
    "AlertRateThreshold", "Fleet", "FleetResult", "migrate_store",
    *_det_all,
]


def __getattr__(name: str):
    # moved to the sigint_domains add-on; kept reachable from the top level so existing code keeps working
    if name in ("infer_on_status", "virtual_well_tests"):
        from sigint_domains import production

        return getattr(production, name)
    raise AttributeError(f"module 'sigint' has no attribute {name!r}")
