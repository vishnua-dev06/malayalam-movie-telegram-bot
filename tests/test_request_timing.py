from app.services.request_timing import UpdateTimings, _current_timings, record_database_time


def test_update_timings_track_database_work():
    timings = UpdateTimings()
    token = _current_timings.set(timings)
    try:
        record_database_time(0.01)
    finally:
        _current_timings.reset(token)
    assert timings.database_seconds == 0.01
