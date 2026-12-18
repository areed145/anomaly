"""Domain calculations built on Sigint: production, deferment, leaks, energy, emissions, flow assurance,
instrument air and batch processes.

These live apart from the ``sigint`` core on purpose. They are checked only against Sigint's own simulators
(see the stability page), and some sit close to the boundary: their outputs are estimates and suggestions for
the people and systems that own the official figures and decide what to do, never figures of record. Import
them as ``from sigint_domains.production import virtual_well_tests``. The old ``sigint.production`` style
paths still work but warn, and will be removed in a later release.
"""

MODULES = ("production", "deferment", "leaks", "energy", "emissions", "flow_assurance", "air", "batch")
