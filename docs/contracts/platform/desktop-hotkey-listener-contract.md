# Platform Desktop Hotkey Listener Contract

## Intent

`ClipAI/platform/hotkey.py` translates physical desktop keyboard input into an
ordered stream of typed Shortcut lifecycle facts. Its quality standard is
predictable user intent: uncertain or stale physical state must never cause an
unrelated Action.

## Boundary and ownership

The platform hotkey module owns:

- key normalization and registered binding matching;
- current Modifier Context and pressed physical keys;
- one distinct `ShortcutPressId` per complete binding match;
- the 500 ms short/long threshold and timer validation;
- stale physical-state recovery;
- OS listener and timer shutdown;
- observation leases for guide key visualization.

It does not resolve Actions, providers, prompts, output routes, UI, guide
quarantine, speech composition, or Workflow policy.

## Canonical lifecycle

A Shortcut Press begins when a complete registered binding first matches. It
ends when every non-modifier function key for that binding is released or when
the physical operation is cancelled. Keeping Ctrl, Alt, or Shift held does not
extend the identity and does not cause a later function-key press to reuse it.

The registrar accepts one callback:

```python
on_event(event: ShortcutInputEvent)
```

The ordered union contains:

- `ShortcutKeyStateChanged(pressed_keys)` — observational key state;
- `ShortcutPressStarted(press_id, shortcut_id)`;
- `ShortcutPressInvoked(press_id, shortcut_id, press_type)` where press type is
  only `short` or `long`;
- `ShortcutPressEnded(press_id, shortcut_id, outcome)` where outcome is
  `released` or `cancelled`;
- `ShortcutAttemptRejected()`;
- `InterruptionRequested(scope)` where scope is `current` or `all`.

There is no `long_release`, generic `cancel`, or Escape value in the Shortcut
Press type.

## Timing and ordering

- Short invoke occurs on non-modifier function-key release, immediately before
  `ShortcutPressEnded(..., "released")`.
- Long invoke occurs when the 500 ms threshold is reached. Function-key release
  later emits only the terminal fact.
- Releasing a modifier before the function key does not invoke or end the
  Shortcut Press.
- Every long timer captures and validates its exact `ShortcutPressId`.
- Q speech composition and its Action key are independent, overlapping
  Shortcut Presses with different identities.
- Escape emits `current` immediately and `all` at the long threshold. It never
  emits Shortcut Press lifecycle facts.
- An active Inline interaction or unpinned foreground Popup may claim physical
  Escape. The native filter suppresses only an unmodified key-down and its
  matching key-up; Ctrl, Alt, Shift, and Windows key chords pass through.
- The Windows hook derives printable Ctrl+Alt ownership from unique effective
  shortcut bindings. It requires Ctrl and left Alt down, Shift, Right Alt
  and Windows up, and a fresh top-row digit, letter or OEM keydown.
  Only the trigger's down, repeats and matching up are consumed. The Alt
  menu mask is sent once per claim. An already-held or passed-through
  trigger stays passive until released, including when modifiers arrive
  late. Numpad, injected events, unrelated bindings and reserved modifier
  combinations retain native handling. The semantic queue gets one down
  and up, and uses the native owner even if modifiers have already changed.
- Configured direct-output Actions snapshot their original editor on the
  first owned trigger. An absent snapshot does not authorize a later
  external editor. Paste capability admission and the single clipboard
  transaction remain independent from shortcut ownership.

## Observation lease

`observe()` atomically:

1. enables `ShortcutKeyStateChanged` delivery;
2. returns `ShortcutObservationSnapshot` containing current pressed keys and
   active Shortcut Press references.

Closing the lease stops observational key-state events. Started, invoked, and
terminal lifecycle facts are never suppressed by observation state.

## Recovery and shutdown

Windows OEM punctuation uses a stable VK-derived token before translated
character text, just as letters, digits and grave do. Shift/layout changes
between down and up must release the same owned key. Normalization and the
physical-state reader share one OEM mapping, so a missed punctuation release
can be recovered on the next physical press. A genuinely held punctuation key
still blocks solo Right Alt and exact Left Alt; recovery never fabricates intent.
The regression matrix runs with the production Right Alt binding enabled.

Before matching a normalized non-injected key-down, the module reconciles
owned pressed tokens with physical Windows state. Owned tokens are registered
binding tokens, modifiers, Escape and Panel digits; ordinary unbound global
typing is never retained as shortcut state. Tokens explicitly reported released
are stale; unknown state is preserved only for owned tokens. Each affected
active Shortcut Press emits one `ShortcutPressEnded(..., "cancelled")`. The
revealing key may then participate in a fresh match, but stale recovery alone
does not produce a rejected-attempt event.

For a trigger consumed by the Windows low-level hook, asynchronous physical
key polling may read released while the hook is still delivering held key-down
events. The registrar identifies such trigger tokens to the same dispatcher;
their active hold ends on the ordered hook release, not a contradictory poll.
Repeated key-downs cannot restart its timer. If the chord's modifiers become
stale or are gone before a later key-down, recovery clears a suppressed trigger
whose release was missed and cancels the affected press. This is adapter
metadata, not a second press-state owner.

`stop()` is idempotent and completely silent. It cancels timers, clears state
and observers, stops the OS listener, and prevents keyboard or timer callbacks
from emitting late facts.

Injected events never mutate physical state or emit facts.

## User trust red lines

When state is uncertain, priority is:

1. avoid unintended Actions;
2. cancel ambiguous active presses explicitly;
3. restore a clean physical state for the next real press;
4. avoid guessing intent.

## Tests

- `tests/platform/test_hotkey.py`
- `tests/platform/test_hotkey_edge_cases.py`
- `tests/platform/test_shortcut_press_lifecycle.py`
- `tests/app/test_hotkey_shortcut_recovery.py`
- `tests/app/test_runtime_shortcut_guide.py`

These cover normalization, short/long ordering, modifier-first release, unique
identities under held modifiers, overlapping speech composition, stale
cancellation, timer races, observation leases, Escape separation, shutdown,
and the guide-close regression.

## Unified Entry Panel modifier hold

The listener owns one generic exact-modifier hold candidate for `Alt` alone.
Pressing Alt with no other held key starts an identity-scoped 500 ms deadline.
Releasing Alt, pressing another modifier, or pressing a non-modifier before the
deadline cancels only that candidate; an ordinary registered direct shortcut
continues through its existing Shortcut Press lifecycle.

At the deadline the listener must recheck the same hold identity and its
listener-owned exact-Alt state before emitting `OpenUnifiedEntryPanel`.
Windows physical-key polling remains recovery-only because it can return a
false negative while the low-level keyboard hook processes Alt. Once opened
while Alt remains held, top-row and numpad digits are claimed for typed Panel digit commands
and must not also create ordinary direct Shortcut Presses. The claim ends when
Alt is released; adding another modifier after the Panel opened does not allow a
digit to double-dispatch as a direct Shortcut Press.

Repeated exact holds while a Panel is already open emit an open/raise intent;
runtime decides whether to reuse the current lifecycle. Windows Alt auto-repeat
key-downs belong to the current physical hold and must not start a second timer
or open intent. When the Panel lifecycle consumes and ends that hold, runtime
settles the exact hold identity through `ShortcutInput`; only a matching active
identity may clear listener state for a fresh physical hold after a missed OS
release. Stale timers, injected events, shutdown and recovered pressed-state
cannot emit a late open or digit.
The listener never knows Panel category or Action IDs.

## Notepad access keys during direct English translation

The Windows filter snapshots the foreground editor on the first consumed
2 keydown. The short English invocation retains that source. Only direct mode waits for that editor.
Runtime schedules the check off the hook and UI threads and drops superseded
results. The Windows adapter waits 75 ms for delayed Alt navigation. It may post
one Escape pair to the same window's focused InputSiteWindowClass only after
observing at least five small visible WinUI popup bridges on its thread.
This is a heuristic for Notepad KeyTips. It never activates a window or sends a
global Escape. A different source, changed native selection bounds during the
wait, cancellation or timeout stops dispatch. Normal selection and paste
validation still apply after focus returns.

## UI Automation selection replacement

The direct-output preference also permits a single-line selection replacement
through the shared Windows Ctrl+V transaction when native capture is
unavailable. The bounded UIA worker must find an explicitly writable Edit
in the original focused window, reject protected controls, and prove a
single selected range in a bounded single-line document. At dispatch it
must find the same control, range, selected text and document fingerprint.
There is no focus repair in this route. The paste operation stages only
plain text with its ownership marker, rechecks the external visit and
clipboard sequence, and sends only Ctrl+V. It cannot report confirmed
delivery or guarantee the receiving editor's Undo behavior.

This adapter admits selection replacement only. Multiline, unsupported
or read-only fields and unresolved evidence fall back to preview. OCR
insertion still requires the verified native caret. Existing native and
Word policies remain in place. Testing the shortcut with a disposable
draft is sufficient to exercise this route; no PID or fixture flag is needed.
