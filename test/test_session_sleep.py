import asyncio
import threading

import arrow
import pytest

import ofscraper.managers.sessionmanager.sessionmanager as sm
import ofscraper.utils.context.run_async as run_async
from ofscraper.managers.sessionmanager.sessionmanager import SessionSleep


def make_sleeper():
    # A current sleep above min_sleep is backoff mode, so async_do_sleep awaits
    # while holding the async lock and a second caller has to wait on it
    sleeper = SessionSleep(
        sleep=0.02,
        min_sleep=0.01,
        difmin=0,
        max_sleep=0.05,
        decay_threshold=60,
        decay_factor=1.5,
        increase_factor=1.5,
        error_name="test",
    )
    sleeper.sleep = 0.02
    return sleeper


def contend(sleeper, second_method):
    async def run():
        return await asyncio.gather(
            sleeper.async_do_sleep(), getattr(sleeper, second_method)()
        )

    return asyncio.run(run())


def test_do_sleep_works_across_event_loops(monkeypatch):
    # ofscraper runs async code in several loops (@run starts a new one per
    # call); a shared asyncio.Lock binds to the first loop that contends on it.
    sleeper = make_sleeper()
    active = 0
    max_active = 0
    waits = []
    epoch = arrow.get(0)

    async def tracked_sleep(seconds):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        waits.append(seconds)
        # Yield to let a contending task try to enter _alock on the same loop.
        await asyncio.sleep(0)
        assert active == 1
        active -= 1

    monkeypatch.setattr(sm, "_async_sleep", tracked_sleep)
    assert sleeper._last_request_time == epoch

    first_results = contend(sleeper, "async_do_sleep")
    first_timestamp = sleeper._last_request_time
    first_loops = set(sleeper._alocks)
    assert first_results == [True, True]
    assert first_timestamp > epoch
    assert len(first_loops) == 1

    second_results = contend(sleeper, "async_do_sleep")
    second_loops = set(sleeper._alocks)
    assert second_results == [True, True]
    assert sleeper._last_request_time >= first_timestamp
    assert len(second_loops) == 1
    assert second_loops != first_loops
    # All four callers serialized without overlapping or collapsing waits.
    assert max_active == 1
    assert waits == [0.02, 0.02, 0.02, 0.02]


def test_pacing_serializes_concurrent_coroutines_without_collapsing_spacing(monkeypatch):
    # In pacing mode (sleep == min_sleep), two concurrent callers on the same
    # loop must serialize on _alock so the second waits for the full pacing gap.
    sleeper = SessionSleep(
        sleep=0.5,
        min_sleep=0.5,
        difmin=0,
        max_sleep=5.0,
        decay_threshold=60,
        decay_factor=1.5,
        increase_factor=1.5,
        error_name="test",
    )
    now = [arrow.get(1_700_000_000)]
    active = 0
    max_active = 0
    waits = []

    monkeypatch.setattr(sm.arrow, "now", lambda *a: now[0])

    async def fake_sleep(seconds):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        waits.append(seconds)
        await asyncio.sleep(0)
        assert active == 1
        now[0] = now[0].shift(seconds=seconds)
        active -= 1

    monkeypatch.setattr(sm, "_async_sleep", fake_sleep)

    async def run():
        # First call runs immediately (no prior request), second and third must pace.
        return await asyncio.gather(
            sleeper.async_do_sleep(),
            sleeper.async_do_sleep(),
            sleeper.async_do_sleep(),
        )

    assert asyncio.run(run()) == [True, True, True]
    assert max_active == 1
    assert waits == [pytest.approx(0.5), pytest.approx(0.5)]
    assert sleeper._last_request_time == arrow.get(1_700_000_001)


@pytest.mark.parametrize("contended", [True, False])
def test_threads_that_ended_do_not_keep_their_locks(contended):
    # @run gives each thread its own loop and never closes it. A lock that
    # was waited on holds its loop, so one lock and loop per thread used to
    # stay for the whole run
    sleeper = make_sleeper()
    loops = []  # closed at the end: an unclosed loop warns when collected

    @run_async.run
    async def work():
        loops.append(asyncio.get_running_loop())
        if contended:
            await asyncio.gather(sleeper.async_do_sleep(), sleeper.async_do_sleep())
        else:
            await sleeper.async_do_sleep()

    async def later():
        await sleeper.async_do_sleep()
        return len(sleeper._alocks)

    try:
        for _ in range(5):
            t = threading.Thread(target=work)
            t.start()
            t.join()
        assert len({id(x) for x in loops}) == 5  # a loop per thread, none closed
        # each thread's lock went when the next loop asked for one
        assert len(sleeper._alocks) <= 1
        assert asyncio.run(later()) == 1  # only the running loop's lock
    finally:
        for loop in loops:
            loop.close()


def test_toomany_req_works_across_event_loops(monkeypatch):
    sleeper = make_sleeper()
    epoch = arrow.get(0)
    waits = []
    in_sleep = False

    real_toomany = sleeper.toomany_req

    def checked_toomany(sent_at=None):
        # Must not run concurrently while async_do_sleep holds _alock.
        assert not in_sleep
        return real_toomany(sent_at)

    async def tracked_sleep(seconds):
        nonlocal in_sleep
        in_sleep = True
        waits.append(seconds)
        await asyncio.sleep(0)
        in_sleep = False

    monkeypatch.setattr(sleeper, "toomany_req", checked_toomany)
    monkeypatch.setattr(sm, "_async_sleep", tracked_sleep)
    assert sleeper._last_error == epoch

    first_res = contend(sleeper, "async_toomany_req")
    first_loops = set(sleeper._alocks)
    first_error_at = sleeper._last_error
    assert first_res == [True, None]
    assert sleeper.sleep == pytest.approx(0.03)
    assert first_error_at > epoch
    assert len(first_loops) == 1

    second_res = contend(sleeper, "async_toomany_req")
    second_loops = set(sleeper._alocks)
    assert second_res == [True, None]
    assert sleeper.sleep == pytest.approx(0.045)
    assert sleeper._last_error >= first_error_at
    assert len(second_loops) == 1
    assert second_loops != first_loops
    assert waits == [pytest.approx(0.02), pytest.approx(0.03)]
