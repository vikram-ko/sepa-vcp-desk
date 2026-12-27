# SEPA / VCP Universal v7 — Cloud Desk & iOS PWA

Automated weekday NSE swing-trading scanner (Pine Universal v7 parity) running on GitHub Actions (`yfinance` zero-login feed) with Telegram alerts, cloud-resilient corporate filings, stock/sector news, and 3 curated one-tap X.com catalyst buttons.

- **15:15 IST (Mon–Fri):** `squat_monitor.py` live breakout & squat check
- **15:50 IST (Mon–Fri):** `vcp_scanner.py` full 744-stock EOD scan
- **Mobile Dashboard:** Served via GitHub Pages from `/docs` (Safari -> Share -> Add to Home Screen)
- **Execution:** 100% manual discretionary entry and sizing (no GTTs, no fixed capital)
