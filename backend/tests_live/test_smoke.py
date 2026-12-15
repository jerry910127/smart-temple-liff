"""正式環境冒煙測試（pytest + requests）：對已部署的後端發真實 HTTP 請求。

只呼叫唯讀或必定被拒絕的端點，不會寫入任何資料、不會推播。
執行：BACKEND_URL=https://smart-temple-liff.onrender.com python -m pytest tests_live -v
案例編號見 docs/TEST_PLAN.md（LIVE-xx）。
"""
import os
import statistics
import time

import pytest
import requests

BASE = os.getenv("BACKEND_URL", "").rstrip("/")
pytestmark = pytest.mark.skipif(not BASE, reason="未設定 BACKEND_URL")


@pytest.fixture(scope="module", autouse=True)
def warm_up():
    """Render 免費方案會休眠，第一個請求可能要 30～60 秒，先喚醒再量時間。"""
    if BASE:
        requests.get(BASE + "/", timeout=90)


def test_health_endpoint_returns_json():
    """LIVE-01：首頁 → 200，JSON 內有版本號。"""
    response = requests.get(BASE + "/", timeout=10)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert "version" in response.json()


def test_response_time_after_warm_up():
    """LIVE-02：喚醒後連打 10 次首頁，P95 < 1.5 秒。"""
    times = []
    for _ in range(10):
        started = time.perf_counter()
        requests.get(BASE + "/", timeout=10).raise_for_status()
        times.append(time.perf_counter() - started)
    p95 = sorted(times)[int(0.95 * (len(times) - 1))]
    print(f"中位數 {statistics.median(times):.3f}s，P95 {p95:.3f}s")
    assert p95 < 1.5


def test_webhook_rejects_unsigned_and_forged_requests():
    """LIVE-03：正式 webhook 沒簽章或簽章錯誤 → 400。"""
    body = '{"destination":"x","events":[]}'
    assert requests.post(BASE + "/webhook", data=body, timeout=10).status_code == 400
    forged = requests.post(BASE + "/webhook", data=body, headers={"X-Line-Signature": "Zm9yZ2Vk"}, timeout=10)
    assert forged.status_code == 400


def test_forged_line_token_is_rejected():
    """LIVE-04：偽造的 LINE ID token → 401（後端真的去 LINE 驗證，不信任前端）。"""
    response = requests.post(BASE + "/api/lighting", json={"id_token": "forged", "light_type": "guangming",
                                                          "name": "測試", "birth": "甲子", "address": "台中"}, timeout=15)
    assert response.status_code == 401


@pytest.mark.parametrize("path", ["/api/staff/me", "/api/staff/lighting", "/api/me"])
def test_member_and_staff_apis_require_token(path):
    """LIVE-05：沒帶 token → 401。"""
    assert requests.post(BASE + path, json={}, timeout=15).status_code == 401


@pytest.mark.parametrize("method, path", [("GET", "/logs"), ("GET", "/api/diagnostic"), ("POST", "/api/admin/weekly-report")])
def test_admin_endpoints_are_not_open(method, path):
    """LIVE-06：管理端點沒帶密鑰 → 401（或未啟用時 404），絕不能是 200。"""
    assert requests.request(method, BASE + path, timeout=10).status_code in (401, 404)


def test_unknown_route_is_404():
    """LIVE-07：不存在的路徑 → 404。"""
    assert requests.get(BASE + "/api/does-not-exist", timeout=10).status_code == 404
