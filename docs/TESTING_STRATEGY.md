# ClipAI 測試架構策略

本文件定義 ClipAI 的測試哲學與測試分層。

核心思想：

> 可測試性就是架構預留的插頭。

ClipAI 一開始就要把系統切成幾個好替換的接縫。像家電插頭一樣，要測試時能把真實世界那些麻煩的東西先拔掉，換成假的來跑。這樣核心邏輯就能很快、很穩地驗證。

## 測試成功來自架構接縫

測試的成功來自 Clean Architecture / Onion Architecture。

業務邏輯只依賴抽象介面，例如：

- `LLMProvider`
- `ApplicationView` / `ResultPresenter`
- typed command queue
- `WorkflowController`（包含 invocation identity、cancellation 與 successful-step history）
- `WorkflowRuntimeModule`（包含 Workflow membership、Foreground Workflow、visible/headless lifetime 與 captured provider binding）
- Clipboard/Input abstraction
- Output abstraction

測試時就能在這些接縫注入 fake 或 mock，把南側的外部世界整個換掉：

- LLM API
- 剪貼簿
- Tkinter
- WebView
- 鍵盤
- 通知
- TTS/STT

因此，架構的結構本身就是可驗證性的基礎。

## 雙層測試模型

ClipAI 測試分成兩層。

### Unit / Sims Tests

這是預設測試層。

特性：

- 快。
- 穩。
- 不碰網路。
- 不開真實 UI。
- 不碰真實剪貼簿。
- 不送真實鍵盤事件。
- 使用 fake provider、fake presenter、fake clipboard、in-memory command queue。

目的：

- 快速驗證核心流程。
- 改完程式馬上得到回饋。
- 讓重構不害怕。

Voice Draft 的細部規則以 `services/voice_draft.py` 的 pure interface 為主要測試面：涵蓋 insertion、revision/frozen target guard、terminal result 套用與 Action/Back transition。`WorkflowController` 只保留少量 integration-style unit tests，驗證它在既有 lock scope 內套用 transition、更新唯一 snapshot、render projection 與維持 navigation 契約。新增案例應補在規則真正所屬的層，不得在 controller tests 再複製一套相同 rule matrix。

預設執行：

```powershell
python scripts/run_unit_tests.py
```

測試啟動器會在開始收集測試前建立可寫的、隔離的 pytest 暫存與快取目錄。它優先使用 `CLIPAI_TEST_TEMP_ROOT`；未設定時先嘗試系統暫存目錄，再嘗試工作樹內被 `.gitignore` 排除的 `.clipai-test-artifacts/`。兩者都不可寫時，它會以明確的測試環境錯誤停止，而不是讓每個使用 `tmp_path` 的 case 各自報錯。

`scripts/verify_managed_update.py` 的 `fast` 與 `synthetic` stage 都執行完整
unit suite 一次；suite 已包含 synthetic E2E，不重跑。`loopback-http` 再執行
真實 loopback，`managed-bundle` 最後執行離線安裝／更新／回滾矩陣。每一階段
失敗都傳回原 exit code，且不啟動後續階段。Harness tests 驗證 stage coverage、
順序、失敗停止，以及 synthetic E2E 仍被預設 marker 收集。

GitHub Windows CI 必須在 Python 3.10、3.11、3.12、3.13 執行 constrained clean install、compile、unit tests 與 architecture tests。排程工作另測未鎖定依賴，但不得影響正式安裝 constraints。

Action Language Pack 的 machine gate 必須執行 strict loader/compiler、`zh-TW`
baseline、跨 pack Action/variant/profile/feedback topology、固定輸出語言、selection
lifecycle、Entry Panel candidate topology/copy、bootstrap atomic fallback、Tray truth
與 architecture boundary 測試。Registry
中的每個 pack 都必須由 `scripts/validate_language_packs.py` 原子驗證；不得只測目前
selected pack。逐項語言品質審查是額外 release gate，不由 snapshot 測試取代。

### Integration Tests

這是手動觸發的真實世界測試。

特性：

- 比較慢。
- 比較接近真實使用情境。
- 可以碰剪貼簿、鍵盤、畫面、通知、TTS/STT。
- 專門驗證混亂情境下是否穩定。

目的：

- 驗證 OS 與 UI 接縫。
- 驗證使用者操作弱點。
- 驗證 race condition、focus、clipboard restore、button click、streaming UI。

手動執行：

```powershell
python scripts/run_unit_tests.py -- -m integration
```

## Tests Folder 結構

目前結構：

```text
tests/
  conftest.py
  app/
  architecture/
  core/
  platform/
  providers/
  services/
  support/
  ui/
```

Unit、sim 與 integration tests 依被測 layer 共置；會接觸真實外部世界的
case 以 `integration` marker 區分，不另建一套與 layer 重複的目錄樹。共用
fake 優先放在最小可見範圍，只有跨多個 test module 使用時才提升至
`tests/conftest.py` 或明確的 helper module。

## conftest.py 責任

`tests/conftest.py` 負責測試前後的全域狀態清理。

應清理：

- cancellation controller。
- memory singleton。
- 環境變數污染。
- 暫存 config path。

應提供：

- `fake_provider`
- `fake_presenter`
- `fake_clipboard`
- `tmp_config_dir`

不得在 unit tests 預設啟動：

- 真實網路。
- 真實 clipboard。
- 真實 keyboard listener。
- 真實 Tkinter mainloop。

## Hotkey 測試重點

Hotkey 是使用者操作上比較脆弱的接縫，必須特別照顧。

Unit / Sims 應測：

- short press 只觸發 short。
- long press 不在 release 時再觸發 short。
- modifier 順序改變仍穩定。
- top-row digits / numpad digits / letters 正確 normalize。
- 多個 action hotkey 彼此隔離。
- 重複 press/release 不造成多次誤觸。
- 已取消但排程中的舊 timer callback 不得完成新的 gesture operation。
- listener stop 必須取消 active timers、清除 dispatcher state，並使 late
  keyboard/timer callbacks 保持無效。

Integration 應測：

- 真實 listener 可註冊與釋放。
- 快速連按不殘留狀態。
- app stop 後 listener、dispatcher state 與 active timers 被確實停止，
  且不得再 enqueue Shortcut intent。

## Popup 測試重點

Fixed placement tests cover Popup/Panel and Inline bottom-center layout,
pointer independence within the sampled monitor, multiple DPI scales, negative
monitor origins, and work-area margins. Primary-surface tests preserve dragged
and replacement bounds; Inline notifications expand upward without moving or
activating the Pill. Preference tests load obsolete cursor/invalid placement
fields without writes or loss of other settings, then verify schema-10 saves
omit those fields. Tray tests cover English grouping, language endonyms,
absence of position controls, and truthful pending/failure/restart projection.

Popup 是另一個穩定性重點。

Unit / Sims 應測：

- loading 狀態。
- streaming chunk append。
- finalize result。
- copy/archive/speak button。
- follow-up toggle。
- close Workflow cleanup。
- presenter unsubscribe event。
- selection 優先於 full output。
- pure `SessionSnapshot → PopupPresentationModel` projector 保持 core-only、
  Tk-free、frozen，且不含 content/flash。
- header/actions/feedback/guidance/speaking 由 `BaseResultSurface.render(model)`
  按 last-model field group 更新；Workflow callbacks 只綁一次。
- feedback 只允許 completed + contract + valid displayed step，submit 讀 live
  step；guidance 由 caller 注入去重事實；contextual question 排除 follow-up。
- baseline available actions 的 render 不得解除 `PopupControl` in-flight disable，
  也不得覆寫 acknowledgement pulse。

Integration 應測：

- 真實 button click。
- popup 開啟後 focus 被搶走。
- streaming 中按 copy/speak/archive。
- popup 關閉後 background callback 不造成 crash。
- clipboard restore 在錯誤與取消情境下仍穩定。
- `FocusEntered` 必須具名攜帶 native foreground 與 toolkit focus；兩軸皆真
  才能通過 initial-focus gate。
- Alt+Tab、taskbar switch 與 external foreground theft 必須透過獨立事實
  釋放 focus，且 Paste/owned dialog guard 不得被繞過。手動矩陣見
  `docs/testing/popup-focus-manual-checklist.md`。

### Paste Operation 測試矩陣

Service 與 runtime sims 必須覆蓋以下 dispatch × cleanup × cancellation
矩陣：

| 時機／條件 | Delivery | Cleanup | Terminal acknowledgement |
| --- | --- | --- | --- |
| global single-flight admission rejected | `not_dispatched` | `not_required` | `failed` |
| worker 執行前取消或 submit 失敗 | `not_dispatched` | `not_required` | `cancelled` 或 `failed` |
| fail-closed preservation 拒絕原生格式 | `not_dispatched` | `not_required` | `failed` |
| clipboard mutation 後、dispatch gate 前取消 | `not_dispatched` | `restored` | `cancelled` |
| dispatch 後成功恢復 | `dispatched_unconfirmed` | `restored` | `dispatched_unconfirmed` |
| dispatch 後發現 external clipboard change | `dispatched_unconfirmed` | `external_change` | `dispatched_unconfirmed` |
| dispatch 後恢復失敗 | `dispatched_unconfirmed` | `failed` | `cleanup_failed` |
| mutation 後、尚未 dispatch 即恢復失敗 | `not_dispatched` | `failed` | `cleanup_failed` |
| dispatch 後才收到取消 | 保留既有 dispatch truth | 實際 cleanup truth | 不得降級為 `cancelled` 或 `failed` |

另外必須驗證：

- container-wide single-flight；重疊請求明確失敗，不排隊、不取代。
- Popup、直接輸出與行內聽寫共用排程。重疊拒絕保留第一筆的取消權與終止回報，
  較舊的完成通知不得釋放新操作的前景或覆寫剪貼簿。
- 已接納但登記失敗時，釋放 tracker 與 lease，保留凍結原文供一次結算。
  復原複製失敗時，同一終止回報保留原始原因與復原原因。
- worker 前取消回報 `cancelled / not_dispatched`，且 cleanup 後恰好一次完成。
- worker 中取消等待真實 cleanup 與 dispatch outcome，不提早釋放 membership。
- dispatch 後只有 `dispatched_unconfirmed` 或 `cleanup_failed`，不得出現
  Paste `succeeded`。
- completion 只經 typed `PasteOperationCompleted` command 回到 runtime。
- `PasteOperationCompleted` 與其他 output acknowledgements 保持 ordered、
  exactly-once，且不得進入可 coalesce 的 Workflow snapshot mailbox。
- runtime 不持有 concrete Paste handle 或 `_paste_jobs` registry；architecture
  test 必須防止這個 ownership 退化。
- stale、重複或晚到 completion 不得完成較新的 output operation。
- `TaskSupervisor.submit()` 拒絕工作時，pending 必須立即接 terminal
  acknowledgement，且 interruption plan 不得殘留 phantom operation。
- tracker/presenter 拋錯時，matching、replaced 與 cancel-all records 的 lease
  仍須釋放；stale settlement 不得碰 handle 或 lease。
- Popup outcome/focus matrix 與 `docs/specs/paste-target-focus-adr.md` 一致。

Windows integration smoke 必須覆蓋 clipboard snapshot、temporary text、
conditional restoration 與 external clipboard change；它驗證 adapter seam，
不把 input injection 當成目標程式已消費內容的證明。

### Canonical selection 與 presentation 測試

- Direct Action 與 Entry Panel 使用同一 `PreparedInput` 判定矩陣：selected、
  confirmed-none、unsupported、timeout、source-changed、cancelled 與空剪貼簿。
- Popup recovery 不呼叫 provider、不建立輸入表單；明確選擇只使用預覽的 frozen
  clipboard。變更系統剪貼簿不影響接續內容；重複、取消與過時選擇不得再次送出。
- Recovery 保留原 Workflow 的 provider binding 與 Action variant。15 秒 expiry
  只關閉 matching、未聚焦、未 pin 的等待視窗，不得關閉已接續的 Action。
- `tests/ui/test_input_recovery.py -m integration` 驗證真實 Tk 按鈕 pending、
  唯讀內容、真實 Return press/release 與同一 surface 的 recovery → request 投影。
- `tests/ui/test_keyboard_confirm_gate.py` 鎖住 300 ms settle、held-elsewhere、
  auto-repeat、modifier、失焦、隱藏選項與每 recovery 最多一次；
  `tests/ui/test_result_dialog.py` 鎖住只有 CREATED/READING_INPUT →
  AWAITING_INPUT_CHOICE 且有 clipboard choice 才 request focus。
- Held-elsewhere 的真實模式不得先呼叫 gate.press 假裝外部事件能送到 Popup。
  聚焦時透過注入的 `KeyboardStateReader` 取樣 held／unknown，等超過 settle
  才送第一個 repeat，再 release；兩者不得確認，下一次 fresh press/release 才可。
  `test_input_recovery.py` 以真實 Tk focus/Return 路徑驗證四個 integration 案例，
  `test_keyboard_state.py` 驗證共用平台 adapter 的 VK_RETURN 映射。

- 直接 Shortcut 的外部 text-capable Action 在 trigger time 擷取 selection；Unified
  Entry Panel 則在 Panel open intent 凍結 selection／clipboard，Action 選取不得
  再次擷取。有效 selection
  優先於 clipboard image 與 clipboard text。
- Popup output action 的明確 selection 優先於 displayed step canonical
  content；沒有 selection 才 fallback，且 typed command 攜帶 semantic text。
- Copy、Paste、Archive、Speech 共用 canonical source，不從 styled widget 或
  presentation text 反推內容。
- Markdown parser 保留 canonical fragments；unsupported syntax 安全降級為
  plain text，不遺失 canonical content。
- Selection Capture 與 Paste 共用 clipboard transaction owner；late restore
  不得覆寫使用者或較新的 operation 所做的 clipboard change。
- 九個 `PasteFailureReason` 都必須有 detection-path 測試；reason 由 typed
  error 傳遞，不得從訊息比對推回，且任兩 reason 不得共用同一句使用者訊息。
- Paste `failed`／`cancelled` 必須在 transaction 與 active membership 釋放後
  將 canonical result 保留到 clipboard，並明示可手動 Ctrl+V。
  `dispatched_unconfirmed`／`cleanup_failed` 必須逐位元保留原 clipboard，
  不得因 convenience fallback 製造重複貼上的風險。

### Physical-key release 測試

- 已成立的單按 Alt 長按必須在 Windows hook 轉交原生 Alt-up 前執行一次
  menu mask；不得等到 pynput queued on_release。短按、Alt+Tab／其他未成立
  chord、injected input、已停止或已結束 hold 不執行 mask。原生 release 先於
  deadline 時，即使 semantic release 尚未處理，late timer 也不得開 Panel。
- Mask 使用 balanced unassigned VK_E8，不送文字、Ctrl、Esc 或替代 Alt-up；
  SendInput 失敗仍須轉交 physical release，且不得污染 pynput 的 ctypes signature。
  `tests/platform/test_anki_alt_menu_integration.py -m integration` 在明確設定
  `CLIPAI_TEST_ANKI_TARGET=hwnd:HEX,PID` 後，驗證真實 Anki 卡片的五次長按與
  短按選單切換。此測試僅在測試 listener 接受合成 Alt；production injected gate
  保持啟用。測試不呼叫 provider，也不變更剪貼簿。

- 每個完整 shortcut match 建立獨立 press identity，直到 non-modifier
  function key release 或明確 cancellation 才結束。
- Release 必須能以 physical／virtual-key identity 對應原 press；modifier
  持續按住時，下一次 function-key press 仍建立新 identity。
- Long-press deadline 必須重新檢查 physical key state；已放開的 action key
  不得被 late timer 誤判為 long press。
- Missing release 的 stale recovery、listener shutdown 與 injected key events
  不得產生第二次 terminal outcome 或污染下一個 press。

### Voice WebView 可見性量測

- Native seam double 必須保留 `System.IntPtr` 的 `ToInt64()` 契約，且只記錄
  Win32/WinForms 請求；不得把 fake 的綠燈當成 Windows compositor 證據。
- `prepare`、`start`、realisation failure 與 UI-thread/direct execution 由快速
  unit tests 覆蓋。
- 發版前在互動式 Windows desktop 以 `scripts/app_flash_watch.py` 每 20 ms
  取樣目標行程全部 visible top-level windows；每個候選策略至少四次，記錄
  samples、visible frames、opaque frames 與最終 layered/visibility 狀態。

### Inline Dictation 受控量測與目前範圍

固定驗證可執行 `python scripts/run_inline_dictation_validation.py --output-dir artifacts/inline-validation-<run>`；互動式 Windows 桌面另加 `--tk --webview`。腳本輸出 JUnit XML 與不含口述內容的 `manifest.json`，將快速模擬、Tk 視窗與 WebView2 分層。Tk 層使用 pytest 的 `sys` capture，避免 Windows 上 Tcl 讀取 `init.tcl` 受 FD capture 影響；manifest 記錄各層的 capture 模式。桌面層的 pytest 暫存放在 `%LOCALAPPDATA%/ClipAI/InlineValidation`；WebView2 profile 與測試頁面另外建立在 `%LOCALAPPDATA%/ClipAI/InlineValidationProfiles`，繼承目錄 ACL，避免 pytest 的受限 `tmp_path` 權限阻止瀏覽器子行程使用 profile。必要桌面案例若因無法取得 foreground 而 skip，該層標為 `blocked`，不能由其餘 Tk 通過案例推論焦點已驗證。自動化多目標矩陣、獨立實體快捷鍵／音源觀察及裝置基線維持 `not_covered` 或 `blocked`。模擬與 pytest 時間不可當成裝置延遲。

已保存的單輪受控桌面案例可重複指定 --attended-report <path> 交給固定 runner；它會由 target.jsonl 和 inline-trace.log 重新判定後列入 manifest 的 attended_smoke。未覆蓋的自動化多目標矩陣仍獨立標示。單輪探索性結果見 docs/evidence/inline-attended-20260927.json，不能當正式裝置基線。

新建的取消案例在 `inline-trace.log` 同時保存內容安全的 App Esc 接收記錄；驗收要求該記錄介於聆聽與取消請求之間，且外部目標沒有收到 Esc。潤稿成功案例必須有 `refine_settled=completed`；Provider 失敗後明確選擇貼原文屬恢復路徑，不能計為潤稿成功。舊案例缺少 App Esc 記錄時仍標為 blocked，除非能從同一輪原始 App log 重新取得。判定依據見 `docs/evidence/inline-attended-oracle-20260928.md`。

若 WebView2 host 在 `test_loaded` 前逾時，先於同一桌面執行 `python scripts/probe_pywebview_bridge.py --visible --timeout 20`。探針只載入固定的純 HTML，檢查 JavaScript `ping` 能否到 Python，並求值固定的 JSON 算式；不使用麥克風、快捷鍵或剪貼簿。輸出 `page_loaded`、`bridge_ready`、`script_eval` 與例外類型。探針失敗可縮小基礎 pywebview／WebView2 鏈路的調查範圍，但不得將產品整合案例改判為通過。

已有受控桌面的內容安全日誌後，可執行 `python scripts/report_inline_dictation_baseline.py <log> --device-cohort <cohort> --evidence controlled_desktop --output <report.json>` 彙整單調時鐘的階段間隔。報表按模式、原文／潤稿與終態分組，缺少終態時記為 `not_observable`；應由外部 observer 補上實際畫面與受控目標讀回，不能由 ClipAI 日誌推論文字已插入。
同一裝置與條件下的兩份報表可用 `python scripts/compare_inline_dictation_baselines.py <before.json> <after.json> --output <comparison.json>` 比較；工具拒絕模擬時鐘與不同裝置分組，並保留樣本數與終態分布。

Inline 的階段、指標、裝置矩陣、隱私界線與工具順序見
[`docs/specs/inline-dictation-measurement-plan.md`](specs/inline-dictation-measurement-plan.md)。
可重播使用者旅程、故障注入、受控桌面目標與發版 gate 見
[`docs/specs/inline-dictation-autonomous-validation-plan.md`](specs/inline-dictation-autonomous-validation-plan.md)。
Right Alt 的本機 Minimal/raw/zh-TW/controlled-Tk cohort 已有 S0 與 S8 各 20 次
唯一貼上配對：first-frame p95 47 → 47 ms，stop→dispatch p95 547 → 516 ms。
[S8 gate](../artifacts/mu-s8-release.jsonl) 與
[比較](../artifacts/mu-s8-final-comparison.json) 保存實測。
起點是 shortcut admission，畫面 observer 為 Tk viewable + DwmFlush；不能當作
精確 HID 或像素時間，也不外推到 refine、其他裝置或 Teams。PTT 的 Voice V1
目標不是這個 cohort 的量測結果。

`scripts/mu_loop.ps1 -Step <step>` 在每一步跑 targeted、architecture、unit、
selection policy gate，拒絕測試數下降或 content leak。S8 的最後程式回歸為
535 / 64 / 2341 通過，另有 9 個真實 Tk integration；
[ADR-0022](adr/0022-right-alt-inline-pill-and-input-recovery.md) 列出測試與桌面證據。
測試中的 slot 字面值必須是最近 1–3／分類 4–7；root 0 只提示、不得產生 Action。
右 Alt solo/chord/注入/滑鼠/mask/threshold 預覽由 platform 測試鎖住；
guide practice 的 threshold 也必須留在同一 captured press 的 quarantine。
trace stages、JSONL/報表欄位與實體提示不可單獨改名，應同步 golden/report/compare。
視覺的 palette/status/spinner/copy 文案只由 voice_visuals golden 與架構測試維護。
S9 補上 held-elsewhere 的聚焦鍵狀態快照後，最終回歸為 547 / 64 / 2343，
recovery integration 4 個通過；見 [最終 gate](../artifacts/mu-final-release.jsonl)
與 [組裝啟停 smoke](../artifacts/mu-s9-composition-smoke.json)。

桌面工具依序執行，不與單元測試或另一個桌面工具同時跑：

1. `probe_inline_pill_focus.py`：實體點擊 Notepad/Word/Edge textarea 的 ✓/✦，
   要求 6/6 show/click foreground、focused control、intent 全通過。
2. `probe_inline_pixel_presence.py`：實際桌面 body 與 fractional-alpha 邊緣，
   黑邊必須為 0；圖片僅在記憶體。樣本須先完成 Tk 映射再讀取。
3. `probe_uia_standby.py --standby on|off --cases 50`：交替 owned source；
   on 要求 p50≤300、p95≤1000 ms、>1000≤2%、unknown_as_none=0，
   worker 最多 2、private≤60 MB、stop 後 0。off 是對照，可能不通過 on 的延遲預算。
4. `run_inline_measurement_app.py` 配合受控 target 與實體快捷鍵；report/compare
   要求同 cohort、兩個固定 interval 各至少 20 次、p95 退化≤10%，並另驗證貼上配對。

快速連續顯示會低估 idle 後的成本，presentation microbenchmark 預設每輪停
250 ms，仍不能取代第四步。Tk 映射可更換 native wrapper，必須驗證後續事件
後 WS_EX_NOACTIVATE 仍在；僅測 show 保留焦點不足以證明 click 不搶焦點。
上述回歸由 `tests/ui/test_inline_pill.py` 與 S8 focus probe 覆蓋。

- 以同一個非 Workflow interaction identity 串起快捷鍵、capture、choice、
  provider invocation、Paste Operation 與終端顯示；各 operation identity 仍獨立。
  缺少的階段標示 `not_observable`，不得補零或把視窗關閉當成 Paste 完成。
- 同時驗證 UI 首次可見回應、分階段 p50/p95 與失敗率、目標文字實際接收、
  剪貼簿還原、取消後無晚到副作用。`dispatched_unconfirmed` 不可計為已插入成功。
- 虛擬時間／故障注入測排序與歸屬；真實互動式 Windows 測延遲、焦點與貼上。
  兩類結果分開報告，並按裝置、冷暖啟動、語言、raw/refine、負載與目標程式分層。
- 一般 trace 不保存音訊、轉錄、prompt、結果文字、剪貼簿內容或視窗標題；
  品質語料需獨立取得明確同意。量測本身的耗時亦須驗證。
- 完整選擇與極簡輸入共用同一個非 Workflow interaction owner；模式在首次
  快捷鍵接受時凍結。極簡模式的第二次短按形成原文貼上意圖，第二次長按形成
  潤稿意圖；正常流程只顯示不搶焦點的狀態，失敗才顯示可操作恢復介面。
  潤稿失敗不得默默貼原文；舊終態通知不得關閉新互動。發版 gate 中錯目標、
  丟棄後貼上、重複貼上、未處理的剪貼簿／麥克風清理與虛假成功不可豁免。

Recipe 回饋與使用引導應測：

- Popup 原始尺寸與結果區高度不因契約、回饋或 coachmark 縮小。
- `ⓘ` Tooltip 固定呈現「AI 幫你」與「AI 不做什麼」，並提示結果不符合預期時可按右上角 `ⓘ` 回饋；回饋不綁定快捷鍵。
- `Ctrl+R` 僅作用於聚焦的 Popup，使用原 invocation 已凍結的輸入與 provider binding 重新產生結果；進行中的舊 invocation 必須先依 identity 取消，晚到結果不得覆寫新 invocation。重新產生按鈕只出現在延伸操作區，不支援的 Workflow 必須維持 disabled。
- 正負案例都只有在使用者明確勾選時保存原文與結果。
- 回饋 pending、成功、失敗與重試反映真實 operation identity。
- 每個 `start_action` Shortcut 的短按與長按 resolved Action 都必須有完整回饋契約；非 Action Shortcut 必須明確列為例外。
- 不同任務的 press variant 必須能覆寫回饋契約，且契約內容納入 Action version。
- 首次提示預設關閉，Tray toggle 預設未勾選；使用者明確開啟後，每個 Action／press type 只顯示一次，重啟後仍保留 seen 狀態。
- Tray checked state 只能在原子保存成功後改變；保存失敗維持舊值。
- 重新顯示所有提示只清空 seen Action，不改變全域開關。

## Runtime 與 concurrency 測試重點

- 單一主要 Popup invariant：新外部 Action 取消舊的未 pin visible Workflow；pinned Workflow 會阻擋第二個主要 Popup，但所有 visible Action shortcut 必須重用既有 pinned Workflow 與同一個 Popup，保留 pinned 狀態並以新 invocation 取代舊 invocation。`Ctrl+Alt+W` 在 active Voice capture 時繼續既有 capture；聚焦的 Voice Review 延續 Draft，聚焦的 completed result 立即展開既有 Follow-up 欄位並把 terminal speech 插入 live caret、不得自動送出。Provider active、Follow-up unavailable 或 visible Popup 未聚焦時必須明確拒絕，不得偷換成新的 Voice Draft；只有沒有 visible Popup 時才建立新的 Voice Draft。
- Global Voice shortcut 與 Popup microphone 必須透過同一個 `WorkflowRuntimeModule` admission interface 測試；matrix 同時涵蓋 trigger、Workflow status、confirmed focus、active capture、Follow-up semantic request、available actions 與 Voice Draft selection。UI test 只驗證 `VoiceCaptureSurfaceContext` projection，不得讓 runtime 讀取 widget visibility-named method。
- Voice capture 不以外部 editable target 為啟動前置條件；沒有 target 時仍須建立 targetless Voice Draft，只有使用者明確執行 Paste 時才解析最新 target，解析失敗則顯示 Paste failure。
- Popup waveform 只呈現 engine 回報的 normalized audio level；未收到音量時保持靜止，不以 timer 製造假波形。至少覆蓋 idle、listening、silence hint、finalizing、capability unavailable 與 provider active disabled 狀態。
- Popup follow-up capture 的 terminal result 只在 Workflow identity 與 capture identity 都相符時插入目前游標；不得自動送出，舊 capture 的 completion／failure 不得清除或覆蓋較新的 capture。
- Voice Draft 編輯測試必須覆蓋重疊的 physical KeyPress／KeyRelease：較新字元已由
  widget 插入、但尚未送達 Workflow 時，較舊 edit acknowledgment 不得重建全文、
  清除 selection 或移動 live caret。Widget mutation 應恰好送出一次 canonical edit，
  程式化 projection 不得回送成新的使用者 edit。
- Action result 與 Voice Draft Follow-up 必須以同一個 `FollowUpContinuation` interface 做 table-driven contract test，涵蓋 Action identity、input source、parent step、captured provider model 與 bounded history；architecture test 必須阻止 Voice-only executor／prompt-builder pipeline 回流。Action root 必須保留初始 Action 的輸入／回答與最近三輪 follow-up 問答；第二輪不得遺失初始內容，超過上限時只裁掉最舊的 follow-up turn。Voice Review 中明確送出的 Follow-up 則必須立即排程 provider request，以 canonical Voice Draft 為固定上下文，並保留最近三輪 Voice Draft 問答；不得無聲略過或套用既有 Action 的 prompt。
- 「問這段」必須驗證 selection 優先、clipboard text fallback、圖片排除、source snapshot 不變、過長不截斷、空問題不送出、語音只插入不送出、首次提交恰好一個 provider invocation，以及回答後沿用同一 contextual source 與最近三輪問答。聚焦 result Popup 再按 `Ctrl+Alt+R` 只開啟既有 composer，不得擷取新來源或建立新 Workflow。
- visible 與 headless Workflow 使用相同 identity／registration 規則；headless Workflow 不得成為 Foreground Workflow，也不得被強制成全域 singleton。
- close/cancel 釋放 Workflow membership；visible completion 保留 membership 供 follow-up，headless completion 立即釋放。
- Workflow 在建立時 capture provider/model binding；後續 configuration change 不得改變既有 Workflow 的 binding。
- 被取代 invocation 的晚到 provider result 由 active invocation ID 與 cancellation token 拒絕。
- revision 較舊的 Workflow snapshot projection 不可覆蓋較新的 UI 狀態；revision 不得作為 provider invocation 或 output-operation identity。
- Worker completion 與 failure 必須先透過 typed command 回到 runtime，再修改 Workflow lifetime state。
- Provider worker 不直接呼叫 Tkinter。
- shutdown 會停止 listener、取消 Workflows 並關閉 thread pool。
- 程式生命週期只建立一個 Tk root/mainloop。

### Tk 循環垃圾回收

- `tests/ui/test_ui_thread_gc.py` 要求 worker 上的循環物件終結次數為 0，
  並驗證物件在呼叫回收的執行緒上終結，以及原本的 GC 啟用狀態可恢復。
- `scripts/verify_ui_thread_gc.py probe` 以真實 Tk 子程序測試持鎖配置與
  Font 終結。啟用修正的子程序須全數在逾時前退出、恢復原本的 GC 狀態、
  保持 worker 終結次數為 0，且每輪 p99 須符合腳本門檻。停用修正的逾時
  紀錄用於重現死鎖。
- 最後一輪 JSONL 紀錄中，停用修正時有 3/3 次在 worker 進入 Font 終結後
  逾時。啟用修正時有 20/20 次正常退出並恢復 GC 狀態，worker 終結數為 0。
  600 筆 GC 呼叫耗時的 p50、p95、p99 分別為 0.096、0.162、0.243 ms，
  各輪 p99 的最大值為 0.410 ms。
- `full` 使用預設 pytest markers 並比對基線的 skipped 與 deselected。
  同環境的未修正基線為 2571 passed、0 skipped、76 deselected，修正後為
  2573 passed、0 skipped、76 deselected。這輪使用 `--baseline-skipped 0`，
  結果保存在 `logs/verify_ui_thread_gc.jsonl`。

## Architecture tests

以 AST 掃描 package-qualified imports，不額外依賴 lint plugin：

- `core` 不得 import 其他 ClipAI layer。
- `services` 只能 import `core`。
- `platform`、`providers`、`ui` 不得彼此或反向 import `services/app`。
- 只有 `app` 可以同時知道 concrete adapters 與 services。
- `app/container.py` 是 assembly entry point；runtime provider rebuild 可位於 focused app composition adapter，但不得下沉到 `services` 或 `providers`。
- 不得存在 global Event Bus 或未設移除期限的 compatibility shim。
- `platform/` 之外不得 import `ctypes`、`win32api`、`win32con`、`win32gui`
  或 `winreg`；此規則使用獨立 AST test，讓錯誤直接指出 native owner。
- `ui/` 不得出現 `sys.platform` 或 `windll`。Native-window doubles 只記錄
  contract request，Headless adapter 必須回傳保守結果，不模擬 Windows。

### Unified Entry Panel

- External readiness 使用虛擬時鐘驗證 480/540 ms、2.8 秒恢復、3 秒逾時、
  來源失效與取消；activation 與 capture 後 confirmation 共用 3 秒額度，
  selection reading 不計入焦點等待。累積等待超過 500 ms 才送 typed
  waiting notice，每段等待最多一次，回到擷取時切回 reading，UI 維持 neutral
  preparing；成功清除，逾時與來源失效須區分。
  close/reopen/retry/terminal 後的舊 notice 不得改變投影。真實 Tk smoke 驗證
  提示原地更新、card 不重建與 Esc close intent。公司負載下的實際延遲仍需以
  activation/capture/confirmation elapsed_ms 分段日誌驗證。

- Catalog tests 以 PRD literal 驗證 `1`–`3` recent、`4`–`7` root category、
  `1`–`4` flagship 與 More 無數字；未知 Action/press type、重複候選、重複 slot、
  多於四個 flagship 與未知欄位都必須 fail closed。
- Language Pack tests 必須驗證每個 canonical `action_id + press_type` 都有 exact、
  非空 candidate `label/description`；`zh-TW` 保持 baseline，`ja-JP` 的 Recent、
  分類清單使用日文 projection。selected pack 的 candidate resource
  無效時必須整包 fallback default，不得混用兩包。
- Coordinator tests 只經 public transition interface 驗證 root、scene、More、
  search、density、Back、root no-op、disabled/pending precedence 與 numeric
  resolution，不讀 private state。Esc 由 runtime close seam 驗證任頁立即關閉並
  cancel preparation，Back 永不 close。
- Runtime tests 必須以 Panel lifecycle ID 加 open-time preparation ID 驗證 close、
  reopen、replace、cancel 與 late completion；舊 completion 不得啟動 Action。
  Accepted surface replacement 必須在 `CREATED` 等第一個 Popup projection 入列前完成註冊；
  rejected admission 不得執行 hook。External capture 必須在 resolve 後以 bounded、
  cancellation-aware confirmation 等待同一 target 從 IME 暫態 foreground 轉移恢復；
  到期時只擷取一次並禁止 clipboard fallback，不得改採新的 foreground target。
- Hotkey tests 覆蓋單按 Alt 的 499/500 ms、deadline identity/listener-state recheck、
  提前 release、Alt auto-repeat suppression、Panel lifecycle 結束後的 identity-scoped
  settlement、direct digit coexistence、Panel-open digit claim、top-row/numpad、
  injected event、stale timer、repeated hold、shutdown 與 no-double-invoke。
- Recent tests 只接受 `WorkflowController` 已接受 step 的最小 identity，涵蓋
  dedupe、重開面板後重播鍵位不變、press-type replay、follow-up root、headless direct Action、synthetic
  exclusion、corrupt/restart/write failure 與 persisted privacy shape。所有可由
  runtime 記錄的 short／long reference 都必須有 localized Recent presentation；
  stale reference 必須安全省略，並以「成功 → record → Panel open」鎖定回歸。
- UI tests 驗證 shared root、build-before-show、keyboard/mouse equivalence、Esc
  stack、tooltip focus、click outside、header non-overlap、header drag、
  Panel/Popup exact logical-size/physical-position bounds、同一 native shell 的
  identity-scoped mount/replace/restore、rollback、既有 Popup 不重新定位與 action
  lifecycle feedback。Shell 規則只經 `PrimarySurfaceHost` public interface 測試；
  presenter 只保留必要 integration coverage，不得斷言 private widget helper。
- UI lifecycle tests 必須證明 preparing/completion 只原地更新 card，
  external preparing Panel 以 visible-without-activation 顯示且不要求 toolkit focus，
  `_body_render_key` 不含 enabled/pending/reason；updater 與 click callback 都讀
  latest option。Pending 顯示 neutral loading，真實 disabled reason 才使用紅色。
- Windows smoke 必須驗證 external target restore → open-time selection capture →
  typed Workflow admission，以及 multi-monitor/DPI、IME、top-row/numpad 與 cursor
  preservation。20 ms sampling 必須證明 transition 沒有 visible gap、第二個 primary
  surface 或 blank frame。UI thread 不得執行 provider 或 blocking selection work。
- External target activation sims 必須驗證首次 Win32 focus request 被暫時拒絕時，
  仍在同一 target 與既有 deadline 內重試；deadline 後維持 fail-closed，且不得替換
  foreground target。共用 Windows activation primitive 必須驗證 foreground 與 target
  input queue 都會 identity-scoped attach 並在完成後反向 detach。
- Windows native adapter tests 必須驗證 pointer-sized HWND/HANDLE/HHOOK signatures；
  WinEvent unhook 失敗時 callback 與 hook ownership 必須保留，且不得重複註冊。

## Marker 規則

Selection evidence 的回歸測試必須區分 confirmed-none、unsupported、timeout、
source-changed、modifier-timeout 與 cancelled。Direct Action／朗讀的 unknown
不得自動使用舊剪貼簿；Entry Panel 只在 unknown、不需放開修飾鍵、且已有 frozen
clipboard 時自動採用。modifier_timeout 必須保持 failed/retry，auto use_clipboard
零次；明確 UseEntryPanelClipboard 仍可採用凍結輸入，stale Panel ID 不生效。空
clipboard 維持 retry。UIA worker 必須驗證同 HWND/PID 順序重用、64 次回收、
換來源先退役、並發 overflow 隔離，以及逾時／取消／錯型／失敗後立即終止回收。
原視窗 ancestry、virtual focus 與選取 range 變更必須丟棄結果。modifier gate
必須證明在來源檢查與唯讀 probe 之後，只保護有正面選取或 selection-only
Copy 證據的相容路徑。none/selected 的 modifier 輪詢必須為零；held Copy
逾時必須零 Copy、零 writes，放開後來源改變也不得 Copy。Anki 灰卡測試須拒絕泛用 Python／寬鬆路徑，
且只在 inner card SetFocus 後的 MainWebView ancestry 授予 Copy。
Entry Panel 必須驗證首次 projection 之前綁定來源，以及 frozen input 不被 live
clipboard 變更取代。
`tests/platform/test_selection_uia_integration.py` 是另行啟用的 Windows 真實
RichTextBox 測試，涵蓋選取、重複相同選取與只有游標；不得將其當成所有 app
皆受支援的證據。
同一 probe 必須跨三次讀取重用，finally 同時清理 probe 與 UI host。
`tests/platform/test_selection_worker_lifecycle.py -m integration` 使用受控真實
子行程驗證 reuse、retirement、EOF、malformed response、取消、overflow 並行停止、
停止後拒絕新請求與晚到 process 清理；不讀取使用者來源或剪貼簿。
停止的 2 秒是所有 worker 共用額度，必須涵蓋強制終止與退出確認；無法確認
時回報失敗並保留 ownership，不得將 timeout 當成成功。
退休失敗必須先解除 owned pointer，下一次 capture 使用新 worker；stop 仍回報
失敗。retiring/cancelled 期間的空回應、例外與無效結果不得誤報引擎故障。
AST 守門驗證 emit reasons 屬 core 封閉集合，app/UI/services 不比對 reason
字串或維護第二個 reason 集合。朗讀通知須覆蓋四種 guidance 類別。

`scripts/selection_reliability_gate.py --iterations 3` 每個 seed 執行 480 案、
27 場景 deterministic policy matrix，以 simulation monotonic/wait 取代真實
sleep；跨次比較 outcome fingerprints，不同則 nondeterministic 並失敗。
六項違規為 policy、clipboard_dirty、unknown_as_none、blind_copy、
copy_while_held、text_mismatch；policy/exact rate 必須全對，六項皆零，p95
小於 1 ms。all-none mutation 必須被拒絕且 unknown_as_none 大於零。
`--cases` 不得小於 27。輸出只含 metadata/hash、reason_histogram 與計數；
延遲只屬 simulation，不得當作裝置證據。必須先寫政策 oracle 的紅燈，再改 production。

`scripts/selection_desktop_loop.py --mode auto --rounds 20` 是獨立装置證據：
owned WinForms host 先取得前景焦點再設定選取，做一次不記錄、剪貼簿指紋不變的
warmup，接著隨機輪替五狀態。held 只用 adapter modifier state，禁止合成按鍵。
至少 100 案、held 全部 selected、剪貼簿全部保留、unknown_as_none 零次，
p50 不超過 50 ms、p95 不超過 130 ms。
`--mode attended --rounds 5` 才驗證實體 Alt 與主程式的熱鍵派送；四狀態含
held_after_open，共 20 案。每案只讀 matching host window token 的新增 capture
log bytes，15 秒內無紀錄就是失敗。實體操作後按 Esc，再點 host「下一案」；
不得在尚未放開／關閉時自動換場景。使用本 checkout 的 `--log logs/clipai.log`，
安裝版預設 `%LOCALAPPDATA%/ClipAI/logs/clipai.log`。Held 類全為 selected、
no_capture_logged 零次、剪貼簿指紋不變才算通過。
兩模式 exit 0/1/2/3 分別為 pass/fail/arguments/blocked；環境 blocked 不能算 pass。
剪貼簿呼叫只有確切 Clipboard is busy 重試 20 次、間隔 0.25 秒，其他 OSError 冒泡；
用盡回 blocked。finally 必須 probe.stop → host shutdown（兩秒後 kill）→
restore_if_unchanged。所有 JSONL 必須拒絕三個測試 fixture 字串，保留失敗與部分
案數，且不得記錄選取／剪貼簿原文。
`scripts/branch_loop.ps1 -Step <step> [-Desktop]` 按階段保存 targeted、architecture、
unit、policy 與可選 auto 結果，只追加 branch-loop.jsonl 並拒絕測試數下降。
tracked selection-reliability.jsonl 只在最後階段更新。ADR-0021 的實測數字均連到
已提交 JSONL，人工證據不能由 auto 代替。
`scripts/selection_probe_content_free.py` 在互動桌面輸出 status/reason/capability/
elapsed 與雜湊來源 identity，不記文字或 executable path。
`scripts/popup_first_frame_benchmark.py` 建立 production Entry Panel／result Popup，
處理真實 Tk idle layout/paint，驗證 surface 可見，再以 `DwmFlush` 等待 Windows compositor
settlement；它量測 first frame 與同 host Entry Panel → Popup reclaim，預設 p95
門檻 150 ms，結果以 JSONL 保存。Synthetic frame construction 不得標示為此 gate。

`scripts/voice_focus_reliability_gate.py` 每個 seed 執行 480 案 deterministic
foreground-lock simulation；必須驗證 focus acquisition、lock timeout 還原與 input queue
反序 detach 全數成功，p95 不超過 0.05ms。輸出只含 aggregate metrics，且每筆固定
`content_recorded=false`、`device_evidence=false`。

Presentation unit tests 必須在未建立 Tk widget 時覆蓋 heading、list、ordered、spacer、
break hint、newline 與 canonical selection projection。Editable tests 必須拒絕任何
display hint、timer normalization 或重複 `<<Modified>>` binding；IME tests 必須驗證
Headless false、zero context 與 native exception fail closed，並由 architecture test 阻止
`ctypes`／`imm32` 外洩至 UI。
`RenderedContent` 必須 immutable、Tk-free，from_plan 保留 segment canonical
串接的尾端換行，無 plan 使用 fallback_text，appended 不保留舊 segments。
唯讀 semantic_content 的 widget.get 必須可設為 pytest.fail；只有 Voice Draft
editing callback 存在時可讀 widget 並 strip hints。Editing 切換不清 block ranges。
Entry × 的實際 Tk smoke 驗證 Popup 同款樣式、Esc tooltip 與 close intent。

`integration` marker 表示測試會碰真實外部世界，例如：

- OS clipboard。
- keyboard listener。
- Tkinter/WebView。
- notification。
- TTS/STT。
- 真實 provider 或本機 provider。

預設 pytest 不跑 integration tests。需要明確指定：

```powershell
python -m pytest -m integration
```

`slow` marker 表示測試成本較高，但不一定碰真實外部世界。

## 最終原則

穩定性是 ClipAI 的產品功能。

測試架構不是附屬品，而是架構設計的一部分。每一個新功能都應思考：這個功能的真實世界接縫在哪裡？測試時能不能拔掉？如果不能，代表架構還沒有切乾淨。


### Entry Panel contextual-question entry

Root slot 8 must remain fixed at the bottom of the root after category 7 without changing slots
1–7. Coordinator tests cover pending/disabled state, root-only selection and
Back navigation. Runtime tests cover click and held-Alt selection, frozen source
reuse, unavailable input, Workflow lineage, pre-projection surface handoff and
no capture/provider work before question submission. Native Panel smoke checks
that the fixed entry renders and dispatches slot 8.

### Result Popup opacity

Preference tests cover legacy defaults, atomic saves, save failures, and the
tray's pending and selected values. The shared-host test verifies that a stale
lease cannot change another surface's alpha. The Windows Tk smoke exercises
pointer positions across the Popup, keyboard input, editing, and capture
projection. Visual readability over light and dark documents is a desktop
acceptance check.
