"""News intelligence: headline ingestion, instrument mapping and impact assessment.

Sources are public RSS feeds that publishers offer for syndication. Official central
bank feeds are treated as confirmed. Media feeds are optional: some publishers block
data-centre IPs with bot protection, and the platform never tries to bypass that; a
blocked feed is reported as an error and skipped.

Every item gets a deterministic rules-based assessment (keywords for currencies,
topics, hawkish/dovish and better/worse-than-expected language, rumour markers). If a
Claude API key is configured, Claude refines the assessment from the headline and
summary only, and the item records which method produced it.
"""
from __future__ import annotations

import asyncio

import email.utils
import hashlib
import html
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import httpx
from defusedxml import ElementTree as ET
from sqlalchemy import desc, select
from sqlalchemy.exc import IntegrityError

from ..db.models import NewsItem
from ..instruments import INSTRUMENTS

log = logging.getLogger(__name__)
UA = "TradingIntelligence/0.2 (+RSS reader)"


@dataclass(frozen=True)
class Feed:
    name: str                      # source name shown in the dashboard (several sections can share one)
    url: str
    official: bool = False
    focus: tuple[str, ...] = ()   # currencies the source is primarily about
    section: str = ""             # e.g. "Forex" for one of a publisher's several feeds
    fallbacks: tuple[str, ...] = ()  # other official URLs for the same feed, tried in order

    @property
    def label(self) -> str:
        return f"{self.name} {self.section}".strip()


FEEDS = [
    # Fed URLs are from federalreserve.gov/feeds/feeds.htm. Monetary-policy releases first
    # (FOMC statements, minutes); all press releases is the fallback.
    Feed("Federal Reserve", "https://www.federalreserve.gov/feeds/press_monetary.xml", True, ("USD",),
         fallbacks=("https://www.federalreserve.gov/feeds/press_all.xml",)),
    Feed("Federal Reserve", "https://www.federalreserve.gov/feeds/speeches_and_testimony.xml", True, ("USD",),
         section="speeches"),
    Feed("European Central Bank", "https://www.ecb.europa.eu/rss/press.html", True, ("EUR",)),
    Feed("Bank of England", "https://www.bankofengland.co.uk/rss/news", True, ("GBP",)),
    Feed("Bank of Japan", "https://www.boj.or.jp/en/rss/whatsnew.xml", True, ("JPY",)),
    # Optional media feeds (may be blocked from cloud IPs; enabled via NEWS_MEDIA_FEEDS=true).
    Feed("FXStreet", "https://www.fxstreet.com/rss/news"),
    Feed("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/", focus=("BTC", "ETH")),
    # Investing.com and Myfxbook publish these RSS feeds for readers; the platform reads them
    # as RSS only (no page scraping) and links every item back to the publisher.
    Feed("Investing.com", "https://www.investing.com/rss/news_1.rss", section="Forex"),
    Feed("Investing.com", "https://www.investing.com/rss/news_95.rss", section="Economic indicators"),
    Feed("Investing.com", "https://www.investing.com/rss/news_11.rss", section="Commodities"),
    Feed("Investing.com", "https://www.investing.com/rss/news_301.rss", section="Crypto", focus=("BTC", "ETH")),
    Feed("Myfxbook", "https://www.myfxbook.com/rss/latest-forex-news"),
    # ForexFactory publishes no news feed; its economic calendar comes in through its official
    # weekly export (see data/calendar.py), not here.
]

# --------------------------------------------------------------------- lexicons
CURRENCY_KEYWORDS = {
    "USD": ["fed", "fomc", "powell", "federal reserve", "u.s.", "us ", "united states", "treasury", "nfp",
            "nonfarm", "non-farm", "dollar", "dxy", "pce", "jolts", "ism"],
    "EUR": ["ecb", "lagarde", "euro area", "eurozone", "euro zone", "euro ", "german", "germany", "bund",
            "france", "italy"],
    "GBP": ["boe", "bank of england", "bailey", "uk ", "u.k.", "britain", "british", "sterling", "pound", "gilt"],
    "JPY": ["boj", "bank of japan", "ueda", "japan", "yen", "jgb"],
    "CHF": ["snb", "swiss national bank", "switzerland", "swiss franc"],
    "CAD": ["boc", "bank of canada", "macklem", "canada", "canadian", "loonie", "oil", "crude", "wti"],
    "AUD": ["rba", "reserve bank of australia", "bullock", "australia", "aussie", "iron ore"],
    "NZD": ["rbnz", "reserve bank of new zealand", "new zealand", "kiwi"],
    "CNH": ["pboc", "china", "chinese", "yuan", "renminbi"],
    "ZAR": ["sarb", "south africa", "rand"],
    "MXN": ["banxico", "mexico", "peso"],
    "TRY": ["cbrt", "turkey", "turkish", "lira"],
    "NOK": ["norges", "norway", "krone"],
    "SEK": ["riksbank", "sweden", "krona"],
    "XAU": ["gold", "bullion"],
    "XAG": ["silver"],
    "USOIL": [" oil", "crude", "wti", "opec"],
    "UKOIL": [" oil", "crude", "brent", "opec"],
    "XNG": ["natural gas", "natgas", "henry hub", " lng "],
    "XPT": ["platinum"],
    "XPD": ["palladium"],
    "XCU": ["copper"],
    "XAL": ["aluminium", "aluminum"],
    "XNI": ["nickel"],
    "XPB": ["lead prices", "lme lead"],
    "XZN": [" zinc"],
    "BTC": ["bitcoin", "btc", "crypto", "etf flows"],
    "ETH": ["ethereum", "ether ", "eth "],
    "SOL": ["solana"],
    "XRP": ["xrp", "ripple"],
    "BNB": ["bnb", "binance"],
    "NAS100": ["nasdaq", "tech stocks", "nvidia", "apple", "microsoft"],
    "SPX500": ["s&p 500", "s&p500", "wall street", "stocks"],
    "US30": ["dow jones", "dow "],
    "GER40": ["dax"],
    "UK100": ["ftse"],
    "JPN225": ["nikkei"],
}
TOPICS = {
    "rate decision": ["rate decision", "interest rate", "policy rate", "raises rates", "cuts rates", "hike", "rate cut",
                      "monetary policy", "basis points", "bps"],
    "inflation": ["cpi", "inflation", "pce", "ppi", "prices"],
    "employment": ["nfp", "nonfarm", "non-farm", "payrolls", "unemployment", "jobless", "employment", "jobs"],
    "growth": ["gdp", "growth", "recession", "contraction"],
    "pmi": ["pmi", "ism", "purchasing managers"],
    "retail sales": ["retail sales", "consumer spending"],
    "yields": ["yield", "treasuries", "bond"],
    "geopolitics": ["war", "sanction", "tariff", "missile", "conflict", "election", "strike", "ceasefire"],
    "commodities": ["oil", "opec", "crude", "gold", "supply"],
    "crypto": ["bitcoin", "crypto", "ethereum", "stablecoin", "etf", "sec "],
}
HAWKISH = ["hawkish", "raise rates", "raises rates", "rate hike", "hikes", "tighten", "tightening", "higher for longer",
           "inflation remains elevated", "upside risks to inflation", "reduce balance sheet", "rate increased",
           "increased to", "raised to", "raises bank rate", "raise interest rates"]
DOVISH = ["dovish", "cut rates", "cuts rates", "rate cut", "easing", "lower rates", "accommodative", "downside risks",
          "pause", "slowing inflation", "rate reduced", "reduced to", "cut to", "lowered to", "lower interest rates"]
BETTER = ["beats", "better than expected", "above expectations", "stronger than expected", "hotter than expected",
          "surges", "jumps", "rises more than expected", "upbeat"]
WORSE = ["misses", "worse than expected", "below expectations", "weaker than expected", "cooler than expected",
         "plunges", "slumps", "falls more than expected", "contracts", "under pressure", "selloff", "sell-off",
         "slides", "tumbles", "losing streak", "sinks", "drops"]
# Words that link a currency only indirectly (commodity exposure): used for relevance, never for tone.
INDIRECT = {"CAD": ["oil", "crude", "wti"], "AUD": ["iron ore"]}
RUMOUR = ["sources say", "according to sources", "reportedly", "rumor", "rumour", "people familiar", "speculation",
          "could consider", "may consider", "unconfirmed", "said to"]
HIGH_IMPACT = {"rate decision", "inflation", "employment"}


@dataclass
class Assessment:
    currencies: list[str] = field(default_factory=list)
    instruments: list[str] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)
    currency_bias: dict[str, str] = field(default_factory=dict)      # ccy -> bullish/bearish
    instrument_bias: dict[str, str] = field(default_factory=dict)    # symbol -> bullish/bearish
    impact: str = "low"
    horizon: str = "short-term"
    confirmed: bool = True
    explanation: str = ""

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def _contains(text: str, words: list[str]) -> bool:
    return any(w in text for w in words)


def instrument_bias(ccy_bias: dict[str, str]) -> dict[str, str]:
    """Translate currency/asset bias into instrument bias (base bullish or quote bearish = bullish)."""
    out = {}
    for sym, inst in INSTRUMENTS.items():
        b, q = ccy_bias.get(inst.base), ccy_bias.get(inst.quote)
        score = (1 if b == "bullish" else -1 if b == "bearish" else 0) - (1 if q == "bullish" else -1 if q == "bearish" else 0)
        if score:
            out[sym] = "bullish" if score > 0 else "bearish"
    return out


def assess_rules(title: str, summary: str, feed: Feed) -> Assessment:
    text = f" {title} {summary} ".lower()
    a = Assessment()
    a.currencies = sorted({c for c, kws in CURRENCY_KEYWORDS.items() if _contains(text, kws)} | set(feed.focus))
    a.topics = [t for t, kws in TOPICS.items() if _contains(text, kws)]
    a.confirmed = feed.official or not _contains(text, RUMOUR)
    tone = 0
    if _contains(text, HAWKISH) or _contains(text, BETTER):
        tone += 1
    if _contains(text, DOVISH) or _contains(text, WORSE):
        tone -= 1
    # Tone applies to the currency the item is about (official feeds: their own currency).
    title_l = f" {title} ".lower()
    direct = [c for c, kws in CURRENCY_KEYWORDS.items()
              if _contains(title_l, [k for k in kws if k not in INDIRECT.get(c, [])])]
    if feed.official:
        # Official releases move a currency only when they are about policy or data.
        targets = list(feed.focus) if set(a.topics) & HIGH_IMPACT else []
    else:
        targets = direct[:2]
    if tone:
        for c in targets:
            a.currency_bias[c] = "bullish" if tone > 0 else "bearish"
    a.instrument_bias = instrument_bias(a.currency_bias)
    a.instruments = sorted(a.instrument_bias) or sorted(s for s, i in INSTRUMENTS.items()
                                                        if {i.base, i.quote} & set(a.currencies))[:12]
    if not a.topics and not a.currency_bias:
        a.instruments = []  # administrative / irrelevant item: keep it, but link no instruments
    a.impact = "high" if set(a.topics) & HIGH_IMPACT and (feed.official or a.currency_bias) else \
        "medium" if a.topics else "low"
    a.horizon = "long-term" if "rate decision" in a.topics or "geopolitics" in a.topics else "short-term"
    parts = []
    if a.currency_bias:
        parts.append(", ".join(f"{c} {b}" for c, b in a.currency_bias.items()) + " (keyword tone)")
    if not a.confirmed:
        parts.append("Contains rumour/speculation language: unconfirmed.")
    a.explanation = " ".join(parts) or "No directional language detected."
    return a


# --------------------------------------------------------------------- parsing
def _strip(s: str | None) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def _date(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        d = email.utils.parsedate_to_datetime(s)
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def parse_feed(xml_text: str) -> list[dict]:
    root = ET.fromstring(xml_text)
    items = []
    ns = {"a": "http://www.w3.org/2005/Atom", "dc": "http://purl.org/dc/elements/1.1/"}
    for it in root.iter("item"):
        items.append({"title": _strip(it.findtext("title")), "link": (it.findtext("link") or "").strip(),
                      "guid": (it.findtext("guid") or it.findtext("link") or "").strip(),
                      "summary": _strip(it.findtext("description"))[:600],
                      "date": _date(it.findtext("pubDate") or it.findtext("dc:date", namespaces=ns))})
    for it in root.iter("{http://www.w3.org/2005/Atom}entry"):
        link = it.find("a:link", ns)
        items.append({"title": _strip(it.findtext("a:title", namespaces=ns)),
                      "link": link.get("href") if link is not None else "",
                      "guid": it.findtext("a:id", namespaces=ns) or "",
                      "summary": _strip(it.findtext("a:summary", namespaces=ns))[:600],
                      "date": _date(it.findtext("a:updated", namespaces=ns) or it.findtext("a:published", namespaces=ns))})
    return [i for i in items if i["title"] and i["date"]]


# --------------------------------------------------------------------- service
class NewsService:
    def __init__(self, session_factory, include_media: bool = True, ai=None, feeds: list[Feed] | None = None,
                 disabled: list[str] | None = None):
        self.sf = session_factory
        off = {d.strip().lower() for d in (disabled or []) if d.strip()}
        self.feeds = feeds or [f for f in FEEDS if (f.official or include_media)
                               and f.name.lower() not in off and f.label.lower() not in off]
        self.ai = ai
        self._lock = asyncio.Lock()
        self.errors: dict[str, str] = {}
        self.last_refresh: datetime | None = None

    async def refresh(self, max_age_days: int = 7) -> int:
        if self._lock.locked():          # a refresh is already running: don't start a second one
            return 0
        async with self._lock:
            return await self._refresh(max_age_days)

    async def _refresh(self, max_age_days: int) -> int:
        new = 0
        cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)
        async with httpx.AsyncClient(timeout=20, headers={"User-Agent": UA}, follow_redirects=True) as c:
            for feed in self.feeds:
                items, err = None, ""
                for url in (feed.url, *feed.fallbacks):
                    try:
                        r = await c.get(url)
                        r.raise_for_status()
                        items = parse_feed(r.text)
                        break
                    except Exception as exc:
                        if isinstance(exc, httpx.HTTPStatusError):
                            err = f"HTTP {exc.response.status_code} from {url}"
                        else:
                            err = f"{type(exc).__name__}: {str(exc)[:120]}"
                if items is None:
                    self.errors[feed.label] = err
                    log.warning("news feed %s failed: %s", feed.label, err)
                    continue
                self.errors.pop(feed.label, None)
                for it in items:
                    if it["date"] < cutoff:
                        continue
                    uid = hashlib.sha1(f"{feed.name}|{it['guid'] or it['link'] or it['title']}".encode()).hexdigest()
                    with self.sf() as db:
                        if db.scalar(select(NewsItem.id).where(NewsItem.uid == uid)):
                            continue  # already stored: no re-assessment, no extra AI cost
                    a = assess_rules(it["title"], it["summary"], feed)
                    method = "rules"
                    if self.ai is not None and a.topics:
                        refined = await asyncio.to_thread(self.ai.assess_news, it["title"], it["summary"], feed.name, feed.official)
                        if refined:
                            a, method = refined, self.ai.model
                    with self.sf() as db:
                        db.add(NewsItem(uid=uid, source=feed.name, title=it["title"], url=it["link"] or None,
                                        published_at=it["date"], summary=it["summary"] or None,
                                        currencies=a.currencies, instruments=a.instruments, topics=a.topics,
                                        analysis={**a.to_dict(), "official": feed.official}, analysed_by=method))
                        try:
                            db.commit()
                            new += 1
                        except IntegrityError:
                            db.rollback()
        self.last_refresh = datetime.now(timezone.utc)
        return new

    def recent(self, hours: int = 24, symbol: str | None = None, limit: int = 100) -> list[NewsItem]:
        since = datetime.now(timezone.utc) - timedelta(hours=hours)
        with self.sf() as db:
            rows = db.scalars(select(NewsItem).where(NewsItem.published_at >= since)
                              .order_by(desc(NewsItem.published_at)).limit(500)).all()
        if symbol:
            rows = [r for r in rows if symbol in (r.instruments or [])]
        return rows[:limit]


def news_alignment(items: list[NewsItem], symbol: str, direction: str, now: datetime,
                   h1_close=None, atr_h1: float | None = None) -> dict:
    """Net news bias for an instrument over recent items, with a crude priced-in check.

    priced_in: the instrument has already moved more than 1.5 x H1 ATR in the news direction
    since the item was published (the information is likely in the price).
    """
    want = "bullish" if direction == "BUY" else "bearish"
    rel = []
    for it in items:
        b = (it.analysis or {}).get("instrument_bias", {}).get(symbol)
        if not b:
            continue
        priced = None
        if h1_close is not None and atr_h1:
            pub = it.published_at if it.published_at.tzinfo else it.published_at.replace(tzinfo=timezone.utc)
            before = h1_close[h1_close.index <= pub]
            if len(before):
                move = float(h1_close.iloc[-1] - before.iloc[-1])
                priced = (move > 1.5 * atr_h1) if b == "bullish" else (move < -1.5 * atr_h1)
        weight = (2 if (it.analysis or {}).get("impact") == "high" else 1) * (1 if (it.analysis or {}).get("confirmed", True) else 0.3)
        rel.append({"title": it.title, "source": it.source, "published_at": it.published_at.isoformat(),
                    "bias": b, "impact": (it.analysis or {}).get("impact"), "priced_in": priced,
                    "confirmed": (it.analysis or {}).get("confirmed", True), "weight": weight, "url": it.url})
    net = sum(r["weight"] * (1 if r["bias"] == want else -1) for r in rel if not r["priced_in"])
    return {"items": rel[:5], "net": net,
            "verdict": "supports" if net > 0 else "opposes" if net < 0 else "neutral"}
