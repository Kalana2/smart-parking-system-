# Slot Service (port 8002)

Keeps a **map of the parking lot in metres** and tells which slots are occupied, using any number of cameras.
It consumes `vehicle.detected.v1` (every camera) and `plate.detected.v1`, and publishes `slot.updated.v1` when a slot
changes and `slot.snapshot.v1` (every slot, its status and the time of its last change; never plates) every
`SNAPSHOT_INTERVAL_SEC` (60), so a reader that started later still knows every slot. The first one goes out an interval after the
start, so the cameras can report the parked cars first. No snapshot is sent while slot
changes are still waiting for the broker.

Open `http://localhost:8002/map` to set it up and watch the lot live. The page can change the map and has no
login, so compose only publishes it on localhost.

## How the map is built

1. Choose a zero point on site. The map is in metres: x grows to the right, y downwards.
2. **Calibrate each camera** (Calibrate camera tab): click at least 6 points on the ground in its picture and type
   where each is on the lot. 8 or more also lets the service correct lens bend. Each point shows how far it is
   from where all the other points predict it; fix any amber or red one. A calibration is refused if a point is
   more than 0.5 m off, and the likely wrong click is named.
3. **Draw the slots** on the map (Draw slots tab) or accept suggestions (below). Vehicles are placed on the map by
   the point where they touch the ground (`ground_point`: bottom of the box for angled views, centre for
   straight-down views).
4. Cameras that are down simply leave a blank patch on the background. A silent camera never frees a slot.

## Accuracy

- A slot changes only after `CONFIRM_FRAMES` consecutive frames agree, and a vehicle's position is the median of
  its last `SMOOTH_FRAMES` frames.
- Where one camera pixel covers more than `MAX_METRES_PER_PIXEL` of ground, detections are ignored; that area is
  tinted red on the map.
- The map cannot be more accurate than the distances you measure.

## Learned slots

A car that stays within 0.5 m for `PARK_MIN_SEC` outside every slot is a parking visit. After `MIN_VISITS` visits
at the same spot the page suggests a 2.5 x 5 m slot there, turned like the nearest slot. Nothing is added until
you accept; a rejected spot is not suggested again. Slots unused for 30 days are listed for you to check.

## Plates

`plate.detected.v1` only labels a vehicle on the map. The same plate seen by two cameras is shown once, at its
latest sighting. It never changes a slot, so a misread cannot free one. Plates are private: do not expose this
page's data publicly.

## Settings

See `.env.example`. `CAMERA_URLS` (`camera_id=url,...`) names every camera's detection service; the ids must match
each detection service's `CAMERA_ID`. Event timestamps are compared with this service's clock, so run all
services on synchronised clocks.

**Upgrading from the single-camera version:** the old `.env` had `CAMERA_ID=cam_overhead` and `IOU_THRESHOLD`.
Detection now uses `CAMERA_ID` as its own camera name (default `cam_01`) and slot/ANPR use `CAMERA_URLS`; remove the old
`IOU_THRESHOLD`/`DETECTION_SERVICE_URL`, and make the camera id in `CAMERA_ID`, `CAMERA_URLS` and the calibration the same.
Frames from a camera with no calibration are ignored, and the log says so once.

Map data is stored in `data/map.json` and `data/learner.json`; `data/state.json` (which slots are occupied) and
`data/outbox.json` (slot events not yet published) let a restart carry on without losing events. All are git-ignored. A damaged file stops the service
from starting instead of being overwritten.

## Tests

`python -m pytest services/slot-service/tests -q`
