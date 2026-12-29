# SEPA / VCP Universal v8 Cloud Desk

- **Pine Script v8:** `SEPA_VCP_Universal_v8.pine` (2-Tier Hybrid: 8 Hard Trap Guards + Traffic-Light Grade A / B / SKIP HUD & Labels).
- **Cloud EOD Scanner:** `vcp_scanner.py` (exact Pine v8 parity, ₹10 Cr 20d median turnover floor, BSE/NSE 14-day filings & Earnings/Board Meeting auto-skip, NumPy-safe JSON).
- **Live 3:15 PM Monitor:** `squat_monitor.py` (v8-aware: Gap-Chase > 2.5% guard, Vol vs Med20 check, auto-skips SKIP handles).
- **PWA Dashboard:** `docs/index.html` (Grade A / Grade B / Skip cards + playbook cues).
- **Precision Scheduling:** Triggered via `cron-job.org` (`workflow_dispatch`) at 15:15 IST and 16:30 IST Mon–Fri.
