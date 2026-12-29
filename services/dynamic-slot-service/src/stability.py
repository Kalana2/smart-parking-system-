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
		return all(abs(p - q) <= self.tolerance_px for p, q in zip(a, b, strict=True))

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
		kept = []
		# Expire before matching, so a gap unseen for too long is not revived.
		for gap in self._gaps:
			if (now - gap["last_seen"]).total_seconds() < self.missing_sec:
				kept.append(gap)
			elif gap["published"]:
				changes.append(self._change(gap, "taken"))
		self._gaps = kept

		for location in locations:
			fit = classify(location[2], location[3])
			# Compare against where the gap started so slow drift becomes a new gap.
			gap = next((g for g in self._gaps if self._matches(g["location"], location)), None)
			if gap is None:
				if fit is None:
					continue
				gap = {"slot_id": f"dyn-{uuid.uuid4().hex[:8]}", "location": location, "since": now, "published": False}
				self._gaps.append(gap)
			gap["last_seen"] = now
			if fit and not gap["published"] and (now - gap["since"]).total_seconds() >= self.stable_sec:
				# Report the gap as it is now, not as it first appeared.
				gap.update(location=location, vehicle_fit=fit, published=True)
				changes.append(self._change(gap, "free"))
		return changes
