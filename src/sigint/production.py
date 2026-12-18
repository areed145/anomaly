"""Moved to :mod:`sigint_domains.production`. This alias warns and will be removed in a later release."""

import sys
import warnings

import sigint_domains.production as _mod

warnings.warn("sigint.production moved to sigint_domains.production; update the import", DeprecationWarning, stacklevel=2)
sys.modules[__name__] = _mod
