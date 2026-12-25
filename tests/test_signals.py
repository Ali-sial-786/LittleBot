"""littlebot/app/signals.py: SIGTERM and Ctrl-C are heard whatever the main thread is doing. (Tests run on it.)"""

from __future__ import annotations

import os
import signal
import threading

import pytest

from littlebot.app.signals import EndSignals

pytestmark = pytest.mark.skipif(os.name == "nt", reason="needs POSIX signals")


class Heard:
    def __init__(self) -> None:
        self.what: list[str] = []
        self.now = threading.Event()

    def __call__(self, why: str) -> None:
        self.what.append(why)
        self.now.set()


@pytest.fixture
def heard():
    h = Heard()
    ends = EndSignals(h)
    h.ends = ends
    yield h
    ends.close()


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_a_signal_is_heard(heard, sig):
    os.kill(os.getpid(), sig)
    assert heard.now.wait(5) and heard.what == [f"signal {int(sig)}"]


def test_a_signal_that_the_main_thread_never_gets(heard):
    """What a main thread that is about to wait for good is like: another thread catches the signal, and Python's own
    handler would run only once the main thread goes on."""
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    try:
        os.kill(os.getpid(), signal.SIGTERM)
        assert heard.now.wait(5) and heard.what == ["signal 15"]
    finally:
        signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM})


def test_a_signal_in_the_middle_of_a_lock():
    """A handler on the main thread would wait here for a lock that the main thread itself has."""
    lock, done = threading.Lock(), threading.Event()

    def then(_why: str) -> None:
        with lock:
            done.set()

    ends = EndSignals(then)
    try:
        with lock:
            os.kill(os.getpid(), signal.SIGTERM)
            assert not done.wait(0.1)
        assert done.wait(5)
    finally:
        ends.close()


def test_one_that_goes_wrong_does_not_make_it_deaf(caplog):
    done = threading.Event()

    def then(why: str) -> None:
        if why == "signal 2":
            raise RuntimeError("no")
        done.set()

    ends = EndSignals(then)
    try:
        os.kill(os.getpid(), signal.SIGINT)
        os.kill(os.getpid(), signal.SIGTERM)
        assert done.wait(5) and "signal 2 went wrong" in caplog.text
    finally:
        ends.close()


def test_afterwards_everything_is_as_before():
    before = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    fd = signal.set_wakeup_fd(-1)
    signal.set_wakeup_fd(fd)
    ends = EndSignals(lambda _why: None)
    assert signal.getsignal(signal.SIGTERM) != before[signal.SIGTERM]
    ends.close()
    ends.close()
    assert {s: signal.getsignal(s) for s in before} == before
    now = signal.set_wakeup_fd(-1)
    signal.set_wakeup_fd(now)
    assert now == fd and not [t for t in threading.enumerate() if t.name == "signals"]


def test_what_came_before_the_end_is_done_before_it():
    """main() asks what the end is to mean only after close(): a SIGTERM counts even in the last moment."""
    what = Heard()
    ends = EndSignals(what)
    os.kill(os.getpid(), signal.SIGTERM)
    ends.close()
    assert what.what == ["signal 15"]


def test_on_another_thread_it_does_nothing():
    before, made = signal.getsignal(signal.SIGTERM), []
    t = threading.Thread(target=lambda: made.append(EndSignals(lambda _why: None)))
    t.start()
    t.join(5)
    assert len(made) == 1 and signal.getsignal(signal.SIGTERM) == before
    made[0].close()
