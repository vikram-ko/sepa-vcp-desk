# SEPA / VCP Universal v9.1 (Zero-Interpretation Edition)

- **Pine Script v9.1:** `SEPA_VCP_Universal_v9_1.pine` (3-state binary OS; Mechanical SL only; ₹5 Cr 20d median liquidity on its own HUD row; Dual-Median Vol Dry-Up `D/20 <= 80% OR 5d/50d <= 70%`; `50D_SKEW` removed so Tier-2 uses only `EXT>15%` and `LEFT_SUPPLY`; NIFTY 50 + Midcap 150 + Smallcap 250 breadth).
- **Universe:** Nifty Total Market 750 (`universe.csv`, auto-refreshed from NSE every Monday + manual toggle) merged with optional `custom_watchlist.csv` for recent IPOs (pre-seeded with `CORONA`).
- **Scanner & 3:16 PM Gate:** `vcp_scanner.py` & `squat_monitor.py` (exact Pine v9.1 parity + fail-fast Kite CLI auth check).
- **PWA Dashboard:** `docs/index.html` (`EXECUTE BUY`, `ARMED`, `IN POSITION` + Midcap 150 & Smallcap 250 pills).
- **Local PC Launcher:** `local_pc_scripts/Run_Kite_OnDemand.bat`.
