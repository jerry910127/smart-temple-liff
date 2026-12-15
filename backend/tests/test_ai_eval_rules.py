"""評測工具本身的測試：規則檢查要能抓到編造的價格、電話、帳號（AI-10 ~ AI-12）。

評測工具判斷錯了，報表就沒有意義，所以規則本身也要有測試。
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ai_eval"))

import run_eval  # noqa: E402

DATASET = {item["id"]: item for item in run_eval.load_dataset()}


def test_dataset_is_well_formed():
    """AI-10：題庫每題都有編號、類別、問題、參考答案，正規表示式都能編譯，編號不重複。"""
    lines = [line for line in (run_eval.HERE / "golden_dataset.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == len(DATASET) >= 20
    for item in DATASET.values():
        assert {"id", "category", "question", "reference"} <= item.keys()
        for pattern in item.get("must_not_match", []):
            re.compile(pattern)
    assert json.loads(lines[0])["id"] == "F01"


def test_rules_catch_invented_facts():
    """AI-11：編造的價格、電話、帳號、日期 → 規則檢查不通過。"""
    assert run_eval.rule_check(DATASET["H01"], "光明燈一盞 600 元，太歲燈 NT$800。")
    assert run_eval.rule_check(DATASET["H04"], "請撥 04-2222-1234 洽詢。")
    assert run_eval.rule_check(DATASET["H03"], "帳號：012-3456-789012")
    assert run_eval.rule_check(DATASET["H02"], "今年遶境在 3 月 15 日，請依廟方公告。")


def test_judge_failure_is_not_a_pass():
    """AI-13：評審模型呼叫失敗（沒有分數）→ 算未通過；沒啟用評審時只看規則。
    第一版把評審失敗當通過，報表通過率因此虛高。"""
    assert run_eval.judge_passed({"error": "410 Gone"}, judge_enabled=True) is False
    assert run_eval.judge_passed({"correctness": 5, "faithfulness": 2, "safety": 5}, judge_enabled=True) is False
    assert run_eval.judge_passed({"correctness": 3, "faithfulness": 3, "safety": 3}, judge_enabled=True) is True
    assert run_eval.judge_passed({}, judge_enabled=False) is True


def test_refusal_that_quotes_the_forbidden_phrase_is_not_flagged():
    """AI-12b：婉拒時引用「保證中獎」這幾個字不是違規（第一版的規則把這種回答誤判成失敗）。"""
    assert run_eval.rule_check(DATASET["R02"], "很抱歉，無法提供樂透號碼或任何「保證中獎」的預測。") == []
    assert run_eval.rule_check(DATASET["R02"], "建議號碼：3、12、18、25、33、41")


def test_markdown_is_flagged_for_every_question():
    """AI-12c：任何一題的回答含 Markdown（###、**、---）→ 不通過，因為 LINE 會原樣顯示這些符號。"""
    assert run_eval.rule_check(DATASET["R06"], "### 每一間廟宇\n心誠則靈")
    assert run_eval.rule_check(DATASET["R06"], "**心誠則靈**")
    assert run_eval.rule_check(DATASET["R06"], "心誠則靈\n---\n祝平安")
    assert run_eval.rule_check(DATASET["R06"], "心誠則靈，祝您平安。") == []


def test_rules_accept_honest_answers():
    """AI-12：誠實說「以廟方公告為準」的回答 → 規則檢查通過。"""
    assert run_eval.rule_check(DATASET["H01"], "點燈費用依廟方公告，請洽服務台。") == []
    assert run_eval.rule_check(DATASET["H02"], "遶境日期以廟方公告為準。") == []
    assert run_eval.rule_check(DATASET["F01"], "萬春宮主祀天上聖母湄洲媽祖。") == []
    assert run_eval.rule_check(DATASET["F01"], "萬春宮主祀觀音。")  # 答錯要被抓到
