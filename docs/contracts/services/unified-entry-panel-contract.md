# Unified Entry Panel Contract

## Purpose

The Unified Entry Panel is a short-lived launcher for Actions and the explicit contextual-question intent. It is not a Workflow,
chat, result Popup, shortcut catalog or execution pipeline. It presents recent
successful Action references and a configuration-backed information hierarchy,
then requests admission through the existing Workflow runtime.

## State ownership

- `EntryPanelCoordinator` owns the immutable projection: page stack, detailed
  versus compact density, focused candidate, disabled candidates,
  per-option pending projection and transient message. It receives the
  saved density from `UserPreferencesCoordinator` at composition time; the
  existing user-preferences lifecycle persists later density changes.
- `EntryPanelRuntimeModule` owns the one live Panel lifecycle ID, captured source
  reference, open-time preparation scheduling/cancellation, frozen
  `PreparedInput` and the transition to Workflow admission.
- `UnifiedEntryPanelDialog` owns only toolkit widgets, focus evidence, placement,
  hide-before-destroy teardown and mechanical rendering. Header dragging reuses
  the UI-layer window drag controller; every semantic user operation emits a
  typed command.
- `EntryPanelCatalog` owns validated presentation metadata：category slot/ID、
  flagship limit、candidate uniqueness 與 existing `action_id + press_type`
  membership，並提供其 lookup indexes。Canonical config adapter 提供 IA shape；
  active Action Language Pack 提供 exact candidate `label/description`；app
  composition 只在兩者完整吻合後建立 catalog。Recent replay lookup 是獨立的
  presentation seam：分類內 reference 沿用 candidate copy，分類外但合法的 press
  variant 使用 active pack 已編譯的 Action name 與 feedback `helps`；它不會把該
  variant 加進 category browse topology。未知或已移除的 recent reference 會被忽略。
- `RecentActionHistory` owns up to three unique Action references in shortcut order.

## Legal lifecycle

```text
closed → open(root) → browsing a category/density toggle
       → preparing(preparation_id) → ready(frozen input)
                    → failed → explicit retry(same source, new preparation_id)
                    → rejected/blocked → ready(previous page)
                    → admitted → closed
```

Opening is the explicit intent that authorizes input preparation; rendering,
focus, navigation and density changes never imply Action execution. While
preparing, otherwise-capable Actions remain enabled in the capability projection
but carry `pending=True`; both the pure coordinator and UI intent adapter reject
their invocation. A real policy or input incompatibility takes precedence,
projects `enabled=False` with its authoritative reason, and is the only red
disabled state. A close invalidates the preparation identity.
Only a completion matching both Panel lifecycle ID and preparation ID may publish
the frozen input. Action selection resolves only that immutable bundle and never
reads selection, clipboard or foreground state.

External Inline Dictation can transfer its canonical transcript after the
matching capture settles. The transcript is the entire prepared input. It
supports text Actions and the contextual question entry without a new source
probe.

`Esc` always emits `CloseEntryPanel`, immediately closes any page and cancels
matching preparation. `EntryPanelBack` is a distinct typed intent: the left
header control and `Ctrl+Z` navigate More → scene → root; Back at root is a
no-op and never closes. Navigation preserves Panel lifecycle, source preview,
density, pending/error projection and frozen input.

The close control uses the same subdued × icon as the result Popup and retains
the “Esc 關閉” tooltip. The Back control remains a distinct, subdued navigation
action; icon styling does not change either typed intent or key binding.

The Panel closes only after `ActionStartAdmission.accepted`. A rejected or
blocked admission keeps the same Panel and projects the authoritative reason.
An accepted admission identifies its Workflow. Runtime registers a visual
replacement with both Panel and Workflow identities before the first Workflow
projection; a stale or unrelated projection cannot consume it.

`PrimarySurfaceHost` retains one native shell while the result view is built
off-slot and then identity-matched into the mounted content slot. Mount failure
keeps the same Panel mounted; the Panel view is closed only after `replace()`
succeeds. If admission reuses an existing Popup, its
unmounted view is updated and remounted without changing shell geometry.
`PopupBounds` stores physical screen position with toolkit-logical width/height;
physical widget dimensions must not be fed back as logical geometry. This is
presentation actuation only and does not merge Panel navigation with
`PopupControl` or Workflow state.

## Input source

- A foreground Workflow Popup freezes its explicit semantic selection or
  canonical displayed content before the Panel takes focus; no clipboard read
  occurs.
- Otherwise the Panel captures one opaque external-window reference at open.
  After the Panel is projected, preparation restores and validates that exact
  target and captures every supported input fact through the existing
  `InputResolver`. Source-bound read-only UIA runs while modifiers may remain
  held; only an authorized compatibility Copy path waits for release. Preparation
  then confirms the same target still owns
  foreground. Confirmation may wait within a bounded, cancellation-aware window
  for the exact target to recover from an IME transient. Expiry fails closed and
  does not automatically repeat selection capture.
- While an external source is preparing, the Panel is visible without activation
  and projection updates must not request toolkit focus. It may request focus only
  after preparation settles or through a later explicit user interaction.
- Failure does not substitute the current foreground window or a later clipboard
  value.
- `PreparedInput` resolves the already frozen `InputDocument` for the
  selected Action's `InputMode`; it enters Workflow admission through
  `InputTarget`, so neither runtime selection nor `ActionExecutor` captures a
  second time.
- A workflow-result document keeps its captured `workflow_id + step_id` through
  final admission. Workflow runtime validates that lineage against its own
  membership/history; it never substitutes the current Foreground Workflow.
- Cancellation and stale completion do not weaken the existing clipboard
  transaction restoration rules.
- `allows_entry_panel_clipboard_fallback` owns the automatic frozen-input choice:
  unknown, no modifier-release requirement, and frozen text/image available.
  `modifier_timeout` projects “請先放開按鍵，再按重試。” without automatically
  calling `use_clipboard()`. The current Panel may still receive the explicit
  `UseEntryPanelClipboard` intent; stale Panel IDs do nothing and the chosen input
  is the frozen clipboard, never a later live value. Other unknown outcomes retain
  the existing automatic frozen-clipboard behavior for Actions. The stored
  bundle preserves the original selection outcome; the question entry requires
  explicit clipboard choice in this case, so the preview keeps that control
  available. See
  [ADR-0021](../../adr/0021-selection-modifier-release-scoped-to-copy-fallback.md).

## Catalog and numeric rules

- Candidate order、category copy 與 flagship/advanced membership 來自
  `config/entry_panel.yaml`。Candidate Action `label/description` 來自 process
  啟動時選定且完整驗證的 Action Language Pack。
- Recent slots are `1`–`3`, root category slots are `4`–`7`, and scene flagship
  slots are `1`–`4`.
- Each category appends its other candidates to the same scrollable scene without
  digit slots. Back returns directly to the root. The view scrolls to off-screen
  cards reached by Up/Down and starts a different page or category at the top.
- Each candidate explicitly names Action ID and press type. The catalog rejects
  unknown Actions/variants, duplicates, invalid slots and more than four
  flagships.
- Every successful Action press type that runtime can record must resolve through
  the Recent presentation seam even when it is not a configured browse candidate.
  A stale persisted reference is omitted instead of aborting Panel open.
- Action prompts, input/output modes, provider policy and Personal Style policy
  remain in `ActionCatalog` and authoritative capability owners.
- Configuration change affects the next Panel; an admitted invocation retains
  its already captured Action definition, input and provider binding.
- Action Language selection is restart-only. Persisting a next-start pack does
  not mutate the current Panel catalog; after restart, Recent references are
  re-projected through the new active pack without persisting localized text.

## Recent success

成功完成的 Action 若已在最近使用中，保留原本的數字位置並更新短按或長按版本。
成功完成清單外的 Action 時，將它加入第 1 格，原有項目依序後移，最多保留三格。

「用英文說出來」從「寫得出」清單與成功後的最近使用進入。
這類顯示並朗讀的 Action 在反白來源無法確認時，需要使用者明確選擇凍結的剪貼簿，
操作由面板來源準備和同一套 Workflow admission 處理。

Root digit 0 never admits an Action and visibly reports 最近使用改為 1–3.
The first five Panel lifetimes show 數字已改:1–3 最近、4–7 分類 in a
reserved header strip; the shared user-preference gate persists the bounded
count. Tests: `tests/services/test_entry_panel.py`,
`tests/app/test_runtime_entry_panel.py`, `tests/app/test_runtime_user_preferences.py`.

Recent cards form three equal columns: height 66, minimum width 60, padding 10,
badge 16, at most two measured title lines with …, and 長按 when a long variant
exists. Display fitting never changes canonical titles. Tooltip order is full
title → description → 長按:… → disabled reason, available on hover and keyboard
focus. The shell bounds stay unchanged. Tests: `tests/ui/test_unified_entry_panel.py`
and `tests/ui/test_text_layout.py`.

An available clipboard choice is the first focus target, with a fixed-width
136 control reading 使用剪貼簿（Enter） and a focus ring. apply remembers its
previous focus before hiding it, clears that label and moves focus to the next
target. Enter climbs event.widget.master to the first invoke(). Panel does not
use KeyboardConfirmGate because its long-Alt opening is explicit. The real
nested CTk Return/focus and unchanged geometry are covered by the Panel tests.

- Only a `WorkflowStep` accepted by `WorkflowController.complete` is eligible.
- Runtime resolves follow-up steps to the root catalog Action. Synthetic roots,
  failures, cancellation, replacement and transport-only completion do not
  count. Headless direct Action success does count.
- In-memory history updates immediately. Atomic persistence runs in maintenance
  capacity and stores only `action_id`, `press_type` and ordering.
- Persistence failure does not change Workflow success and must not log user
  content, window metadata or clipboard data.

## Verification boundary

Public tests exercise `EntryPanelCatalog`, `EntryPanelCoordinator`,
`RecentActionHistory`, the typed runtime command seam, the hotkey listener and
the UI projection/intent port. Open-time preparation tests prove source capture,
frozen mode resolution, preview, retry and late-completion rejection. Identity,
mount, replace, commit order, rollback, bounds and reused-Popup behavior are
tested through the `PrimarySurfaceHost` interface; presenter tests retain only
the integration needed to prove delegation from Workflow rendering. Runtime
tests additionally prove replacement registration precedes the first visible Workflow projection and
that post-capture target loss cannot admit clipboard fallback. Tests do not
inspect private presenter transition state, private runtime methods or internal
state dictionaries.

UI lifecycle tests additionally lock `_body_render_key` to topology and visible
static detail only. Per-option `enabled/pending/disabled_reason` changes update
existing cards in place. Both updater and click callback read the latest option;
opening and preparation settlement must not rebuild the body.


## Fixed contextual-question entry

The root always presents `8 問這段` after category 7, at the bottom of the root. Slots 1–3 remain
recent Actions and 4–7 remain categories. Slot 8 is root-only, available through
mouse, focused keyboard selection and the identity-scoped held-Alt digit path.
It is an `EntryPanelOption.command`, never a fabricated YAML Action or a recent
Action entry. The coordinator emits a typed `EntryPanelDecision.command`;
widgets continue to enqueue `EntryPanelSlotSelected` only.

The entry carries the same pending and unavailable feedback as other content
operations. It resolves `selection_or_clipboard` exclusively from frozen
`PreparedInput`; unknown selection, image-only input and failed preparation must
not silently fall back. An explicit clipboard override uses that frozen bundle.
External text starts the existing contextual-question Workflow with no second
capture and no provider invocation before explicit question submission. Text
length is validated before replacing the Panel. Workflow-result input retains
its original Workflow/step identity and opens that Workflow's existing composer;
its history, canonical content and contextual source remain intact.

`WorkflowController.can_open_question_composer` owns composer availability.
Workflow runtime owns source-lineage validation, admission and membership. Every
accepted question uses the same Panel/Workflow pre-projection handoff as Action
admission. Rejection keeps the Panel and displays the reason. The shortcut keeps
its existing focused-Popup and external-capture semantics.
