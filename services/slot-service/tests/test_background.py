import sys
from pathlib import Path

import cv2
import numpy as np
import pytest


SRC_DIR = Path(__file__).resolve().parent.parent / "src"
sys.path.append(str(SRC_DIR))
sys.path.append(str(Path(__file__).resolve().parent))

from background import map_bounds, render_background
from mapping import CameraMap
from scene import HEIGHT, WIDTH, make, to_pixel

# Pixel (x, y) of a 100x100 picture is map position (x / 10, y / 10) metres.
CAMERA = CameraMap(
	"cam", [[0, 0], [100, 0], [100, 100], [0, 100], [60, 30], [30, 70]], [[0, 0], [10, 0], [10, 10], [0, 10], [6, 3], [3, 7]]
)


def test_bounds_cover_cameras_and_slots_with_a_margin():
	bounds = map_bounds({"cameras": [CAMERA.to_dict()], "slots": [{"polygon": [[20, 0], [30, 0], [30, 5]]}]})
	assert bounds == [-2.0, -2.0, 32.0, 12.0]
	assert map_bounds({"cameras": [], "slots": []}) == [0, 0, 20, 15]


def test_a_huge_map_is_refused():
	huge = {"cameras": [], "slots": [{"polygon": [[0, 0], [900, 0], [900, 5]]}]}
	with pytest.raises(ValueError):
		map_bounds(huge)


def test_picture_lands_where_the_camera_sees_it():
	picture = np.zeros((100, 100, 3), np.uint8)
	picture[:, :50] = (0, 0, 255)  # left half red = map x 0..5 m
	image, scale = render_background([(CAMERA, picture)], [0, 0, 20, 10], px_per_m=10)
	assert image.shape[:2] == (100, 200) and scale == 10
	assert tuple(image[50, 20]) == (0, 0, 255)  # 2 m
	assert tuple(image[50, 80])[2] < 50  # 8 m: not red
	assert tuple(image[50, 150]) == (30, 30, 30)  # 15 m: nobody sees it


def test_the_ground_beyond_the_horizon_is_left_blank():
	to_image = cv2.getPerspectiveTransform(
		np.float32([[0, 0], [4, 0], [4, 20], [0, 20]]), np.float32([[100, 300], [540, 300], [400, 200], [240, 200]])
	)
	ground = np.float32([[0, 0], [4, 0], [4, 20], [0, 20], [3, 5], [1, 14]])
	road = CameraMap("cam", cv2.perspectiveTransform(ground[None], to_image)[0].tolist(), ground.tolist())
	picture = np.full((360, 640, 3), 255, np.uint8)  # all white, including the sky above the horizon
	image, _ = render_background([(road, picture)], [-40, -40, 40, 60], px_per_m=5)
	assert (image == 255).all(axis=2).sum() < 0.5 * image.shape[0] * image.shape[1]
	assert tuple(image[0, 0]) == (30, 30, 30)


def test_a_bent_lens_is_straightened_on_the_map():
	camera = make(k1=-0.12)
	picture = np.zeros((HEIGHT, WIDTH, 3), np.uint8)
	px, py = to_pixel([5, 8], -0.12)
	cv2.circle(picture, (round(px), round(py)), 4, (255, 255, 255), -1)
	image, _ = render_background([(camera, picture)], [0, 0, 10, 15], px_per_m=10)
	ys, xs = np.nonzero(image[:, :, 0] > 100)
	assert (xs.mean(), ys.mean()) == pytest.approx((50, 80), abs=2)


def test_ground_where_one_pixel_means_too_much_is_tinted():
	camera = make()
	picture = np.full((HEIGHT, WIDTH, 3), 128, np.uint8)
	plain, _ = render_background([(camera, picture)], [0, 0, 10, 15], px_per_m=10)
	tinted, _ = render_background([(camera, picture)], [0, 0, 10, 15], px_per_m=10, max_m_per_px=0.09)
	# In this scene the ground 1 m down the map is close to the camera, 14 m down is far from it.
	assert camera.metres_per_pixel(*to_pixel([5, 1])) < 0.09 < camera.metres_per_pixel(*to_pixel([5, 14]))
	assert tuple(tinted[10, 50]) == tuple(plain[10, 50])  # near: left alone
	assert tinted[140, 50, 2] > plain[140, 50, 2]  # far: shown reddish
