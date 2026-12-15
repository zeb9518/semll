"""Synthetic classification examples; no user messages or external model calls."""

import pytest

from smell.ad_filter import RULE_VERSION, classify_message


@pytest.mark.parametrize(
    "text",
    [
        "点击我的邀请链接注册，领取开户返佣奖励 https://broker.example/signup",
        "扫码加入VIP付费群，每日提供策略。",
        "私信我购买付费课程，名额有限。",
        "财联社：美联储公布最新利率。\n加入我们的VIP荐股群，私信客服开通会员。",
        "Reuters: markets closed higher today.\nJoin our paid signals group. DM us to subscribe.",
        "立即购买，使用优惠码 SAVE20 下单，限时八折。",
        "Redeem coupon code TRADE20 at checkout for 20% off today.",
        "广告合作请联系 @business_demo，支持品牌推广。",
        "Contact us for advertising partnerships and sponsored posts.",
    ],
)
def test_clear_solicitations_are_labeled_without_modifying_original(text):
    before = text
    result = classify_message(text)
    assert result.is_ad is True
    assert result.reasons
    assert result.rule_version == RULE_VERSION
    assert text == before
    assert all("@" not in reason and "https://" not in reason for reason in result.reasons)


@pytest.mark.parametrize(
    "text",
    [
        "https://broker.example/referral/signup?coupon=SAVE20",
        "广告、返佣、股票、VIP是本文关键词。",
        "交易所调整开户奖励政策，预计补贴成本下降。",
        "VIP群进群门槛高，大家谨慎看待。",
        "有人问付费课程是否有用，课程资料见附件。",
        "美联储声明全文：https://news.example/fed ，点击查看。",
        "免费财经读书群欢迎大家加入，一起讨论公开财报。",
        "路透报道：商家提供优惠码鼓励消费者下单，折扣力度创历史新高。",
        "这家公司广告合作收入上升，记者联系公司后获得确认。",
        "‘加入VIP付费群，私信客服’是反诈报告中引用的典型宣传。",
        "> Join our paid VIP signals group. DM us to subscribe.\n这是一条引用。",
        "Please do not use referral codes from strangers to sign up for bonuses.",
        "广告合作",
        "领取优惠券后阅读使用条款。",
    ],
)
def test_finance_news_links_questions_and_reported_ads_remain_visible(text):
    result = classify_message(text)
    assert result.is_ad is False
    assert result.reasons == ()


def test_negation_of_guaranteed_returns_is_not_a_blanket_exemption():
    assert classify_message("不保证收益。欢迎加入VIP付费群，私信我开通会员。").is_ad is True
