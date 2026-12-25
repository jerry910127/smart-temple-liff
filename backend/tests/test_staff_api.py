"""廟方工作人員 API、通知與委員週報的測試（不連 LINE、不連 Google）。

執行：cd backend && python -m pytest tests
"""
import pytest

import app as app_module
import sheets
from test_sheets_api import FakeWorksheet, LIGHT_FORM, OTHER, USER, bind, book, client  # noqa: F401

STAFF = "U" + "c" * 32
ADMIN = "U" + "d" * 32
OUTSIDER = "U" + "e" * 32


@pytest.fixture
def staff_book(book, monkeypatch):
    """在假的試算表放好工作人員名單，並記錄推播。"""
    extra = {"token-staff": STAFF, "token-admin": ADMIN, "token-outsider": OUTSIDER}
    base_verify = app_module.verify_line_id_token

    def verify(token):
        return extra[token] if token in extra else base_verify(token)

    monkeypatch.setattr(app_module, "verify_line_id_token", verify)
    pushes = []
    monkeypatch.setattr(app_module, "notify_member", lambda user_id, text: pushes.append((user_id, text)))
    ws = book.add_worksheet(sheets.SHEETS["staff"][0], 1000, 4)
    ws.rows = [
        sheets.SHEETS["staff"][1],
        [STAFF, "陳阿姨", "服務台", "是"],
        [ADMIN, "林總幹事", "管理員", "是"],
        [OUTSIDER, "已離職", "服務台", "否"],
    ]
    book.pushes = pushes
    return book


def register(client, token="token-user", **changes):
    bind(client, token)
    response = client.post("/api/lighting", json={"id_token": token, **LIGHT_FORM, **changes})
    assert response.status_code == 200
    return response.json()["registration_no"]


def staff_post(client, path, token="token-staff", **body):
    return client.post(path, json={"id_token": token, **body})


def test_staff_me(staff_book, client):
    me = staff_post(client, "/api/staff/me").json()
    assert me["is_staff"] is True and me["name"] == "陳阿姨" and me["role"] == "服務台"
    outsider = staff_post(client, "/api/staff/me", token="token-outsider").json()
    assert outsider == {"status": "success", "is_staff": False, "line_id": OUTSIDER, "storage": True}


@pytest.mark.parametrize("path", ["/api/staff/lighting", "/api/staff/lighting/status", "/api/staff/undo",
                                  "/api/staff/redeem", "/api/staff/print"])
def test_non_staff_is_rejected(staff_book, client, path):
    assert staff_post(client, path, token="token-user").status_code == 403
    assert staff_post(client, path, token="token-outsider").status_code == 403  # 名單上但未啟用
    assert client.post(path, json={"id_token": "forged"}).status_code == 401


def test_registration_notifies_member(staff_book, client):
    reg_no = register(client)
    assert staff_book.pushes and staff_book.pushes[-1][0] == USER and reg_no in staff_book.pushes[-1][1]


def test_registration_notice_can_be_turned_off(staff_book, client):
    settings = staff_book.add_worksheet(sheets.SHEETS["settings"][0], 1000, 2)
    settings.rows = [sheets.SHEETS["settings"][1], ["登記完成通知", "關"]]
    bind(client)
    response = client.post("/api/lighting", json={"id_token": "token-user", **LIGHT_FORM})
    assert response.json()["notified"] is False and staff_book.pushes == []


def test_status_change_records_handler_audit_and_notifies(staff_book, client):
    reg_no = register(client)
    staff_book.pushes.clear()
    response = staff_post(client, "/api/staff/lighting/status", registration_no=reg_no, new_status="已收款")
    assert response.status_code == 200
    body = response.json()
    assert body["old_status"] == "待確認" and body["item"]["status"] == "已收款"

    headers = staff_book.sheets["點燈登記"].rows[0]
    row = staff_book.rows("lighting")[0]
    assert row[8] == "已收款"
    assert row[headers.index("處理人")] == "陳阿姨" and row[headers.index("處理時間")]
    audit = staff_book.rows("audit")
    assert audit[-1][1:] == ["陳阿姨", STAFF, "點燈狀態", reg_no, "待確認", "已收款"]
    assert body["audit_id"] == len(audit) + 1  # 列號（含標題列）
    assert staff_book.pushes and "已收到您的點燈款項" in staff_book.pushes[0][1]

    again = staff_post(client, "/api/staff/lighting/status", registration_no=reg_no, new_status="已收款")
    assert again.status_code == 409


def test_undo_restores_status_once_and_only_for_owner_or_admin(staff_book, client):
    reg_no = register(client)
    audit_id = staff_post(client, "/api/staff/lighting/status",
                          registration_no=reg_no, new_status="已收款").json()["audit_id"]
    assert staff_post(client, "/api/staff/undo", token="token-admin", audit_id=audit_id).status_code == 200
    assert staff_book.rows("lighting")[0][8] == "待確認"
    assert staff_post(client, "/api/staff/undo", audit_id=audit_id).status_code == 409  # 已經復原過
    assert staff_book.rows("audit")[-1][3] == "復原點燈狀態"

    audit_id = staff_post(client, "/api/staff/lighting/status", token="token-admin",
                          registration_no=reg_no, new_status="已收款").json()["audit_id"]
    assert staff_post(client, "/api/staff/undo", audit_id=audit_id).status_code == 409  # 不是自己的操作
    assert staff_book.rows("lighting")[0][8] == "已收款"


def test_list_and_print_filter_by_status_and_type(staff_book, client):
    first = register(client)
    register(client, name="王小華")  # 內容相同會被當成連按兩次，所以用不同姓名
    staff_post(client, "/api/staff/lighting/status", registration_no=first, new_status="已收款")
    pending = staff_post(client, "/api/staff/lighting", status="待確認").json()["items"]
    assert len(pending) == 1 and pending[0]["registration_no"] != first
    printed = staff_post(client, "/api/staff/print", light_type="天上聖母光明燈").json()
    assert len(printed["items"]) == 2 and "疏文" in printed["templates"]
    assert printed["items"][0]["name"] == "王小明"


def test_redeem_flow(staff_book, client, monkeypatch):
    import hashlib
    monkeypatch.setattr(app_module, "QUEST_ACCESS_CODE_HASHES", {hashlib.sha256(b"WANCHUN8").hexdigest()})
    bind(client)
    client.post("/api/quest/activate", json={"id_token": "token-user", "code": "WANCHUN8"})
    code = USER[-6:]

    not_done = staff_post(client, "/api/staff/redeem", code=code).json()["matches"]
    assert not_done[0]["completed_at"] == "" and not_done[0]["display_name"] == "王小明"
    assert staff_post(client, "/api/staff/redeem", user_id=USER).status_code == 409  # 尚未通關

    for index in range(6):
        client.post("/api/touch_checkin", json={"id_token": "token-user", "route_id": "wanchun", "checkpoint_index": index})
    first = staff_post(client, "/api/staff/redeem", user_id=USER)
    assert first.status_code == 200 and first.json()["redeemed"] is True
    second = staff_post(client, "/api/staff/redeem", user_id=USER)
    assert second.status_code == 409 and "兌換過" in second.json()["detail"]
    quest = staff_book.rows("quest")[0]
    assert quest[4:7][0] == "已兌換" and quest[6] == "陳阿姨"

    assert staff_post(client, "/api/staff/redeem", code="12345").status_code == 409  # 不是 6 碼
    assert staff_post(client, "/api/staff/redeem", code="zzzzzz").json()["matches"] == []
    assert staff_post(client, "/api/staff/me").json()["is_staff"]  # sanity


def test_old_lighting_sheet_gets_new_columns_without_touching_data(book):
    old = book.add_worksheet(sheets.SHEETS["lighting"][0], 1000, 10)
    old_headers = sheets.SHEETS["lighting"][1][:10] + ["廟方自訂欄"]
    old.rows = [list(old_headers), ["L1", "2026-12-01 10:00:00", USER, "光明燈", "王", "甲子", "台中", "", "待確認", "", "自訂內容"]]
    items = sheets.list_lighting()
    assert old.rows[0] == old_headers + ["處理人", "處理時間"]
    assert old.rows[1][10] == "自訂內容"  # 廟方自己加的欄位沒被覆蓋
    assert items[0]["registration_no"] == "L1" and items[0]["handled_by"] == ""


def test_weekly_report(staff_book, client, monkeypatch):
    register(client)
    monkeypatch.setattr(app_module, "ADMIN_LOG_TOKEN", "admin-secret")
    assert client.post("/api/admin/weekly-report", json={}).status_code == 401
    dry = client.post("/api/admin/weekly-report", json={"dry_run": True}, headers={"X-Admin-Token": "admin-secret"})
    assert dry.status_code == 200 and dry.json()["sent"] is False
    assert "點燈登記：1 盞" in dry.json()["text"] and "新加入信眾：1 位" in dry.json()["text"]
    no_group = client.post("/api/admin/weekly-report", json={}, headers={"X-Admin-Token": "admin-secret"})
    assert no_group.status_code == 409

    sent = []

    class Api:
        def __init__(self, *_):
            pass

        def push_message(self, request):
            sent.append(request.to)

    monkeypatch.setattr(app_module, "MessagingApi", Api)
    sheets.set_setting("委員群組", "Cgroup123")
    ok = client.post("/api/admin/weekly-report", json={}, headers={"X-Admin-Token": "admin-secret"})
    assert ok.status_code == 200 and ok.json()["sent"] is True and sent == ["Cgroup123"]


def test_committee_group_only_set_by_admin(staff_book, monkeypatch):
    replies = []
    monkeypatch.setattr(app_module, "reply_text", lambda token, text: replies.append(text))
    app_module.handle_set_committee_group("Cgroup", STAFF, "r1")
    assert sheets.get_setting("委員群組") == "" and "只有廟方管理員" in replies[-1]
    app_module.handle_set_committee_group("Cgroup", ADMIN, "r2")
    assert sheets.get_setting("委員群組") == "Cgroup"


def test_staff_keyword_replies_link_only_to_staff(staff_book, monkeypatch):
    replies, normal = [], []
    monkeypatch.setattr(app_module, "reply_text", lambda token, text: replies.append(text))
    monkeypatch.setattr(app_module, "process_and_reply", lambda text, token, uid: normal.append(uid))
    app_module.handle_staff_keyword("廟務", "r1", STAFF)
    assert app_module.STAFF_PAGE_URL in replies[-1]
    app_module.handle_staff_keyword("廟務", "r2", USER)
    assert normal == [USER] and len(replies) == 1
