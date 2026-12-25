"""手動測試練習用後端：真的後端程式，但試算表、LINE 登入、推播都換成假的。

- 試算表：放在記憶體裡，重啟或呼叫「重設」就回到初始資料。
- LINE 登入：只認 token-staff（服務台陳阿姨）、token-admin（管理員）、token-user（已同意個資告知的信眾）、
  token-guest（還沒同意的信眾）。
- 推播與回覆：不會真的送出，改記在「推播紀錄」「回覆紀錄」裡，可以用 GET /practice/sheet 查看。
- AI 模型：換成假的，固定回一句話；POST /practice/ai {"mode": "down"} 可以模擬模型全部掛掉。
- LINE 聊天訊息：POST /practice/line-event 代替 LINE 平台，把訊息簽章後送進真正的 /webhook。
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
WEBHOOK_SECRET = "practice-only-secret"  # 只用來替練習訊息簽章，不是真的 LINE 密鑰
os.environ["LINE_CHANNEL_SECRET"] = WEBHOOK_SECRET
os.chdir(backend)
sys.path.insert(0, str(backend))

import base64  # noqa: E402
import hashlib  # noqa: E402
import hmac  # noqa: E402
import json  # noqa: E402

import uvicorn  # noqa: E402
from fastapi import Body, HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app as app_module  # noqa: E402
import sheets  # noqa: E402

STAFF = "U" + "c" * 32
ADMIN = "U" + "d" * 32
USER = "U" + "a" * 32
GUEST = "U" + "b" * 32  # 還沒同意個資告知的信眾
TOKENS = {"token-staff": STAFF, "token-admin": ADMIN, "token-user": USER, "token-guest": GUEST}
GROUP = "C" + "9" * 32
SPEAKERS = {"staff": STAFF, "admin": ADMIN, "user": USER, "guest": GUEST}
PUSHES = []
REPLIES = []
AI_CALLS = []
AI_MODE = {"mode": "ok"}
AI_REPLY = "【練習用 AI 回覆】信士您好，這是假模型的固定回答。"


class FakeMessagingApi:
    """取代 LINE Messaging API：只把要送出的訊息記下來。"""

    def __init__(self, api_client=None):
        pass

    def push_message(self, request):
        PUSHES.append({"to": request.to[-6:], "text": request.messages[0].text})

    def reply_message(self, request):
        REPLIES.append({"reply_token": request.reply_token, "text": request.messages[0].text})

    def __getattr__(self, name):  # 載入動畫等其他呼叫一律略過
        return lambda *args, **kwargs: None


class FakeBlobApi:
    def __init__(self, api_client=None):
        pass

    def get_message_content(self, message_id):
        return b"practice-image"


class FakeModel:
    """取代 Gemini／NVIDIA：記錄每次呼叫；mode=down 時模擬逾時。"""

    def __init__(self):
        self.chat = self
        self.completions = self

    def create(self, model, messages, **kwargs):
        user = messages[-1]["content"]
        AI_CALLS.append({"question": user if isinstance(user, str) else "（圖片）"})
        if AI_MODE["mode"] == "down":
            raise TimeoutError("practice: model down")

        class Msg:
            content = AI_REPLY
            reasoning_content = ""

        class Choice:
            message = Msg()

        class Response:
            choices = [Choice()]

        return Response()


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
    REPLIES.clear()
    AI_CALLS.clear()
    AI_MODE["mode"] = "ok"
    for name in ("PENDING_FORTUNES", "LAST_PUSHED_FORTUNES"):
        getattr(app_module, name, {}).clear()
    staff = sheets._worksheet("staff")
    staff.rows[1:] = [[STAFF, "陳阿姨", "服務台", "是"], [ADMIN, "林總幹事", "管理員", "是"]]
    lighting = sheets._worksheet("lighting")
    lighting.append_row(["L20261215-TEST", "2026-12-15 09:00:00", USER, "天上聖母光明燈",
                         "測試甲", "甲子年正月初一", "台中市測試路1號", "", "待確認", ""])
    sheets._worksheet("audit")
    if "members" in sheets.SHEETS:
        sheets.upsert_member(USER, "測試甲", consent_version=app_module.CONSENT_VERSION)
    for key in ("fortunes", "settings"):
        if key in sheets.SHEETS:
            sheets._worksheet(key)


def fake_verify(token):
    if not isinstance(token, str) or token not in TOKENS:
        raise HTTPException(status_code=401, detail="Invalid LINE ID token")
    return TOKENS[token]


sheets.is_enabled = lambda: True
sheets._open_spreadsheet = lambda: book
app_module.verify_line_id_token = fake_verify
app_module.notify_member = lambda user_id, text: PUSHES.append({"to": user_id[-6:], "text": text})
app_module.MessagingApi = FakeMessagingApi
app_module.MessagingApiBlob = FakeBlobApi
fake_model = FakeModel()
app_module.ai_candidates = lambda vision=False: [("Fake", fake_model, "fake-model", {})]


@app_module.app.get("/practice/sheet")
def practice_sheet():
    """查看假試算表的點燈登記、操作紀錄與推播紀錄。"""
    def table(key):
        rows = sheets._worksheet(key).get_all_values()
        return [dict(zip(rows[0], row)) for row in rows[1:]]
    result = {"點燈登記": table("lighting"), "操作紀錄": table("audit"), "推播紀錄": PUSHES,
              "回覆紀錄": REPLIES, "AI 呼叫紀錄": AI_CALLS, "AI 狀態": AI_MODE["mode"]}
    if "fortunes" in sheets.SHEETS:
        result["求籤紀錄"] = table("fortunes")
    if "settings" in sheets.SHEETS:
        result["設定"] = table("settings")
    return result


@app_module.app.post("/practice/reset")
def practice_reset():
    reset()
    return {"status": "reset"}


@app_module.app.post("/practice/ai")
def practice_ai(data: dict = Body(...)):
    """切換假 AI：{"mode": "ok"} 正常回答，{"mode": "down"} 模擬所有模型都逾時。"""
    if data.get("mode") not in ("ok", "down"):
        raise HTTPException(status_code=400, detail="mode 只能是 ok 或 down")
    AI_MODE["mode"] = data["mode"]
    return {"AI 狀態": AI_MODE["mode"]}


@app_module.app.post("/practice/line-event")
def practice_line_event(data: dict = Body(...)):
    """代替 LINE 平台送一則聊天事件進 /webhook（會幫忙簽章），回傳 Bot 因此送出的訊息。

    chat：user（一對一）、group（群組）、room（多人聊天室）
    speaker：user（信眾）、staff（服務台陳阿姨）、admin（管理員林總幹事）
    type：text（預設，需附 text）、image（圖片）、join（Bot 被邀進群組）
    """
    chat = data.get("chat", "user")
    speaker = data.get("speaker", "user")
    kind = data.get("type", "text")
    if chat not in ("user", "group", "room") or speaker not in SPEAKERS or kind not in ("text", "image", "join"):
        raise HTTPException(status_code=400, detail="chat、speaker 或 type 的值不對，請看 /docs 的說明")

    source = {"type": chat, "userId": SPEAKERS[speaker]}
    if chat == "group":
        source["groupId"] = GROUP
    elif chat == "room":
        source["roomId"] = "R" + "9" * 32
    number = len(REPLIES) + len(AI_CALLS) + len(PUSHES) + 1
    event = {"mode": "active", "timestamp": 1797300000000, "source": source,
             "webhookEventId": f"practice{number:04d}", "deliveryContext": {"isRedelivery": False}}
    if kind == "join":
        event.update({"type": "join", "replyToken": f"reply-{number}"})
    else:
        message = {"id": str(1000 + number), "quoteToken": "q"}
        if kind == "text":
            message.update({"type": "text", "text": str(data.get("text", ""))})
        else:
            message.update({"type": "image", "contentProvider": {"type": "line"}})
        event.update({"type": "message", "replyToken": f"reply-{number}", "message": message})

    body = json.dumps({"destination": "practice", "events": [event]}, ensure_ascii=False)
    digest = hmac.new(WEBHOOK_SECRET.encode(), body.encode("utf-8"), hashlib.sha256).digest()
    before = (len(REPLIES), len(PUSHES), len(AI_CALLS))
    response = TestClient(app_module.app).post(
        "/webhook", content=body.encode("utf-8"),
        headers={"X-Line-Signature": base64.b64encode(digest).decode(), "Content-Type": "application/json"})
    settings = {row[0]: row[1] for row in sheets._worksheet("settings").get_all_values()[1:] if len(row) > 1} \
        if "settings" in sheets.SHEETS else {}
    return {"webhook_status": response.status_code,
            "bot_replies": [r["text"] for r in REPLIES[before[0]:]],
            "bot_pushes": [p["text"] for p in PUSHES[before[1]:]],
            "ai_called": len(AI_CALLS) > before[2],
            "committee_group_set": bool(settings.get("委員群組"))}


reset()
print(f"練習用後端：{backend}，http://localhost:{port}")
uvicorn.run(app_module.app, host="127.0.0.1", port=port, log_level="warning")
