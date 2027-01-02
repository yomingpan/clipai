import gc
import threading

import pytest

from ClipAI.ui.ui_thread_gc import UiThreadGarbageCollector


@pytest.fixture(autouse=True)
def restore_gc_settings():
    was_enabled = gc.isenabled()
    thresholds = gc.get_threshold()
    try:
        yield
    finally:
        gc.set_threshold(*thresholds)
        if was_enabled:
            gc.enable()
        else:
            gc.disable()


def test_cyclic_garbage_is_finalized_only_on_the_collecting_thread():
    finalized_on = []
    allocations = []

    class CyclicGarbage:
        def __init__(self):
            self.cycle = self

        def __del__(self):
            finalized_on.append(threading.current_thread().name)

    def allocate_on_worker():
        CyclicGarbage()
        # Keep the tracked allocations alive so the count remains above threshold.
        allocations.extend([] for _ in range(2000))

    collector = UiThreadGarbageCollector()
    gc.enable()
    gc.collect()
    gc.set_threshold(1, 1, 1)
    collector.install()
    try:
        worker = threading.Thread(target=allocate_on_worker, name="worker")
        worker.start()
        worker.join()
        assert finalized_on == []

        for _ in range(3):
            collector.collect_if_due()
            if finalized_on:
                break
        assert finalized_on == [threading.current_thread().name]
    finally:
        collector.uninstall()


def test_uninstall_restores_automatic_collection():
    gc.enable()
    collector = UiThreadGarbageCollector()

    collector.install()
    try:
        assert not gc.isenabled()
    finally:
        collector.uninstall()

    assert gc.isenabled()
