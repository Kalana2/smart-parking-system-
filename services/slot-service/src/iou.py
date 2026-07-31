from shapely import Polygon


def bbox_to_polygon(bbox):
	x1, y1, x2, y2 = bbox
	return Polygon([(x1, y1), (x2, y1), (x2, y2), (x1, y2)])


def polygon_iou(poly_a, poly_b):
	if not poly_a.is_valid or not poly_b.is_valid:
		return 0.0
	intersection = poly_a.intersection(poly_b).area
	union = poly_a.union(poly_b).area
	if union == 0:
		return 0.0
	return intersection / union


def bbox_iou(bbox_a, bbox_b):
	poly_a = bbox_to_polygon(bbox_a)
	poly_b = bbox_to_polygon(bbox_b)
	return polygon_iou(poly_a, poly_b)


def match_vehicle_to_slot(vehicle_bbox, slot_polygon):
	vehicle_poly = bbox_to_polygon(vehicle_bbox)
	return polygon_iou(vehicle_poly, slot_polygon)
