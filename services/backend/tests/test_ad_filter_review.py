"""Independent synthetic finance-chat examples for conservative ad classification.

These are authored examples, not messages or credentials from a Telegram account.
No model or external service is used.
"""

import pytest

from smell.ad_filter import classify_message


@pytest.mark.parametrize(
    "message",
    [
        pytest.param(
            "美股VIP付费群，每月199元，私信 @market_demo 开通会员，获取每日股票策略。",
            id="cn-paid-stock-group",
        ),
        pytest.param(
            "加入我们的VIP股票信号群，会员费99美元/月，联系 @signal_demo 立即订阅。",
            id="cn-paid-signals-subscription",
        ),
        pytest.param(
            "使用我的邀请码 TRADE20 开户，注册即可领取20美元奖励。"
            "立即注册：https://broker.example/register?ref=TRADE20",
            id="cn-referral-signup-reward",
        ),
        pytest.param(
            "Join our paid VIP stock signals group for $49/month. "
            "DM @signals_demo to subscribe today.",
            id="en-paid-stock-group",
        ),
        pytest.param(
            "Use my referral code TRADE20 to sign up at "
            "https://broker.example/register and get a $20 bonus.",
            id="en-referral-signup-reward",
        ),
        pytest.param(
            "风险提示：不保证收益。VIP股票会员199元/月，私信 @vip_demo 购买，限时开放名额。",
            id="cn-real-promotion-with-disclaimer",
        ),
        pytest.param(
            "Returns are not guaranteed. Join our paid VIP stock signals group "
            "for $49/month; DM @signals_demo to subscribe.",
            id="en-real-promotion-with-disclaimer",
        ),
    ],
)
def test_explicit_commercial_solicitations_are_ads(message):
    result = classify_message(message)
    assert result.is_ad is True
    assert result.reasons, "A hidden message must include a readable classification reason."


@pytest.mark.parametrize(
    "message",
    [
        pytest.param("英伟达目标价上调至199美元，维持买入评级。", id="cn-price-and-rating"),
        pytest.param(
            "Analysts upgrade the stock to Buy with a $199 price target.",
            id="en-price-and-rating",
        ),
        pytest.param(
            "美联储维持利率不变，声明全文见 https://news.example/fed-statement 。",
            id="cn-financial-news-link",
        ),
        pytest.param(
            "Join the central bank press conference live: https://news.example/press-conference",
            id="en-official-event-not-commercial",
        ),
        pytest.param(
            "路透报道：该平台推出付费订阅服务，月费29美元，预计将影响下季度收入。",
            id="cn-news-about-paid-product",
        ),
        pytest.param(
            "The company reported that its premium subscription costs $29 per month; "
            "subscription revenue rose 12% year over year.",
            id="en-revenue-report-about-subscription",
        ),
        pytest.param(
            "警惕骗局：对方让你“加入VIP股票群，每月199元，私信客服领取稳赚策略”，请勿转账。",
            id="cn-warning-quotes-paid-group-ad",
        ),
        pytest.param(
            "SEC warns: 'Join our VIP stock signals group for $49/month; "
            "DM @signals_demo to subscribe' is a scam. Do not send money.",
            id="en-warning-quotes-paid-group-ad",
        ),
        pytest.param(
            "反诈提醒：不要使用陌生人的邀请码开户领奖励，也不要点击其开户链接。",
            id="cn-negated-referral-promotion",
        ),
        pytest.param(
            "Do not use referral codes from strangers to sign up for a trading bonus. "
            "This is a scam warning, not a promotion.",
            id="en-negated-referral-promotion",
        ),
        pytest.param(
            "大家觉得付费研报有用吗？这个VIP股票群每月199元，值得买吗？",
            id="cn-question-about-paid-stock-group",
        ),
        pytest.param(
            "Does anyone know whether this $49/month VIP stock group is worth paying for?",
            id="en-question-about-paid-stock-group",
        ),
        pytest.param(
            "点击查看完整财报：https://investor.example/earnings；广告收入同比增长20%。",
            id="cn-earnings-link-and-ad-revenue",
        ),
        pytest.param(
            "The broker reduced referral bonuses this quarter, "
            "lowering customer acquisition costs.",
            id="en-news-about-referral-bonuses",
        ),
        pytest.param(
            "交易所调整开户奖励政策，降低获客成本。",
            id="cn-referral-policy-description",
        ),
        pytest.param(
            "这个VIP群进群门槛很高，会员讨论很活跃。",
            id="cn-paid-group-description-without-invitation",
        ),
        pytest.param(
            "付费会员群。\n警方提醒不要点击陌生人发来的链接。\n请联系当地警方。",
            id="warning-separates-unrelated-commercial-term-and-action",
        ),
    ],
)
def test_news_questions_and_quoted_scam_warnings_remain_visible(message):
    assert classify_message(message).is_ad is False
