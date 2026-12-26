import os
import sys
import smtplib
from email.message import EmailMessage
from datetime import datetime, timezone, timedelta

import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus

import requests
import yfinance as yf
from bs4 import BeautifulSoup

STOCK_NAME = "A17U.SI"
COMPANY_NAME = "CapitaLand Ascendas REIT"
DAILY_ALERT = 2.0
WEEKLY_ALERT = 2.0
NEWS_COUNT = 3
NEWS_DAYS = 3
DIVIDEND_LOOKAHEAD_DAYS = 45

GOOGLE_NEWS_RSS = "https://news.google.com/rss/search?q={query}&hl=en-SG&gl=SG&ceid=SG:en"
CALENDAR_URL = "https://investor.capitaland-ascendasreit.com/financial-calendar.html"
BROWSER_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                 "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"}
MY_EMAIL = os.environ.get("MY_EMAIL")
MY_PASSWORD = os.environ.get("MY_PASSWORD")
DRY_RUN = os.environ.get("DRY_RUN") == "1"

SGT = timezone(timedelta(hours=8))


def send_email(subject: str, body: str):
    if DRY_RUN:
        sys.stdout.reconfigure(encoding="utf-8")
        print(f"Subject: {subject}\n\n{body}")
        return
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = MY_EMAIL
    msg["To"] = MY_EMAIL
    msg.set_content(body)
    with smtplib.SMTP("smtp.gmail.com", 587) as connection:
        connection.starttls()
        connection.login(MY_EMAIL, MY_PASSWORD)
        connection.send_message(msg)


def pct(change: float) -> str:
    arrow = "🔺" if change > 0 else "🔻" if change < 0 else "▬"
    return f"{arrow}{abs(change):.2f}%"


def get_news() -> list:
    """Latest articles from Google News RSS: list of dicts with title, source, url, published."""
    query = quote_plus(f'"{COMPANY_NAME}" when:{NEWS_DAYS}d')
    try:
        response = requests.get(GOOGLE_NEWS_RSS.format(query=query), headers=BROWSER_HEADERS, timeout=30)
        response.raise_for_status()
        root = ET.fromstring(response.content)
    except (requests.RequestException, ET.ParseError) as err:
        print(f"Google News request failed: {err}")
        return []
    cutoff = datetime.now(SGT) - timedelta(days=NEWS_DAYS)
    articles = []
    for item in root.iter("item"):
        title = item.findtext("title", "").strip()
        source = item.findtext("source", "").strip()
        if source and title.endswith(f" - {source}"):
            title = title[: -len(f" - {source}")]
        try:
            published = parsedate_to_datetime(item.findtext("pubDate", "")).astimezone(SGT)
        except (TypeError, ValueError):
            continue
        if published < cutoff:
            continue
        articles.append({"title": title, "source": source,
                         "url": item.findtext("link", "").strip(), "published": published})
    articles.sort(key=lambda a: a["published"], reverse=True)
    return articles[:NEWS_COUNT]


DATE_RE = r"\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}"
# CLAR lists each distribution as several components on one ex-date (taxable dividend,
# tax-exempt dividend, capital distribution); they add up to the declared DPU.
EVENT_DATE_RE = re.compile(rf"(?<!\d)(?<!Date: )(?<!Date )(?<!Date:)({DATE_RE})")
COMPONENT_RE = re.compile(
    rf"Ex-?\s*Dividend\s*(DIVIDEND|CAPITAL\s+DISTRIBUTION)\s*:?\s*SGD\s*([\d.]+)"
    rf"(?:\s*Record\s+Date\s*:?\s*({DATE_RE}))?"
    rf"(?:\s*Payable\s+Date\s*:?\s*({DATE_RE}))?",
    re.IGNORECASE,
)


def parse_date(text):
    if not text:
        return None
    text = " ".join(text.split())
    for fmt in ("%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    return None


def get_dividends() -> list:
    """Distributions scraped from the CLAR IR calendar, components summed per ex-date."""
    try:
        response = requests.get(CALENDAR_URL, headers=BROWSER_HEADERS, timeout=30)
        response.raise_for_status()
    except requests.RequestException as err:
        print(f"CLAR calendar request failed: {err}")
        return []
    text = BeautifulSoup(response.text, "html.parser").get_text(" ")
    text = " ".join(text.split())
    starts = list(EVENT_DATE_RE.finditer(text))
    by_ex = {}  # the page shows each event twice (calendar and table view): dedupe per ex-date
    for i, start in enumerate(starts):
        ex_date = parse_date(start.group(1))
        end = starts[i + 1].start() if i + 1 < len(starts) else len(text)
        if not ex_date:
            continue
        for p in COMPONENT_RE.finditer(text, start.end(), end):
            event = by_ex.setdefault(ex_date, {"ex": ex_date, "parts": [], "record": None, "payable": None})
            part = ("Capital" if "CAPITAL" in p.group(1).upper() else "Dividend", float(p.group(2)))
            if part not in event["parts"]:
                event["parts"].append(part)
            event["record"] = event["record"] or parse_date(p.group(3))
            event["payable"] = event["payable"] or parse_date(p.group(4))
    dividends = list(by_ex.values())
    for d in dividends:
        d["amount"] = sum(amount for _, amount in d["parts"])
    if not dividends:
        print("No distribution rows found on the CLAR calendar page; the page layout may have changed.")
    return dividends


def pick_dividend(dividends: list, today):
    """The dividend still in progress (not yet paid) or most recently announced."""
    def last_date(d):
        return d["payable"] or d["record"] or d["ex"]
    pending = [d for d in dividends if last_date(d) >= today]
    if pending:
        return min(pending, key=lambda d: d["ex"])
    recent = [d for d in dividends if (today - last_date(d)).days <= DIVIDEND_LOOKAHEAD_DAYS]
    return max(recent, key=lambda d: d["ex"]) if recent else None


def when(day, today) -> str:
    delta = (day - today).days
    if delta == 0:
        return "TODAY"
    if delta == 1:
        return "tomorrow"
    if delta > 1:
        return f"in {delta} days"
    return f"{-delta} days ago"


def get_closes():
    """Daily closes, topped up with intraday data when Yahoo's daily bars lag behind."""
    ticker = yf.Ticker(STOCK_NAME)
    daily = ticker.history(period="1mo", interval="1d")["Close"].dropna()
    closes = {ts.date(): float(p) for ts, p in daily.items()}
    try:
        intraday = ticker.history(period="5d", interval="30m")["Close"].dropna()
        for ts, p in intraday.items():
            day = ts.tz_convert(SGT).date() if ts.tzinfo else ts.date()
            closes[day] = float(p)  # later bars overwrite earlier ones -> last trade of the day
    except Exception as err:
        print(f"Intraday top-up failed: {err}")
    return sorted(closes.items())


def trading_days_between(start, end) -> int:
    """Weekdays after start up to and including end."""
    count, day = 0, start
    while day < end:
        day += timedelta(days=1)
        if day.weekday() < 5:
            count += 1
    return count


close = get_closes()
if len(close) < 6:
    raise SystemExit(f"Only {len(close)} closes returned for {STOCK_NAME}; need at least 6.")

today = datetime.now(SGT).date()
latest_day, latest = close[-1]
previous = close[-2][1]
week_ago = close[-6][1]

daily_move = (latest - previous) / previous * 100
weekly_move = (latest - week_ago) / week_ago * 100

alerts = []
if abs(daily_move) >= DAILY_ALERT:
    alerts.append(f"one-day move of {pct(daily_move)}")
if abs(weekly_move) >= WEEKLY_ALERT:
    alerts.append(f"5-day move of {pct(weekly_move)}")

dividend = pick_dividend(get_dividends(), today)
subject_tags = []
if dividend and dividend["ex"] == today:
    subject_tags.append(f"EX-DIV S${dividend['amount']:.5f}")
if dividend and dividend["payable"] == today:
    subject_tags.append(f"DIV PAID S${dividend['amount']:.5f}")

subject = (f"{'ALERT ' if alerts else ''}{STOCK_NAME}: {pct(daily_move)} today, {pct(weekly_move)} over 5 days"
           + "".join(f" | {tag}" for tag in subject_tags))

lines = [f"{COMPANY_NAME} ({STOCK_NAME})",
         f"Latest close S${latest:.3f} on {latest_day.strftime('%a %d %b %Y')}", ""]
if trading_days_between(latest_day, today) > 1:
    lines += [f"⚠️ Price data may be stale: latest close is {latest_day.strftime('%a %d %b')}, "
              f"but today is {today.strftime('%a %d %b')}.", ""]
if alerts:
    lines += ["ALERT: " + "; ".join(alerts), ""]
lines.append("Last 6 closes:")
for day, price in close[-6:]:
    lines.append(f"  {day.strftime('%a %d %b')}: S${price:.3f}")
lines.append("")

lines.append("Dividend:")
if dividend:
    if dividend["payable"] == today:
        lines.append(f"  💰 Dividend of S${dividend['amount']:.5f} per unit is paid TODAY")
    else:
        lines.append(f"  S${dividend['amount']:.5f} per unit")
    if len(dividend["parts"]) > 1:
        lines.append("  Made up of: " + " + ".join(f"{kind} S${amt:.5f}" for kind, amt in dividend["parts"]))
    for label, key in (("Ex-dividend", "ex"), ("Record date", "record"), ("Payable", "payable")):
        if dividend[key]:
            lines.append(f"  {label}: {dividend[key].strftime('%a %d %b %Y')} ({when(dividend[key], today)})")
else:
    lines.append(f"  No upcoming dividend found. Check {CALENDAR_URL}")
lines.append("")

articles = get_news()
if articles:
    lines.append("Latest news:")
    for article in articles:
        lines += [f"  {article['published'].strftime('%d %b %Y')}  {article['title']}"
                  + (f" ({article['source']})" if article["source"] else ""),
                  f"  {article['url']}", ""]
else:
    lines.append("No recent news articles found.")

send_email(subject, "\n".join(lines))
