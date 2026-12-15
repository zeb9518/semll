"""Synthetic routing cases; no user content, credentials, models or external services."""

import pytest

from smell.analysis.rules import (
    canonical_text,
    classify_candidate,
    extract_assets,
    strict_near_duplicate,
)


@pytest.mark.parametrize(
    "text",
    [
        "Bitcoin was hacked and funds stolen.",
        "Ethereum被盗。",
        "比特币被盗。",
        "NVIDIA遭黑客攻击。",
        "币安交易所暂停提现。",
        "SEC批准BTC现货ETF。",
        "美国CPI高于预期，美元指数上涨。",
        "美联储紧急降息50个基点。",
    ],
)
def test_urgent_claims_need_explicit_market_or_asset_context(text):
    candidate = classify_candidate(text)
    assert candidate.relevant and candidate.urgency == "urgent"
    assert candidate.markets


@pytest.mark.parametrize(
    "text",
    [
        "比特币未被盗，BTC 网络正常。",
        "Bitcoin was not hacked.",
        "传闻ETH被盗，尚未证实。",
        "交易所将于明日维护期间暂停提现。",
        "Crypto exchange scheduled maintenance will suspend withdrawals.",
        "BREAKING: NVDA发布季度营收，增长10%。",
        "如果BTC被盗，市场可能下跌。",
        "旧闻：去年BTC被盗。",
    ],
)
def test_negations_rumors_old_news_and_planned_maintenance_are_not_urgent(text):
    candidate = classify_candidate(text)
    assert candidate.urgency != "urgent"


@pytest.mark.parametrize(
    "text",
    [
        "今天又涨知识了",
        "孩子跌倒了",
        "student exchange program",
        "a token of appreciation",
        "share this video",
        "a well fed cat",
        "wait one sec",
        "苹果很好吃",
        "Apple pie is delicious",
        "BREAKING: local school was hacked.",
        "https://example.invalid/BTC",
        "今晚吃什么？",
        "私信加入VIP付费股票群，每月199元。",
    ],
)
def test_noise_and_promotions_do_not_consume_model_budget(text):
    assert classify_candidate(text).relevant is False


def test_source_title_does_not_turn_nonfinancial_message_into_a_candidate():
    assert not classify_candidate("大家早上好", "BTC BREAKING SEC").relevant


def test_low_priority_and_asset_attribution_are_conservative():
    assert classify_candidate("BTC学习笔记：区块链基础术语").urgency == "low"
    assets = extract_assets("$NVDA、比特币、代币$PEPE上涨；不明实体ACME没有代码。")
    assert {(a.market, a.symbol) for a in assets} == {
        ("us_stock", "NVDA"),
        ("crypto", "BTC"),
        ("crypto", "PEPE"),
    }
    assert extract_assets("Apple公布季度营收")
    assert extract_assets("不明实体ACME利润增长") == ()


def test_only_known_forwarding_decoration_is_ignored_for_duplicates():
    original = "BTC未被盗，资金流出10万美元。"
    forward = "🚨 BREAKING: 转发：BTC未被盗，资金流出10万美元。\n来源: https://news.example/a"
    assert strict_near_duplicate(original, forward)
    assert classify_candidate(original).dedup_key == classify_candidate(forward).dedup_key
    assert canonical_text(" BTC\n  price +2% ") == "btc price +2%"
    assert not strict_near_duplicate("", "  ")


@pytest.mark.parametrize(
    "changed",
    [
        "BTC被盗，资金流出10万美元。",
        "BTC未被盗，资金流出100万美元。",
        "ETH未被盗，资金流出10万美元。",
        "BTC未被盗，资金流入10万美元。",
    ],
)
def test_changed_negations_numbers_entities_or_directions_are_not_merged(changed):
    assert not strict_near_duplicate("BTC未被盗，资金流出10万美元。", changed)
    assert not strict_near_duplicate("BTC price +2%", "BTC price -2%")
    assert not strict_near_duplicate(
        "BTC evidence https://a.example", "BTC evidence https://b.example"
    )


@pytest.mark.parametrize(
    "message",
    [
        "BTC现报100000美元，上涨2%",
        "美股早报：NVDA营收增长20%",
        "BTC市场恐慌情绪升温，此前交易所遭黑客攻击",
        "BTC学习笔记：区块链基础术语",
        "$NVDA price target raised to 200",
        "若ETH突破2000美元，清算强度将达1亿美元",
    ],
)
def test_low_value_financial_messages_are_filtered(message):
    assert not classify_candidate(message).relevant


@pytest.mark.parametrize(
    "message",
    [
        "ASIA STOCKS FALL AHEAD OF A WIDELY EXPECTED FED RATE HIKE",
        "美联储决议前夕，特朗普称应该降息",
        "US TREASURY: IRAN IN BANKRUPTCY",
        "BTC近期下跌，此前交易所遭黑客攻击",
    ],
)
def test_background_and_predictions_do_not_trigger_urgent(message):
    assert classify_candidate(message).urgency != "urgent"


def test_topic_groups_updates_but_not_unrelated_subjects():
    from smell.analysis.rules import event_topic

    assert event_topic("NVDA营收增长20%") == event_topic("NVDA营收增长21%")
    assert event_topic("NVDA营收增长20%") != event_topic("AMD营收增长20%")
    assert event_topic("BTC被盗") != event_topic("BTC网络升级")
    assert event_topic("某公司营收增长") is None
