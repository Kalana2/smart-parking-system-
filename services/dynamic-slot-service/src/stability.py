"""Report a gap as free only once it has lasted, and as taken when it goes away."""

import uuid

from classifier import classify


class GapTracker:
	def __init__(self, stable_sec, missing_sec, tolerance_px):
		self.stable_sec = stable_sec
		self.missing_sec = missing_sec
		self.tolerance_px = tolerance_px
		self._gaps = []

	def _matches(self, a, b):
		return all(abs(p - q) <= self.tolerance_px for p, q in zip(a, b))

	def _change(self, gap, status):
		return {
			"slot_id": gap["slot_id"],
			"location": gap["location"],
			"status": status,
			"vehicle_fit": gap["vehicle_fit"],
			"stable_since": gap["since"],
		}

	def update(self, locations, now):
		"""Feed one frame's gaps; return the gaps whose status changed."""
		changes = []
		for location in locations:
			fit = classify(location[2], location[3])
			if fit is None:
				continue
			# Compare against where the gap started so slow drift becomes a new gap.
			gap = next((g for g in self._gaps if self._matches(g["location"], location)), None)
			if gap is None:
				gap = {
					"slot_id": f"dyn-{uuid.uuid4().hex[:8]}",
					"location": location,
					"vehicle_fit": fit,
					"since": now,
					"published": False,
				}
				self._gaps.append(gap)
			gap["last_seen"] = now
			if not gap["published"] and (now - gap["since"]).total_seconds() >= self.stable_sec:
				gap["published"] = True
				changes.append(self._change(gap, "free"))

		kept = []
		for gap in self._gaps:
			if (now - gap["last_seen"]).total_seconds() < self.missing_sec:
				kept.append(gap)
			elif gap["published"]:
				changes.append(self._change(gap, "taken"))
		self._gaps = kept
		return changes
