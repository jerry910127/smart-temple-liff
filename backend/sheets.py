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
    "lighting": ("點燈登記", ["登記編號", "登記時間", "LINE ID", "燈種", "姓名", "農曆生辰", "地址", "祈願", "處理狀態", "廟方備註", "處理人", "處理時間"]),
    "quest": ("解謎進度", ["LINE ID", "啟動時間", "已完成關卡", "通關時間", "擺飾兌換狀態", "兌換時間", "經手人"]),
    "fortunes": ("求籤紀錄", ["時間", "LINE ID", "籤號", "籤名"]),
    "staff": ("工作人員", ["LINE ID", "姓名", "角色", "啟用"]),
    "audit": ("操作紀錄", ["時間", "工作人員", "工作人員 LINE ID", "動作", "對象", "原狀態", "新狀態"]),
    "templates": ("列印格式", ["名稱", "內容"]),
    "settings": ("設定", ["項目", "值"]),
}

# 新建工作表時預先放入的內容，廟方之後可自行修改
SEED_ROWS = {
    "templates": [
        ["疏文", "具疏信士　{姓名}\n生於　{生辰}\n現居　{地址}\n誠心奉安　{燈種}　一盞\n祈求　{祈願}"],
        ["名冊標題", "萬春宮　點燈名冊"],
    ],
    "settings": [
        ["登記完成通知", "開"],
        ["收款通知", "開"],
        ["安燈通知", "開"],
        ["委員群組", ""],
    ],
}

LIGHTING_STATUSES = ["待確認", "已收款", "已安燈"]
# 點燈只能一步一步往前；往回改只能透過「復原」（undo_audit），而且會留下紀錄
LIGHTING_NEXT = {"待確認": "已收款", "已收款": "已安燈"}
# 同一人、同一份內容在這段時間內重送，視為連按兩次，回傳原本的登記編號
DUPLICATE_WINDOW = timedelta(minutes=10)

_lock = threading.Lock()
_spreadsheet = None
_worksheets = {}
_headers = {}
_logger = print


class SheetUserError(Exception):
    """操作本身不成立（例如找不到、已兌換過），訊息可直接顯示給工作人員；不視為系統錯誤。"""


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
    """取得工作表；不存在時自動建立並寫入欄位標題，舊工作表缺少的新欄位會補在最右側。"""
    if key not in _worksheets:
        title, headers = SHEETS[key]
        spreadsheet = _open_spreadsheet()
        try:
            ws = spreadsheet.worksheet(title)
        except Exception:
            ws = spreadsheet.add_worksheet(title=title, rows=1000, cols=len(headers))
            ws.append_row(headers, value_input_option="RAW")
            for row in SEED_ROWS.get(key, []):
                ws.append_row(row, value_input_option="RAW")
        _headers[key] = _ensure_headers(ws, headers)
        _worksheets[key] = ws
    return _worksheets[key]


def _ensure_headers(ws, headers):
    """缺少的欄位標題補在現有最右欄之後（不覆蓋廟方自行加的欄位），回傳完整標題列。"""
    rows = ws.get_all_values()
    current = list(rows[0]) if rows else []
    missing = [h for h in headers if h not in current]
    if missing:
        current = current + missing
        _write_row(ws, 1, current)
    return current


def _col(key: str, name: str) -> int:
    """依標題找欄位位置（從 0 起算）。"""
    return _headers[key].index(name)


def _col_letter(index: int) -> str:
    letters = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(ord("A") + rem) + letters
    return letters


def _update_cells(ws, row_number: int, values_by_col: dict):
    """只改指定的儲存格，不動同一列的其他欄位（包含廟方自己加的欄）。"""
    for col, value in values_by_col.items():
        cell = f"{_col_letter(col)}{row_number}"
        ws.update(range_name=cell, values=[[value]], value_input_option="RAW")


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
            except SheetUserError:
                raise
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
    end_column = _col_letter(len(values) - 1)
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
    """寫入一筆點燈登記，回傳 (登記編號, 是否新建立)；停用或失敗回傳 None。

    同一人在 DUPLICATE_WINDOW 內送出完全相同、仍待確認的登記（例如網路慢時連按兩次），
    不會新增第二筆，而是回傳原本的登記編號。整段在 _safe 的鎖裡執行，同時送出也只會有一筆。
    """
    key = (user_id, form["light_type"], form["name"], form["birth"], form["address"])

    def run():
        ws = _worksheet("lighting")
        now = datetime.now(TAIPEI)
        for row in ws.get_all_values()[1:]:
            registered_at = _parse_time(_cell(row, 1))
            if (tuple(_cell(row, i) for i in (2, 3, 4, 5, 6)) == key
                    and (_cell(row, 8) or "待確認") == "待確認"
                    and registered_at and now - registered_at < DUPLICATE_WINDOW):
                return _cell(row, 0), False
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
        return reg_no, True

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


# ---------- 廟方工作人員 ----------

def get_staff(user_id: str):
    """回傳啟用中的工作人員 {user_id, name, role}；不在名單或未啟用回傳 None。"""
    def run():
        _, row = _find_row(_worksheet("staff"), user_id, 0)
        if not row or _cell(row, 3).strip() != "是":
            return None
        role = "管理員" if _cell(row, 2).strip() == "管理員" else "服務台"
        return {"user_id": user_id, "name": _cell(row, 1).strip() or user_id[-6:], "role": role}

    return _safe("讀取工作人員", run)


def get_setting(key: str, default: str = "") -> str:
    def run():
        for row in _worksheet("settings").get_all_values()[1:]:
            if _cell(row, 0).strip() == key:
                return _cell(row, 1).strip()
        return default

    value = _safe("讀取設定", run, default=default)
    return default if value is None else value


def set_setting(key: str, value: str):
    def run():
        ws = _worksheet("settings")
        row_number, _ = _find_row(ws, key, 0)
        if row_number is None:
            ws.append_row([key, value], value_input_option="RAW")
        else:
            _write_row(ws, row_number, [key, value])

    _safe("寫入設定", run)


def setting_enabled(key: str) -> bool:
    """「設定」工作表裡的開關；沒寫或寫「開」視為開啟。"""
    return get_setting(key, "開") != "關"


def get_templates() -> dict:
    def run():
        return {
            _cell(row, 0).strip(): _cell(row, 1)
            for row in _worksheet("templates").get_all_values()[1:]
            if _cell(row, 0).strip()
        }

    templates = _safe("讀取列印格式", run, default=None)
    return templates if templates is not None else {name: text for name, text in SEED_ROWS["templates"]}


def _append_audit(staff: dict, action: str, target: str, old: str, new: str) -> int:
    """寫入操作紀錄並回傳列號（作為復原用的編號）。呼叫端須已持有鎖。"""
    ws = _worksheet("audit")
    ws.append_row([now_text(), staff["name"], staff["user_id"], action, target, old, new], value_input_option="RAW")
    return len(ws.get_all_values())


def _parse_time(text: str):
    try:
        return datetime.strptime(text.strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=TAIPEI)
    except (ValueError, AttributeError):
        return None


# ---------- 點燈（工作人員） ----------

def _lighting_dict(row, row_number: int) -> dict:
    return {
        "row": row_number,
        "registration_no": _cell(row, 0),
        "registered_at": _cell(row, 1),
        "user_id": _cell(row, 2),
        "light_type": _cell(row, 3),
        "name": _cell(row, 4),
        "birth": _cell(row, 5),
        "address": _cell(row, 6),
        "wish": _cell(row, 7),
        "status": _cell(row, 8) or "待確認",
        "note": _cell(row, 9),
        "handled_by": _cell(row, _col("lighting", "處理人")),
        "handled_at": _cell(row, _col("lighting", "處理時間")),
    }


def list_lighting(status: str = None, light_type: str = None, since: str = None, until: str = None):
    """列出點燈登記；since／until 為 YYYY-MM-DD（含當天）。依燈種、登記時間排序。"""
    def run():
        ws = _worksheet("lighting")
        items = []
        for row_number, row in enumerate(ws.get_all_values()[1:], start=2):
            if not _cell(row, 0):
                continue
            item = _lighting_dict(row, row_number)
            day = item["registered_at"][:10]
            if status and item["status"] != status:
                continue
            if light_type and item["light_type"] != light_type:
                continue
            if since and day < since:
                continue
            if until and day > until:
                continue
            items.append(item)
        items.sort(key=lambda i: (i["light_type"], i["registered_at"]))
        return items

    return _safe("讀取點燈登記", run, default=None)


def set_lighting_status(reg_no: str, new_status: str, staff: dict) -> dict:
    """改點燈處理狀態並留下操作紀錄；回傳 {item, audit_id, old_status}。"""
    if new_status not in LIGHTING_STATUSES:
        raise SheetUserError("狀態不正確")

    def run():
        ws = _worksheet("lighting")
        row_number, row = _find_row(ws, reg_no, 0)
        if row_number is None:
            raise SheetUserError("找不到這個登記編號")
        old = _cell(row, 8) or "待確認"
        if old == new_status:
            raise SheetUserError(f"這筆已經是「{new_status}」")
        if LIGHTING_NEXT.get(old) != new_status:
            raise SheetUserError(f"「{old}」不能直接改成「{new_status}」")
        now = now_text()
        _update_cells(ws, row_number, {
            8: new_status,
            _col("lighting", "處理人"): staff["name"],
            _col("lighting", "處理時間"): now,
        })
        audit_id = _append_audit(staff, "點燈狀態", reg_no, old, new_status)
        item = _lighting_dict(row, row_number)
        item.update(status=new_status, handled_by=staff["name"], handled_at=now)
        return {"item": item, "audit_id": audit_id, "old_status": old}

    return _safe("更新點燈狀態", run, retry=False)


# ---------- 擺飾兌換 ----------

def find_quest_by_code(code: str):
    """以 LINE ID 末 6 碼找解謎紀錄，附上信眾顯示名稱。"""
    code = (code or "").strip().lower()
    if len(code) != 6:
        raise SheetUserError("兌換碼是 6 碼")

    def run():
        names = {_cell(r, 0): _cell(r, 1) for r in _worksheet("members").get_all_values()[1:]}
        matches = []
        for row in _worksheet("quest").get_all_values()[1:]:
            user_id = _cell(row, 0)
            if user_id and user_id.lower().endswith(code):
                matches.append({
                    "user_id": user_id,
                    "display_name": names.get(user_id, ""),
                    "completed_at": _cell(row, 3),
                    "redeem_status": _cell(row, 4) or "未兌換",
                    "redeemed_at": _cell(row, 5),
                    "redeemed_by": _cell(row, 6),
                })
        return matches

    return _safe("查詢兌換碼", run, default=None)


def redeem_quest(user_id: str, staff: dict) -> dict:
    def run():
        ws = _worksheet("quest")
        row_number, row = _find_row(ws, user_id, 0)
        if row_number is None:
            raise SheetUserError("找不到這位信眾的解謎紀錄")
        if not _cell(row, 3):
            raise SheetUserError("這位信眾尚未通關")
        if _cell(row, 4) == "已兌換":
            raise SheetUserError(f"已於 {_cell(row, 5)} 兌換過（經手人：{_cell(row, 6)}）")
        now = now_text()
        _update_cells(ws, row_number, {4: "已兌換", 5: now, 6: staff["name"]})
        audit_id = _append_audit(staff, "擺飾兌換", user_id, _cell(row, 4) or "未兌換", "已兌換")
        return {"audit_id": audit_id, "redeemed_at": now}

    return _safe("擺飾兌換", run, retry=False)


# ---------- 復原 ----------

def undo_audit(audit_id: int, staff: dict) -> dict:
    """把一筆操作改回原狀態；只能復原自己的操作（管理員除外），且只能復原一次。"""
    def run():
        rows = _worksheet("audit").get_all_values()
        if not 2 <= audit_id <= len(rows):
            raise SheetUserError("找不到這筆操作紀錄")
        record = rows[audit_id - 1]
        action, target, old, new = _cell(record, 3), _cell(record, 4), _cell(record, 5), _cell(record, 6)
        if _cell(record, 2) != staff["user_id"] and staff["role"] != "管理員":
            raise SheetUserError("只能復原自己的操作")
        if action == "點燈狀態":
            ws = _worksheet("lighting")
            row_number, row = _find_row(ws, target, 0)
            if row_number is None or (_cell(row, 8) or "待確認") != new:
                raise SheetUserError("狀態已經變更，無法復原")
            _update_cells(ws, row_number, {
                8: old,
                _col("lighting", "處理人"): staff["name"],
                _col("lighting", "處理時間"): now_text(),
            })
        elif action == "擺飾兌換":
            ws = _worksheet("quest")
            row_number, row = _find_row(ws, target, 0)
            if row_number is None or _cell(row, 4) != "已兌換":
                raise SheetUserError("狀態已經變更，無法復原")
            _update_cells(ws, row_number, {4: old, 5: "", 6: ""})
        else:
            raise SheetUserError("這筆操作不能復原")
        _append_audit(staff, f"復原{action}", target, new, old)
        return {"action": action, "target": target, "status": old}

    return _safe("復原操作", run, retry=False)


# ---------- 週報 ----------

def weekly_stats(days: int = 7):
    """統計最近 days 天的數字；停用或失敗回傳 None。"""
    def run():
        since = datetime.now(TAIPEI) - timedelta(days=days)

        def recent(text):
            moment = _parse_time(text)
            return bool(moment and moment >= since)

        members = _worksheet("members").get_all_values()[1:]
        lighting = _worksheet("lighting").get_all_values()[1:]
        quest = _worksheet("quest").get_all_values()[1:]
        fortunes = _worksheet("fortunes").get_all_values()[1:]

        by_type = {}
        for row in lighting:
            if recent(_cell(row, 1)):
                by_type[_cell(row, 3)] = by_type.get(_cell(row, 3), 0) + 1
        status_counts = {s: 0 for s in LIGHTING_STATUSES}
        for row in lighting:
            if _cell(row, 0):
                status = _cell(row, 8) or "待確認"
                status_counts[status] = status_counts.get(status, 0) + 1
        return {
            "days": days,
            "new_members": sum(1 for r in members if recent(_cell(r, 2))),
            "lighting_new": sum(by_type.values()),
            "lighting_by_type": by_type,
            "lighting_status": status_counts,
            "quest_activated": sum(1 for r in quest if recent(_cell(r, 1))),
            "quest_completed": sum(1 for r in quest if recent(_cell(r, 3))),
            "quest_redeemed": sum(1 for r in quest if recent(_cell(r, 5))),
            "fortunes": sum(1 for r in fortunes if recent(_cell(r, 0))),
        }

    return _safe("統計週報", run, default=None)
