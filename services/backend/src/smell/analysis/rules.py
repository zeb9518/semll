"""Conservative routing and exact/strict duplicate helpers; no inference or I/O.

Priority describes when to inspect a claim, never its truth or price direction.
The store owns the duplicate time window. This module never merges changed numbers,
negations, named entities, tickers, URLs, or substantively different word sequences.
"""

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

from smell.ad_filter import classify_message
from smell.analysis.schemas import AssetRef

RULE_VERSION = "market-impact-v2"

# Known symbols only; unknown symbols require an explicit $ prefix in the source.
ASSETS = {
    "BTC": ("crypto", "Bitcoin", ("bitcoin", "比特币")),
    "ETH": ("crypto", "Ethereum", ("ethereum", "以太坊")),
    "SOL": ("crypto", "Solana", ("solana",)),
    "BNB": ("crypto", "BNB", ()),
    "XRP": ("crypto", "XRP", ()),
    "DOGE": ("crypto", "Dogecoin", ("dogecoin", "狗狗币")),
    "ADA": ("crypto", "Cardano", ("cardano",)),
    "AVAX": ("crypto", "Avalanche", ()),
    "USDT": ("crypto", "Tether", ("tether",)),
    "USDC": ("crypto", "USD Coin", ()),
    "NVDA": ("us_stock", "NVIDIA", ("nvidia", "英伟达")),
    "TSLA": ("us_stock", "Tesla", ("tesla", "特斯拉")),
    "AAPL": ("us_stock", "Apple", ("apple", "苹果公司")),
    "MSFT": ("us_stock", "Microsoft", ("microsoft", "微软")),
    "AMZN": ("us_stock", "Amazon", ("amazon", "亚马逊")),
    "GOOGL": ("us_stock", "Alphabet", ("alphabet", "谷歌")),
    "META": ("us_stock", "Meta", ()),
    "AMD": ("us_stock", "AMD", ()),
    "COIN": ("us_stock", "Coinbase", ("coinbase",)),
    "MSTR": ("us_stock", "MicroStrategy", ("microstrategy",)),
    "JPM": ("us_stock", "JPMorgan", ("jpmorgan", "摩根大通")),
    "SPY": ("us_stock", "S&P 500 ETF", ()),
    "QQQ": ("us_stock", "Nasdaq 100 ETF", ()),
}

URL = re.compile(r"(?:https?://|www\.)\S+", re.I)
EXPLICIT = re.compile(
    r"(?<![A-Za-z0-9_$])\$([A-Za-z]{1,8}(?:[.-][A-Za-z]{1,3})?)(?![A-Za-z0-9_.-])"
)
CRYPTO = re.compile(
    r"加密|数字货币|代币|区块链|稳定币|币安|欧易|链上|交易所|"
    r"\b(?:crypto|cryptocurrency|blockchain|stablecoin|binance|defi)\b",
    re.I,
)
STOCK = re.compile(
    r"美股|纳斯达克|标普|股价|股票|财报|营收|利润|上市公司|每股|"
    r"\b(?:stocks?|share price|shareholder|equities|earnings|revenue|nasdaq|s&p|eps)\b",
    re.I,
)
MACRO = re.compile(
    r"美联储|央行|利率|通胀|非农|美债|国债|美元指数|关税|降息|加息|"
    r"(?-i:\b(?:Fed|FED)\b)|\b(?:federal reserve|fomc|cpi|inflation|treasury|tariffs?|"
    r"interest rates?|central bank)\b",
    re.I,
)
FINANCE = re.compile(
    r"金融|投资|融资|基金|债券|资产|资金|退市|破产|银行|ETF|(?-i:\bSEC\b)|"
    r"\b(?:financial|finance|investors?|funds?|bankruptcy|bank|etf)\b",
    re.I,
)
UNCERTAIN = re.compile(
    r"辟谣|否认|不实|谣言|传闻|据传|未经证实|未证实|并未|没有|不会|并非|未遭|未被|"
    r"尚未|未发生|旧闻|去年|往年|历史回顾|此前|曾经|前夕|如果|可能|预计|预期将|市场预期|"
    r"\b(?:rumou?rs?|unconfirmed|alleged|denies?|denied|false|not|never|"
    r"no evidence|last year|historical|previously|ahead of|if|could|might|expected)\b",
    re.I,
)
SECURITY = re.compile(
    r"遭.{0,8}(?:攻击|入侵)|被盗|黑客攻击|私钥泄露|合约漏洞|资金外流|"
    r"\b(?:hacked|exploit(?:ed)?|security breach|private key leak|funds? stolen)\b",
    re.I,
)
FAILURE = re.compile(
    r"暂停(?:提币|提款|提现)|停止(?:提币|提款|提现)|停提|破产|资不抵债|挤兑|脱锚|"
    r"\b(?:halt(?:s|ed)? withdrawals?|suspend(?:s|ed)? withdrawals?|"
    r"bankruptcy|insolven(?:t|cy)|bank run|depeg(?:ged|s)?)\b",
    re.I,
)
REGULATORY = re.compile(
    r"(?:SEC|监管|法院).{0,50}(?:起诉|禁令|禁止交易|查封|重罚|批准.{0,15}ETF|拒绝.{0,15}ETF)|"
    r"\b(?:sec|regulator|court).{0,70}(?:sues|lawsuit|ban|injunction|"
    r"approves?.{0,20}etf|rejects?.{0,20}etf)\b",
    re.I,
)
MACRO_SHOCK = re.compile(
    r"(?:CPI|通胀|非农).{0,50}(?:超预期|高于预期|低于预期|意外|above.{0,20}expect|"
    r"below.{0,20}expect|surpris)|(?:美联储|央行|FOMC|Fed).{0,50}"
    r"(?:紧急|意外|加息|降息|rate.{0,12}(?:cut|hike)|(?:cut|hike).{0,12}rate)",
    re.I,
)
LOW = re.compile(
    r"早安|晚安|打卡|投票|闲聊|学习笔记|术语|科普|历史回顾|旧闻|"
    r"\b(?:good morning|good night|poll|glossary|tutorial|historical recap)\b",
    re.I,
)
MAINTENANCE = re.compile(
    r"(?:计划|例行|定期|预定|将于).{0,40}(?:维护|升级)|(?:维护|升级)期间|"
    r"\b(?:scheduled|planned|routine).{0,30}maintenance\b",
    re.I,
)
SENTENCES = re.compile(r"[\n。！？!?;；]+|(?<=\.)\s+")


# Automatic analysis is an event feed, not a replay of every financial headline.
NOISE = re.compile(
    r"早讯|晚讯|午讯|早报|晚报|日报|周报|行情分析|技术分析|市场情绪|乐观情绪|恐慌情绪|"
    r"清算强度|清算热力|若.{0,35}(?:突破|跌破)|鲸鱼|巨鲸|转入交易所|转出交易所|"
    r"目标价|评级|支撑位|阻力位|交易策略|看涨评论|看跌评论|"
    r"\b(?:morning brief|daily recap|weekly recap|price target|raises? target|cuts? target|"
    r"technical analysis|support level|resistance level|whale|liquidation heatmap|"
    r"bullish sentiment|bearish sentiment|bid-to-cover)\b",
    re.I,
)
MATERIAL = re.compile(
    r"财报|营收|净利润|每股收益|业绩|收购|并购|回购|融资|上市|退市|裁员|"
    r"批准|起诉|禁令|监管|关税|降息|加息|利率决议|利率声明|通胀|非农|CPI|PCE|"
    r"被盗|攻击|漏洞|暂停提现|暂停提款|暂停提币|破产|脱锚|"
    r"主网上线|网络升级|协议升级|硬分叉|"
    r"\b(?:earnings|revenue|eps|acqui(?:re[sd]?|sition)|merger|buyback|funding|"
    r"layoffs?|delist|approv(?:e[sd]?|al)|sues?|lawsuit|ban|tariffs?|rate (?:cut|hike|decision)|"
    r"inflation|payrolls?|cpi|pce|hacked|exploit(?:ed)?|bankruptcy|depeg|"
    r"halt(?:s|ed)? withdrawals?|network upgrade|mainnet launch)\b",
    re.I,
)


def event_topic(text: str) -> tuple[str, tuple[str, ...]] | None:
    """Only coalesce same-subject developments; every source remains separate evidence."""
    assets = tuple(sorted(asset.symbol for asset in extract_assets(text)))
    categories = (
        ("security", SECURITY),
        ("failure", FAILURE),
        ("regulation", REGULATORY),
        ("earnings", re.compile(r"财报|营收|净利润|每股收益|\b(?:earnings|revenue|eps)\b", re.I)),
        ("acquisition", re.compile(r"收购|并购|\b(?:acquisition|merger|acquires?)\b", re.I)),
        (
            "upgrade",
            re.compile(
                r"网络升级|协议升级|硬分叉|主网上线|\b(?:network upgrade|mainnet launch)\b", re.I
            ),
        ),
    )
    if assets:
        for category, pattern in categories:
            if pattern.search(text):
                return category, assets
    if re.search(r"美联储|\b(?:federal reserve|fomc|fed)\b", text, re.I) and re.search(
        r"利率|降息|加息|\brates?\b", text, re.I
    ):
        return "fed-rates", ()
    # Do not group unrelated countries' inflation releases or unknown entities.
    return None


@dataclass(frozen=True)
class Candidate:
    relevant: bool
    urgency: Literal["urgent", "normal", "low"]
    dedup_key: str
    reason: str
    markets: tuple[str, ...] = ()
    assets: tuple[AssetRef, ...] = ()


def canonical_text(text: str) -> str:
    """Drop only known forwarding decoration; retain substantive tokens and body URLs."""
    text = unicodedata.normalize("NFKC", text).strip()
    for _ in range(3):
        text = re.sub(
            r"^(?:[🚨⚡🔴\ufe0f]\s*)*(?:breaking(?: news)?|快讯|突发|转发|转载)\s*[:：]\s*",
            "",
            text,
            flags=re.I,
        )
    lines = text.splitlines()
    if lines and re.fullmatch(r"\s*(?:来源|source)\s*[:：]\s*https?://\S+\s*", lines[-1], re.I):
        lines.pop()
    body = re.sub(r"\|FJ\s*$", "", "\n".join(lines), flags=re.I)
    body = re.sub(r"\s+\.\.\.\s*$", "", body)
    return re.sub(r"\s+", " ", body).strip().casefold()


def strict_near_duplicate(left: str, right: str) -> bool:
    # Deliberately no fuzzy distance: a changed digit, entity or negation can reverse impact.
    return bool(canonical_text(left)) and canonical_text(left) == canonical_text(right)


def extract_assets(text: str) -> tuple[AssetRef, ...]:
    text = URL.sub(" ", text)
    found: dict[str, AssetRef] = {}
    has_finance = bool(STOCK.search(text) or CRYPTO.search(text) or FINANCE.search(text))
    for symbol, (market, name, aliases) in ASSETS.items():
        # Names such as Apple/Meta/Coin can occur outside markets. Require finance
        # context for names; standalone uppercase whitelisted tickers remain explicit.
        token = re.search(rf"(?<![A-Za-z0-9_$]){re.escape(symbol)}(?![A-Za-z0-9_])", text)
        alias = (has_finance or symbol not in {"AAPL", "AMZN"}) and any(
            re.search(rf"(?<![A-Za-z]){re.escape(value)}(?![A-Za-z])", text, re.I)
            for value in aliases
        )
        if token or alias:
            found[symbol] = AssetRef(market=market, symbol=symbol, name=name)
    for match in EXPLICIT.finditer(text):
        symbol = match.group(1).upper()
        known = ASSETS.get(symbol)
        if known:
            market, name, _ = known
        else:
            market = (
                "crypto" if CRYPTO.search(text) else "us_stock" if STOCK.search(text) else "market"
            )
            name = symbol
        found[symbol] = AssetRef(market=market, symbol=symbol, name=name)
    return tuple(found.values())


def _markets(text: str, assets: tuple[AssetRef, ...]) -> tuple[str, ...]:
    markets = {asset.market for asset in assets}
    if CRYPTO.search(text):
        markets.add("crypto")
    if STOCK.search(text):
        markets.add("us_stock")
    if MACRO.search(text) or FINANCE.search(text):
        markets.add("market")
    return tuple(sorted(markets))


def classify_candidate(text: str, source: str = "") -> Candidate:
    # Source titles are untrusted labels, not evidence of relevance or urgency.
    del source
    canonical = canonical_text(text)
    key = hashlib.sha256(canonical.encode()).hexdigest()
    assets = extract_assets(text)
    markets = _markets(URL.sub(" ", text), assets)
    if classify_message(text).is_ad:
        return Candidate(False, "low", key, "疑似广告，跳过模型分析")
    if not markets:
        return Candidate(False, "low", key, "未发现明确金融资产或市场关联")
    if LOW.search(text) or NOISE.search(text):
        return Candidate(
            False, "low", key, "行情复述、观点或低时效内容，不自动分析", markets, assets
        )
    for fragment in SENTENCES.split(text):
        if UNCERTAIN.search(fragment) or MAINTENANCE.search(fragment):
            continue
        linked = _markets(fragment, extract_assets(fragment))
        asset_event = bool(
            extract_assets(fragment) or CRYPTO.search(fragment) or STOCK.search(fragment)
        )
        if linked and (
            (asset_event and (SECURITY.search(fragment) or FAILURE.search(fragment)))
            or REGULATORY.search(fragment)
            or (
                MACRO_SHOCK.search(fragment)
                and re.search(
                    r"宣布|决定|紧急|超预期|高于预期|低于预期|意外|\b(?:announces?|cuts?|hikes?|surprise|above|below)\b",
                    fragment,
                    re.I,
                )
            )
        ):
            return Candidate(
                True, "urgent", key, "资产相关的重大事件声明，优先核读但未核实", markets, assets
            )
    if not MATERIAL.search(text):
        return Candidate(
            False, "low", key, "缺少明确事件或新增事实，仅保留原始消息", markets, assets
        )
    reason = (
        "原文含否定、传闻或历史限定，不能直接推断涨跌" if UNCERTAIN.search(text) else "普通财经消息"
    )
    return Candidate(True, "normal", key, reason, markets, assets)
