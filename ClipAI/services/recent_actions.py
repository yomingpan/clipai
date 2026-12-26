from __future__ import annotations

from ClipAI.core.models import EntryActionRef


class RecentActionHistory:
    def __init__(self, refs: tuple[EntryActionRef, ...] = ()) -> None:
        unique: list[EntryActionRef] = []
        for ref in refs:
            if any(item.action_id == ref.action_id for item in unique):
                continue
            unique.append(ref)
        self._refs = tuple(unique[:3])

    @property
    def refs(self) -> tuple[EntryActionRef, ...]:
        return self._refs

    def record(self, ref: EntryActionRef) -> tuple[EntryActionRef, ...]:
        for index, item in enumerate(self._refs):
            if item.action_id == ref.action_id:
                self._refs = (*self._refs[:index], ref, *self._refs[index + 1:])
                break
        else:
            self._refs = (ref, *self._refs[:2])
        return self._refs
