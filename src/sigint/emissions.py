"""Moved to :mod:`sigint_domains.emissions`. This alias warns and will be removed in a later release."""

import sys
import warnings

import sigint_domains.emissions as _mod

warnings.warn("sigint.emissions moved to sigint_domains.emissions; update the import", DeprecationWarning, stacklevel=2)
sys.modules[__name__] = _mod
