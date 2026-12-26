# CLAR daily digest

Daily email for CapitaLand Ascendas REIT (SGX: A17U): today's move, the 5-day move, recent closes, the current distribution (total per unit with its taxable / tax-exempt / capital breakdown, plus ex/record/payable dates) and the latest news. Subject gets an `ALERT` prefix when either move is 2% or more, and an `EX-DIV` / `DIV PAID` tag on the ex-distribution and payment dates.

Prices from Yahoo Finance via `yfinance` (daily bars, topped up with intraday data when Yahoo's daily history lags), distributions scraped from the [CLAR IR calendar](https://investor.capitaland-ascendasreit.com/financial-calendar.html), news from Google News RSS, email via Gmail SMTP.

Runs on GitHub Actions at 6 pm SGT (weekdays). Secrets needed: `MY_EMAIL`, `MY_PASSWORD`.
