# Dynamic Slot Service (port 8004)

Consumes `vehicle.detected.v1`, finds space between neighbouring vehicles and publishes
`dynamic.slot.detected.v1`: `free` once a gap has lasted `STABLE_SEC`, `taken` when it goes away.

| Variable | Default | Meaning |
|---|---|---|
| `STABLE_SEC` | 5 | How long a gap must last before it is reported |
| `MISSING_SEC` | 2 | How long a gap may be unseen before it counts as gone |
| `MATCH_TOLERANCE_PX` | 30 | How far a gap may move and still be the same gap |

Vehicle-fit sizes are pixel values in `src/classifier.py`.

Endpoints: `/healthz`, `/readyz`, `/api/dynamic-slots/latest?limit=10`.

Test: `python -m pytest services/dynamic-slot-service/tests -q`
