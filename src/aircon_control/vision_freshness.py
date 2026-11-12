"""Separate display liveness from the stricter observation lifetime for control."""

PREVIEW_STALE_AFTER_S = 5.0


def freshness_state(now, *, observed_at, preview_updated_at, camera_status, valid_for_ms):
    frame_age = None if observed_at is None else max(0., now-observed_at)
    preview_age = None if preview_updated_at is None else max(0., now-preview_updated_at)
    running = camera_status == 'running'
    return dict(
        frame_age_s=frame_age,
        stale=frame_age is None or frame_age >= valid_for_ms/1000 or not running,
        preview_age_s=preview_age,
        preview_stale=preview_age is None or preview_age >= PREVIEW_STALE_AFTER_S or not running,
        preview_stale_after_s=PREVIEW_STALE_AFTER_S,
    )
