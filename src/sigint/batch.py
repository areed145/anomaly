"""Moved to :mod:`sigint_domains.batch`. This alias warns and will be removed in a later release."""

import sys
import warnings

import sigint_domains.batch as _mod

warnings.warn("sigint.batch moved to sigint_domains.batch; update the import", DeprecationWarning, stacklevel=2)
sys.modules[__name__] = _mod
