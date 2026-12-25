"""實體擲筊場次 API 的測試（不連 LINE）。

執行：cd backend && python -m pytest tests/test_toss_api.py
"""
import pytest

import app as app_module
import toss_sessions
from test_sheets_api import OTHER, TOKENS, USER, book, client  # noqa: F401

KEY = "test-device-key"
DEVICE = {"X-Device-Key": KEY}
OTHER_TOKEN = next(t for t, u in TOKENS.items() if u == OTHER)


@pytest.fixture
def toss(book, client, monkeypatch):
    toss_sessions.reset()
    monkeypatch.setattr(app_module, "TOSS_DEVICE_KEY", KEY)
    client.pushes = []
    monkeypatch.setattr(app_module, "notify_member", lambda user_id, text: client.pushes.append((user_id, text)))
    clock = {"now": 1000.0}
    monkeypatch.setattr(toss_sessions, "_now", lambda: clock["now"])
    client.clock = clock
    yield client
    toss_sessions.reset()


def device(client, path, **body):
    return client.post(f"/api/toss/{path}", json=body, headers=DEVICE)


def open_session(client):
    data = device(client, "session").json()
    return data["session_id"], data["join_url"].split("?s=")[1]


def join(client, code, token="token-user"):
    return client.post("/api/toss/join", json={"id_token": token, "code": code})


def send(client, sid, n, result="sheng", **extra):
    return device(client, "result", session_id=sid, toss_id=f"toss-{n:04d}", result=result, **extra)


def test_full_flow_pushes_one_summary(toss):
    sid, code = open_session(toss)
    assert device(toss, "state", session_id=sid).json()["session_status"] == "waiting"
    joined = join(toss, code).json()
    assert joined["session_status"] == "active"
    for n, result in enumerate(["xiao", "sheng", "sheng", "sheng"]):
        assert send(toss, sid, n, result).status_code == 200
    watch = toss.post("/api/toss/watch", json={"watch_token": joined["watch_token"]}).json()
    assert [t["label"] for t in watch["tosses"]] == ["笑杯", "聖杯", "聖杯", "聖杯"] and watch["sheng_streak"] == 3
    assert toss.pushes == []  # 進行中不推播，節省額度
    assert device(toss, "end", session_id=sid).json()["notice_queued"] is True
    assert device(toss, "end", session_id=sid).json()["notice_queued"] is False
    assert len(toss.pushes) == 1
    user, text = toss.pushes[0]
    assert user == USER and "第 1 次：笑杯" in text and "連續 3 個聖杯" in text and "測試" not in text
    assert toss.post("/api/toss/watch", json={"watch_token": joined["watch_token"]}).json()["session_status"] == "ended"


@pytest.mark.parametrize("path", ["session", "state", "result", "end"])
def test_device_endpoints_need_key(toss, monkeypatch, path):
    url = f"/api/toss/{path}"
    assert toss.post(url, json={}).status_code == 401
    assert toss.post(url, json={}, headers={"X-Device-Key": "wrong"}).status_code == 401
    monkeypatch.setattr(app_module, "TOSS_DEVICE_KEY", "")
    assert toss.post(url, json={}, headers={"X-Device-Key": ""}).status_code == 503


def test_join_needs_line_identity_and_is_exclusive(toss):
    sid, code = open_session(toss)
    assert join(toss, code, "forged").status_code == 401
    assert join(toss, "wrong-code").status_code == 404
    assert join(toss, code).status_code == 200
    assert join(toss, code).status_code == 200  # 同一人重新整理頁面
    assert join(toss, code, OTHER_TOKEN).status_code == 409


def test_responses_never_expose_line_id_or_session_id(toss):
    sid, code = open_session(toss)
    joined = join(toss, code)
    send(toss, sid, 1)
    state = device(toss, "state", session_id=sid)
    assert USER not in joined.text + state.text
    assert sid not in joined.text
    # 掃碼拿到的 code 不能當成 session_id 用
    assert send(toss, code, 2).status_code == 404


def test_result_retry_is_idempotent(toss):
    sid, code = open_session(toss)
    join(toss, code)
    send(toss, sid, 1)
    assert len(send(toss, sid, 1).json()["tosses"]) == 1


def test_result_validation(toss):
    sid, code = open_session(toss)
    assert send(toss, sid, 1).status_code == 409  # 還沒有人加入
    join(toss, code)
    for bad in ["unclear", "", None, ["sheng"]]:
        assert send(toss, sid, 1, bad).status_code == 400
    assert device(toss, "result", session_id=sid, toss_id="短", result="sheng").status_code == 400
    assert device(toss, "result", session_id=["x"], toss_id="toss-0001", result="sheng").status_code == 404
    device(toss, "end", session_id=sid)
    assert send(toss, sid, 2).status_code == 409


def test_end_without_toss_or_member_does_not_push(toss):
    sid, _ = open_session(toss)
    assert device(toss, "end", session_id=sid).json()["notice_queued"] is False
    sid, code = open_session(toss)
    join(toss, code)
    assert device(toss, "end", session_id=sid).json()["notice_queued"] is False
    assert toss.pushes == []


def test_simulated_result_is_labelled(toss):
    sid, code = open_session(toss)
    join(toss, code)
    send(toss, sid, 1, simulated=True)
    device(toss, "end", session_id=sid)
    assert "聖杯（測試）" in toss.pushes[0][1] and "並非實際擲筊" in toss.pushes[0][1]


def test_sessions_expire(toss):
    sid, code = open_session(toss)
    toss.clock["now"] += toss_sessions.WAIT_SECONDS
    assert join(toss, code).status_code == 404
    sid, code = open_session(toss)
    joined = join(toss, code).json()
    toss.clock["now"] += toss_sessions.ACTIVE_SECONDS
    assert send(toss, sid, 1).status_code == 404
    assert toss.post("/api/toss/watch", json={"watch_token": joined["watch_token"]}).status_code == 404


def test_watch_rejects_bad_token(toss):
    open_session(toss)
    for bad in [None, "", "x", 5, "中文"]:
        assert toss.post("/api/toss/watch", json={"watch_token": bad}).status_code == 404
