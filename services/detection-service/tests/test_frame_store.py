import sys
from pathlib import Path


SRC_DIR = Path(__file__).resolve().parent.parent / "src"
sys.path.append(str(SRC_DIR))

from frame_store import FrameStore


def test_returns_the_exact_frame_or_the_newest():
    store = FrameStore()
    assert store.get() is None
    store.add(0, b"zero")
    store.add(3, b"three")
    assert store.get(0) == b"zero"
    assert store.get() == b"three"
    assert store.get(1) is None


def test_old_frames_are_dropped():
    store = FrameStore(max_frames=2)
    for i in range(3):
        store.add(i, b"%d" % i)
    assert store.get(0) is None
    assert store.get(1) == b"1"
