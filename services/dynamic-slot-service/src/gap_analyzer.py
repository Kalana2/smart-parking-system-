"""Find the empty space between neighbouring vehicles. Boxes are [x1, y1, x2, y2]."""


def _same_row(box, row):
	top, bottom = row[0][1], row[0][3]  # a growing extent would chain rows together
	overlap = min(box[3], bottom) - max(box[1], top)
	return overlap >= 0.5 * min(box[3] - box[1], bottom - top)


def _rows(boxes):
	rows = []
	for box in sorted(boxes, key=lambda b: b[1]):
		row = next((r for r in rows if _same_row(box, r)), None)
		if row is None:
			rows.append([box])
		else:
			row.append(box)
	return rows


def _intersects(box, gap):
	x, y, width, height = gap
	return box[0] < x + width and box[2] > x and box[1] < y + height and box[3] > y


def find_gaps(boxes):
	"""Return [x, y, width, height] for each space between neighbours in a row."""
	gaps = []
	for row in _rows(boxes):
		left = None  # the vehicle reaching furthest right so far
		for box in sorted(row, key=lambda b: b[0]):
			if left and box[0] > left[2]:
				height = max(left[3] - left[1], box[3] - box[1])
				gap = [left[2], min(left[1], box[1]), box[0] - left[2], height]
				if not any(_intersects(other, gap) for other in boxes):
					gaps.append(gap)
			if left is None or box[2] > left[2]:
				left = box
	return gaps
