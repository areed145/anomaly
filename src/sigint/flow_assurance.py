"""Moved to :mod:`sigint_domains.flow_assurance`. This alias warns and will be removed in a later release."""

import sys
import warnings

import sigint_domains.flow_assurance as _mod

warnings.warn("sigint.flow_assurance moved to sigint_domains.flow_assurance; update the import", DeprecationWarning, stacklevel=2)
sys.modules[__name__] = _mod
