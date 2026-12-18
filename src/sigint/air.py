"""Moved to :mod:`sigint_domains.air`. This alias warns and will be removed in a later release."""

import sys
import warnings

import sigint_domains.air as _mod

warnings.warn("sigint.air moved to sigint_domains.air; update the import", DeprecationWarning, stacklevel=2)
sys.modules[__name__] = _mod
