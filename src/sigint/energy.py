"""Moved to :mod:`sigint_domains.energy`. This alias warns and will be removed in a later release."""

import sys
import warnings

import sigint_domains.energy as _mod

warnings.warn("sigint.energy moved to sigint_domains.energy; update the import", DeprecationWarning, stacklevel=2)
sys.modules[__name__] = _mod
