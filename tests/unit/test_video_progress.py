from datetime import datetime, timezone

from app.models import VideoWatchProgress
from app.routers.progress import video_watch_response


def test_new_video_has_no_progress_and_must_be_watched():
    result = video_watch_response(None)

    assert result.completion_percent == 0
    assert result.resume_item_index == 0
    assert result.resume_position_seconds == 0
    assert not result.can_complete


def test_video_progress_merges_overlap_but_resumes_before_a_gap():
    watch = VideoWatchProgress(
        item_count=1,
        item_progress={
            "0": {
                "intervals": [[60, 100], [15, 35], [0, 20]],
                "duration_seconds": 100,
                "last_position_seconds": 100,
                "completed": True,
            }
        },
    )

    result = video_watch_response(watch)

    assert result.watched_seconds == 75
    assert result.completion_percent == 75
    assert result.resume_position_seconds == 35
    assert not result.can_complete


def test_lesson_completion_requires_all_video_items():
    first_item = {
        "intervals": [[0, 100]],
        "duration_seconds": 100,
        "last_position_seconds": 100,
        "completed": True,
    }
    watch = VideoWatchProgress(item_count=2, item_progress={"0": first_item})

    partial = video_watch_response(watch)
    assert partial.completion_percent == 50
    assert partial.resume_item_index == 1
    assert not partial.can_complete

    watch.item_progress = {"0": first_item, "1": dict(first_item)}
    complete = video_watch_response(watch)
    assert complete.completion_percent == 100
    assert complete.resume_item_index is None
    assert complete.can_complete


def test_old_single_video_records_resume_at_watched_position():
    watch = VideoWatchProgress(
        item_count=1,
        watched_seconds=20,
        duration_seconds=100,
        last_position_seconds=80,
        last_reported_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )

    result = video_watch_response(watch)

    assert result.completion_percent == 20
    assert result.resume_position_seconds == 20
    assert not result.can_complete
