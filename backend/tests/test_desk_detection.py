"""Crop geometry and isolated confidence settings, without camera footage."""

from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from sentinel.services.ai.detection import DetectionService, cfg
from sentinel.services.ai.zone_tracker import ZoneConfig, ZoneTracker


FRAME = np.zeros((120, 200, 3), dtype=np.uint8)
DESK = [(90, 60), (140, 60), (140, 116), (90, 116)]


def box(x, y, score=0.25):
    return SimpleNamespace(
        xyxy=np.array([[x - 3, y - 4, x + 3, y + 4]]), cls=[0], conf=[score],
    )


@pytest.mark.parametrize("view", ["sideways", "upright", "padding"])
async def test_clipped_crop_maps_only_desk_centres_and_does_not_change_primary(view):
    service = DetectionService()
    service._ready = True
    # 9px margin. Crop starts at (81, 51), clipped at the bottom, size 69x69.
    # (134, 97) maps to (53, 46) and after a quarter turn to (46, 16).
    sideways = box(46, 16) if view == "sideways" else box(46, 4)
    upright = box(53, 46) if view == "upright" else box(5, 46)
    outputs = [[sideways]]
    if view != "sideways":
        outputs.append([upright])
    outputs.append([])
    service._model = Mock(side_effect=[[SimpleNamespace(boxes=boxes)] for boxes in outputs])
    try:
        assert await service.desk_person_possible(FRAME, [DESK]) == (view != "padding")
        for call in service._model.call_args_list:
            assert call.args[0].shape == (69, 69, 3)
            assert call.args[0].flags.c_contiguous
            assert call.kwargs["conf"] == 0.15 and call.kwargs["imgsz"] == 640
        assert not await service.detect(FRAME)
        assert service._model.call_args.kwargs["conf"] == cfg.YOLO_CONFIDENCE
        assert service._model.call_args.kwargs["imgsz"] == cfg.YOLO_IMGSZ
    finally:
        service._executor.shutdown()


def test_separate_desks_do_not_treat_gap_as_occupied():
    service = DetectionService()
    other = [(0, 60), (40, 60), (40, 116), (0, 116)]
    # Crop (0, 37) to (164, 120). A person at (65, 87) is between the desks.
    service._run_inference = Mock(side_effect=[
        [SimpleNamespace(cx=50, cy=99)], [SimpleNamespace(cx=65, cy=50)],
    ])
    assert not service._check_desk(FRAME, [DESK, other])
    with pytest.raises(ValueError):
        service._check_desk(FRAME[:60], [DESK])


def test_edge_of_desk_does_not_turn_an_anonymous_person_into_an_unattended_guest():
    tracker = ZoneTracker("cam", "door", "tenant", [
        ZoneConfig("d", "Desk", "staff_desk", DESK),
        ZoneConfig("r", "Reception", "reception", [(0, 0), (200, 0), (200, 120), (0, 120)],
                   staff_required=True, max_absence_seconds=10, max_wait_seconds=10),
    ], poll_interval_sec=5)
    for i, x in enumerate([139, 140, 141, 141, 140, 141]):
        person = SimpleNamespace(track_id=str(i), cx=x, cy=90, bbox=[x-6, 62, x+6, 118])
        assert not tracker.update([person], {}, timestamp_ms=i * 5000)
        assert tracker.reception_timer()["state"] == ("occupied" if x < 140 else "uncertain")
