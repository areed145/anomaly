# Sigint

## Guiding principle

Sigint owns behavior over time (what's normal, what changed, why, and what comes next), and nothing about
what things are or what anyone does about it.

Before adding a capability, place it with the test in `docs/how-it-works/boundary.md`:
measurements belong to the historian, identity and relationships to the asset/identity layer, decisions and
actions downstream. Sigint may infer relationships from behavior only as evidence or suggestions, and may write
back only its own outputs, never measurements or setpoints.
