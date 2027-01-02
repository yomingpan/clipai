import gc


class UiThreadGarbageCollector:
    """Schedule cyclic collection from the Tk event loop."""

    def __init__(self) -> None:
        self._was_enabled: bool | None = None

    def install(self) -> None:
        if self._was_enabled is not None:
            return
        self._was_enabled = gc.isenabled()
        gc.disable()

    def collect_if_due(self) -> None:
        if self._was_enabled is None:
            return
        counts = gc.get_count()
        thresholds = gc.get_threshold()
        for generation in (2, 1, 0):
            threshold = thresholds[generation]
            if threshold > 0 and counts[generation] > threshold:
                gc.collect(generation)
                return

    def uninstall(self) -> None:
        if self._was_enabled is None:
            return
        if self._was_enabled:
            gc.enable()
        else:
            gc.disable()
        self._was_enabled = None
