# Minimum (width, height) in pixels, largest first.
# shortcut: pixel sizes assume one fixed overhead camera height; calibrate per camera if that varies.
MIN_SIZES = (("van", 250, 300), ("car", 150, 200), ("motorcycle", 60, 80))


def classify(width, height):
	"""Largest vehicle type that fits in the gap, or None."""
	for name, min_width, min_height in MIN_SIZES:
		if width >= min_width and height >= min_height:
			return name
	return None
