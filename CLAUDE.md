# Sigint

## Guiding principle

Sigint owns judgment about behavior over time: what is normal, what changed, why, and what comes next.
It owns nothing about what things are, how they connect, or what anyone does about it.

Before adding a capability, place it with the test in `docs/how-it-works/boundary.md`:
measurements belong to the historian, identity and relationships to the asset/identity layer, decisions and
actions downstream. Sigint may infer relationships from behavior only as evidence or suggestions, and may write
back only its own outputs, never measurements or setpoints.
