"""廟方 Google 試算表存取層。

資料存放在廟方自己的 Google 試算表，後端以服務帳號寫入。
未設定 GOOGLE_SERVICE_ACCOUNT_JSON 與 TEMPLE_SHEET_ID 時停用（本機開發與測試用），
此時讀取回傳 None、寫入不做任何事。
"""
import base64
import json
import os
import secrets
import threading
from datetime import datetime, timedelta, timezone

TAIPEI = timezone(timedelta(hours=8))
QUEST_TOTAL_CHECKPOINTS = 6

# 工作表代號 → (工作表名稱, 欄位標題)。欄位順序即寫入順序，廟方可在最右側自行加欄。
SHEETS = {
    "members": ("信眾", ["LINE ID", "顯示名稱", "首次綁定時間", "最近互動時間", "好友狀態", "個資同意版本", "同意時間"]),
    "lighting": ("點燈登記", ["登記編號", "登記時間", "LINE ID", "燈種", "姓名", "農曆生辰", "地址", "祈願", "處理狀態", "廟方備註"]),
    "quest": ("解謎進度", ["LINE ID", "啟動時間", "已完成關卡", "通關時間", "擺飾兌換狀態", "兌換時間", "經手人"]),
    "fortunes": ("求籤紀錄", ["時間", "LINE ID", "籤號", "籤名"]),
}

_lock = threading.Lock()
_spreadsheet = None
_worksheets = {}
_logger = print


def set_logger(fn):
    global _logger
    _logger = fn


def is_enabled() -> bool:
    return bool(os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip() and os.getenv("TEMPLE_SHEET_ID", "").strip())


def now_text() -> str:
    return datetime.now(TAIPEI).strftime("%Y-%m-%d %H:%M:%S")


def _open_spreadsheet():
    global _spreadsheet
    if _spreadsheet is None:
        import gspread
        from google.oauth2.service_account import Credentials

        raw = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
        info = json.loads(base64.b64decode(raw).decode("utf-8"))
        creds = Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/spreadsheets"]
        )
        _spreadsheet = gspread.authorize(creds).open_by_key(os.getenv("TEMPLE_SHEET_ID", "").strip())
    return _spreadsheet


def _worksheet(key: str):
    """取得工作表；不存在時自動建立並寫入欄位標題。"""
    if key not in _worksheets:
        title, headers = SHEETS[key]
        spreadsheet = _open_spreadsheet()
        try:
            ws = spreadsheet.worksheet(title)
        except Exception:
            ws = spreadsheet.add_worksheet(title=title, rows=1000, cols=len(headers))
            ws.append_row(headers, value_input_option="RAW")
        _worksheets[key] = ws
    return _worksheets[key]


def _safe(action: str, fn, default=None, retry: bool = True):
    """失敗只記錄、不中斷主要流程（例如求籤推播）。

    retry=True 時失敗會重試一次；新增列的動作不重試，避免網路逾時造成重複資料。
    """
    if not is_enabled():
        return default
    attempts = 2 if retry else 1
    with _lock:
        for attempt in range(attempts):
            try:
                return fn()
            except Exception as error:
                _worksheets.clear()  # 工作表可能被改名或刪除，下次重新取得
                if attempt == attempts - 1:
                    _logger(f"試算表{action}失敗：{type(error).__name__}: {error}")
    return default


def _find_row(ws, user_id: str, column: int):
    """回傳 (列號, 該列內容)；列號從 1 起算，找不到回傳 (None, None)。"""
    rows = ws.get_all_values()
    for index, row in enumerate(rows[1:], start=2):
        if len(row) > column and row[column] == user_id:
            return index, row
    return None, None


def _cell(row, index: int) -> str:
    return row[index] if row and len(row) > index else ""


def _write_row(ws, row_number: int, values):
    end_column = chr(ord("A") + len(values) - 1)
    ws.update(range_name=f"A{row_number}:{end_column}{row_number}", values=[values], value_input_option="RAW")


# ---------- 信眾 ----------

def upsert_member(user_id: str, display_name: str = "", consent_version: str = None):
    def run():
        ws = _worksheet("members")
        now = now_text()
        row_number, row = _find_row(ws, user_id, 0)
        if row_number is None:
            ws.append_row(
                [user_id, display_name, now, now, "好友", consent_version or "", now if consent_version else ""],
                value_input_option="RAW",
            )
            return
        values = [
            user_id,
            display_name or _cell(row, 1),
            _cell(row, 2) or now,
            now,
            _cell(row, 4),
            consent_version or _cell(row, 5),
            now if consent_version else _cell(row, 6),
        ]
        _write_row(ws, row_number, values)

    _safe("寫入信眾", run)


def set_friend_status(user_id: str, status: str):
    """只更新已綁定（同意告知）的信眾；未綁定者不建立資料。"""
    def run():
        ws = _worksheet("members")
        now = now_text()
        row_number, row = _find_row(ws, user_id, 0)
        if row_number is None:
            return
        values = [_cell(row, i) for i in range(7)]
        values[3], values[4] = now, status
        _write_row(ws, row_number, values)

    _safe("更新好友狀態", run)


# ---------- 點燈 ----------

def append_lighting(user_id: str, form: dict):
    """寫入一筆點燈登記，回傳登記編號；停用或失敗回傳 None。"""
    def run():
        ws = _worksheet("lighting")
        now = datetime.now(TAIPEI)
        reg_no = f"L{now:%Y%m%d}-{secrets.token_hex(2).upper()}"
        ws.append_row(
            [
                reg_no,
                now.strftime("%Y-%m-%d %H:%M:%S"),
                user_id,
                form["light_type"],
                form["name"],
                form["birth"],
                form["address"],
                form.get("wish", ""),
                "待確認",
                "",
            ],
            value_input_option="RAW",
        )
        return reg_no

    return _safe("寫入點燈登記", run, retry=False)


# ---------- 解謎 ----------

def _parse_checkpoints(text: str):
    return sorted({int(part) for part in text.split(",") if part.strip().isdigit()})


def upsert_quest(user_id: str, activated: bool = False, checkpoint: int = None):
    """activated=True 記錄啟動時間；checkpoint 為 1~6 的關卡編號。"""
    def run():
        ws = _worksheet("quest")
        now = now_text()
        row_number, row = _find_row(ws, user_id, 0)
        values = [_cell(row, i) for i in range(7)] if row else [user_id, "", "", "", "未兌換", "", ""]
        if activated and not values[1]:
            values[1] = now
        if checkpoint:
            done = set(_parse_checkpoints(values[2]))
            done.add(checkpoint)
            values[2] = ",".join(str(n) for n in sorted(done))
            if len(done) >= QUEST_TOTAL_CHECKPOINTS and not values[3]:
                values[3] = now
        if row_number is None:
            ws.append_row(values, value_input_option="RAW")
        else:
            _write_row(ws, row_number, values)

    _safe("寫入解謎進度", run)


# ---------- 求籤 ----------

def append_fortune(user_id: str, lot_no: str, lot_name: str):
    def run():
        _worksheet("fortunes").append_row([now_text(), user_id, lot_no, lot_name], value_input_option="RAW")

    _safe("寫入求籤紀錄", run, retry=False)


# ---------- 讀取 ----------

def get_member_state(user_id: str):
    """回傳信眾目前狀態；停用或失敗回傳 None。"""
    def run():
        _, member = _find_row(_worksheet("members"), user_id, 0)
        _, quest = _find_row(_worksheet("quest"), user_id, 0)
        return {
            "consent_version": _cell(member, 5),
            "quest_activated": bool(_cell(quest, 1)),
            "quest_checkpoints": _parse_checkpoints(_cell(quest, 2)),
            "quest_completed": bool(_cell(quest, 3)),
            "quest_redeem_status": _cell(quest, 4) or ("未兌換" if quest else ""),
        }

    return _safe("讀取信眾狀態", run)
