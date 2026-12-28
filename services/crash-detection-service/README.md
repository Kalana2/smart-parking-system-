# Crash Detection Service (port 8005)

Consumes `vehicle.detected.v1` from every camera and publishes `crash.detected.v1` when one of three rules fires.
It works on one camera's picture at a time, in pixels, with no map, so it is a **tripwire for a person to look at, not a verdict**.

| Rule | Fires when | Severity |
|---|---|---|
| `overlap` | two vehicles' boxes newly overlap (IoU above `IOU_THRESHOLD`), and at least one was moving | high |
| `velocity` | a vehicle running at a steady speed stops within about `WINDOW_SEC` | medium |
| `trajectory` | a moving vehicle's heading changes by more than `HEADING_CHANGE_DEG` | low |

- A rule repeats for the same vehicles only after `COOLDOWN_SEC`. A vehicle that just had a more serious alert gets no
  lesser one, so one collision is one `overlap`, not three events.
- A vehicle is identified by (`camera_id`, `track_id`). A track id that comes back after `STALE_SEC` is treated as a new vehicle.
- Only cars, motorcycles, buses, trucks and bicycles count. People and anything else are ignored.
- A car already slowing is braking, not crashing: the stop must come from a steady speed of at least
  `SUDDEN_STOP_MIN_SPEED_PX_S`.

## Expect false alarms

One camera and boxes cannot tell a crash from a car turning into a bay (`trajectory`), a hard stop at a barrier
(`velocity`), or one car passing in front of another on an angled view (`overlap`). That is why `overlap` needs a
moving vehicle, why the severities differ, and why each rule has a cooldown. Speeds are pixels per second, so tune
`MIN_MOVING_PX_S` and `SUDDEN_STOP_MIN_SPEED_PX_S` to your camera's resolution and height. Event times come from the
detection service's clock.

If an alert is lost because the broker is down, it is retried with the next frame, but it is kept in memory only.

## Settings

`MIN_MOVING_PX_S` (30), `SUDDEN_STOP_MIN_SPEED_PX_S` (100), `VELOCITY_DROP_RATIO` (0.7), `WINDOW_SEC` (0.5),
`HEADING_CHANGE_DEG` (60), `IOU_THRESHOLD` (0.5), `COOLDOWN_SEC` (10), `STALE_SEC` (5), plus the usual `RABBITMQ_*` and
`EVENT_SCHEMA_*_PATH` variables.

Endpoints: `/healthz`, `/readyz`, `/api/crashes/latest?limit=10`.

Test: `python -m pytest services/crash-detection-service/tests -q`
