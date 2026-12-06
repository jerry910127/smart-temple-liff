"""信眾綁定與廟方試算表寫入的測試。

不連 LINE、不連 Google：以假的 ID token 驗證與記憶體試算表取代。
執行：cd backend && python -m pytest tests
"""
import hashlib
import os
import sys

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as app_module  # noqa: E402
import sheets  # noqa: E402

USER = "U" + "a" * 32
OTHER = "U" + "b" * 32
TOKENS = {"token-user": USER, "token-other": OTHER}


class FakeWorksheet:
    def __init__(self):
        self.rows = []
        self.fail = False

    def get_all_values(self):
        if self.fail:
            raise RuntimeError("sheet down")
        return [list(row) for row in self.rows]

    def append_row(self, values, value_input_option=None):
        if self.fail:
            raise RuntimeError("sheet down")
        assert value_input_option == "RAW"
        self.rows.append([str(v) for v in values])

    def update(self, range_name=None, values=None, value_input_option=None):
        """支援 "A2:G2"（整列）與 "K5"（單格），與 gspread 的 A1 表示法相同。"""
        assert value_input_option == "RAW"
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
        if title not in self.sheets:
            raise KeyError(title)
        return self.sheets[title]

    def add_worksheet(self, title, rows, cols):
        self.sheets[title] = FakeWorksheet()
        return self.sheets[title]

    def rows(self, key):
        title = sheets.SHEETS[key][0]
        return self.sheets[title].rows[1:] if title in self.sheets else []


class FailingMessagingApi:
    def __init__(self, *_):
        pass

    def push_message(self, *_args, **_kwargs):
        raise RuntimeError("not a friend")


@pytest.fixture
def book(monkeypatch):
    fake = FakeSpreadsheet()
    monkeypatch.setattr(sheets, "is_enabled", lambda: True)
    monkeypatch.setattr(sheets, "_open_spreadsheet", lambda: fake)
    sheets._worksheets.clear()
    app_module.RATE_LIMIT_BUCKETS.clear()
    app_module.LAST_PUSHED_FORTUNES.clear()

    def fake_verify(token):
        if token not in TOKENS:
            raise HTTPException(status_code=401, detail="Invalid LINE ID token")
        return TOKENS[token]

    monkeypatch.setattr(app_module, "verify_line_id_token", fake_verify)
    monkeypatch.setattr(app_module, "MessagingApi", FailingMessagingApi)
    yield fake
    sheets._worksheets.clear()


@pytest.fixture
def client():
    return TestClient(app_module.app)


def bind(client, token="token-user"):
    return client.post("/api/members/bind", json={
        "id_token": token,
        "consent_version": app_module.CONSENT_VERSION,
        "display_name": "王小明",
    })


LIGHT_FORM = {
    "light_type": "guangming",
    "name": "王小明",
    "birth": "甲子年三月十五日",
    "address": "台中市中區成功路 1 號",
    "wish": "=闔家平安",
}


def test_bind_then_me_reports_consent(book, client):
    assert client.post("/api/me", json={"id_token": "token-user"}).json()["consented"] is False
    assert bind(client).status_code == 200
    me = client.post("/api/me", json={"id_token": "token-user"}).json()
    assert me["storage"] is True and me["consented"] is True
    member = book.rows("members")
    assert len(member) == 1
    assert member[0][0] == USER and member[0][1] == "王小明"
    assert member[0][5] == app_module.CONSENT_VERSION and member[0][6]


def test_bind_twice_updates_same_row(book, client):
    bind(client)
    bind(client)
    assert len(book.rows("members")) == 1


def test_bind_rejects_wrong_consent_version(book, client):
    response = client.post("/api/members/bind", json={"id_token": "token-user", "consent_version": "old"})
    assert response.status_code == 400
    assert book.rows("members") == []


def test_invalid_token_writes_nothing(book, client):
    assert client.post("/api/members/bind", json={
        "id_token": "forged", "consent_version": app_module.CONSENT_VERSION,
    }).status_code == 401
    assert client.post("/api/lighting", json={"id_token": "forged", **LIGHT_FORM}).status_code == 401
    assert book.rows("members") == [] and book.rows("lighting") == []


def test_lighting_requires_consent(book, client):
    response = client.post("/api/lighting", json={"id_token": "token-user", **LIGHT_FORM})
    assert response.status_code == 403
    assert book.rows("lighting") == []


def test_lighting_is_recorded_as_pending(book, client):
    bind(client)
    response = client.post("/api/lighting", json={"id_token": "token-user", **LIGHT_FORM})
    assert response.status_code == 200
    reg_no = response.json()["registration_no"]
    row = book.rows("lighting")[0]
    assert row[0] == reg_no and row[2] == USER
    assert row[3] == "天上聖母光明燈"
    assert row[4:8] == ["王小明", "甲子年三月十五日", "台中市中區成功路 1 號", "=闔家平安"]
    assert row[8] == "待確認" and row[9] == ""


def test_lighting_validates_fields(book, client):
    bind(client)
    bad_type = client.post("/api/lighting", json={"id_token": "token-user", **LIGHT_FORM, "light_type": "x"})
    missing = client.post("/api/lighting", json={"id_token": "token-user", **LIGHT_FORM, "name": " "})
    too_long = client.post("/api/lighting", json={"id_token": "token-user", **LIGHT_FORM, "address": "台" * 200})
    assert (bad_type.status_code, missing.status_code, too_long.status_code) == (400, 400, 413)
    assert book.rows("lighting") == []


def test_quest_progress_follows_the_line_account(book, client, monkeypatch):
    bind(client)
    monkeypatch.setattr(app_module, "QUEST_ACCESS_CODE_HASHES", {hashlib.sha256(b"WANCHUN8").hexdigest()})
    assert client.post("/api/quest/activate", json={"code": "wanchun8"}).status_code == 401  # 沒有 token
    assert client.post("/api/quest/activate", json={"id_token": "token-user", "code": "wanchun8"}).status_code == 200
    for index in range(6):
        response = client.post("/api/touch_checkin", json={
            "id_token": "token-user", "route_id": "wanchun", "checkpoint_index": index,
        })
        assert response.status_code == 200
    quest = client.post("/api/me", json={"id_token": "token-user"}).json()["quest"]
    assert quest == {"activated": True, "checkpoints": [1, 2, 3, 4, 5, 6], "completed": True, "redeem_status": "未兌換"}
    other = client.post("/api/me", json={"id_token": "token-other"}).json()["quest"]
    assert other["activated"] is False and other["checkpoints"] == []
    assert len(book.rows("quest")) == 1


def test_fortune_is_recorded_without_question_text(book, client):
    bind(client)
    response = client.post("/api/push_fortune", json={
        "id_token": "token-user", "text": "第五籤【戊辰】中吉", "lot_no": "5", "lot_name": "第五籤【戊辰】",
    })
    assert response.status_code == 200
    row = book.rows("fortunes")[0]
    assert row[1:] == [USER, "5", "第五籤【戊辰】"]


def test_nothing_is_recorded_without_consent(book, client, monkeypatch):
    monkeypatch.setattr(app_module, "QUEST_ACCESS_CODE_HASHES", {hashlib.sha256(b"WANCHUN8").hexdigest()})
    assert client.post("/api/quest/activate", json={"id_token": "token-user", "code": "WANCHUN8"}).status_code == 200
    client.post("/api/touch_checkin", json={"id_token": "token-user", "route_id": "wanchun", "checkpoint_index": 0})
    client.post("/api/push_fortune", json={"id_token": "token-user", "text": "第五籤", "lot_no": "5", "lot_name": "第五籤"})
    sheets.set_friend_status(USER, "已封鎖")
    assert book.rows("quest") == [] and book.rows("fortunes") == [] and book.rows("members") == []


def test_sheet_failure_does_not_break_fortune_push(book, client):
    bind(client)
    book.add_worksheet(sheets.SHEETS["fortunes"][0], 1000, 4).fail = True
    response = client.post("/api/push_fortune", json={
        "id_token": "token-user", "text": "第五籤", "lot_no": "5", "lot_name": "第五籤",
    })
    assert response.status_code == 200


def test_friend_status_updates(book):
    sheets.upsert_member(USER, "王小明", "v1")
    sheets.set_friend_status(USER, "好友")
    sheets.set_friend_status(USER, "已封鎖")
    rows = book.rows("members")
    assert len(rows) == 1 and rows[0][4] == "已封鎖"


def test_storage_disabled(monkeypatch, client):
    monkeypatch.setattr(sheets, "is_enabled", lambda: False)
    monkeypatch.setattr(app_module, "verify_line_id_token", lambda token: USER)
    app_module.RATE_LIMIT_BUCKETS.clear()
    me = client.post("/api/me", json={"id_token": "token-user"}).json()
    assert me["storage"] is False and me["consented"] is False
    assert client.post("/api/lighting", json={"id_token": "token-user", **LIGHT_FORM}).status_code == 503


def test_logs_mask_line_ids():
    app_module.log_event(f"信徒 [{USER}] 測試")
    assert USER not in app_module.SERVER_LOGS[-1]
    assert USER[-6:] in app_module.SERVER_LOGS[-1]


# ---------- 安全性：推播只採信驗證過的身分、管理端點需要密鑰 ----------

def test_push_fortune_ignores_unverified_user_id(book, client):
    for body in (
        {"user_id": OTHER, "text": "第五籤"},
        {"id_token": "forged", "user_id": OTHER, "text": "第五籤"},
    ):
        assert client.post("/api/push_fortune", json=body).status_code in (400, 401)
    assert OTHER not in app_module.PENDING_FORTUNES


def test_admin_endpoints_require_token(client, monkeypatch):
    monkeypatch.setattr(app_module, "ADMIN_LOG_TOKEN", "")
    assert client.get("/api/diagnostic").status_code == 404
    assert client.get("/logs").status_code == 404
    monkeypatch.setattr(app_module, "ADMIN_LOG_TOKEN", "secret-token")
    monkeypatch.setattr(app_module, "LINE_CHANNEL_ACCESS_TOKEN", "")
    assert client.get("/api/diagnostic").status_code == 401
    assert client.get("/api/diagnostic", headers={"X-Admin-Token": "wrong"}).status_code == 401
    ok = client.get("/api/diagnostic", headers={"X-Admin-Token": "secret-token"})
    assert ok.status_code == 200 and "recent_logs" in ok.json()
    assert client.get("/logs", headers={"X-Admin-Token": "secret-token"}).status_code == 200
