"""Moved to :mod:`sigint_domains.deferment`. This alias warns and will be removed in a later release."""

import sys
import warnings

import sigint_domains.deferment as _mod

warnings.warn("sigint.deferment moved to sigint_domains.deferment; update the import", DeprecationWarning, stacklevel=2)
sys.modules[__name__] = _mod
