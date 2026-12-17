"""Detector implementations."""

from .kalman import KalmanDetector, SensorFusionKalman, estimate_noise
from .multivariate import CorrelationBreak, IsolationForestDetector, MahalanobisDetector, PCADetector
from .proxy import ProxyModel, RLSProxy
from .streaming import StreamingCUSUM, StreamingEWMA, StreamingFlatline, StreamingMahalanobis, StreamingRobustZ
from .subsequence import SubsequenceIForest, SubsequencePCA
from .univariate import (
    CUSUM,
    EWMAControl,
    Flatline,
    MatrixProfileDiscord,
    RangeCheck,
    RateOfChange,
    RollingRobustZ,
    SeasonalProfile,
    matrix_profile,
)

__all__ = [
    "CUSUM", "CorrelationBreak", "EWMAControl", "Flatline", "IsolationForestDetector", "KalmanDetector",
    "MahalanobisDetector", "MatrixProfileDiscord", "PCADetector", "ProxyModel", "RLSProxy", "RangeCheck",
    "RateOfChange", "RollingRobustZ", "SeasonalProfile", "SensorFusionKalman", "StreamingCUSUM",
    "StreamingEWMA", "StreamingFlatline", "StreamingMahalanobis", "StreamingRobustZ", "SubsequenceIForest",
    "SubsequencePCA", "estimate_noise",
    "matrix_profile",
]
