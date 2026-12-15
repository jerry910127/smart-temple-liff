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
