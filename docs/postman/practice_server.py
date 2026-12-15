"""手動測試練習用後端：真的後端程式，但試算表、LINE 登入、推播都換成假的。

- 試算表：放在記憶體裡，重啟或呼叫「重設」就回到初始資料。
- LINE 登入：只認 token-staff（工作人員陳阿姨）、token-admin（管理員）、token-user（信眾）。
- 推播：不會真的送出，改記在「推播紀錄」裡，可以用 GET /practice/sheet 查看。
- 所有密鑰在啟動前清空，不會連到 LINE、Google 或 AI 模型。

用法：python practice_server.py <backend 資料夾> <port>
例如：python docs/postman/practice_server.py backend 8012
"""
import os
import sys
from pathlib import Path

backend = Path(sys.argv[1]).resolve()
port = int(sys.argv[2])

# 先清空密鑰再載入後端（load_dotenv 不會覆蓋已經存在的環境變數）
for key in ["LINE_CHANNEL_SECRET", "LINE_CHANNEL_ACCESS_TOKEN", "LINE_CHANNEL_ID", "GEMINI_API_KEY",
            "NVIDIA_API_KEY", "GOOGLE_SERVICE_ACCOUNT_JSON", "TEMPLE_SHEET_ID", "ADMIN_LOG_TOKEN"]:
    os.environ[key] = ""
os.chdir(backend)
sys.path.insert(0, str(backend))

import uvicorn  # noqa: E402
from fastapi import HTTPException  # noqa: E402

import app as app_module  # noqa: E402
import sheets  # noqa: E402

STAFF = "U" + "c" * 32
ADMIN = "U" + "d" * 32
USER = "U" + "a" * 32
TOKENS = {"token-staff": STAFF, "token-admin": ADMIN, "token-user": USER}
PUSHES = []


class FakeWorksheet:
    def __init__(self):
        self.rows = []

    def get_all_values(self):
        return [list(row) for row in self.rows]

    def append_row(self, values, value_input_option=None):
        self.rows.append([str(v) for v in values])

    def update(self, range_name=None, values=None, value_input_option=None):
        start = range_name.split(":")[0]
        letters = "".join(ch for ch in start if ch.isalpha())
        row_number = int("".join(ch for ch in start if ch.isdigit()))
        col = 0
        for ch in letters:
            col = col * 26 + (ord(ch) - ord("A") + 1)
        col -= 1
        while len(self.rows) < row_number:
            self.rows.append([])
        row = self.rows[row_number - 1]
        for offset, value in enumerate(values[0]):
            while len(row) <= col + offset:
                row.append("")
            row[col + offset] = str(value)


class FakeSpreadsheet:
    def __init__(self):
        self.sheets = {}

    def worksheet(self, title):
        return self.sheets[title]

    def add_worksheet(self, title, rows, cols):
        self.sheets[title] = FakeWorksheet()
        return self.sheets[title]


book = FakeSpreadsheet()


def reset():
    """建立初始資料：兩位工作人員、一筆「待確認」的點燈登記。"""
    book.sheets.clear()
    sheets._worksheets.clear()
    app_module.RATE_LIMIT_BUCKETS.clear()
    PUSHES.clear()
    staff = sheets._worksheet("staff")
    staff.rows[1:] = [[STAFF, "陳阿姨", "服務台", "是"], [ADMIN, "林總幹事", "管理員", "是"]]
    lighting = sheets._worksheet("lighting")
    lighting.append_row(["L20261215-TEST", "2026-12-15 09:00:00", USER, "天上聖母光明燈",
                         "測試甲", "甲子年正月初一", "台中市測試路1號", "", "待確認", ""])
    sheets._worksheet("audit")


def fake_verify(token):
    if not isinstance(token, str) or token not in TOKENS:
        raise HTTPException(status_code=401, detail="Invalid LINE ID token")
    return TOKENS[token]


sheets.is_enabled = lambda: True
sheets._open_spreadsheet = lambda: book
app_module.verify_line_id_token = fake_verify
app_module.notify_member = lambda user_id, text: PUSHES.append({"to": user_id[-6:], "text": text})


@app_module.app.get("/practice/sheet")
def practice_sheet():
    """查看假試算表的點燈登記、操作紀錄與推播紀錄。"""
    def table(key):
        rows = sheets._worksheet(key).get_all_values()
        return [dict(zip(rows[0], row)) for row in rows[1:]]
    return {"點燈登記": table("lighting"), "操作紀錄": table("audit"), "推播紀錄": PUSHES}


@app_module.app.post("/practice/reset")
def practice_reset():
    reset()
    return {"status": "reset"}


reset()
print(f"練習用後端：{backend}，http://localhost:{port}")
uvicorn.run(app_module.app, host="127.0.0.1", port=port, log_level="warning")
