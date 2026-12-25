# Postman 手動測試練習

在本機同時跑「修正前」與「修正後」兩個後端，用 Postman 親手重現 BUG-1，再確認修正有效。

練習用後端（`practice_server.py`）跑的是真的後端程式，只把外部服務換成假的：

| 外部服務 | 換成 |
|---|---|
| Google 試算表 | 記憶體裡的假試算表，初始有一筆「待確認」的登記 `L20261215-TEST` |
| LINE 登入 | 假 token：`token-staff`（工作人員）、`token-admin`（管理員）、`token-user`（信眾） |
| LINE 推播 | 不會送出，記在「推播紀錄」 |
| 密鑰 | 啟動前全部清空，不會連到任何外部服務 |

另外多了兩個練習用端點：`GET /practice/sheet` 查看試算表與推播紀錄、`POST /practice/reset` 回到初始資料。

## 啟動

在 `web_page/` 底下（需要先 `pip install -r backend/requirements.txt`）：

```bash
git worktree add ../linebye-before-fix main          # 修正前的程式（main 尚未合併修正時）
python docs/postman/practice_server.py ../linebye-before-fix/backend 8011
python docs/postman/practice_server.py backend 8012  # 另開一個終端機
```

## 操作

1. Postman → **Import** → 選 `BUG-1.postman_collection.json`。
2. 點集合名稱 → **Variables** 分頁，確認 `baseUrl` 是 `http://localhost:8011`（修正前）。
3. 依編號 0 → 5 逐一送出，每次看下方的 **Body** 與 **Test Results**。
4. 把 `baseUrl` 改成 `http://localhost:8012`（修正後），按 **Save**，再從 0 開始送一次。
5. 也可以用 **Runner** 一次跑完整個集合，比較兩邊有幾個測試失敗。

預期結果見 [MANUAL_TEST_CHECKLIST.md](../MANUAL_TEST_CHECKLIST.md) 第 8 節。

## 重新測試用的練習伺服器（8013）

`practice-retest`（`http://localhost:8013`）除了上面的功能，另外提供：

| 網址 | 用途 |
|---|---|
| `POST /practice/reset` | 重設資料、頻率限制計數、AI 狀態 |
| `GET /practice/sheet` | 看點燈登記、操作紀錄、推播紀錄、回覆紀錄、AI 呼叫紀錄、求籤紀錄、設定 |
| `POST /practice/ai` | `{"mode": "down"}` 模擬 AI 模型全部掛掉，`{"mode": "ok"}` 恢復 |
| `POST /practice/line-event` | 代替 LINE 送一則聊天訊息進真正的 `/webhook`，回傳 Bot 的反應 |

`/practice/line-event` 的內容：

```json
{ "chat": "group", "speaker": "admin", "type": "text", "text": "設為委員群組" }
```

- `chat`：`user`（一對一）、`group`（群組）、`room`（多人聊天室）
- `speaker`：`user`（信眾）、`guest`（未同意個資的信眾）、`staff`（服務台）、`admin`（管理員）
- `type`：`text`、`image`、`join`（Bot 被邀進群組）

假身分：`token-user`（已同意個資告知的信眾）、`token-guest`（尚未同意）、`token-staff`、`token-admin`。
