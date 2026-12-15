"""Conservative, local-only detection of direct promotional solicitations.

This is a reversible *suspected ad* label, not a factual judgment. URLs, prices,
stock terms, or advertising vocabulary alone are insufficient. Quoted material,
reporting, questions and explicit scam warnings do not supply advertising signals.
The classifier never changes the source text and never calls a model or network.
"""

import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass

RULE_VERSION = "local-promotions-v1"

QUOTES = re.compile(
    r'“[^”]*”|‘[^’]*’|「[^」]*」|『[^』]*』|"[^"\n]*"|(?<!\w)\x27[^\x27\n]+\x27(?!\w)'
)
URLS = re.compile(r"(?:https?://|www\.|t\.me/)\S+", re.IGNORECASE)
MENTIONS = re.compile(r"@[\w]+")
SENTENCES = re.compile(r"\n+|(?<=[。！？；;])\s*|(?<=[.!?])\s+")
CONTEXT = re.compile(
    r"警惕|谨防|提防|反诈|防骗|诈骗|骗局|骗子|不要|请勿|切勿|勿信|别信|"
    r"报道|报导|新闻称|声称|谎称|宣称|引述|引用|转述|宣传语|广告语|"
    r"对方(?:让|称|要求)|有人(?:让|称|要求)|所谓|"
    r"值得(?:买|加入|订阅)|有没有人|请问|该不该|应不应该|是否应该|"
    r"大家.{0,24}(?:觉得|认为)|"
    r"记者(?:联系|获悉|采访)|(?:广告|推广)合作(?:收入|营收|成本)|"
    r"(?:进群|入群|加群)(?:门槛|要求|条件|人数|费用|记录)|"
    r"(?:注册|开户)(?:奖励)?(?:政策|流程|规则|条件|数据)|"
    r"(?:宣布|调整|提高|降低|取消|削减).{0,24}(?:返佣|返现|推荐奖励|开户奖励)|"
    r"\b(?:beware|scam|fraud|warns?|warned|reported|reportedly|quoted|alleged)\b|"
    r"\b(?:do not|don't|according to|should i|does anyone|has anyone|do you think)\b|"
    r"^\W*(?:路透|彭博|新华社|财联社|警方|监管|记者|Reuters|Bloomberg|SEC)\b",
    re.IGNORECASE,
)


def pattern(value: str) -> re.Pattern:
    return re.compile(value, re.IGNORECASE)


GROUP_CTA = pattern(
    r"加群|进群|入群|加入|扫码|私信|私聊|联系|添加|加我|开通|立即订阅|购买|"
    r"\b(?:join|subscribe|sign[ -]?up|enroll|dm|message|contact)\b"
)
GROUP_PROMO = pattern(
    r"(?:vip|付费|收费|会员|内部|荐股|带单|跟单|信号).{0,16}(?:群|会员)|"
    r"(?:群|会员).{0,16}(?:付费|收费|vip|荐股|带单|跟单)|"
    r"\b(?:paid|vip|premium).{0,30}(?:group|signals?|membership)|"
    r"\b(?:stock|trading|forex|crypto)\s+signals?\s+(?:group|membership)\b"
)
REFERRAL_CTA = pattern(
    r"点击|使用|输入|填写|通过|扫码|注册|开户|领取|"
    r"\b(?:use|enter|click|register|claim|sign[ -]?up)\b|\bopen\s+(?:an?\s+)?account\b"
)
REFERRAL_PROMO = pattern(
    r"返佣|返现|邀请码|推荐码|邀请链接|专属链接|开户.{0,12}奖励|"
    r"手续费.{0,8}(?:优惠|折扣|返)|"
    r"\b(?:referral|affiliate|cashback|rebates?|invite code|sign[ -]?up bonus)\b"
)
CONTACT_CTA = pattern(
    r"私信|私聊|加我|加微|联系(?:我|我们|客服|助理|老师)|添加.{0,12}(?:微信|客服|助理)|"
    r"\b(?:dm|message|contact|pm)\s+(?:me|us|@contact)\b"
)
CONTACT_PROMO = pattern(
    r"代投|代操|托管|付费咨询|付费服务|收费课程|付费课程|开通会员|"
    r"购买(?:课程|服务|会员)|报名(?:课程|培训)|"
    r"(?:课程|培训).{0,20}(?:优惠|折扣|特价|元|美元)|"
    r"带单|跟单|荐股群|股票信号|免费(?:资料|课程|策略|信号)|"
    r"\b(?:paid|subscription|subscribe|discount|mentorship)\b"
)
SALE_CTA = pattern(r"下单|购买|抢购|领取|\b(?:buy|order|shop|purchase|checkout|redeem)\b")
COUPON = pattern(r"优惠码|优惠券|折扣码|\b(?:coupon|promo|discount)\s+code\b")
DISCOUNT = pattern(
    r"折扣|限时|特价|立减|满.{0,5}减|\d+(?:\.\d+)?\s*折|\b(?:discount|save|off|limited time)\b"
)
PARTNERSHIP = pattern(
    r"广告合作|推广合作|商务合作|广告投放|广告位|接广告|接推广|"
    r"\b(?:advertising partnerships?|paid promotions?|sponsored posts?)\b"
)
PARTNERSHIP_CTA = pattern(r"联系|私聊|私信|咨询|\b(?:contact|dm|message|email)\b")
RULES = (
    (GROUP_CTA, GROUP_PROMO, "邀请加入付费或荐股群"),
    (REFERRAL_CTA, REFERRAL_PROMO, "引导注册并提供返佣或推荐奖励"),
    (CONTACT_CTA, CONTACT_PROMO, "引导私聊购买课程或推广服务"),
    (PARTNERSHIP_CTA, PARTNERSHIP, "招揽广告或推广合作"),
)


@dataclass(frozen=True)
class AdClassification:
    is_ad: bool
    reasons: tuple[str, ...]
    rule_version: str = RULE_VERSION


def _eligible_fragments(text: str) -> list[str | None]:
    # Markdown blockquotes and conventional quote spans are reporting context,
    # not the sender's own invitation. URL contents and usernames are not signals.
    quote_marker = "__quoted_context__"
    unquoted = "\n".join(
        quote_marker if line.lstrip().startswith(">") else line for line in text.splitlines()
    )
    unquoted = QUOTES.sub(quote_marker, unquoted)
    unquoted = URLS.sub(" ", unquoted)
    unquoted = MENTIONS.sub("@contact", unquoted)
    return [
        part.strip()
        if part.strip() and quote_marker not in part and not CONTEXT.search(part)
        else None
        for part in SENTENCES.split(unquoted)
    ]


def _nearby_pair(fragment: str, action: re.Pattern, promotion: re.Pattern) -> bool:
    promotions = list(promotion.finditer(fragment))
    starts = [match.start() for match in promotions]
    ends = [match.end() for match in promotions]
    # finditer spans are ordered and non-overlapping. Inspect only the nearest
    # non-overlapping promotion on either side, avoiding an action × promo loop.
    for left in action.finditer(fragment):
        before = bisect_right(ends, left.start()) - 1
        after = bisect_left(starts, left.end())
        if before >= 0 and left.start() - ends[before] <= 160:
            return True
        if after < len(starts) and starts[after] - left.end() <= 160:
            return True
    return False


def classify_message(text: str) -> AdClassification:
    fragments = _eligible_fragments(text)
    # A pitch often puts its price and CTA on adjacent lines. Keep the window
    # short, and never borrow signals from reporting/warning/quoted fragments.
    candidates = [
        *(part for part in fragments if part is not None),
        *(
            f"{left} {right}"
            for left, right in zip(fragments, fragments[1:], strict=False)
            if left is not None and right is not None and len(left) + len(right) <= 480
        ),
    ]
    reasons = tuple(
        reason
        for action, promotion, reason in RULES
        if any(_nearby_pair(part, action, promotion) for part in candidates)
    )
    if any(
        _nearby_pair(part, SALE_CTA, COUPON) and _nearby_pair(part, COUPON, DISCOUNT)
        for part in candidates
    ):
        reasons += ("使用优惠码或优惠券引导促销下单",)
    return AdClassification(is_ad=bool(reasons), reasons=reasons)
