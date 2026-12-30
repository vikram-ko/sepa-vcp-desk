import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

try:
    import yfinance as yf
except ImportError:
    yf = None

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

IST = timezone(timedelta(hours=5, minutes=30))
GAP_CHASE_PCT = 2.5

BASE_DIR = Path(__file__).parent
DOCS_DIR = BASE_DIR / "docs"
DOCS_DIR.mkdir(exist_ok=True)
CACHE_DIR = BASE_DIR / "data_cache"
STATE_FILE = BASE_DIR / "state.json"
DOCS_SQUAT_JSON = DOCS_DIR / "squat_output.json"

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
DASHBOARD_URL = os.environ.get("DASHBOARD_URL", "").strip()


def now_ist_str():
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M IST")


KITE_AUTH_SIGNATURES = (
    "session expired",
    "kite auth login",
    "tokenexception",
    "invalid api_key",
    "access_token",
    "not logged in",
    "unauthorized",
    "auth required",
)


class KiteAuthError(RuntimeError):
    """Raised immediately when Kite CLI session is expired or unauthenticated."""


def _is_kite_auth_error(text):
    low = str(text or "").lower()
    return any(sig in low for sig in KITE_AUTH_SIGNATURES)


def run_kite(args):
    try:
        proc = subprocess.run(["kite", "--json"] + args, capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise KiteAuthError("`kite` CLI executable not found in PATH.") from exc
    raw_out = (proc.stdout or "").strip()
    raw_err = (proc.stderr or "").strip()
    combined = f"{raw_err}\n{raw_out}".strip()
    if proc.returncode != 0:
        if _is_kite_auth_error(combined):
            raise KiteAuthError(combined)
        raise RuntimeError(combined)
    parsed = json.loads(raw_out) if raw_out else {}
    if isinstance(parsed, dict) and parsed.get("ok") is False:
        if _is_kite_auth_error(json.dumps(parsed)):
            raise KiteAuthError(str(parsed))
        raise RuntimeError(str(parsed))
    return parsed


def verify_kite_session():
    run_kite(["market", "quote", "NSE:RELIANCE"])


def get_local_vol_baselines(symbol):
    csv_path = CACHE_DIR / f"{symbol}.csv"
    if not csv_path.exists():
        return None, None
    df = pd.read_csv(csv_path)
    if len(df) < 50:
        return None, None
    vol50 = float(df["volume"].tail(50).mean())
    vol_med20 = float(df["volume"].tail(20).median())
    return vol50, vol_med20


def fetch_yf_live_and_baselines(symbol):
    if yf is None:
        raise RuntimeError("yfinance is not installed.")
    raw = yf.download(f"{symbol}.NS", period="4mo", interval="1d", auto_adjust=False, progress=False, threads=False)
    if raw is None or len(raw) < 25:
        raise RuntimeError("Insufficient yfinance history")
    if isinstance(raw.columns, pd.MultiIndex):
        raw.columns = [c[0] for c in raw.columns]
    raw = raw.dropna(subset=["Close"]).copy()
    latest = raw.iloc[-1]
    hist = raw.iloc[:-1] if len(raw) > 50 else raw

    opn = float(latest["Open"]) if pd.notna(latest["Open"]) else float(latest["Close"])
    ltp = float(latest["Close"])
    high = float(latest["High"])
    low = float(latest["Low"])
    vol = float(latest["Volume"]) if pd.notna(latest["Volume"]) else 0.0
    bar_date = pd.to_datetime(raw.index[-1]).strftime("%Y-%m-%d")

    vol50 = float(hist["Volume"].tail(50).mean()) if len(hist) >= 20 else None
    vol_med20 = float(hist["Volume"].tail(20).median()) if len(hist) >= 20 else None
    return opn, ltp, high, low, vol, vol50, vol_med20, bar_date


def classify_breakout(opn, ltp, high, low, pivot, vol, vol_med20):
    rng_pct = ((ltp - low) / (high - low) * 100.0) if high > low else 50.0
    vol_pct_m20 = (vol / vol_med20 * 100.0) if (vol_med20 and vol_med20 > 0) else 0.0
    gap_pct = ((opn - pivot) / pivot * 100.0) if pivot > 0 else 0.0

    if pivot <= 0:
        return "WATCHLIST", rng_pct, vol_pct_m20, gap_pct, "Manual check — no stored pivot in state.json."
    if high < pivot:
        return "NOT TRIGGERED", rng_pct, vol_pct_m20, gap_pct, "Still inside handle — watch Pivot for manual entry."
    if vol == 0:
        return "MARKET CLOSED", rng_pct, 0.0, gap_pct, "Live volume is 0 (weekend or after-hours quote)."
    if gap_pct > GAP_CHASE_PCT and ltp >= pivot:
        return "GAP CHASE", rng_pct, vol_pct_m20, gap_pct, f"Opened +{gap_pct:.1f}% above Pivot — DO NOT CHASE; wait pullback <=1.5%."
    if ltp >= pivot and vol_pct_m20 >= 140.0 and rng_pct >= 60.0:
        return "STRONG BREAKOUT", rng_pct, vol_pct_m20, gap_pct, "Valid expansion — hold conviction and respect Mechanical SL."
    if ltp >= pivot and vol_pct_m20 >= 100.0 and rng_pct >= 50.0:
        return "MODERATE", rng_pct, vol_pct_m20, gap_pct, "Valid breakout — maintain strict Mechanical SL."
    if vol_pct_m20 >= 120.0:
        return "HIGH-VOL SQUAT", rng_pct, vol_pct_m20, gap_pct, "Heavy overhead supply — NO NEW ENTRY; keep strict Mechanical SL if holding."
    return "WEAK (Low Vol Squat)", rng_pct, vol_pct_m20, gap_pct, "SHORT-LEASH RULE: Do not buy squat. Never widen to ATR."


def send_telegram(msg):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
            json={"chat_id": TELEGRAM_CHAT_ID, "text": msg, "disable_web_page_preview": True},
            timeout=10,
        )
    except Exception as e:
        print(f"[WARN] Telegram failed: {e}")


def main():
    parser = argparse.ArgumentParser(description="3:15 PM Live Squat & Low-Volume Breakout Monitor (v8.1)")
    parser.add_argument("--source", choices=["yfinance", "kite"], default="yfinance", help="Data source (default: yfinance)")
    parser.add_argument("--symbols", type=str, default="", help="Optional comma-separated symbols e.g. SAILIFE,PGIL")
    parser.add_argument("--skip-telegram", action="store_true", help="Skip Telegram notification")
    args = parser.parse_args()

    state_map = {}
    if STATE_FILE.exists():
        with open(STATE_FILE, "r", encoding="utf-8") as fp:
            state_map = json.load(fp)

    targets = {}
    if args.symbols.strip():
        for s in [x.strip().upper() for x in args.symbols.split(",") if x.strip()]:
            targets[s] = state_map.get(s, {"pivot": 0.0, "mech_sl": 0.0, "status": "MANUAL", "grade": "A"})
    else:
        for s, st in state_map.items():
            # Skip auto-skipped IN_HANDLE symbols so staff isn't alerted on Earnings/Stacked-Flag handles
            if st.get("status") == "IN_HANDLE" and st.get("grade") == "SKIP":
                continue
            if st.get("status") in ("IN_HANDLE", "BREAKOUT_ACTIVE"):
                targets[s] = st

    now_str = now_ist_str()
    rows = []

    if args.source == "kite":
        try:
            verify_kite_session()
        except KiteAuthError as e:
            msg = f"⛔ 3:15 PM Squat Monitor ABORTED ({now_str}): Kite CLI session expired. Run `kite auth login`. ({e})"
            print("\n" + msg)
            if not args.skip_telegram:
                send_telegram(msg)
            sys.exit(2)

    if not targets:
        print(f"\n[{now_str}] No active Grade A/B IN_HANDLE / BREAKOUT_ACTIVE symbols in state.json.")
        payload = {
            "meta": {"generated_at": now_str, "source": args.source.upper(), "checked_count": 0},
            "results": [],
        }
        DOCS_SQUAT_JSON.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return

    print(f"\n=== 3:15 PM LIVE SQUAT & VOLUME MONITOR v8.1 ({now_str} | {args.source.upper()}) ===")
    print("=" * 124)
    print(f"{'GRD':<4} {'SYMBOL':<11} {'LTP':>8} {'PIVOT':>8} {'HIGH':>8} {'GAP%':>6} {'RNG%':>6} {'VOL/M20':>8} {'VERDICT'}")
    print("-" * 124)

    alerts = []
    for sym, st in targets.items():
        try:
            pivot = float(st.get("pivot", 0.0))
            mech_sl = float(st.get("mech_sl", 0.0))
            grade = st.get("grade", "A")
            if args.source == "yfinance":
                opn, ltp, high, low, vol, vol50, vol_med20, bar_date = fetch_yf_live_and_baselines(sym)
                if not vol50 and st.get("vol50"):
                    vol50 = float(st["vol50"])
                if not vol_med20 and st.get("vol_med20"):
                    vol_med20 = float(st["vol_med20"])
            else:
                raw = run_kite(["market", "quote", f"NSE:{sym}"])
                q = raw.get(f"NSE:{sym}", {})
                ltp = float(q.get("last_price", 0.0))
                ohlc = q.get("ohlc", {})
                opn = float(ohlc.get("open", ltp))
                high = float(ohlc.get("high", ltp))
                low = float(ohlc.get("low", ltp))
                vol = float(q.get("volume", 0.0))
                bar_date = datetime.now(IST).strftime("%Y-%m-%d")
                vol50, vol_med20 = get_local_vol_baselines(sym)
                if not vol50 and st.get("vol50"):
                    vol50 = float(st["vol50"])
                if not vol_med20 and st.get("vol_med20"):
                    vol_med20 = float(st["vol_med20"])
                time.sleep(0.35)

            distorted = bool(vol50 and vol_med20 and (vol50 / vol_med20 >= 2.0))
            verdict, rng_pct, vol_pct_m20, gap_pct, action = classify_breakout(opn, ltp, high, low, pivot, vol, vol_med20)
            if grade == "B" and verdict in ("STRONG BREAKOUT", "MODERATE"):
                action = f"[GRADE B — OWNER CALL] {action}"

            print(
                f"{grade:<4} {sym:<11} {ltp:>8.2f} {pivot:>8.2f} {high:>8.2f} "
                f"{gap_pct:>+5.1f}% {rng_pct:>5.1f}% {vol_pct_m20:>7.1f}% {verdict}"
            )
            print(f"   -> Action: {action}")

            rows.append({
                "symbol": sym,
                "grade": grade,
                "caution_flags": st.get("caution_flags", []),
                "status": st.get("status", "IN_HANDLE"),
                "bar_date": bar_date,
                "open": round(opn, 2),
                "ltp": round(ltp, 2),
                "pivot": round(pivot, 2),
                "mech_sl": round(mech_sl, 2),
                "high": round(high, 2),
                "low": round(low, 2),
                "gap_pct": round(gap_pct, 2),
                "rng_pct": round(rng_pct, 1),
                "vol_pct_m20": round(vol_pct_m20, 1),
                "vol_distorted": distorted,
                "verdict": verdict,
                "action": action,
            })

            if verdict in ("STRONG BREAKOUT", "MODERATE", "GAP CHASE", "HIGH-VOL SQUAT", "WEAK (Low Vol Squat)"):
                g_tag = "🟢A" if grade == "A" else ("🟡B" if grade == "B" else "🔴SKIP")
                alerts.append(
                    f"• [{g_tag}] {sym}: {verdict} | LTP {ltp:.2f} vs Piv {pivot:.2f} | Gap {gap_pct:+.1f}% | Vol/M20 {vol_pct_m20:.0f}% | Rng {rng_pct:.0f}%"
                )
        except KiteAuthError as e:
            msg = f"⛔ 3:15 PM Squat Monitor ABORTED ({now_str}): Kite session expired at {sym}. Run `kite auth login`."
            print("\n" + msg)
            if not args.skip_telegram:
                send_telegram(msg)
            sys.exit(2)
        except Exception as e:
            print(f"{sym:<11} [ERROR] {e}")

    print("=" * 124 + "\n")

    payload = {
        "meta": {"generated_at": now_str, "source": args.source.upper(), "checked_count": len(rows)},
        "results": rows,
    }
    DOCS_SQUAT_JSON.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    if not args.skip_telegram and alerts and TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
        msg = f"3:15 PM Squat Check v8.1 ({now_str}):\n" + "\n".join(alerts)
        if DASHBOARD_URL:
            msg += f"\n\nOpen Desk: {DASHBOARD_URL}"
        send_telegram(msg)


if __name__ == "__main__":
    main()
