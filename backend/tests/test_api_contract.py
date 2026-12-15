"""API 合約測試：狀態碼、輸入驗證、邊界值、權限、冪等性、限流。

每個測試都對應 docs/TEST_PLAN.md 的一個案例編號（API-xx）。
不連 LINE、不連 Google：沿用 test_sheets_api.py 的假試算表與假 token。
執行：cd backend && python -m pytest tests
"""
import base64
import hashlib
import hmac
import json

import pytest
from fastapi import HTTPException
from linebot.v3 import WebhookParser

import app as app_module
import sheets
from test_sheets_api import LIGHT_FORM, USER, bind, book, client  # noqa: F401

SECRET = "test-channel-secret"
# 其他測試會把 token 驗證換成假的；這裡先留住真正的函式，確認假的和真的行為一致
REAL_VERIFY = app_module.verify_line_id_token


def sign(body: str, secret: str = SECRET) -> str:
    digest = hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


@pytest.fixture
def webhook(monkeypatch):
    """用測試專用的 channel secret 驗簽，不用正式環境的密鑰。"""
    monkeypatch.setattr(app_module, "parser", WebhookParser(SECRET))
    return json.dumps({"destination": "Uxxxxxxxx", "events": []})


# ---------- Webhook 簽章（API-01 ~ API-04） ----------

def test_webhook_without_signature_is_rejected(client, webhook):
    """API-01：沒有 X-Line-Signature → 400，不處理任何事件。"""
    assert client.post("/webhook", content=webhook).status_code == 400


def test_webhook_with_wrong_signature_is_rejected(client, webhook):
    """API-02：用別的密鑰簽名（偽造請求）→ 400。"""
    response = client.post("/webhook", content=webhook, headers={"X-Line-Signature": sign(webhook, "attacker")})
    assert response.status_code == 400


def test_webhook_signature_covers_the_body(client, webhook):
    """API-03：簽章正確但內容被竄改 → 400（簽章要綁定整個 body）。"""
    tampered = webhook.replace("[]", '[{"type":"unfollow"}]')
    response = client.post("/webhook", content=tampered, headers={"X-Line-Signature": sign(webhook)})
    assert response.status_code == 400


def test_webhook_with_valid_signature_is_accepted(client, webhook):
    """API-04：LINE 平台的驗證請求（空事件）→ 200。"""
    response = client.post("/webhook", content=webhook, headers={"X-Line-Signature": sign(webhook)})
    assert response.status_code == 200


def test_webhook_error_does_not_leak_internal_details(client, webhook):
    """API-05：簽章正確但 body 不是 JSON → 400，且錯誤訊息不外洩內部例外內容。"""
    body = "not json"
    response = client.post("/webhook", content=body, headers={"X-Line-Signature": sign(body)})
    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid webhook body"


# ---------- 請求格式與型別（API-10 ~ API-14） ----------

@pytest.mark.parametrize("body", ["not json", "[1, 2]", "null"])
def test_non_object_json_is_400(book, client, body):
    """API-10：body 不是 JSON 物件 → 400。"""
    response = client.post("/api/lighting", content=body, headers={"Content-Type": "application/json"})
    assert response.status_code == 400


def test_missing_token_is_401(book, client):
    """API-11：沒帶 id_token → 401，不寫入任何資料。"""
    response = client.post("/api/lighting", json=LIGHT_FORM)
    assert response.status_code == 401
    assert book.rows("lighting") == []


@pytest.mark.parametrize("token", [None, "", "   ", 123, ["x"]])
def test_real_token_check_rejects_missing_token_with_401(token):
    """API-11b：用真正的驗證函式（不是測試替身）確認沒帶 token → 401，不會先去連 LINE。
    這個案例是正式環境冒煙測試（LIVE-05）抓到的：原本回 400，假的驗證函式卻回 401，所以單元測試沒發現。"""
    with pytest.raises(HTTPException) as caught:
        REAL_VERIFY(token)
    assert caught.value.status_code == 401


@pytest.mark.parametrize("field, value", [
    ("name", 123), ("name", None), ("name", ["王小明"]), ("birth", {"y": 1984}), ("address", True),
])
def test_wrong_field_type_is_400(book, client, field, value):
    """API-12：欄位型別錯誤（數字、null、陣列、物件、布林）→ 400。"""
    bind(client)
    response = client.post("/api/lighting", json={"id_token": "token-user", **LIGHT_FORM, field: value})
    assert response.status_code == 400
    assert book.rows("lighting") == []


@pytest.mark.parametrize("light_type", ["", "GUANGMING", "天上聖母光明燈", "unknown", None])
def test_unknown_light_type_is_400(book, client, light_type):
    """API-13：燈種不在清單（大小寫、中文名稱、空字串）→ 400。"""
    bind(client)
    response = client.post("/api/lighting", json={"id_token": "token-user", **LIGHT_FORM, "light_type": light_type})
    assert response.status_code == 400


@pytest.mark.parametrize("value", ["", "   ", "\n\t"])
def test_blank_required_field_is_400(book, client, value):
    """API-14：必填欄位只有空白 → 400。"""
    bind(client)
    response = client.post("/api/lighting", json={"id_token": "token-user", **LIGHT_FORM, "name": value})
    assert response.status_code == 400


# ---------- 邊界值（API-20 ~ API-22） ----------

@pytest.mark.parametrize("field, limit", [("name", 40), ("birth", 60), ("address", 120)])
@pytest.mark.parametrize("delta, expected", [(-1, 200), (0, 200), (1, 413)])
def test_field_length_boundaries(book, client, field, limit, delta, expected):
    """API-20：上限 -1、上限、上限 +1 → 200、200、413。"""
    bind(client)
    value = "字" * (limit + delta)
    response = client.post("/api/lighting", json={"id_token": "token-user", **LIGHT_FORM, field: value})
    assert response.status_code == expected


def test_length_is_counted_after_trimming(book, client):
    """API-21：前後空白不算長度（40 字加空白仍可登記），存進去的是去掉空白的值。"""
    bind(client)
    response = client.post("/api/lighting", json={"id_token": "token-user", **LIGHT_FORM, "name": "  " + "字" * 40 + "  "})
    assert response.status_code == 200
    assert book.rows("lighting")[0][4] == "字" * 40


def test_optional_wish_is_truncated_not_rejected(book, client):
    """API-22：選填的祈願超過 120 字 → 截到 120 字，不擋登記。"""
    bind(client)
    response = client.post("/api/lighting", json={"id_token": "token-user", **LIGHT_FORM, "wish": "安" * 121})
    assert response.status_code == 200
    assert book.rows("lighting")[0][7] == "安" * 120


# ---------- 冪等性與限流（API-30 ~ API-32） ----------

def test_double_submit_creates_one_registration(book, client):
    """API-30：同一份登記連按兩次（網路慢時常見）→ 同一個登記編號、只有一筆資料、只通知一次。"""
    bind(client)
    body = {"id_token": "token-user", **LIGHT_FORM}
    first = client.post("/api/lighting", json=body).json()
    second = client.post("/api/lighting", json=body).json()
    assert first["registration_no"] == second["registration_no"]
    assert second["duplicate"] is True and second["notified"] is False
    assert len(book.rows("lighting")) == 1


def test_different_registrations_are_not_merged(book, client):
    """API-31：同一人替家人各點一盞（姓名不同）→ 兩筆，不能被當成重複。"""
    bind(client)
    client.post("/api/lighting", json={"id_token": "token-user", **LIGHT_FORM})
    client.post("/api/lighting", json={"id_token": "token-user", **LIGHT_FORM, "name": "王小華"})
    assert len(book.rows("lighting")) == 2


def test_rate_limit_returns_429_after_five_per_minute(book, client):
    """API-32：同一人 1 分鐘內第 6 次登記 → 429，前 5 次正常。"""
    bind(client)
    codes = [
        client.post("/api/lighting", json={"id_token": "token-user", **LIGHT_FORM, "name": f"家人{i}"}).status_code
        for i in range(6)
    ]
    assert codes == [200] * 5 + [429]


# ---------- 權限：管理 API（API-40） ----------

@pytest.mark.parametrize("headers", [{}, {"X-Admin-Token": ""}, {"X-Admin-Token": "wrong"}])
def test_admin_api_rejects_missing_or_wrong_token(client, monkeypatch, headers):
    """API-40：週報 API 沒帶或帶錯管理密鑰 → 401；未設定密鑰時整支 API 不存在（404）。"""
    monkeypatch.setattr(app_module, "ADMIN_LOG_TOKEN", "")
    assert client.post("/api/admin/weekly-report", headers=headers).status_code == 404
    monkeypatch.setattr(app_module, "ADMIN_LOG_TOKEN", "right-token")
    assert client.post("/api/admin/weekly-report", headers=headers).status_code == 401
