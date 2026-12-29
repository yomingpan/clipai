from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

from ClipAI.core.errors import PASTE_FAILURE_MESSAGES, PasteFailure
from ClipAI.core.models import InlineOrigin, InterruptibleOperationRef, OutputActionKind, OutputOperationIntent, OutputOperationResult, PasteOutcome, UserFacingError, WorkflowOrigin
from ClipAI.core.ports import OperationHandle, OperationTracker, OutputOperationPresenter
from ClipAI.services.user_control import InterruptibleOperationLease, UserControlCoordinator

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _ActiveOutputOperation:
    intent: OutputOperationIntent
    handle: OperationHandle | None
    lease: InterruptibleOperationLease | None
    registration_failed: bool = False


class OutputOperationCoordinator:
    """Own output identity, terminal acknowledgement, tracker, and interruption lease."""

    def __init__(self, presenter: OutputOperationPresenter, tracker: OperationTracker | None = None) -> None:
        self._presenter = presenter
        self._tracker = tracker
        self._user_control: UserControlCoordinator | None = None
        self._active: dict[tuple[str, str], _ActiveOutputOperation] = {}
        self._latest_paste_id: str | None = None
        self._lock = threading.RLock()

    def bind_user_control(self, user_control: UserControlCoordinator) -> None:
        self._user_control = user_control

    def begin(self, intent: OutputOperationIntent, *, retain_on_failure: bool = False) -> None:
        tracker_kind = "tts" if intent.kind == "speech" else intent.kind
        key = (intent.workflow_id, intent.kind)
        record = _ActiveOutputOperation(intent, None, None)
        pending_attempted = False
        installed = False
        with self._lock:
            previous = self._active.get(key)
            if intent.kind == "paste":
                self._latest_paste_id = intent.operation_id
        try:
            if self._tracker is not None:
                record = _ActiveOutputOperation(
                    intent, self._tracker.start(f"{tracker_kind}:{intent.operation_id}", tracker_kind), None
                )
            if self._user_control is not None and not isinstance(intent.origin, InlineOrigin):
                lease = self._user_control.begin(InterruptibleOperationRef(
                    intent.operation_id,
                    intent.kind,
                    workflow_id=intent.workflow_id,
                    surface_id=intent.workflow_id if intent.workflow_id != "global" else "",
                ))
                record = _ActiveOutputOperation(intent, record.handle, lease)
            with self._lock:
                if self._active.get(key) is not previous:
                    raise RuntimeError("Output operation changed during registration")
                self._active[key] = record
                installed = True
            self._release(previous, "cancelled")
            if not isinstance(intent.origin, InlineOrigin):
                pending_attempted = True
                self._presenter.present_output_operation(
                    OutputOperationResult(intent.operation_id, intent.workflow_id, intent.kind, "pending")
                )
        except BaseException as error:
            displaced = None
            with self._lock:
                current = self._active.get(key)
                owns_slot = current is record if installed else current is previous
                if owns_slot and (retain_on_failure or pending_attempted):
                    self._active[key] = _ActiveOutputOperation(intent, None, None, registration_failed=True)
                    if not installed:
                        displaced = previous
                elif installed and owns_slot:
                    self._active.pop(key)
            for released, state in ((record if not installed or owns_slot else None, "failed"), (displaced, "cancelled")):
                try:
                    self._release(released, state)
                except BaseException:
                    logger.exception("Output registration rollback failed for %s", intent.operation_id)
            if owns_slot and pending_attempted and not retain_on_failure:
                try:
                    self.fail(intent, error)
                except BaseException:
                    logger.exception("Output registration failure feedback failed for %s", intent.operation_id)
            raise

    def present_paste_rejection(self, result: OutputOperationResult) -> None:
        """Project a rejected request which never held output resources."""
        self._presenter.present_output_operation(result)

    def is_latest_paste(self, operation_id: str) -> bool:
        """Late settlement may release resources but must skip Paste recovery."""
        with self._lock:
            return self._latest_paste_id == operation_id

    def discard_failed_paste_registration(self, workflow_id: str) -> None:
        with self._lock:
            key = (workflow_id, "paste")
            record = self._active.get(key)
            if record is not None and record.registration_failed:
                self._active.pop(key)

    def settle(self, result: OutputOperationResult) -> bool:
        if result.state == "pending":
            raise ValueError("pending output-operation state belongs to begin()")
        key = (result.workflow_id, result.kind)
        with self._lock:
            record = self._active.get(key)
            if record is None or record.intent.operation_id != result.operation_id:
                return False
            self._active.pop(key, None)
        release_error: BaseException | None = None
        try:
            self._release(record, result.state)
        except BaseException as exc:
            release_error = exc
        if not isinstance(record.intent.origin, InlineOrigin):
            self._presenter.present_output_operation(result)
        if release_error is not None:
            raise release_error
        return True

    def active_intent(
        self,
        operation_id: str,
        workflow_id: str,
        kind: OutputActionKind,
    ) -> OutputOperationIntent | None:
        with self._lock:
            record = self._active.get((workflow_id, kind))
            if record is None or record.intent.operation_id != operation_id:
                return None
            return record.intent

    def fail(self, intent: OutputOperationIntent, error: BaseException) -> bool:
        if intent.kind == "paste" and not isinstance(error, PasteFailure):
            error = PasteFailure("unknown", PASTE_FAILURE_MESSAGES["unknown"])
        reason = (
            error.reason
            if intent.kind == "paste" and isinstance(error, PasteFailure)
            else None
        )
        return self.settle(OutputOperationResult(
            intent.operation_id,
            intent.workflow_id,
            intent.kind,
            "failed",
            UserFacingError(str(error), "Try again or open diagnostics if the problem continues."),
            reason=reason,
        ))

    def cancel_operation(self, operation_id: str) -> OutputOperationIntent | None:
        with self._lock:
            record = next((value for value in self._active.values() if value.intent.operation_id == operation_id), None)
        if record is None:
            return None
        self.settle(OutputOperationResult(operation_id, record.intent.workflow_id, record.intent.kind, "cancelled"))
        return record.intent

    def cancel_all(self, *, exclude_operation_ids: frozenset[str] = frozenset()) -> tuple[OutputOperationIntent, ...]:
        with self._lock:
            records = tuple(record for record in self._active.values() if record.intent.operation_id not in exclude_operation_ids)
        first_error: BaseException | None = None
        for record in records:
            try:
                self.settle(OutputOperationResult(
                    record.intent.operation_id,
                    record.intent.workflow_id,
                    record.intent.kind,
                    "cancelled",
                ))
            except BaseException as exc:
                first_error = first_error or exc
        if first_error is not None:
            raise first_error
        return tuple(record.intent for record in records)

    @staticmethod
    def _release(record: _ActiveOutputOperation | None, state: str) -> None:
        if record is None:
            return
        try:
            if record.handle is not None:
                if state in {"succeeded", "dispatched_unconfirmed"}:
                    record.handle.succeed()
                elif state in {"failed", "cleanup_failed"}:
                    record.handle.fail()
                else:
                    record.handle.cancel()
        finally:
            if record.lease is not None:
                record.lease.finish()


def paste_outcome_result(intent: OutputOperationIntent, outcome: PasteOutcome) -> OutputOperationResult:
    if intent.kind != "paste":
        raise ValueError("Paste outcome requires a Paste Operation intent")
    if outcome.state == "failed" or outcome.needs_review:
        suggestion = (
            "請核對原欄位。" if outcome.needs_review
            else "Try again or open diagnostics if the problem continues."
        )
        return OutputOperationResult(
            intent.operation_id,
            intent.workflow_id,
            "paste",
            "failed",
            UserFacingError(outcome.message, suggestion),
            reason=outcome.reason,
            origin=intent.origin,
        )
    return OutputOperationResult(
        intent.operation_id,
        intent.workflow_id,
        "paste",
        outcome.state,
        message=outcome.message,
        reason=outcome.reason,
        origin=intent.origin,
    )


def should_recover_paste_to_clipboard(intent: OutputOperationIntent, outcome: PasteOutcome) -> bool:
    return (
        bool(intent.text)
        and not isinstance(intent.origin, InlineOrigin)
        and not (isinstance(intent.origin, WorkflowOrigin) and intent.origin.direct_step_id)
        and outcome.state in {"failed", "cancelled"}
        and outcome.delivery == "not_dispatched"
        and outcome.cleanup in {"not_required", "restored"}
        and outcome.reason != "another_paste_active"
    )
