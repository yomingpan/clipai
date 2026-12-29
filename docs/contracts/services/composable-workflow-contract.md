# Composable Workflow Contract

## Intent

Visible Workflow 是可連續處理的互動 surface，不只是單次 Action 的輸出。每次 Action execution 是 immutable invocation；一個 Workflow 保存成功 step history，並由單一 `WorkflowController` 擁有內部狀態。

## Invocation

`ActionInvocation` 必須明確包含 invocation ID、action/press type、input target、result route、workflow ID 與 parent step ID。Runtime 不得依 action ID 決定 input 或 output policy。

每個 invocation 擁有獨立 cancellation token。Workflow 只接受目前 active invocation ID 的 progress、success 或 failure；被取代的 worker 晚到時不得更新 visible Workflow surface 或回報成功。

## Input Resolution

Runtime owns the semantic Foreground Workflow identity. UI supplies a read-only
`WorkflowContextReader` that returns content and selection for the workflow ID
chosen by runtime policy; toolkit focus only reports activation candidates.

- 所有 text-capable Action 固定優先使用 Foreground Workflow surface 的非空 selection。
- 沒有 selection 時使用 displayed successful step 的 canonical content。
- 沒有有效 Workflow context 時才套用 Action 的 `external_fallback`：`selection_or_clipboard` 或 `clipboard`。
- 舊 `input_policy` 只保留一個 release 的 config-loader 相容期，不進入 domain model。

## History

- 只有 successful result 成為 workflow step。
- 新 invocation processing 時保留上一個成功內容並顯示真實 status。
- Failure 保留既有 content/history。
- Back 不呼叫 provider。一般 Workflow 只切換已完成 step；第一個 Action result 若帶有 Voice Draft origin，Back 會回到該 Draft 的 Review projection。
- 從歷史 step 成功產生新結果時，捨棄該 step 之後的 forward history；失敗不得修改 history。
- History 僅存在於 visible Workflow lifetime，關閉後不持久化。

## Voice Draft Seam

- Voice Draft 是 Workflow lifetime 內的 ephemeral canonical text，不是另一個 Session，也不持久化。
- `WorkflowController` 是 snapshot、history、lock scope 與 UI render 的唯一 owner；`services/voice_draft.py` 只計算 immutable transition，不持有狀態或呼叫外部能力。
- Interim recognition 只供即時預覽，不得成為 canonical Draft。只有 terminal recognition result 可以套用至 Draft。
- Recognition 開始時凍結 insertion target 與 Draft revision；若使用者在完成前編輯 Draft，過時結果不得覆寫較新的內容。
- 由 Voice Draft 執行 Action 時，origin 隨 successful step 保存；從第一個 Action result Back 時，回到同一份 Draft Review，不重新呼叫 provider。

## Workflow Lifetime

- `WorkflowRuntimeModule` is the single owner of workflow membership, the
  semantic Foreground Workflow identity, and each workflow's captured provider
  binding.
- A workflow keeps the provider and model binding captured when it starts;
  follow-ups do not switch when runtime configuration changes.
- Visible and headless workflows share the same identity rules. Headless
  workflows are never foreground, but the lifetime model does not impose a
  global headless singleton.
- Duplicate workflow registration is rejected. Ending an unknown or
  already-ended workflow is an idempotent no-op.
- Cancellation and close release the workflow record. Visible completion keeps
  the record available for follow-up until close; headless completion releases
  it immediately.
- Worker completion and failure re-enter the runtime through typed commands
  before lifetime state changes.

## Routing

Action execution 產生 `ProcessedResult`，再由 typed `ResultRoute` 決定 visible Workflow 或 speech destination。Visible route 投影到既有 Workflow surface；speech route 使用 headless Workflow 執行，完成後立即釋放 membership。Provider 不呼叫 UI/TTS；UI 不呼叫 provider。

Entry Panel 明確選取 `popup_and_speech` Action，或直接按下該 Action 的快捷鍵時，
預設授權同一 invocation 顯示與朗讀。「用英文說出來」預設使用 `Ctrl+Alt+Z`。
Workflow 接受結果後，`SpeakAcceptedResult` 以 Workflow ID、accepted step ID 與自動朗讀授權代次交給
output runtime。只有該 step 仍是目前顯示的完成結果，且朗讀資源可用時，才能建立獨立的
speech operation，沿用 Popup 的停止及 media lane。畫面投影、追問和重新產生不授權朗讀。
English Companion 短按結果使用 `english_learning_compact`，依序朗讀第一個非空行的
英文詞語及第三個非空行的英文例句。未選取文字時，Popup 的朗讀按鈕使用同一順序。
每段播放失敗可重試一次，整次朗讀共用同一個 operation identity。取消後停止重試與後續播放。

### Tray · Pause Automatic Read-Aloud

有朗讀服務時，Tray 提供「Pause Automatic Read-Aloud」。每次啟動預設不勾選，設定只在本次執行有效。
Tray 送出 SetAutomaticSpeechPaused，等待回覆時暫停接受點擊，勾選狀態依 SpeechCoordinator 回覆更新。
SpeechCoordinator 擁有暫停狀態與授權代次。勾選時使先前的授權失效，並只取消仍在播放或排隊的
自動朗讀操作。調速後仍沿用原本的自動或手動來源。Popup 按鈕、Ctrl+Q、明確朗讀快捷鍵
與語音序列仍可使用。

只有啟用自動朗讀時開始的 popup_and_speech 才取得代次。暫停不改變原輸入來源檢查或
Popup 結果。重新開啟只對之後的請求生效，先前等待中、暫停期間開始或已顯示的結果一律不補播。

## Shortcut Sequence Seam

Platform 輸出 ordered `ShortcutInputEvent` lifecycle。Runtime 原樣 enqueue，
並把未被 guide quarantine 的 `ShortcutPressInvoked` 交由
`ShortcutSequenceCoordinator` 解析。
Coordinator 是 shortcut sequence policy 與 lifecycle 的單一 owner；
timeout、waiting、cancellation 與 speech routing state 不得放進 platform
listener。


### English Direct Paste (Beta) — Windows pilot

The short physical `translate_to_english` binding on `ctrl+alt+2` requests
this mode when the saved choice is Paste Selection. The tray opens Shortcut
Output Settings. The preference defaults to Preview and schema 10 stores only
explicit boolean true. Capture the saved preference once at shortcut admission.
Shortcut composition, long press, regular Panel selection, follow-up, retry
and speech do not inherit the request.

The English translation row in the Writing scene offers one explicit
Paste Selection Once intent through its overflow control. That intent uses
the Panel's frozen input and read-only editor proof from preparation. After
Workflow admission, the Panel may hand focus to the original editor once
while its exact surface still holds the foreground. Successful handoff
dismisses the Panel before the provider runs. Failed handoff uses the normal
result Popup. The paste adapter still revalidates the original
editor and selection immediately before dispatch. Re-observing the same
external window after dismissing the Panel is allowed. Visiting another
external window changes its observation epoch and prevents dispatch.

For Word only, the reviewed vocabulary is exactly **早安。 → Good morning.**, **晚安。 →
Good night.**, **謝謝你。 → Thank you.** and **明天見。 → See you tomorrow.**
Source punctuation is significant. The reviewed English result may omit its final period. The provider must finish with the exact reviewed
plain text, unchanged by presentation cleanup. These pairs constrain this
experiment only. They never supply a translation or replace provider execution.

WorkflowRuntimeModule binds the explicit intent to the invocation and its
external selection request before the first projection. The native adapter
checks only that bound source and cannot activate windows. When the native
editor has already verified the selection and captured its document digest,
use that frozen selection as the invocation input. Avoid a duplicate UIA read
that can fail after a focus change. Without native evidence, the standard
selection reader and explicit clipboard recovery still apply. Require the same observed HWND, process, focused document
pane, build, document, range endpoints and text. In Word require main story and reject
restricted documents, revisions, fields, tables, form controls and links.
Only a complete accepted step with matching identity may consume the intent
once. For eligible operations the existing tray icon reflects provider activity.
Direct paste starts and normal dispatches do not raise system notifications.
Shortcut Output Settings displays the saved short-press route, pending state
and save outcome. The Action Panel and Recent entries for English translation
display their preview route before activation.
When the operation is ineligible,
retain the canonical result and show the specific reason below the Action title
and the existing workflow attention surface. Cancellation or unusable output
must not initiate paste.

ResultOutputRuntimeModule uses the same PasteOperationCoordinator and
ClipboardTransactionCoordinator for clipboard-based paste. For Word,
compare the clipboard sequence inside the native write lock and check ownership
again before range-bound Word PasteSpecial (plain text). No global Ctrl+V,
manual clipboard fallback, retry, automatic undo or submission is permitted.
Keep dispatch unconfirmed and notify the user if clipboard restoration fails.

**Cross-app Windows beta.** Eligibility follows the focused editor rather
than the executable name, app version, or filename. Unicode Win32 Edit,
RichEdit20W, RichEdit50W and RichEditD2DPT can participate when the control
is visible, enabled, writable and neither password-protected nor restricted
to numbers or a forced case. The beta reads at most 4096 UTF-16 units and
supports multiline documents and selections. Native edits require a complete,
unchanged plain-text response with the same internal line count as the selection.
For native edits only, restore any omitted trailing selection line breaks in the
paste payload. Extra breaks require preview. Keep the canonical translation intact.
Use the native last line offset and length to verify whether CRLF counts as one or two UTF-16 units.
If that total is inconsistent, accept the native last line start plus the document's
UTF-16 tail length only for uniform CRLF with one display line per paragraph.
Ambiguous offsets still require preview.
RichEdit may select one implicit paragraph mark beyond the measured document end.
Exclude it from the translated text and logical end, retain its presence in the
selection proof, and compare the original native bounds again before dispatch.
The Word vocabulary does not apply to native text controls.
It binds the window, process, focused child, control class, title, selection
and document digest. The Paste Operation owner sends one undoable native
EM_REPLACESEL to the checked child. This path does not touch the clipboard.
Unsupported or changed controls fall back to preview.

Manual acceptance on a new app uses disposable text. Select `早安。` in
`LEFT 早安。 RIGHT`, enable the tray beta, press physical Ctrl+Alt+2, and
check the result. One Ctrl+Z should restore the complete original. The
Notepad fixture passed manual acceptance. Other control hosts need their
own observations.

**Acceptance gate.** The production build allowlist starts empty. Before
adding a Word build, test a release candidate restricted to that build in a
disposable unsaved editable Word document. Select each exact phrase between
unchanged sentinels, press the real shortcut, check the complete document and
press Ctrl+Z once immediately. Verify exact restoration including formatting.
Repeat with the preference off and manual paste from the popup. Record each
build and field type, time from trigger through verification (including waiting,
corrections and recovery), verified successes / attempted tasks and complete
one-step restorations / attempted undos. Separately exercise changed selection,
field, foreground, clipboard, cancellation and late completions. Missing desktop,
provider or undo evidence leaves the build unsupported. Never test on existing
documents or substitute simulated timing for desktop evidence.
