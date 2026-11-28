"""The reminder scheduler, the event bus, Windows notifications and saved conversations."""

import asyncio
import os
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from jarvis.core.errors import InvalidInputError, NotFoundError
from jarvis.db.database import Database, init_db
from jarvis.services import toast as toast_module
from jarvis.services.conversations import ConversationStore
from jarvis.services.events import EventBus
from jarvis.services.scheduler import ReminderScheduler
from jarvis.services.tasks import TaskService
from jarvis.services.toast import WindowsToaster

UTC = timezone.utc


class Clock:
    def __init__(self):
        self.t = datetime(2026, 11, 28, 10, 0, 0, tzinfo=UTC)

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


class FakeNotifier:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def notify(self, title, body):
        if self.fail:
            raise RuntimeError("toast broke")
        self.sent.append((title, body))


def setup(tmp_path, notifier=None, **kw):
    path = tmp_path / "j.db"
    init_db(path)
    clock = Clock()
    tasks = TaskService(Database(path), clock)
    bus = EventBus()
    notifier = notifier if notifier is not None else FakeNotifier()
    return tasks, bus, ReminderScheduler(tasks, bus, notifier, clock=clock, **kw), clock, notifier


# =========================================================================== scheduler
def test_a_due_reminder_fires_once_and_everyone_is_told(tmp_path):
    tasks, bus, sched, clock, notifier = setup(tmp_path)
    q = bus.subscribe()
    r = tasks.add("reminder", "Call mom", due=clock.t + timedelta(minutes=5))
    assert sched.tick() == [] and q.empty()  # not yet
    clock.advance(minutes=5)
    (event,) = sched.tick()
    assert event["type"] == "reminder_due" and event["task"]["id"] == r.id and event["late"] is False
    assert q.get_nowait() == event
    assert notifier.sent == [("JARVIS reminder", "Call mom")]
    assert sched.tick() == [] and q.empty() and len(notifier.sent) == 1  # exactly once
    assert tasks.get(r.id).notified_at is not None and tasks.get(r.id).status == "open"  # still open until the user completes it
    assert list(sched.recent) == [r.id] and sched.fired_total == 1


def test_reminders_that_came_due_while_jarvis_was_off_fire_late(tmp_path):
    tasks, bus, sched, clock, notifier = setup(tmp_path, late_seconds=120)
    q = bus.subscribe()
    tasks.add("reminder", "missed", due=clock.t + timedelta(minutes=1))
    clock.advance(hours=3)  # "the computer was off"
    (event,) = sched.tick()
    assert event["late"] is True and event["task"]["overdue"] is True
    assert notifier.sent[0][0] == "JARVIS reminder (overdue)"


def test_a_reminder_fired_on_time_is_not_flagged_late(tmp_path):
    tasks, _, sched, clock, _ = setup(tmp_path, late_seconds=120)
    tasks.add("reminder", "x", due=clock.t + timedelta(minutes=1))
    clock.advance(minutes=1, seconds=30)  # 30 s after the due time: within the grace
    assert sched.tick()[0]["late"] is False


def test_completed_or_deleted_reminders_never_fire(tmp_path):
    tasks, _, sched, clock, notifier = setup(tmp_path)
    a = tasks.add("reminder", "done", due=clock.t + timedelta(minutes=1))
    b = tasks.add("reminder", "deleted", due=clock.t + timedelta(minutes=1))
    tasks.complete(a.id)
    tasks.delete(b.id)
    clock.advance(minutes=5)
    assert sched.tick() == [] and notifier.sent == []


def test_several_due_reminders_fire_in_time_order(tmp_path):
    tasks, _, sched, clock, notifier = setup(tmp_path)
    tasks.add("reminder", "second", due=clock.t + timedelta(minutes=2))
    tasks.add("reminder", "first", due=clock.t + timedelta(minutes=1))
    clock.advance(minutes=10)
    assert [e["task"]["title"] for e in sched.tick()] == ["first", "second"]


def test_snoozing_fires_it_again_later(tmp_path):
    tasks, _, sched, clock, notifier = setup(tmp_path)
    r = tasks.add("reminder", "x", due=clock.t + timedelta(minutes=1))
    clock.advance(minutes=1)
    sched.tick()
    tasks.snooze(r.id, minutes=10)
    clock.advance(minutes=5)
    assert sched.tick() == []
    clock.advance(minutes=6)
    assert len(sched.tick()) == 1 and len(notifier.sent) == 2


def test_a_dated_task_only_notifies_if_it_asked_to(tmp_path):
    tasks, _, sched, clock, notifier = setup(tmp_path)
    tasks.add("task", "quiet", due=clock.t + timedelta(minutes=1))
    tasks.add("task", "loud", due=clock.t + timedelta(minutes=1), notify=True)
    clock.advance(minutes=2)
    assert [e["task"]["title"] for e in sched.tick()] == ["loud"]


def test_a_broken_notifier_does_not_stop_the_others_or_lose_the_event(tmp_path):
    tasks, bus, sched, clock, notifier = setup(tmp_path, notifier=FakeNotifier(fail=True))
    q = bus.subscribe()
    tasks.add("reminder", "a", due=clock.t + timedelta(minutes=1))
    tasks.add("reminder", "b", due=clock.t + timedelta(minutes=1))
    clock.advance(minutes=2)
    assert len(sched.tick()) == 2 and q.qsize() == 2  # the in-app events still went out


def test_works_without_any_notifier(tmp_path):
    tasks, bus, _, clock, _ = setup(tmp_path)
    sched = ReminderScheduler(tasks, bus, None, clock=clock)
    tasks.add("reminder", "x", due=clock.t + timedelta(minutes=1))
    clock.advance(minutes=2)
    assert len(sched.tick()) == 1


def test_two_schedulers_can_never_double_fire(tmp_path):
    """Even two processes sharing the database: the atomic claim lets exactly one fire it."""
    tasks, bus, s1, clock, n1 = setup(tmp_path)
    n2 = FakeNotifier()
    s2 = ReminderScheduler(tasks, bus, n2, clock=clock)
    tasks.add("reminder", "x", due=clock.t + timedelta(minutes=1))
    clock.advance(minutes=2)
    assert len(s1.tick()) + len(s2.tick()) == 1 and len(n1.sent) + len(n2.sent) == 1


def test_the_running_loop_fires_reminders_in_real_time(tmp_path):
    async def go():
        path = tmp_path / "j.db"
        init_db(path)
        from jarvis.core.timeutil import utcnow

        tasks = TaskService(Database(path))  # the real clock
        bus = EventBus()
        sched = ReminderScheduler(tasks, bus, None, poll_seconds=0.2)
        q = bus.subscribe()
        tasks.add("reminder", "real time", due=utcnow() + timedelta(seconds=1))
        runner = asyncio.create_task(sched.run())
        try:
            event = await asyncio.wait_for(q.get(), timeout=6)
        finally:
            runner.cancel()
            with pytest.raises(asyncio.CancelledError):
                await runner
        assert event["task"]["title"] == "real time" and sched.running is False

    asyncio.run(go())


def test_a_crash_inside_a_tick_does_not_kill_the_loop(tmp_path):
    async def go():
        tasks, bus, sched, clock, _ = setup(tmp_path)
        sched._poll = 0.05
        calls = {"n": 0}
        real = sched.tick

        def flaky():
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("boom")
            return real()

        sched.tick = flaky
        runner = asyncio.create_task(sched.run())
        await asyncio.sleep(0.3)
        runner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await runner
        assert calls["n"] >= 3  # it kept going after the exception

    asyncio.run(go())


# ============================================================================== event bus
def test_bus_delivers_to_every_subscriber_and_counts():
    async def go():
        bus = EventBus()
        assert bus.publish({"x": 1}) == 0  # nobody listening: fine
        a, b = bus.subscribe(), bus.subscribe()
        assert bus.subscribers == 2 and bus.publish({"x": 2}) == 2
        assert a.get_nowait() == b.get_nowait() == {"x": 2}
        bus.unsubscribe(a)
        assert bus.publish({"x": 3}) == 1 and a.empty()
        bus.unsubscribe(a)  # twice is harmless

    asyncio.run(go())


def test_a_stuck_window_cannot_block_others_and_loses_only_its_oldest():
    async def go():
        bus = EventBus(queue_size=2)
        stuck, healthy = bus.subscribe(), bus.subscribe()
        for i in range(5):
            bus.publish({"n": i})
            healthy.get_nowait()  # this one keeps up
        assert [stuck.get_nowait()["n"] for _ in range(2)] == [3, 4]  # newest survived

    asyncio.run(go())


# ========================================================================= notifications
def test_the_toast_gets_its_text_through_the_environment_never_the_script(monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["env"] = cmd, kw["env"]
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(toast_module.subprocess, "run", fake_run)
    monkeypatch.setattr(WindowsToaster, "supported", staticmethod(lambda: True))
    nasty = "x'; Remove-Item C:\\* -Recurse #  $(Get-Date) <b>&amp;"
    t = WindowsToaster()
    assert t.send("JARVIS", nasty) is True
    assert nasty not in " ".join(seen["cmd"]) and "-EncodedCommand" in seen["cmd"]  # not in the command line at all
    assert seen["env"]["JARVIS_TOAST_BODY"] == nasty and seen["env"]["JARVIS_TOAST_TITLE"] == "JARVIS"
    assert t.last["ok"] is True and t.last["error"] is None


def test_toast_failure_and_timeout_are_recorded_honestly(monkeypatch):
    monkeypatch.setattr(WindowsToaster, "supported", staticmethod(lambda: True))
    monkeypatch.setattr(toast_module.subprocess, "run", lambda c, **k: subprocess.CompletedProcess(c, 1, "", "Access denied\nmore"))
    t = WindowsToaster()
    assert t.send("a", "b") is False and t.last == {"ok": False, "at": t.last["at"], "error": "Access denied"}

    def hang(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(toast_module.subprocess, "run", hang)
    assert t.send("a", "b") is False and "TimeoutExpired" in t.last["error"]


def test_toast_is_off_when_unsupported_or_disabled(monkeypatch):
    calls = []
    monkeypatch.setattr(toast_module.subprocess, "run", lambda *a, **k: calls.append(1))
    monkeypatch.setattr(WindowsToaster, "supported", staticmethod(lambda: False))
    t = WindowsToaster()
    t.notify("a", "b")
    assert t.send("a", "b") is False and calls == [] and "not available" in t.last["error"]
    monkeypatch.setattr(WindowsToaster, "supported", staticmethod(lambda: True))
    off = WindowsToaster(enabled=False)
    off.notify("a", "b")
    assert off.active is False and calls == []


def test_notify_does_not_block_the_caller(monkeypatch):
    import threading

    release, started = threading.Event(), threading.Event()
    monkeypatch.setattr(WindowsToaster, "supported", staticmethod(lambda: True))

    def slow(cmd, **kw):
        started.set()
        release.wait(5)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(toast_module.subprocess, "run", slow)
    t = WindowsToaster()
    t.notify("a", "b")  # returns immediately although the "toast" is still running
    assert started.wait(2) and t.last["ok"] is None
    release.set()


@pytest.mark.skipif(os.environ.get("JARVIS_TEST_REAL_TOAST") != "1", reason="shows a real notification; run with JARVIS_TEST_REAL_TOAST=1")
def test_a_real_windows_toast_can_be_shown():
    t = WindowsToaster()
    assert t.send("JARVIS test", "If you can read this, Windows notifications work.") is True


# ============================================================================ conversations
def store(tmp_path):
    path = tmp_path / "j.db"
    init_db(path)
    return ConversationStore(Database(path), Clock())


def test_a_conversation_is_created_with_its_first_message(tmp_path):
    s = store(tmp_path)
    s.save_message("conv-0001", "msg-0001", "user", "What is the capital of France?")
    s.save_message("conv-0001", "msg-0002", "assistant", "Paris.")
    c = s.get("conv-0001")
    assert c["title"] == "What is the capital of France?"
    assert [(m["role"], m["content"], m["status"]) for m in c["messages"]] == [("user", "What is the capital of France?", "done"), ("assistant", "Paris.", "done")]


def test_long_first_messages_make_short_titles(tmp_path):
    s = store(tmp_path)
    s.save_message("conv-0001", "msg-0001", "user", "word " * 30)
    assert len(s.get("conv-0001")["title"]) == 44 and s.get("conv-0001")["title"].endswith("…")


def test_saving_the_same_message_again_updates_it(tmp_path):
    s = store(tmp_path)
    s.save_message("conv-0001", "msg-0001", "user", "hi")
    s.save_message("conv-0001", "msg-0002", "assistant", "partial", status="stopped")
    s.save_message("conv-0001", "msg-0002", "assistant", "partial and then the rest", status="done")
    msgs = s.get("conv-0001")["messages"]
    assert len(msgs) == 2 and msgs[1]["content"] == "partial and then the rest" and msgs[1]["status"] == "done"


def test_a_message_id_from_another_conversation_cannot_overwrite(tmp_path):
    s = store(tmp_path)
    s.save_message("conv-0001", "msg-0001", "user", "mine")
    s.save_message("conv-0002", "msg-0001", "user", "hijack")  # same message id, different conversation
    assert s.get("conv-0001")["messages"][0]["content"] == "mine"


def test_summaries_are_newest_first_and_skip_empty_conversations(tmp_path):
    s = store(tmp_path)
    s.save_message("conv-0001", "msg-0001", "user", "older")
    s._clock.advance(minutes=1)
    s.save_message("conv-0002", "msg-0002", "user", "newer")
    s.save_message("conv-0002", "msg-0003", "assistant", "reply")
    assert [(c["title"], c["message_count"]) for c in s.summaries()] == [("newer", 2), ("older", 1)]


def test_messages_come_back_in_the_order_they_were_written(tmp_path):
    s = store(tmp_path)
    for i in range(10):
        s.save_message("conv-0001", f"msg-{i:04d}", "user" if i % 2 == 0 else "assistant", f"m{i}")
    assert [m["content"] for m in s.get("conv-0001")["messages"]] == [f"m{i}" for i in range(10)]
    assert [m["content"] for m in s.recent_messages("conv-0001", 3)] == ["m7", "m8", "m9"]


def test_error_messages_are_not_fed_back_as_context(tmp_path):
    s = store(tmp_path)
    s.save_message("conv-0001", "msg-0001", "user", "hi")
    s.save_message("conv-0001", "msg-0002", "assistant", "oops", status="error")
    assert [m["content"] for m in s.recent_messages("conv-0001")] == ["hi"]


def test_rename_delete_and_delete_all(tmp_path):
    s = store(tmp_path)
    s.save_message("conv-0001", "msg-0001", "user", "one")
    s.save_message("conv-0002", "msg-0002", "user", "two")
    assert s.rename("conv-0001", "  Trip   plans ")["title"] == "Trip plans"
    with pytest.raises(InvalidInputError):
        s.rename("conv-0001", "  ")
    with pytest.raises(NotFoundError):
        s.rename("conv-9999", "x")
    assert s.delete("conv-0001") is True and s.delete("conv-0001") is False
    with pytest.raises(NotFoundError):
        s.get("conv-0001")
    assert s.delete_all() == 1 and s.summaries() == [] and s.count() == 0


@pytest.mark.parametrize("bad", ["short", "has space in it", "../../etc/passwd", "x" * 65, "ünïcode-id-123", ""])
def test_ids_are_validated(tmp_path, bad):
    s = store(tmp_path)
    with pytest.raises(InvalidInputError):
        s.save_message(bad, "msg-0001", "user", "x")
    with pytest.raises(InvalidInputError):
        s.save_message("conv-0001", bad, "user", "x")


def test_invalid_role_or_status_is_refused(tmp_path):
    s = store(tmp_path)
    with pytest.raises(InvalidInputError):
        s.save_message("conv-0001", "msg-0001", "system", "x")
    with pytest.raises(InvalidInputError):
        s.save_message("conv-0001", "msg-0001", "user", "x", status="weird")


def test_conversations_survive_a_restart(tmp_path):
    first = store(tmp_path)
    first.save_message("conv-0001", "msg-0001", "user", "remember me")
    second = ConversationStore(Database(tmp_path / "j.db"))
    assert second.get("conv-0001")["messages"][0]["content"] == "remember me"
