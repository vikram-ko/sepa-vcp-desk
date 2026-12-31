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

# Binary 3:15 PM Execution Gate Thresholds (Exact Pine v9 Parity)
BO_VOL_MIN_PCT = 100.0
BO_CR_MIN_PCT = 50.0
BO_MAX_CHASE_PCT = 4.0
MAX_EFF_RISK_PCT = 7.5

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
    if len(df) < 20:
        return None, None
    vol50 = float(df["volume"].tail(50).mean()) if len(df) >= 50 else None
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


def classify_v9_315_gate(ltp, high, low, pivot, mech_sl, vol, vol_med20):
    rng_pct = ((ltp - low) / (high - low) * 100.0) if high > low else 50.0
    vol_pct_m20 = (vol / vol_med20 * 100.0) if (vol_med20 and vol_med20 > 0) else 0.0
    chase_pct = ((ltp - pivot) / pivot * 100.0) if pivot > 0 else 999.0
    eff_risk_pct = ((ltp - mech_sl) / ltp * 100.0) if (ltp > 0 and mech_sl > 0) else 999.0

    passed = (
        pivot > 0
        and vol > 0
        and (ltp > pivot)
        and (rng_pct >= BO_CR_MIN_PCT)
        and (vol_pct_m20 >= BO_VOL_MIN_PCT)
        and (chase_pct <= BO_MAX_CHASE_PCT)
        and (eff_risk_pct <= MAX_EFF_RISK_PCT)
    )
    if passed:
        return "EXECUTE BUY", rng_pct, vol_pct_m20, chase_pct, eff_risk_pct, "All 4 binary gates PASS — place order (3:15–3:25 PM) after X news veto."

    reasons = []
    if vol == 0:
        reasons.append("vol=0")
    if ltp <= pivot:
        reasons.append("ltp<=pivot")
    if rng_pct < BO_CR_MIN_PCT:
        reasons.append(f"cr={rng_pct:.0f}%<{BO_CR_MIN_PCT:.0f}%")
    if vol_pct_m20 < BO_VOL_MIN_PCT:
        reasons.append(f"vol={vol_pct_m20:.0f}%<{BO_VOL_MIN_PCT:.0f}%")
    if chase_pct > BO_MAX_CHASE_PCT:
        reasons.append(f"chase=+{chase_pct:.1f}%>{BO_MAX_CHASE_PCT:.0f}%")
    if eff_risk_pct > MAX_EFF_RISK_PCT:
        reasons.append(f"risk={eff_risk_pct:.1f}%>{MAX_EFF_RISK_PCT:.1f}%")
    return "NO ACTION", rng_pct, vol_pct_m20, chase_pct, eff_risk_pct, "Gate fail: " + ", ".join(reasons)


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
    parser = argparse.ArgumentParser(description="3:15 PM Binary Close Gate Monitor (Universal v9.1)")
    parser.add_argument("--source", choices=["yfinance", "kite"], default="yfinance", help="Data source (default: yfinance)")
    parser.add_argument("--symbols", type=str, default="", help="Optional comma-separated symbols e.g. SAILIFE,AETHER")
    parser.add_argument("--skip-telegram", action="store_true", help="Skip Telegram notification")
    args = parser.parse_args()

    state_map = {}
    if STATE_FILE.exists():
        with open(STATE_FILE, "r", encoding="utf-8") as fp:
            state_map = json.load(fp)

    targets = {}
    if args.symbols.strip():
        for s in [x.strip().upper() for x in args.symbols.split(",") if x.strip()]:
            targets[s] = state_map.get(s, {"pivot": 0.0, "mech_sl": 0.0, "status": "ARMED", "size_mult": 1.0, "size_label": "1.0x FULL"})
    else:
        for s, st in state_map.items():
            if st.get("status") in ("ARMED", "IN_HANDLE"):
                targets[s] = st

    now_str = now_ist_str()
    rows = []

    if args.source == "kite":
        try:
            verify_kite_session()
        except KiteAuthError as e:
            msg = f"⛔ 3:15 PM Binary Gate ABORTED ({now_str}): Kite CLI session expired. Run `kite auth login`. ({e})"
            print("\n" + msg)
            if not args.skip_telegram:
                send_telegram(msg)
            sys.exit(2)

    if not targets:
        print(f"\n[{now_str}] NO ACTION — 0 ARMED symbols in state.json.")
        payload = {
            "meta": {"generated_at": now_str, "source": args.source.upper(), "checked_count": 0, "version": "v9.1"},
            "results": [],
        }
        DOCS_SQUAT_JSON.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return

    print(f"\n=== 3:15 PM BINARY CLOSE GATE v9.1 ({now_str} | {args.source.upper()}) ===")
    print("=" * 118)
    print(f"{'SIZE':<10} {'SYMBOL':<11} {'LTP':>8} {'PIVOT':>8} {'MECH SL':>8} {'RNG%':>6} {'VOL/M20':>8} {'CHASE%':>7} {'RISK%':>6} {'VERDICT'}")
    print("-" * 118)

    alerts = []
    for sym, st in targets.items():
        try:
            pivot = float(st.get("pivot", 0.0))
            mech_sl = float(st.get("mech_sl", 0.0))
            size_mult = float(st.get("size_mult", 1.0))
            size_label = st.get("size_label", "1.0x FULL" if size_mult >= 0.99 else "0.5x HALF")

            if args.source == "yfinance":
                opn, ltp, high, low, vol, vol50, vol_med20, bar_date = fetch_yf_live_and_baselines(sym)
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
                _, vol_med20 = get_local_vol_baselines(sym)
                if not vol_med20 and st.get("vol_med20"):
                    vol_med20 = float(st["vol_med20"])
                time.sleep(0.35)

            verdict, rng_pct, vol_pct_m20, chase_pct, eff_risk_pct, action = classify_v9_315_gate(
                ltp, high, low, pivot, mech_sl, vol, vol_med20
            )
            print(
                f"{size_label:<10} {sym:<11} {ltp:>8.2f} {pivot:>8.2f} {mech_sl:>8.2f} "
                f"{rng_pct:>5.1f}% {vol_pct_m20:>7.1f}% {chase_pct:>+6.1f}% {eff_risk_pct:>5.1f}% {verdict}"
            )
            print(f"   -> {action}")

            rows.append({
                "symbol": sym,
                "size_mult": size_mult,
                "size_label": size_label,
                "flags": st.get("flags", []),
                "bar_date": bar_date,
                "open": round(opn, 2),
                "ltp": round(ltp, 2),
                "pivot": round(pivot, 2),
                "mech_sl": round(mech_sl, 2),
                "high": round(high, 2),
                "low": round(low, 2),
                "rng_pct": round(rng_pct, 1),
                "vol_pct_m20": round(vol_pct_m20, 1),
                "chase_pct": round(chase_pct, 2),
                "eff_risk_pct": round(eff_risk_pct, 2),
                "verdict": verdict,
                "action": action,
            })

            if verdict == "EXECUTE BUY":
                alerts.append(
                    f"🟢 EXECUTE BUY ({size_label}) · {sym}\n"
                    f"  LTP {ltp:.2f} (Piv {pivot:.2f}, {chase_pct:+.1f}%) | SL {mech_sl:.2f} (-{eff_risk_pct:.1f}%) | Vol/M20 {vol_pct_m20:.0f}% | CR {rng_pct:.0f}%"
                )
        except KiteAuthError as e:
            msg = f"⛔ 3:15 PM Binary Gate ABORTED ({now_str}): Kite session expired at {sym}. Run `kite auth login`."
            print("\n" + msg)
            if not args.skip_telegram:
                send_telegram(msg)
            sys.exit(2)
        except Exception as e:
            print(f"{sym:<11} [ERROR] {e}")

    print("=" * 118 + "\n")

    payload = {
        "meta": {"generated_at": now_str, "source": args.source.upper(), "checked_count": len(rows), "version": "v9.1"},
        "results": rows,
    }
    DOCS_SQUAT_JSON.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    if not args.skip_telegram and alerts and TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
        msg = f"3:15 PM Binary Gate v9.1 ({now_str}):\n\n" + "\n".join(alerts)
        msg += "\n\nRun 10s X Veto check before placing order."
        if DASHBOARD_URL:
            msg += f"\nOpen Desk: {DASHBOARD_URL}"
        send_telegram(msg)


if __name__ == "__main__":
    main()
