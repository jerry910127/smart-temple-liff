"""點燈「訂單」流程：狀態轉移、決策表、併發。

點燈登記在系統裡就是一張訂單：信眾線上下單（待確認）→ 到廟繳費（已收款）→ 安燈（已安燈）。
系統刻意不做線上金流，所以「付款」是工作人員在服務台確認收款。
每個測試對應 docs/TEST_PLAN.md 的案例編號（ORD-xx）。
"""
import threading

import pytest
from fastapi.testclient import TestClient

import app as app_module
import sheets
from test_sheets_api import LIGHT_FORM, USER, bind, book, client  # noqa: F401
from test_staff_api import ADMIN, register, staff_book, staff_post  # noqa: F401


def set_status(book, reg_no, status):
    for row in book.sheets[sheets.SHEETS["lighting"][0]].rows[1:]:
        if row[0] == reg_no:
            row[8] = status


def audit_rows(book):
    return book.rows("audit")


# ---------- 狀態轉移（ORD-01 ~ ORD-09） ----------
#
#   待確認 ──確認收款──▶ 已收款 ──確認安燈──▶ 已安燈
#      ▲                   │
#      └──────復原─────────┘   （往回只能透過「復原」，而且會留紀錄）

VALID = [("待確認", "已收款"), ("已收款", "已安燈")]
INVALID = [
    ("待確認", "已安燈"),   # 沒收款就安燈，還會通知信眾「已安奉完成」
    ("已收款", "待確認"),   # 往回改要用「復原」，直接改會繞過復原的限制
    ("已安燈", "已收款"),
    ("已安燈", "待確認"),
    ("已收款", "已收款"),   # 重複送出
    ("已安燈", "已安燈"),
]


@pytest.mark.parametrize("current, target", VALID)
def test_valid_transitions(staff_book, client, current, target):
    """ORD-01：合法的下一步 → 200，記下處理人並寫一筆操作紀錄。"""
    reg_no = register(client)
    set_status(staff_book, reg_no, current)
    response = staff_post(client, "/api/staff/lighting/status", registration_no=reg_no, new_status=target)
    assert response.status_code == 200
    assert response.json()["item"]["status"] == target
    assert audit_rows(staff_book)[-1][5:7] == [current, target]


@pytest.mark.parametrize("current, target", INVALID)
def test_invalid_transitions_are_rejected(staff_book, client, current, target):
    """ORD-02：跳關、倒退、重複 → 409，狀態不變、不留紀錄、不通知信眾。"""
    reg_no = register(client)
    set_status(staff_book, reg_no, current)
    staff_book.pushes.clear()
    response = staff_post(client, "/api/staff/lighting/status", registration_no=reg_no, new_status=target)
    assert response.status_code == 409
    row = next(r for r in staff_book.rows("lighting") if r[0] == reg_no)
    assert row[8] == current
    assert audit_rows(staff_book) == []
    assert staff_book.pushes == []


@pytest.mark.parametrize("target", ["已退款", "", "待確認 ", "PAID"])
def test_unknown_status_is_rejected(staff_book, client, target):
    """ORD-03：不存在的狀態 → 400 或 409，不能寫進試算表。"""
    reg_no = register(client)
    response = staff_post(client, "/api/staff/lighting/status", registration_no=reg_no, new_status=target)
    assert response.status_code in (400, 409)
    assert next(r for r in staff_book.rows("lighting") if r[0] == reg_no)[8] == "待確認"


def test_unknown_registration_is_409(staff_book, client):
    """ORD-04：登記編號不存在 → 409「找不到」。"""
    response = staff_post(client, "/api/staff/lighting/status", registration_no="L20260101-FFFF", new_status="已收款")
    assert response.status_code == 409


def test_full_lifecycle_with_undo(staff_book, client):
    """ORD-05：完整走一次：收款 → 復原 → 再收款 → 安燈；復原只能用一次。"""
    reg_no = register(client)
    paid = staff_post(client, "/api/staff/lighting/status", registration_no=reg_no, new_status="已收款").json()
    assert staff_post(client, "/api/staff/undo", audit_id=paid["audit_id"]).status_code == 200
    assert staff_post(client, "/api/staff/undo", audit_id=paid["audit_id"]).status_code == 409
    assert staff_post(client, "/api/staff/lighting/status", registration_no=reg_no, new_status="已收款").status_code == 200
    assert staff_post(client, "/api/staff/lighting/status", registration_no=reg_no, new_status="已安燈").status_code == 200
    actions = [(r[3], r[5], r[6]) for r in audit_rows(staff_book)]
    assert actions == [
        ("點燈狀態", "待確認", "已收款"),
        ("復原點燈狀態", "已收款", "待確認"),
        ("點燈狀態", "待確認", "已收款"),
        ("點燈狀態", "已收款", "已安燈"),
    ]


# ---------- 決策表：信眾登記（ORD-10） ----------
#
# 條件            R1   R2   R3   R4   R5
# token 有效       Y    N    Y    Y    Y
# 試算表已設定     Y    -    N    Y    Y
# 欄位正確         Y    -    -    N    Y
# 已同意個資       Y    -    -    -    N
# ────────────────────────────────────
# 結果            200  401  503  400  403

DECISION_TABLE = [
    ("R1", "token-user", True, True, True, 200),
    ("R2", "forged", True, True, True, 401),
    ("R3", "token-user", False, True, True, 503),
    ("R4", "token-user", True, False, True, 400),
    ("R5", "token-user", True, True, False, 403),
]


@pytest.mark.parametrize("rule, token, enabled, valid_form, consented, expected", DECISION_TABLE)
def test_lighting_decision_table(book, client, monkeypatch, rule, token, enabled, valid_form, consented, expected):
    """ORD-10：登記 API 的條件組合與結果。"""
    if consented:
        bind(client)
    monkeypatch.setattr(sheets, "is_enabled", lambda: enabled)
    form = dict(LIGHT_FORM) if valid_form else {**LIGHT_FORM, "light_type": "bogus"}
    response = client.post("/api/lighting", json={"id_token": token, **form})
    assert response.status_code == expected, rule
    if expected != 200:
        monkeypatch.setattr(sheets, "is_enabled", lambda: True)
        assert book.rows("lighting") == [], f"{rule} 不能寫入任何資料"


# ---------- 決策表：復原權限（ORD-11） ----------
#
# 條件               R1   R2   R3
# 自己的操作          Y    N    N
# 管理員              -    N    Y
# ─────────────────────────────
# 結果               200  409  200

@pytest.mark.parametrize("undo_token, expected", [("token-staff", 200), ("token-other-staff", 409), ("token-admin", 200)])
def test_undo_permission_table(staff_book, client, monkeypatch, undo_token, expected):
    """ORD-11：只能復原自己的操作，管理員例外。"""
    other = "U" + "f" * 32
    staff_book.sheets[sheets.SHEETS["staff"][0]].rows.append([other, "黃志工", "服務台", "是"])
    base = app_module.verify_line_id_token
    monkeypatch.setattr(app_module, "verify_line_id_token",
                        lambda token: other if token == "token-other-staff" else base(token))
    reg_no = register(client)
    paid = staff_post(client, "/api/staff/lighting/status", registration_no=reg_no, new_status="已收款").json()
    assert staff_post(client, "/api/staff/undo", token=undo_token, audit_id=paid["audit_id"]).status_code == expected


# ---------- 併發（ORD-20 ~ ORD-21） ----------

def run_together(n, fn):
    """n 個執行緒在同一瞬間呼叫 fn，回傳各自的結果。"""
    barrier = threading.Barrier(n)
    results = [None] * n

    def worker(i):
        barrier.wait()
        results[i] = fn(i)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    return results


def test_two_staff_confirm_payment_at_the_same_time(staff_book, client):
    """ORD-20：兩位工作人員同時按「已收款」→ 只有一位成功、只記一筆、信眾只收到一則通知。"""
    reg_no = register(client)
    staff_book.pushes.clear()
    tokens = ["token-staff", "token-admin", "token-staff", "token-admin", "token-staff"]
    codes = run_together(len(tokens), lambda i: TestClient(app_module.app).post(
        "/api/staff/lighting/status",
        json={"id_token": tokens[i], "registration_no": reg_no, "new_status": "已收款"},
    ).status_code)
    assert sorted(codes) == [200, 409, 409, 409, 409]
    assert len(audit_rows(staff_book)) == 1
    assert len(staff_book.pushes) == 1


def test_same_keepsake_redeemed_twice_at_the_same_time(staff_book, client):
    """ORD-21：同一個兌換碼在兩個櫃台同時兌換 → 只有一個成功（避免擺飾多送）。"""
    quest = staff_book.add_worksheet(sheets.SHEETS["quest"][0], 1000, 7)
    quest.rows = [sheets.SHEETS["quest"][1], [USER, "2026-12-01 10:00:00", "1,2,3,4,5,6", "2026-12-01 11:00:00", "", "", ""]]
    tokens = ["token-staff", "token-admin", "token-staff", "token-admin"]
    codes = run_together(len(tokens), lambda i: TestClient(app_module.app).post(
        "/api/staff/redeem", json={"id_token": tokens[i], "user_id": USER},
    ).status_code)
    assert sorted(codes) == [200, 409, 409, 409]
    assert quest.rows[1][4] == "已兌換"
