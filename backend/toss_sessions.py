"""實體擲筊場次：平板 App 開場次、信眾掃碼加入、App 回報結果。

只存在記憶體，不寫入信眾資料；場次最長 30 分鐘。後端重新啟動時進行中的場次會消失，請信眾重新掃碼。
"""
import secrets
import threading
import time

WAIT_SECONDS = 5 * 60       # QR Code 沒人掃的有效時間
ACTIVE_SECONDS = 30 * 60    # 信眾加入後的最長時間
KEEP_ENDED_SECONDS = 5 * 60  # 結束後保留給信眾頁面讀取
MAX_SESSIONS = 200
MAX_TOSSES = 50

RESULTS = {"sheng": "聖杯", "xiao": "笑杯", "yin": "陰杯"}


class TossError(Exception):
    """status 為 HTTP 狀態碼，訊息可直接顯示給使用者。"""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


_lock = threading.Lock()
_sessions = {}  # session_id -> dict
_now = time.time


def reset():
    with _lock:
        _sessions.clear()


def _purge():
    now = _now()
    for sid in [sid for sid, s in _sessions.items() if now >= s["expires_at"]]:
        del _sessions[sid]


def _get(session_id) -> dict:
    _purge()
    session = _sessions.get(session_id) if isinstance(session_id, str) else None
    if not session:
        raise TossError(404, "場次不存在或已過期，請重新開始")
    return session


def _by_code(code) -> dict:
    _purge()
    for session in _sessions.values():
        if isinstance(code, str) and secrets.compare_digest(session["code"].encode(), code.encode()):
            return session
    raise TossError(404, "QR Code 已過期，請廟方人員重新產生")


def create() -> dict:
    """session_id 只給平板；code 放進 QR Code 給信眾。兩者分開，掃碼的人無法假造結果。"""
    with _lock:
        _purge()
        if len(_sessions) >= MAX_SESSIONS:
            raise TossError(503, "目前場次太多，請稍後再試")
        session = {
            "session_id": secrets.token_urlsafe(24),
            "code": secrets.token_urlsafe(12),
            "watch_token": secrets.token_urlsafe(24),
            "user_id": None,
            "status": "waiting",
            "tosses": [],
            "expires_at": _now() + WAIT_SECONDS,
        }
        _sessions[session["session_id"]] = session
        return dict(session)


def join(code, user_id: str) -> dict:
    """回傳含 watch_token 的狀態；信眾頁面之後用它查詢結果，不必每次重新驗證 LINE 身分。"""
    with _lock:
        session = _by_code(code)
        if session["user_id"] not in (None, user_id):
            raise TossError(409, "這個 QR Code 已經有人使用，請廟方人員重新產生")
        if session["status"] == "waiting":
            session.update(user_id=user_id, status="active", expires_at=_now() + ACTIVE_SECONDS)
        return dict(public_view(session), watch_token=session["watch_token"])


def view_for_user(watch_token) -> dict:
    with _lock:
        _purge()
        for session in _sessions.values():
            if (session["user_id"] and isinstance(watch_token, str)
                    and secrets.compare_digest(session["watch_token"].encode(), watch_token.encode())):
                return public_view(session)
        raise TossError(404, "場次已結束或過期，請重新掃碼")


def view_for_device(session_id) -> dict:
    with _lock:
        return public_view(_get(session_id))


def add_result(session_id, toss_id: str, result: str, simulated: bool) -> dict:
    """同一個 toss_id 重送時不會重複計算，網路不穩時 App 可以放心重試。"""
    with _lock:
        session = _get(session_id)
        if any(t["id"] == toss_id for t in session["tosses"]):
            return public_view(session)
        if session["status"] != "active":
            raise TossError(409, "場次尚未有信眾加入，或已經結束")
        if len(session["tosses"]) >= MAX_TOSSES:
            raise TossError(409, "這個場次的擲筊次數已達上限")
        session["tosses"].append({"id": toss_id, "result": result, "simulated": simulated, "at": int(_now())})
        return public_view(session)


def end(session_id):
    """結束場次。回傳 (user_id, tosses)；已結束過則 user_id 為 None，避免重複推播。"""
    with _lock:
        session = _get(session_id)
        if session["status"] == "ended":
            return None, session["tosses"]
        user_id = session["user_id"]
        session.update(status="ended", expires_at=_now() + KEEP_ENDED_SECONDS)
        return user_id, list(session["tosses"])


def streak(tosses) -> int:
    """最後連續幾個聖杯。"""
    count = 0
    for toss in reversed(tosses):
        if toss["result"] != "sheng":
            break
        count += 1
    return count


def public_view(session) -> dict:
    """不含 session_id 與 LINE ID，可以回給平板或信眾。"""
    return {
        "session_status": session["status"],
        "tosses": [dict(t, label=RESULTS[t["result"]]) for t in session["tosses"]],
        "sheng_streak": streak(session["tosses"]),
    }


def summary_text(tosses) -> str:
    lines = ["🙏 萬春宮 擲筊結果", ""]
    lines += [f"第 {i} 次：{RESULTS[t['result']]}{'（測試）' if t['simulated'] else ''}"
              for i, t in enumerate(tosses, 1)]
    count = streak(tosses)
    if count >= 2:
        lines += ["", f"最後連續 {count} 個聖杯。"]
    if any(t["simulated"] for t in tosses):
        lines += ["", "※ 標示「測試」的結果含模擬筊杯，並非實際擲筊。"]
    return "\n".join(lines)
