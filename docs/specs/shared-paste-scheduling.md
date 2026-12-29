# Popup、直接輸出與行內聽寫共用貼上排程

Q1–Q18 已確認。本規格定義實作與驗收條件。

三個入口共用一次接納、一次輸出登記和一處工作提交。使用者觸發第二次貼上時，原操作保有執行權、取消權與畫面狀態。每次請求只產生一次有效的終止回饋。目標程式是否實際收到內容，無法由派送結果推定。

## 1. 入口與責任（Q1、Q4–Q6、Q14）

| 入口 | 觸發時凍結的事實 | 入口負責的回饋 |
| --- | --- | --- |
| Popup | 操作 ID、Workflow ID、明確選取文字或目前顯示步驟的語意內容、目標 | 按鈕狀態、失敗提示、可用的手動貼上方式 |
| 直接輸出 | 操作 ID、Workflow ID、步驟 ID、已驗證的替換文字與原始目標證據 | 保留預覽、結束隱藏 Workflow 或要求核對原欄位 |
| 行內聽寫 | 操作 ID、互動 ID、原始辨識文字、此次要貼上的文字與凍結目標 | 聽寫狀態、Recovery、明確 Copy 或放棄。沿用獨立互動生命週期 |

入口先驗證輸入。Popup 無目標時以 no_target_observed 處理，無文字時略過復原複製。直接輸出證據不足時回預覽。行內聽寫缺少文字或目標時結束等待，僅在有可用文字時提供 Copy。所有入口沿用既有輸入與目標驗證，呈現、焦點變更或 Workflow revision 都不能自行觸發貼上。

| 模組 | 唯一責任 |
| --- | --- |
| [runtime_outputs.py](../../ClipAI/app/runtime_outputs.py) | 串接接納、輸出登記、互動工作提交及取消鉤子，執行已決定的復原動作 |
| [paste_operation.py](../../ClipAI/services/paste_operation.py) | 容器內唯一的 Paste 接納、取消意圖、派送事實、清理結果及終止命令 |
| [output_operation.py](../../ClipAI/services/output_operation.py) | 輸出紀錄、tracker、取消權、單次結算、既有 paste_outcome_result 映射及可獨立測試的復原政策 |
| [task_supervisor.py](../../ClipAI/app/task_supervisor.py) | 依操作 ID 提交 interactive 工作及轉送取消 |
| [clipboard_transaction.py](../../ClipAI/services/clipboard_transaction.py) | 暫時寫入、條件還原及永久寫入的序列化 |
| [runtime.py](../../ClipAI/app/runtime.py) | 依來源路由有序完成命令，讓各入口核對自身身分 |
| [runtime_workflows.py](../../ClipAI/app/runtime_workflows.py) | Workflow 存續、前景歸屬與直接輸出預覽 |
| [voice_input.py](../../ClipAI/services/voice_input.py) | 行內互動生命週期、辨識文字與 Recovery |

沿用上述模組。app 只保留排程與中斷需要的身分。禁止另建 Paste registry、工作佇列、剪貼簿鎖、還原快照或全域事件通道。

## 2. 排程介面與順序（Q2、Q3、Q6、Q10、Q13）

在 app 內共用下列私有介面。所有呼叫點明確判斷 state，禁止對結果物件做真假值判斷。檢查 paste_english 及其呼叫端、測試替身，避免遺留舊的布林判斷。

```python
def _schedule_paste(
    self,
    intent: OutputOperationIntent,
    target: PasteTarget,
) -> PasteScheduleResult:
    ...
```

PasteScheduleResult 是 frozen dataclass。state 使用 PasteScheduleState，failure 使用 PasteFailure | None。以建構驗證排除非法組合。已知錯誤沿用型別化原因，未知例外轉為 unknown 與安全訊息。跨模組結果僅傳遞不可變的原因與訊息值，避免傳遞原始例外與 traceback。

| state | failure | 呼叫端責任 |
| --- | --- | --- |
| START_FAILED | 必填 | 接納前失敗，確定不會收到 Paste 完成命令。由入口處理一次失敗 |
| COMPLETION_MANAGED | 必為 None | 已接手或已送出完成命令。禁止入口再補發失敗、重試貼上或自行複製 |

Q13 取代 Q4 中先登記再接納的順序。Q8 的資源回滾由輸出模組執行，Paste 終止結果由 Paste 模組決定。

```mermaid
flowchart TD
    V[入口驗證] -->|有效| A[admit]
    V -->|無效| L[入口回饋]
    A -->|確定未接納且無命令| L
    A -->|忙碌| R[拒絕 B 並送出 B 的完成命令]
    A -->|接納| B[begin]
    B -->|成功| S[submit interactive]
    B -->|失敗| T[回滾本次資源] --> F[fail_to_start]
    S -->|失敗| F
    S -->|成功| E[execute]
    E --> C[完成命令]
    F --> C
    C --> I[核對身分與復原政策]
    R --> I
```

1. 用同一組 operation_id、workflow_id、origin、text、target 建立 PasteRequest。admit 必須保證接納前例外不殘留 membership，也沒有已送出的完成命令。若內部已接手，依實際身分走既有終止路徑。禁止只憑捕獲例外推斷尚未接手。
2. 忙碌時由 admit 發出一次 failed / not_dispatched / not_required，原因為 another_paste_active。直接回傳 COMPLETION_MANAGED。跳過 begin 與 submit。
3. 接納後才呼叫 begin。若失敗，先回滾本次取得的資源，再呼叫 fail_to_start(operation_id, error)。提交失敗也走 fail_to_start。兩者均回傳 COMPLETION_MANAGED。若取消已先結算，fail_to_start 回傳 False 時沿用先前結果。
4. 唯一提交點以 operation_id 執行 execute，取消鉤子只呼叫對應的 request_cancel。工作開始前取消可直接終止，晚啟動的工作必須無效。執行中取消等待實際派送與清理完成。派送後收到取消仍保留派送事實。
5. 先釋放 Paste membership 與剪貼簿交易，再經既有命令佇列送出 PasteOperationCompleted。工作返回、Future 完成與畫面更新都不能取代該命令。

## 3. 原子性、重疊與晚到通知（Q6、Q8、Q10）

**輸出登記。** begin 對 Copy、Paste、Archive、Speech 共用。逐一保護 tracker 建立、取消權取得、紀錄替換、舊紀錄釋放與 Pending 呈現。失敗時依本次身分回滾，已取得的 handle 與 lease 各釋放一次。即使 tracker 拋錯，仍須在 finally 釋放 lease。若新操作已取代該紀錄，回滾不能移除新紀錄。已結算的舊操作不得復活。行內聽寫沿用既有中斷歸屬。

**接納後 begin 失敗。** 現行 PasteOperationCompleted 只有 ID、origin 和 outcome。Popup 若失去原 OutputOperationIntent，就無法安全復原觸發當下的選文。建議由 OutputOperationCoordinator 利用既有輸出紀錄保留此次接納的不可變 intent 至完成命令消費，回滾時清空已釋放的資源引用。該紀錄只供比對與結算，沒有執行權或取消權。已發出的 Pending 由同一次終止結算收尾。由 settle 唯一投影終止狀態，避免 begin 和 fail_to_start 各顯示一次失敗。工作流關閉、替換或 shutdown 時清除殘留引用。禁止重讀畫面、取新步驟文字或將原文寫進診斷。

**重疊。** A 執行時 B 遭拒，B 不取得 tracker、lease 或 Pending。Popup 以 B 的身分顯示一次短暫忙碌提示，維持 A 的 Pending 與 Esc 歸屬。直接輸出 B 留在預覽，行內 B 保留可操作的文字。即使 B 在驗證階段就失敗，也不能透過現有 _reject_paste 再次 begin 取代 A。若該次請求會干擾正在進行的 Paste，優先保護 A，略過復原寫入。

**完成命令。** Popup 的一般終止結果需匹配 Workflow、操作 ID 與 kind。忙碌拒絕走獨立提示，不能對 A 呼叫 settle。直接輸出另核對原始步驟及 WorkflowOrigin，行內另核對 interaction_id 和 operation_id。各入口只接受一次有效結果。失去輸出登記不代表行內或直接輸出的合法拒絕通知應被捨棄。

在複製、改變前景、關閉 Popup、發出通知及進入 Recovery **之前**完成身分檢查。特別測試 A 已釋放、完成命令尚在排隊、B 已接納的順序。A 的晚到命令不得寫入剪貼簿、移除 B 的取消權或改動 B 的畫面。Popup 僅在有效的 dispatched_unconfirmed 且目前 Workflow 可見、未釘選、仍為前景時，沿用既有前景釋放規則。命令逐筆消費，與可合併的 Workflow 快照分開。

## 4. 復原政策（Q5、Q7、Q9、Q11、Q12）

在 services/output_operation.py 以純函式依 origin、狀態、delivery、cleanup、reason、needs_review 和可用文字決定復原動作。以既有型別表達，必要時採小型列舉。app 執行副作用。Workflow 與聽寫模組各自決定畫面生命週期。

| 情境 | Popup | 直接輸出 | 行內聽寫 |
| --- | --- | --- | --- |
| 驗證失敗、START_FAILED、一般 failed，確定未派送 | 有文字才自動 Copy，顯示原因 | 保留預覽及原因 | 有文字進 Recovery，等待明確 Copy 或放棄 |
| another_paste_active | 忙碌提示，保留 A | 保留預覽 | 保留原文供手動處理 |
| cancelled 且未派送 | 依既有政策復原文字 | 結束並回饋取消 | 結束，尊重放棄意圖 |
| dispatched_unconfirmed | 顯示已送出、可核對 | 依既有規則結束 | 完成互動並提示核對 |
| 已派送且 needs_review | 提醒核對 | 顯示預覽與核對提示 | 保留核對提示 |
| cleanup_failed | 呈現清理警告 | 已派送時警告核對，未派送時保留預覽與警告 | 保留警告與內容供使用者處理 |

優先保護派送與清理事實。若已派送、清理失敗、收到重疊拒絕、操作已過期或原文為空，一律略過自動 Copy。即使 needs_review 映射為畫面失敗，也要保留已派送事實。任何來源都不自動重送 Paste。行內聽寫的永久複製只由明確 Copy 意圖啟動。

Popup 復原只透過既有 OutputActions.copy 與容器共用 ClipboardTransactionCoordinator 執行。複製成功後才提示可按 Ctrl+V。禁止重讀或覆蓋已由外部更新且應受保護的剪貼簿內容。所有貼上終止狀態限定為 failed、cancelled、dispatched_unconfirmed、cleanup_failed。

**雙重失敗。** 建議在 OutputOperationResult 末端加入預設為 None 的 recovery_reason，型別為 PasteFailureReason | None。reason 保留原始原因，PasteOutcome 保留派送與清理事實。復原複製失敗時記錄 recovery_reason = clipboard_unavailable，再執行一次 settle。取代 _preserve_failed_paste_content 內提前 fail 並丟失原始原因的行為。取消後復原失敗也要呈現復原錯誤，保留原取消事實。診斷只記錄允許的身分、狀態和型別化原因。

範例：原始 reason 為 target_changed，復原失敗為 clipboard_unavailable。畫面顯示「原目標視窗已切換，無法貼上。剪貼簿目前無法使用，請稍後手動複製。」只送一筆終止回報。

## 5. 驗收（Q15）

以公開入口和可觀察結果驗證。使用可控制工作啟動和命令消費時機的測試替身，關鍵重疊與取消案例再用真正的 PasteOperationCoordinator 驗證。避免以睡眠等待競態。

| 測試位置 | 必測情境與斷言 |
| --- | --- |
| [test_output_operation.py](../../tests/services/test_output_operation.py) | 四種操作逐階段注入例外，含 presenter、tracker、lease、替換與 cancel-all。無殘留資源、無幽靈中斷，舊結算無效 |
| [test_paste_operation.py](../../tests/services/test_paste_operation.py) | 一次接納、執行、終止。工作前取消、執行中取消、派送後取消、重複 execute、fail_to_start 與取消競爭 |
| [test_runtime.py](../../tests/app/test_runtime.py) | 三入口參數化驗證正常派送、接納前例外、begin 部分失敗、submit 失敗、重疊、取消、過期與重複完成、清理失敗。驗證輸出回報數、實際寫入次數與原文一致性 |
| [test_runtime_paste_cancellation.py](../../tests/app/test_runtime_paste_cancellation.py) | 同一 Popup 連按、跨 Workflow、三入口有序交叉重疊。B 被拒後 A 仍可取消及正常結算，A 先完成後 B 可獨立啟動 |
| [test_runtime_voice_input.py](../../tests/app/test_runtime_voice_input.py) | 所有失敗階段零自動 Copy，Recovery 可明確複製原文，放棄與舊互動通知不改變新互動 |
| [test_popup_control.py](../../tests/ui/test_popup_control.py) | A 的 Pending 不被 B 提示取代，拒絕提示冪等，舊結果不改變新按鈕或前景 |
| [test_paste_failure_contracts.py](../../tests/architecture/test_paste_failure_contracts.py) | 型別化原因、唯一剪貼簿擁有者、無平行 Paste registry。確認共用提交流程及跨層依賴方向 |

更新兩個既有斷言。重疊測試增加 A 的取消權、最終回報以及 B 零複製。雙重失敗測試改驗原始 reason 與 recovery_reason 同時保留。另驗 Popup 復原成功、無文字、外部剪貼簿變更、已派送需核對、未派送清理失敗及復原 Copy 本身失敗。不可只依畫面字串推斷結果。

依 [測試策略](../TESTING_STRATEGY.md) 執行目標測試、架構套件、完整單元套件及 Windows integration smoke。實機驗證完整 snapshot、暫時文字、條件還原、外部變更與原生格式。無桌面或案例跳過時分別記錄，禁止以模擬通過代替實機結果。

## 6. 遷移與回退（Q16）

1. 先記錄現有測試基線與失敗重現。回歸測試隨修正提交，保留既有派送和取消矩陣。
2. 強化共用 begin 的資源回滾。以四種操作逐階段故障測試驗收。
3. 一起切換接納順序、型別化結果、未完成登記的回報與忙碌提示。先驗證 Popup、直接輸出，並確保仍在舊路徑的行內請求不能取代其他操作。必要時和下一步合併為同一可發布變更。
4. 將行內聽寫接到相同排程，移除重複的 begun、admitted、submit、取消鉤子與啟動失敗分支。確認只有一處提交 Paste 工作。
5. 集中復原政策，加入第二個失敗原因，更新 UI、診斷與相容性測試。替換舊入口時同步移除舊決策。
6. 逐步同步對應合約，最後跑完整驗收。任一步若有重複派送、誤複製、取消權遺失、Pending 卡住或未確認派送被當作成功，停止發布並回退該組變更。依賴同一新契約的呼叫端與實作一同回退。

決策對照：[ADR-0003](../adr/0003-clipboard-transaction-ownership.md)、[ADR-0004](../adr/0004-paste-operation-commit-truth.md) 保留原有擁有權。實作時補充 [ADR-0008](../adr/0008-output-operation-settlement.md) 的接納順序與回滾、[ADR-0009](../adr/0009-typed-paste-failure-and-content-recovery.md) 的來源例外與雙重失敗，對齊 [ADR-0019](../adr/0019-inline-dictation-interaction-lifetime.md)、[ADR-0022](../adr/0022-right-alt-inline-pill-and-input-recovery.md)、[Popup 合約](../contracts/services/popup-output-actions-contract.md)、[行內聽寫合約](../contracts/services/inline-dictation-contract.md)、[架構規範](../ARCHITECTURE_BOUNDARIES.md) 與測試策略。

## 7. 已確認的介面細節

- Q17：接納後 begin 失敗，立即釋放 tracker 和取消權，僅由既有輸出紀錄保留不可變 intent 供一次完成通知比對與復原。Popup 忙碌拒絕由獨立提示呈現。
- Q18：以 reason 保留原始失敗，新增選填 recovery_reason 保存復原失敗，讓既有單一失敗呼叫端沿用原欄位。
