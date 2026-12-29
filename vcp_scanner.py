import argparse
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import webbrowser
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import xml.etree.ElementTree as ET

try:
    import feedparser
except ImportError:
    feedparser = None
import numpy as np
import pandas as pd
import requests

try:
    import yfinance as yf
except ImportError:
    yf = None

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# ==================== USER CONFIGURATION (UNIVERSAL v7 PARITY) ====================
STOP_ENGINE = "Mechanical"     # "Mechanical" or "ATR"

# Core Pine Inputs (Exact v7 Parity)
ATR_THRESH_PCT = 60.0          # ta.sma(tr, 5) / ta.sma(tr, 20) <= 60%
VOL_THRESH_PCT = 60.0          # volume / ta.sma(volume, 50) <= 60%
REQ_SMA200_UP = True
ALLOW_IPO = True
MARKET_FILTER = False          # Matches Pine input.bool(false)
MAX_OFF_52W_PCT = 25.0
DIST_VOL_MULT_PCT = 200.0
MAX_DIST_DAYS = 0
MIN_PRICE_RS = 50.0
MIN_TURNOVER_RS = 5.0 * 1e7    # Rs 5 Cr daily turnover
MAX_RISK_PCT = 7.5
ATR_BUFFER_MULT = 0.5
VOL_SURGE_MIN_PCT = 140.0
MIN_CR_PCT = 50.0
TIME_STOP_SMART = 15
TIME_STOP_HARD = 30
EXIT_50SMA_RUNNER = True

FILING_LOOKBACK_DAYS = 14
KITE_SLEEP_SEC = 0.36
YF_CHUNK_SIZE = 75

# Telegram Phone Alerts & Dashboard Link (loaded from GitHub Secrets / Env Vars)
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
DASHBOARD_URL = os.environ.get("DASHBOARD_URL", "").strip()

IST = timezone(timedelta(hours=5, minutes=30))

BASE_DIR = Path(__file__).parent
DOCS_DIR = BASE_DIR / "docs"
DOCS_DIR.mkdir(exist_ok=True)
CACHE_DIR = BASE_DIR / "data_cache"
CACHE_DIR.mkdir(exist_ok=True)
UNIVERSE_CSV = BASE_DIR / "universe.csv"
TOKENS_FILE = BASE_DIR / "tokens_cache.json"
STATE_FILE = BASE_DIR / "state.json"
OUT_JSON = BASE_DIR / "vcp_scan_output.json"
DOCS_JSON = DOCS_DIR / "vcp_scan_output.json"

UNIVERSE_URLS = [
    "https://www.niftyindices.com/IndexConstituent/ind_niftytotalmarket_list.csv",
    "https://nsearchives.nseindia.com/content/indices/ind_niftytotalmarket_list.csv",
]

RISK_KEYWORDS = [
    "gst", "sebi", "show cause", "penalty", "raid", "fire",
    "resignation", "qip", "floor price", "board meeting", "default",
    "litigation", "insolvency", "nclt", "income tax", "pledge", "probe",
]

# ==================== CURATED 3-BUTTON X.COM HANDLE POOLS ====================
X_WIRES_HANDLES = [
    "marketalertsz", "REDBOXINDIA", "VPickr", "CNBCTV18Live",
    "NDTVProfitIndia", "ETMarkets", "ETNOWlive", "vluxeinvests", "PTI_News",
]

X_DESKS_HANDLES = [
    "moneycontrolcom", "bsindia", "livemint", "businessline",
    "yatinmota", "nimeshscnbc", "blitzkreigm", "hormaz_fatakia",
    "Sharad9Dubey", "arijitbarman76",
]

X_REDFLAGS_CORE = [
    "suchetadalal", "nrmangal", "leading_nowhere", "LiveLawIndia",
    "barandbench", "SEBI_India", "CCI_India", "Tijori1",
]

X_SECTOR_HANDLES = {
    "Healthcare": ["VikasReports", "ekta_batra"],
    "Chemicals": ["JoshiEien"],
    "Information Technology": ["chandrarsrikant", "samidhas"],
    "Telecommunication": ["chandrarsrikant", "samidhas"],
    "Financial Services": ["RBI", "dugalira", "FinMinIndia", "SangitaMehtaET"],
    "Power": ["ETEnergyWorld", "MinOfPower", "PIB_India"],
    "Oil Gas & Consumable Fuels": ["ETEnergyWorld", "MinOfPower", "PIB_India"],
    "Utilities": ["ETEnergyWorld", "MinOfPower", "PIB_India"],
    "Capital Goods": ["DefenceMinIndia", "SpokespersonMoD", "RailMinIndia", "PIB_India"],
    "Construction": ["DefenceMinIndia", "SpokespersonMoD", "RailMinIndia", "PIB_India"],
    "Services": ["DefenceMinIndia", "SpokespersonMoD", "RailMinIndia", "PIB_India"],
    "Fast Moving Consumer Goods": ["EtRetail", "SnehiShah11"],
    "Consumer Durables": ["EtRetail", "SnehiShah11"],
    "Consumer Services": ["EtRetail", "SnehiShah11"],
}
X_DEFAULT_SECTOR_HANDLES = ["PIB_India", "FinMinIndia"]


# ==================== GENERIC HELPERS ====================
def now_ist_str():
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M IST")


def load_json_file(path, default):
    if path.exists():
        try:
            with open(path, "r", encoding="utf-8") as fp:
                return json.load(fp)
        except Exception:
            pass
    return default


def _json_default(obj):
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.floating):
        val = float(obj)
        return None if (np.isnan(val) or np.isinf(val)) else val
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, (date, datetime)):
        return obj.isoformat()
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def save_json_file(path, data):
    with open(path, "w", encoding="utf-8") as fp:
        json.dump(data, fp, indent=2, default=_json_default)


def clean_company_name(name, symbol):
    if not isinstance(name, str) or not name.strip():
        return symbol
    s = re.sub(r"\([^)]*\)", "", name.strip()).strip()
    cleaned = re.sub(
        r",?\s*\b(Limited|Ltd\.?|Private|Pvt\.?|PLC|Inc\.?)\b\.?", "", s, flags=re.I
    ).strip()
    cleaned = re.sub(r"[\s,&.-]+$", "", cleaned).strip()
    words = cleaned.split()
    generic_tail = {
        "india", "industries", "holdings", "holding",
        "enterprises", "enterprise", "corporation", "company",
    }
    while len(words) > 2 and words[-1].lower().strip(".") in generic_tail:
        words.pop()
    cleaned = " ".join(words).strip()
    if len(cleaned) > 26:
        cleaned = " ".join(cleaned.split()[:3])
    return cleaned if cleaned else symbol


def build_x_links(symbol, company_name, industry):
    short_name = clean_company_name(company_name, symbol)
    if short_name.upper() == symbol.upper():
        term = f'"{symbol}"'
    else:
        term = f'("{symbol}" OR "{short_name}")'

    def make_url(handles):
        from_clause = " OR ".join(f"from:{h}" for h in handles)
        q = f"{term} ({from_clause}) -filter:replies"
        return f"https://x.com/search?q={urllib.parse.quote(q)}&f=live"

    sec_handles = X_SECTOR_HANDLES.get(industry, X_DEFAULT_SECTOR_HANDLES)
    return {
        "short_name": short_name,
        "wires": make_url(X_WIRES_HANDLES),
        "desks": make_url(X_DESKS_HANDLES),
        "redflags": make_url(X_REDFLAGS_CORE + sec_handles),
        "sector_handles": sec_handles,
        "nse_url": f"https://www.nseindia.com/get-quotes/equity?symbol={urllib.parse.quote(symbol)}",
        "tv_url": f"https://www.tradingview.com/chart/?symbol=NSE%3A{urllib.parse.quote(symbol)}",
    }


def clean_universe_df(df):
    df = df.copy()
    df.columns = [c.strip() for c in df.columns]
    if "Series" in df.columns:
        df = df[df["Series"].astype(str).str.strip().str.upper() == "EQ"]
    df["Symbol"] = df["Symbol"].astype(str).str.strip().str.upper()
    df = df[~df["Symbol"].str.startswith("DUMMY")]
    if "Industry" not in df.columns:
        df["Industry"] = "NSE Equity"
    if "Company Name" not in df.columns:
        df["Company Name"] = df["Symbol"]
    if "ISIN Code" not in df.columns:
        df["ISIN Code"] = ""
    df["Industry"] = df["Industry"].fillna("NSE Equity").astype(str).str.strip()
    df["Company Name"] = df["Company Name"].fillna(df["Symbol"]).astype(str).str.strip()
    df["ISIN Code"] = df["ISIN Code"].fillna("").astype(str).str.strip()
    return (
        df[["Symbol", "Company Name", "Industry", "ISIN Code"]]
        .drop_duplicates(subset=["Symbol"])
        .reset_index(drop=True)
    )


def load_universe(force_refresh=False):
    if UNIVERSE_CSV.exists() and not force_refresh:
        return clean_universe_df(pd.read_csv(UNIVERSE_CSV))

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/csv,text/plain,*/*",
    }
    for url in UNIVERSE_URLS:
        try:
            r = requests.get(url, headers=headers, timeout=15)
            if r.status_code == 200 and "Symbol" in r.text:
                df = pd.read_csv(io.StringIO(r.text))
                df.to_csv(UNIVERSE_CSV, index=False)
                return clean_universe_df(df)
        except Exception as e:
            print(f"[WARN] Universe download failed from {url}: {e}")

    if UNIVERSE_CSV.exists():
        return clean_universe_df(pd.read_csv(UNIVERSE_CSV))
    raise RuntimeError(f"Could not load universe CSV at {UNIVERSE_CSV}")


# ==================== DATA SOURCE 1: YFINANCE (CLOUD ZERO-LOGIN) ====================
def normalize_yf_df(raw_df):
    if raw_df is None or len(raw_df) == 0:
        return pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume"])
    df = raw_df.copy()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0] if isinstance(c, tuple) else c for c in df.columns]
    df = df.reset_index()
    col_map = {}
    for c in df.columns:
        lc = str(c).lower().strip()
        if lc in ("date", "datetime", "index"):
            col_map[c] = "date"
        elif lc in ("open", "high", "low", "close", "volume"):
            col_map[c] = lc
    df = df.rename(columns=col_map)
    req = ["date", "open", "high", "low", "close", "volume"]
    if not all(k in df.columns for k in req):
        return pd.DataFrame(columns=req)
    df = df[req].copy()
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    if getattr(df["date"].dt, "tz", None) is not None:
        df["date"] = df["date"].dt.tz_localize(None)
    df["date"] = df["date"].dt.normalize()
    for c in ["open", "high", "low", "close", "volume"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["date", "open", "high", "low", "close"])
    df = df[df["close"] > 0]
    df["volume"] = df["volume"].fillna(0.0)
    return df.drop_duplicates(subset=["date"], keep="last").sort_values("date").reset_index(drop=True)


def fetch_yf_single(ticker, period="2y"):
    if yf is None:
        raise RuntimeError("yfinance is not installed. Run: pip install yfinance")
    raw = yf.download(
        ticker,
        period=period,
        interval="1d",
        auto_adjust=False,
        progress=False,
        threads=False,
    )
    return normalize_yf_df(raw)


def fetch_yf_batch(symbols, period="2y"):
    if yf is None:
        raise RuntimeError("yfinance is not installed. Run: pip install yfinance")
    data_map = {}
    total = len(symbols)
    t0 = time.time()
    for start in range(0, total, YF_CHUNK_SIZE):
        chunk = symbols[start : start + YF_CHUNK_SIZE]
        tickers = [f"{s}.NS" for s in chunk]
        try:
            raw = yf.download(
                tickers,
                period=period,
                interval="1d",
                group_by="ticker",
                auto_adjust=False,
                progress=False,
                threads=True,
            )
            if len(chunk) == 1:
                data_map[chunk[0]] = normalize_yf_df(raw)
            elif isinstance(raw.columns, pd.MultiIndex):
                lvl0 = set(raw.columns.get_level_values(0))
                lvl1 = set(raw.columns.get_level_values(1))
                for sym, tk in zip(chunk, tickers):
                    try:
                        if tk in lvl0:
                            sub = raw[tk]
                        elif tk in lvl1:
                            sub = raw.xs(tk, axis=1, level=1)
                        else:
                            continue
                        norm = normalize_yf_df(sub)
                        if len(norm) > 0:
                            data_map[sym] = norm
                    except Exception:
                        pass
        except Exception as e:
            print(f"[WARN] yfinance chunk {start}-{start + len(chunk)} error: {e}")
        done = min(start + len(chunk), total)
        print(f"  yfinance batch: [{done}/{total}] ({time.time() - t0:.0f}s elapsed) | loaded: {len(data_map)}")
    return data_map


# ==================== DATA SOURCE 2: KITE CLI (OPTIONAL LOCAL PC) ====================
def run_kite(args, retries=2):
    cmd = ["kite", "--json"] + args
    for attempt in range(retries + 1):
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode == 0:
            return json.loads(proc.stdout)
        err = (proc.stderr or proc.stdout).strip()
        if ("429" in err or "Too Many" in err or "rate" in err.lower()) and attempt < retries:
            time.sleep(2.0 * (attempt + 1))
            continue
        raise RuntimeError(f"Kite CLI failed ({' '.join(args)}): {err}")


def get_token(exchange_symbol, tokens_cache):
    if exchange_symbol in tokens_cache:
        return int(tokens_cache[exchange_symbol])
    data = run_kite(["market", "resolve", exchange_symbol])
    matches = data.get("matches", []) if isinstance(data, dict) else []
    if not matches:
        raise ValueError(f"Token not found for {exchange_symbol}")
    tok = int(matches[0]["instrument_token"])
    tokens_cache[exchange_symbol] = tok
    return tok


def parse_kite_candles(raw):
    if isinstance(raw, dict):
        if "candles" in raw:
            rows = raw["candles"]
        elif isinstance(raw.get("data"), dict) and "candles" in raw["data"]:
            rows = raw["data"]["candles"]
        else:
            rows = raw.get("data", [])
    else:
        rows = raw

    if not rows:
        return pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume"])

    if isinstance(rows[0], dict):
        df = pd.DataFrame(rows)
        rename_map = {}
        for col in df.columns:
            low_col = col.lower()
            if low_col in ("date", "timestamp", "time"):
                rename_map[col] = "date"
            elif low_col in ("open", "high", "low", "close", "volume"):
                rename_map[col] = low_col
        df = df.rename(columns=rename_map)
    else:
        df = pd.DataFrame([r[:6] for r in rows], columns=["date", "open", "high", "low", "close", "volume"])

    df = df[["date", "open", "high", "low", "close", "volume"]].copy()
    df["date"] = pd.to_datetime(df["date"].astype(str).str.slice(0, 10), errors="coerce")
    for c in ["open", "high", "low", "close", "volume"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df.dropna(subset=["date", "close"]).sort_values("date").reset_index(drop=True)


def fetch_or_update_kite_candles(symbol, tokens_cache, exchange_symbol=None, full_days=420, skip_fetch=False):
    ex_sym = exchange_symbol or f"NSE:{symbol}"
    cache_path = CACHE_DIR / f"{symbol.replace(' ', '_')}.csv"

    cached_df = None
    if cache_path.exists():
        try:
            cached_df = pd.read_csv(cache_path)
            cached_df["date"] = pd.to_datetime(cached_df["date"].astype(str).str.slice(0, 10), errors="coerce")
            cached_df = cached_df.dropna(subset=["date", "close"]).sort_values("date").reset_index(drop=True)
        except Exception:
            cached_df = None

    if skip_fetch:
        return cached_df if cached_df is not None else pd.DataFrame()

    end_dt = datetime.now(IST)
    if cached_df is not None and len(cached_df) >= 60:
        start_dt = end_dt - timedelta(days=10)
    else:
        start_dt = end_dt - timedelta(days=full_days)

    token = get_token(ex_sym, tokens_cache)
    raw = run_kite([
        "historical", "candles",
        "--instrument-token", str(token),
        "--interval", "day",
        "--from", start_dt.strftime("%Y-%m-%d 09:15:00"),
        "--to", end_dt.strftime("%Y-%m-%d 15:30:00"),
    ])
    time.sleep(KITE_SLEEP_SEC)

    new_df = parse_kite_candles(raw)
    if cached_df is not None and len(cached_df) > 0:
        combined = pd.concat([cached_df, new_df], ignore_index=True)
        combined = combined.drop_duplicates(subset=["date"], keep="last").sort_values("date").reset_index(drop=True)
    else:
        combined = new_df

    if len(combined) > 0:
        combined.to_csv(cache_path, index=False)
    return combined


# ==================== INDICATORS (EXACT PINE PARITY) ====================
def rma(series, length):
    return series.ewm(alpha=1.0 / length, adjust=False, min_periods=length).mean()


def compute_tr(df):
    prev_close = df["close"].shift(1)
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev_close).abs(),
        (df["low"] - prev_close).abs(),
    ], axis=1).max(axis=1)
    return tr


def compute_rsi(close, length=14):
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = rma(gain, length)
    avg_loss = rma(loss, length)
    rs = avg_gain / avg_loss.replace(0, np.nan)
    return 100.0 - (100.0 / (1.0 + rs))


# ==================== CLOUD-RESILIENT FILINGS + STOCK & SECTOR NEWS ====================
def _has_risk_flag(text):
    low = str(text).lower()
    return any(k in low for k in RISK_KEYWORDS)


def fetch_nse_filings_direct(symbol, days_back=FILING_LOOKBACK_DAYS):
    today = datetime.now(IST).date()
    start = today - timedelta(days=days_back)
    url = "https://www.nseindia.com/api/corporate-announcements"
    params = {
        "index": "equities",
        "symbol": symbol,
        "from_date": start.strftime("%d-%m-%Y"),
        "to_date": today.strftime("%d-%m-%Y"),
    }
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
        "Accept": "application/json",
        "Referer": "https://www.nseindia.com/",
    }
    try:
        sess = requests.Session()
        sess.headers.update(headers)
        r = sess.get(url, params=params, timeout=8)
        if r.status_code != 200:
            sess.get("https://www.nseindia.com", timeout=6)
            r = sess.get(url, params=params, timeout=8)
        if r.status_code != 200:
            return None
        items = r.json()
        if not isinstance(items, list):
            return None
        results = []
        for item in items[:5]:
            desc = str(item.get("desc") or item.get("attchmntText") or "").strip()
            dt = str(item.get("an_dt") or item.get("sort_date") or "").strip()[:11]
            if desc:
                results.append({"source": "NSE", "date": dt, "text": desc[:150], "risk_flag": _has_risk_flag(desc)})
        return results
    except Exception:
        return None


def fetch_bse_filings_fallback(symbol, isin="", days_back=FILING_LOOKBACK_DAYS):
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Origin": "https://www.bseindia.com",
        "Referer": "https://www.bseindia.com/",
    }
    try:
        query = isin if isin else symbol
        sr = requests.get(
            "https://api.bseindia.com/BseIndiaAPI/api/PeerSmartSearch/w",
            params={"Type": "SS", "text": query},
            headers=headers,
            timeout=8,
        )
        m = re.search(r"\b(\d{6})\b", sr.text or "")
        if not m:
            return None
        scrip_cd = m.group(1)
        today = datetime.now(IST).date()
        start = today - timedelta(days=days_back)
        r = requests.get(
            "https://api.bseindia.com/BseIndiaAPI/api/AnnSubCategoryGetData/w",
            params={
                "pageno": "1",
                "strCat": "-1",
                "strPrevDate": start.strftime("%Y%m%d"),
                "strScrip": scrip_cd,
                "strSearch": "P",
                "strToDate": today.strftime("%Y%m%d"),
                "strType": "C",
                "subcategory": "-1",
            },
            headers=headers,
            timeout=8,
        )
        if r.status_code != 200:
            return None
        payload = r.json()
        rows = payload.get("Table", []) if isinstance(payload, dict) else []
        results = []
        for item in rows[:5]:
            headline = str(item.get("NEWSSUB") or item.get("HEADLINE") or "").strip()
            dt = str(item.get("NEWS_DT") or "")[:10]
            if headline:
                results.append({"source": "BSE", "date": dt, "text": headline[:150], "risk_flag": _has_risk_flag(headline)})
        return results
    except Exception:
        return None



def _parse_rss_entries(rss_url, limit=3):
    entries = []
    if feedparser is not None:
        try:
            feed = feedparser.parse(rss_url)
            for e in feed.entries[:limit]:
                entries.append({
                    "title": str(getattr(e, "title", "")).strip(),
                    "published": str(getattr(e, "published", "")).strip(),
                    "link": str(getattr(e, "link", "")).strip(),
                })
            return entries
        except Exception:
            pass
    try:
        r = requests.get(rss_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
        if r.status_code == 200:
            root = ET.fromstring(r.text)
            for item in root.findall(".//item")[:limit]:
                entries.append({
                    "title": (item.findtext("title") or "").strip(),
                    "published": (item.findtext("pubDate") or "").strip(),
                    "link": (item.findtext("link") or "").strip(),
                })
    except Exception:
        pass
    return entries


def fetch_filings_rss_fallback(symbol, short_name):
    q = f'("{symbol}" OR "{short_name}") ("exchange filing" OR "order win" OR "board meeting" OR "SEBI" OR "NSE" OR "BSE") when:14d'
    rss_url = f"https://news.google.com/rss/search?q={urllib.parse.quote_plus(q)}&hl=en-IN&gl=IN&ceid=IN:en"
    results = []
    for entry in _parse_rss_entries(rss_url, limit=3):
        title = entry["title"]
        pub = entry["published"][:16]
        if title:
            results.append({"source": "FILING-RSS", "date": pub, "text": title[:150], "risk_flag": _has_risk_flag(title)})
    return results


def fetch_corporate_filings(symbol, short_name, isin=""):
    nse = fetch_nse_filings_direct(symbol)
    if nse is not None:
        return nse
    bse = fetch_bse_filings_fallback(symbol, isin=isin)
    if bse is not None:
        return bse
    return fetch_filings_rss_fallback(symbol, short_name)


def fetch_news(symbol, short_name, industry):
    headlines = []
    queries = [
        f'("{symbol}" OR "{short_name}") India stock news when:14d',
        f'India "{industry}" sector exports policy tariff OR earnings when:14d',
    ]
    for idx, q in enumerate(queries):
        rss_url = f"https://news.google.com/rss/search?q={urllib.parse.quote_plus(q)}&hl=en-IN&gl=IN&ceid=IN:en"
        tag = "STOCK" if idx == 0 else "SECTOR"
        for entry in _parse_rss_entries(rss_url, limit=2):
            if entry["title"]:
                headlines.append({
                    "type": tag,
                    "title": entry["title"],
                    "link": entry["link"],
                })
    return headlines[:4]


def send_telegram(message):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        requests.post(
            url,
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": message,
                "disable_web_page_preview": True,
            },
            timeout=10,
        )
    except Exception as e:
        print(f"[WARN] Telegram alert failed: {e}")


# ==================== PINE UNIVERSAL v7 BAR-BY-BAR REPLAY ====================
def replay_universal_v7(symbol, company_name, industry, isin, df, nifty_ret_map, midcap_ok_map):
    min_bars = 60 if ALLOW_IPO else 220
    if df is None or len(df) < min_bars:
        return None, None

    df = df.copy().reset_index(drop=True)
    n = len(df)
    dates_str = df["date"].dt.strftime("%Y-%m-%d").tolist()

    close = df["close"].to_numpy(dtype=float)
    open_p = df["open"].to_numpy(dtype=float)
    high = df["high"].to_numpy(dtype=float)
    low = df["low"].to_numpy(dtype=float)
    vol = df["volume"].to_numpy(dtype=float)

    # Moving averages
    sma50_s = df["close"].rolling(50).mean()
    sma200_s = df["close"].rolling(200).mean()
    ema20_s = df["close"].ewm(span=20, adjust=False).mean()
    sma50 = sma50_s.to_numpy(dtype=float)
    sma200 = sma200_s.to_numpy(dtype=float)
    sma50_10ago = sma50_s.shift(10).to_numpy(dtype=float)
    sma200_20ago = sma200_s.shift(20).fillna(0.0).to_numpy(dtype=float)
    ema20 = ema20_s.to_numpy(dtype=float)

    # Exact Pine ATR Contraction: ta.sma(ta.tr, 5) / ta.sma(ta.tr, 20)
    tr_s = compute_tr(df)
    atr5 = tr_s.rolling(5).mean().to_numpy(dtype=float)
    atr20 = tr_s.rolling(20).mean().to_numpy(dtype=float)
    atr14 = rma(tr_s, 14).to_numpy(dtype=float)

    # Volume & Turnover
    vol50_s = df["volume"].rolling(50).mean()
    vol50 = vol50_s.to_numpy(dtype=float)
    vol_med20 = df["volume"].rolling(20).median().to_numpy(dtype=float)
    rsi14 = compute_rsi(df["close"], 14).to_numpy(dtype=float)

    # Rolling 5-bar Pivot / SL & 52W High
    g_pivot = df["high"].rolling(5).max().to_numpy(dtype=float)
    g_sl = df["low"].rolling(5).min().to_numpy(dtype=float)
    high_252 = df["high"].rolling(252, min_periods=252).max()
    high_50 = df["high"].rolling(50, min_periods=50).max()
    high_52w = high_252.fillna(high_50).to_numpy(dtype=float)

    # Closing Range % & Distribution Days (exact Pine: vol >= 200%, close < open, close < close[1], cr < 50%)
    rng = high - low
    cr_pct = np.where(rng > 0, ((close - low) / np.where(rng > 0, rng, 1.0)) * 100.0, 50.0)
    vol_ratio = np.where((vol50 > 0) & (~np.isnan(vol50)), (vol / vol50) * 100.0, np.nan)
    prev_close = np.roll(close, 1)
    prev_close[0] = close[0]
    is_dist = (close < open_p) & (close < prev_close) & (vol_ratio >= DIST_VOL_MULT_PCT) & (cr_pct < 50.0)
    dist_count = pd.Series(is_dist.astype(float)).rolling(20).sum().to_numpy(dtype=float)

    # 60-day Stock Return
    c_60ago = df["close"].shift(60).to_numpy(dtype=float)
    stock_ret = np.where((c_60ago > 0) & (~np.isnan(c_60ago)), (close - c_60ago) / c_60ago, np.nan)

    # Align Benchmark Returns & Market Filter by Date
    bench_ret = np.full(n, np.nan, dtype=float)
    mkt_ok = np.ones(n, dtype=bool)
    last_br = np.nan
    last_mk = True
    for i, ds in enumerate(dates_str):
        if ds in nifty_ret_map:
            last_br = nifty_ret_map[ds]
        if ds in midcap_ok_map:
            last_mk = midcap_ok_map[ds]
        bench_ret[i] = last_br
        mkt_ok[i] = last_mk

    # ---------------- BAR-BY-BAR STATE MACHINE (EXACT PINE SECTION 3 & 4) ----------------
    state = 0
    active_pivot = np.nan
    active_sl = np.nan
    active_sl_atr = np.nan
    pivot_bar = -1
    entry_bar = -1
    setup_date = ""
    breakout_date = ""
    breakout_quality = "IN HANDLE"

    fixed_t1 = np.nan
    fixed_t2 = np.nan

    last_c_setup = False

    for i in range(n):
        c_i, o_i, h_i, l_i, v_i = close[i], open_p[i], high[i], low[i], vol[i]
        s50, s200 = sma50[i], sma200[i]

        # Rule 1: Trend / Young IPO Mode
        is_young_ipo = ALLOW_IPO and np.isnan(s200) and (not np.isnan(s50))
        if is_young_ipo:
            s50_prev = sma50_10ago[i] if not np.isnan(sma50_10ago[i]) else s50
            c_trend = (c_i > s50) and (s50 > s50_prev) and (c_i > MIN_PRICE_RS)
        elif not np.isnan(s200) and not np.isnan(s50):
            s200_up = (s200 > sma200_20ago[i]) if REQ_SMA200_UP else True
            c_trend = (c_i > s50) and (c_i > s200) and (s50 > s200) and s200_up and (c_i > MIN_PRICE_RS)
        else:
            c_trend = False

        # Rule 2: ATR Contraction (5d SMA / 20d SMA <= 60%)
        if (not np.isnan(atr5[i])) and (not np.isnan(atr20[i])) and atr20[i] > 0:
            atr_ratio_i = (atr5[i] / atr20[i]) * 100.0
            c_vci = atr_ratio_i <= ATR_THRESH_PCT
        else:
            c_vci = False

        # Rule 3: Vol Dry-Up & Rs 5 Cr Turnover
        vr_i = vol_ratio[i]
        turnover_i = c_i * v_i
        c_vdu = (not np.isnan(vr_i)) and (vr_i <= VOL_THRESH_PCT) and (turnover_i >= MIN_TURNOVER_RS)

        # Rule 4: RS vs NIFTY (60d)
        c_rs = (not np.isnan(stock_ret[i])) and (not np.isnan(bench_ret[i])) and (stock_ret[i] > bench_ret[i])

        # Rule 5: Market Filter
        c_mkt = mkt_ok[i] if MARKET_FILTER else True

        # Rule 6 & 7: Overhang Checks
        h52 = high_52w[i]
        off_52w = ((h52 - c_i) / h52) * 100.0 if (not np.isnan(h52) and h52 > 0) else 999.0
        c_52w = off_52w <= MAX_OFF_52W_PCT
        c_dist = (not np.isnan(dist_count[i])) and (dist_count[i] <= MAX_DIST_DAYS)
        c_setup = c_trend and c_vci and c_vdu and c_rs and c_mkt and c_52w and c_dist

        gp, gsl, a14 = g_pivot[i], g_sl[i], atr14[i]
        gsl_atr = gsl - (ATR_BUFFER_MULT * a14) if (not np.isnan(gsl) and not np.isnan(a14)) else np.nan
        tmp_risk_pct = ((gp - gsl) / gp) * 100.0 if (not np.isnan(gp) and gp > 0) else 100.0
        valid_box = (not np.isnan(gsl)) and (gsl > 0) and (gp > gsl) and (tmp_risk_pct <= MAX_RISK_PCT)

        if i == n - 1:
            last_c_setup = c_setup

        # Anchor from State 0
        if c_setup and valid_box and (state == 0):
            state = 1
            active_pivot = gp
            active_sl = gsl
            active_sl_atr = gsl_atr
            pivot_bar = i
            setup_date = dates_str[i]
            breakout_quality = "IN HANDLE"

        # Dynamic Handle Tightening in State 1
        is_tighter = (
            (state == 1) and c_setup and valid_box
            and (h_i <= active_pivot)
            and ((gp - gsl) < (active_pivot - active_sl))
            and (gsl >= active_sl)
        )
        if is_tighter:
            active_pivot = gp
            active_sl = gsl
            active_sl_atr = gsl_atr
            pivot_bar = i
            setup_date = dates_str[i]

        # Second-Chance Re-Anchoring in State 2
        if state == 2:
            curr_1r = active_pivot + (active_pivot - active_sl)
            curr_risk_pct = ((active_pivot - active_sl) / active_pivot) * 100.0
            if ((i - entry_bar) > 5) and (h_i < curr_1r) and c_setup and valid_box and (tmp_risk_pct < curr_risk_pct):
                state = 1
                active_pivot = gp
                active_sl = gsl
                active_sl_atr = gsl_atr
                pivot_bar = i
                setup_date = dates_str[i]
                breakout_quality = "IN HANDLE (RE-ANCHORED)"

        # Breakout Trigger (State 1 -> State 2)
        is_breakout = (state == 1) and (h_i > active_pivot)
        if is_breakout:
            locked_risk = active_pivot - active_sl
            fixed_t1 = active_pivot + (2.0 * locked_risk)
            fixed_t2 = active_pivot + (3.0 * locked_risk)
            entry_bar = i
            breakout_date = dates_str[i]
            state = 2

            cr_i = cr_pct[i]
            is_squat_close = (cr_i < 40.0) or (c_i < active_pivot)
            if vr_i >= 100.0 and is_squat_close:
                breakout_quality = "HIGH-VOL SQUAT"
            elif vr_i >= VOL_SURGE_MIN_PCT and cr_i >= MIN_CR_PCT:
                breakout_quality = "MASSIVE (Valid)"
            elif vr_i >= 100.0 and cr_i >= MIN_CR_PCT:
                breakout_quality = "GOOD (Standard)"
            elif vr_i >= 75.0:
                breakout_quality = "BUILDING (Monitor)"
            else:
                breakout_quality = "WEAK (Low Vol Squat)"

        # State Exits (Exact Pine Section 4)
        lost_sma200 = (not np.isnan(s200)) and (c_i < s200)

        if state == 2:
            days_in = i - entry_bar
            is_smart_stop = (days_in >= TIME_STOP_SMART) and (c_i < active_pivot)
            is_hard_stop = days_in >= TIME_STOP_HARD
            if (l_i < active_sl) or lost_sma200 or is_smart_stop or is_hard_stop or (h_i >= fixed_t2):
                state = 0
            elif h_i >= fixed_t1:
                state = 3
                active_sl = active_pivot

        elif state == 3:
            if (l_i < active_sl) or lost_sma200 or (EXIT_50SMA_RUNNER and (not np.isnan(s50)) and c_i < s50) or (h_i >= fixed_t2):
                state = 0

        if state == 1:
            if (l_i < active_sl) or ((i - pivot_bar) > 20) or lost_sma200:
                state = 0

    if state not in (1, 2):
        return None, None

    # Final Metrics on Latest Bar (No GTTs, No Capital/Position Sizing)
    i = n - 1
    ltp = round(float(close[i]), 2)
    s50_last = float(sma50[i])
    s200_last = float(sma200[i]) if not np.isnan(sma200[i]) else 0.0
    ext_50 = ((ltp / s50_last) - 1.0) * 100.0 if s50_last > 0 else 0.0
    atr_r_last = (atr5[i] / atr20[i]) * 100.0 if (not np.isnan(atr20[i]) and atr20[i] > 0) else 0.0
    vr50_last = float(vol_ratio[i]) if not np.isnan(vol_ratio[i]) else 0.0
    vmed20_last = float(vol_med20[i]) if not np.isnan(vol_med20[i]) else 0.0
    v50_last = float(vol50[i]) if not np.isnan(vol50[i]) else 0.0
    vr_m20_last = (float(vol[i]) / vmed20_last * 100.0) if vmed20_last > 0 else 0.0
    vol_distorted = bool((v50_last / vmed20_last >= 2.0) if vmed20_last > 0 else False)
    rsi_last = float(rsi14[i]) if not np.isnan(rsi14[i]) else 50.0
    cr_last = float(cr_pct[i])
    weak_candle = bool((cr_last < 45.0) or (float(close[i]) < float(open_p[i]) * 0.985))
    mom_weak = bool((float(close[i]) < float(ema20[i])) or (rsi_last < 55.0))

    lock_piv = round(float(active_pivot), 2)
    lock_msl = round(float(active_sl), 2)
    lock_asl = round(float(active_sl_atr), 2) if not np.isnan(active_sl_atr) else lock_msl
    act_sl = lock_msl if STOP_ENGINE == "Mechanical" else lock_asl
    risk_sh = max(lock_piv - act_sl, 0.05)
    risk_pct = round((risk_sh / lock_piv) * 100.0, 2)
    r1_lvl = round(lock_piv + risk_sh, 2)
    r2_lvl = round(lock_piv + 2.0 * risk_sh, 2)

    status_str = "IN_HANDLE" if state == 1 else "BREAKOUT_ACTIVE"
    if state == 2 and entry_bar == i:
        status_str = "BREAKOUT_TODAY"

    note = ""
    if state == 2 and high[i] >= r1_lvl:
        note = "1R HIT -> Watch Trail to Breakeven"

    links = build_x_links(symbol, company_name, industry)

    state_entry = {
        "status": "IN_HANDLE" if state == 1 else "BREAKOUT_ACTIVE",
        "company_name": company_name,
        "industry": industry,
        "setup_date": setup_date,
        "breakout_date": breakout_date,
        "pivot": lock_piv,
        "mech_sl": lock_msl,
        "atr_sl": lock_asl,
        "r1_trail": r1_lvl,
        "r2_target": r2_lvl,
        "vol50": round(v50_last, 2),
        "vol_med20": round(vmed20_last, 2),
    }

    record = {
        "symbol": symbol,
        "company_name": company_name,
        "short_name": links["short_name"],
        "industry": industry,
        "isin": isin,
        "status": status_str,
        "is_young_ipo": bool(ALLOW_IPO and np.isnan(sma200[i])),
        "raw_setup_today": bool(last_c_setup),
        "setup_date": setup_date,
        "breakout_date": breakout_date,
        "bars_elapsed": int((i - pivot_bar) if state == 1 else (i - entry_bar)),
        "last_date": dates_str[i],
        "ltp": ltp,
        "dist_pivot_pct": round(((ltp / lock_piv) - 1.0) * 100.0, 2),
        "pivot": lock_piv,
        "mech_sl": lock_msl,
        "atr_sl": lock_asl,
        "active_sl": act_sl,
        "risk_pct": risk_pct,
        "r1_trail": r1_lvl,
        "r2_target": r2_lvl,
        "sma50": round(s50_last, 2),
        "sma200": round(s200_last, 2),
        "ext_50sma_pct": round(ext_50, 1),
        "extended_flag": bool(ext_50 > 20.0),
        "atr_ratio_pct": round(atr_r_last, 1),
        "vol_pct_50d": round(vr50_last, 1),
        "vol_pct_med20": round(vr_m20_last, 1),
        "vol_distorted": vol_distorted,
        "rsi14": round(rsi_last, 1),
        "close_rng_pct": round(cr_last, 1),
        "weak_candle": weak_candle,
        "mom_weak": mom_weak,
        "breakout_quality": breakout_quality,
        "note": note,
        "links": links,
        "filings": [],
        "news": [],
    }
    return record, state_entry


# ==================== MAIN RUNNER ====================
def main():
    parser = argparse.ArgumentParser(description="SEPA / VCP Universal v7 - Cloud & Local Scanner")
    parser.add_argument("--source", choices=["yfinance", "kite"], default="yfinance", help="Data source (default: yfinance)")
    parser.add_argument("--limit", type=int, default=0, help="Scan only first N stocks")
    parser.add_argument("--cache-only", action="store_true", help="Kite mode only: run offline on cached CSVs")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser")
    parser.add_argument("--skip-news", action="store_true", help="Skip filings & news fetch")
    parser.add_argument("--skip-telegram", action="store_true", help="Skip Telegram alert")
    parser.add_argument("--refresh-universe", action="store_true", help="Re-download Nifty Total 750 CSV")
    args = parser.parse_args()

    print("\n=== SEPA / VCP UNIVERSAL v7 - CLOUD / DESK SCANNER ===")
    uni_df = load_universe(force_refresh=args.refresh_universe)
    if args.limit > 0:
        uni_df = uni_df.head(args.limit)
    total = len(uni_df)
    print(f"Source: {args.source.upper()} | Universe: {total} symbols | Stop Engine: {STOP_ENGINE}")

    tokens_cache = load_json_file(TOKENS_FILE, {}) if args.source == "kite" else {}

    # 1. Benchmarks
    nifty_ret_map = {}
    nifty_60d_latest = None
    last_market_date = ""
    try:
        if args.source == "yfinance":
            df_nifty = fetch_yf_single("^NSEI", period="2y")
        else:
            df_nifty = fetch_or_update_kite_candles("NIFTY50", tokens_cache, "NSE:NIFTY 50", full_days=420, skip_fetch=args.cache_only)
        df_nifty["ret60"] = (df_nifty["close"] - df_nifty["close"].shift(60)) / df_nifty["close"].shift(60)
        for _, r in df_nifty.dropna(subset=["ret60"]).iterrows():
            nifty_ret_map[r["date"].strftime("%Y-%m-%d")] = float(r["ret60"])
        if len(df_nifty) > 60:
            nifty_60d_latest = float(df_nifty["ret60"].iloc[-1]) * 100.0
            last_market_date = df_nifty["date"].iloc[-1].strftime("%Y-%m-%d")
            print(f"NIFTY 50 (60d Return): {nifty_60d_latest:+.2f}% (last bar: {last_market_date})")
    except Exception as e:
        print(f"[WARN] NIFTY 50 issue: {e}")

    midcap_ok_map = {}
    midcap_ok_latest = True
    midcap_label = "NIFTY MIDCAP 150"
    try:
        if args.source == "yfinance":
            df_mid = fetch_yf_single("MID150BEES.NS", period="2y")
            midcap_label = "MID150BEES (Midcap 150 Proxy)"
            if len(df_mid) < 60:
                df_mid = fetch_yf_single("HDFCMID150.NS", period="2y")
                midcap_label = "HDFCMID150 (Midcap 150 Proxy)"
        else:
            df_mid = fetch_or_update_kite_candles("NIFTYMIDCAP150", tokens_cache, "NSE:NIFTY MIDCAP 150", full_days=420, skip_fetch=args.cache_only)
        df_mid["sma50"] = df_mid["close"].rolling(50).mean()
        for _, r in df_mid.dropna(subset=["sma50"]).iterrows():
            midcap_ok_map[r["date"].strftime("%Y-%m-%d")] = bool(r["close"] > r["sma50"])
        if len(df_mid) >= 50:
            midcap_ok_latest = bool(df_mid["close"].iloc[-1] > df_mid["sma50"].iloc[-1])
            print(f"{midcap_label}: {df_mid['close'].iloc[-1]:.2f} vs 50 SMA {df_mid['sma50'].iloc[-1]:.2f} -> {'PASS' if midcap_ok_latest else 'FAIL'}")
    except Exception as e:
        print(f"[WARN] Midcap 150 issue: {e}")

    # 2. Fetch & Replay Loop
    t0 = time.time()
    yf_data_map = fetch_yf_batch(uni_df["Symbol"].tolist(), period="2y") if args.source == "yfinance" else {}

    actionable = []
    state_map = {}
    errors = 0
    loaded_count = 0
    matched_date_count = 0

    for i, row in uni_df.iterrows():
        sym = row["Symbol"]
        cname = row["Company Name"]
        ind = row["Industry"]
        isin = row["ISIN Code"]
        idx = i + 1
        try:
            if args.source == "yfinance":
                df = yf_data_map.get(sym)
            else:
                if (not args.cache_only) and (idx % 25 == 0 or idx == 1 or idx == total):
                    print(f"  Progress: [{idx}/{total}] ({time.time() - t0:.0f}s elapsed) | Active: {len(actionable)}")
                    save_json_file(TOKENS_FILE, tokens_cache)
                df = fetch_or_update_kite_candles(sym, tokens_cache, skip_fetch=args.cache_only)
            if df is None or len(df) == 0:
                errors += 1
                continue
            loaded_count += 1
            if last_market_date and df["date"].iloc[-1].strftime("%Y-%m-%d") == last_market_date:
                matched_date_count += 1
            rec, st_entry = replay_universal_v7(sym, cname, ind, isin, df, nifty_ret_map, midcap_ok_map)
            if rec is not None:
                actionable.append(rec)
                state_map[sym] = st_entry
        except Exception:
            errors += 1

    if args.source == "kite" and not args.cache_only:
        save_json_file(TOKENS_FILE, tokens_cache)

    # ---- Data Health / Freshness Check (guards against holidays, Muhurat & Yahoo lag) ----
    prev_meta = load_json_file(OUT_JSON, {}).get("meta", {})
    prev_mkt_date = str(prev_meta.get("market_date", ""))
    today_ist = datetime.now(IST).date()
    today_str = today_ist.strftime("%Y-%m-%d")
    is_weekday = today_ist.weekday() < 5
    match_ratio = (matched_date_count / loaded_count) if loaded_count > 0 else 0.0

    health_status = "OK"
    health_issues = []
    if loaded_count < min(680, int(total * 0.9)):
        health_status = "LOW_COVERAGE"
        health_issues.append(f"Only {loaded_count}/{total} stocks loaded from {args.source.upper()}")
    if last_market_date and loaded_count > 0 and match_ratio < 0.90:
        health_status = "PARTIAL_LAG"
        health_issues.append(f"{matched_date_count}/{loaded_count} ({match_ratio*100:.0f}%) stocks match {last_market_date}")
    if is_weekday and last_market_date and last_market_date < today_str and args.source == "yfinance":
        if health_status == "OK":
            health_status = "STALE_FEED"
        health_issues.append(f"Latest bar is {last_market_date} (today is {today_str} — holiday, special session, or feed lag)")

    if health_issues:
        health_message = (
            f"Data health: {health_status} — {'; '.join(health_issues)}. "
            "Cross-check shortlisted names on PC (kite-cli) before taking action."
        )
    else:
        health_message = f"Healthy — {matched_date_count}/{loaded_count} stocks synced to {last_market_date or today_str}."

    skip_state_overwrite = (
        args.source == "yfinance"
        and prev_mkt_date
        and last_market_date == prev_mkt_date
        and health_status in ("STALE_FEED", "LOW_COVERAGE")
        and STATE_FILE.exists()
    )
    if skip_state_overwrite:
        print(f"[WARN] Stale/low-coverage feed ({health_status}); keeping previous state.json intact.")
    else:
        save_json_file(STATE_FILE, state_map)

    # Sort: BREAKOUT_TODAY -> IN_HANDLE -> BREAKOUT_ACTIVE
    order = {"BREAKOUT_TODAY": 0, "IN_HANDLE": 1, "BREAKOUT_ACTIVE": 2}
    actionable.sort(key=lambda x: (order.get(x["status"], 9), not x["raw_setup_today"], x["ext_50sma_pct"]))

    # 3. Enrich Active Setups with Filings & Stock/Sector News
    if actionable and not args.skip_news:
        print(f"\nFetching 14d corporate filings & stock/sector news for {len(actionable)} active stock(s)...")
        for r in actionable:
            r["filings"] = fetch_corporate_filings(r["symbol"], r["short_name"], isin=r.get("isin", ""))
            r["news"] = fetch_news(r["symbol"], r["short_name"], r["industry"])

    # 4. Console Table (Clean — No GTTs, No Fixed Capital/Qty)
    print("\n" + "=" * 116)
    print(f"{'SYMBOL':<12} {'STATE':<15} {'LTP':>8} {'PIVOT':>8} {'MECH SL':>8} {'ATR SL':>8} {'RISK%':>6} {'2R TGT':>8} {'ATR%':>5} {'V50/M20':>9} {'FLAGS'}")
    print("-" * 116)
    for r in actionable:
        fl = []
        if r["raw_setup_today"]:
            fl.append("RAW_TODAY")
        if r["vol_distorted"]:
            fl.append("50D_DIST")
        if r["extended_flag"]:
            fl.append("EXT>20%")
        if r["mom_weak"]:
            fl.append("MOM_WEAK")
        if r["status"] != "IN_HANDLE":
            fl.append(r["breakout_quality"])
        print(
            f"{r['symbol']:<12} {r['status']:<15} {r['ltp']:>8.2f} {r['pivot']:>8.2f} "
            f"{r['mech_sl']:>8.2f} {r['atr_sl']:>8.2f} {r['risk_pct']:>5.1f}% {r['r2_target']:>8.2f} "
            f"{r['atr_ratio_pct']:>4.0f}% {r['vol_pct_50d']:>4.0f}/{r['vol_pct_med20']:<4.0f} {' | '.join(fl)}"
        )
    if not actionable:
        print("  No active VCP Handles or Breakouts today. Cash is a position.")
    print("=" * 116)
    print(f"Completed in {time.time() - t0:.1f}s | Active: {len(actionable)} | Errors/Skipped: {errors}")

    meta = {
        "generated_at": now_ist_str(),
        "market_date": last_market_date or datetime.now(IST).strftime("%Y-%m-%d"),
        "source": args.source.upper(),
        "scanned_count": total,
        "loaded_count": loaded_count,
        "matched_date_count": matched_date_count,
        "nifty_60d": f"{nifty_60d_latest:+.2f}%" if nifty_60d_latest is not None else "N/A",
        "midcap_status": "PASS" if midcap_ok_latest else "FAIL",
        "stop_engine": STOP_ENGINE,
        "data_health": {
            "status": health_status,
            "message": health_message,
            "check_pc": health_status != "OK",
        },
    }
    payload = {"meta": meta, "results": actionable}
    save_json_file(OUT_JSON, payload)
    save_json_file(DOCS_JSON, payload)
    print(f"Saved state -> {STATE_FILE}")
    print(f"Saved PWA JSON -> {DOCS_JSON}")

    # 5. Telegram Summary Alert (No GTTs, No Capital/Qty)
    if not args.skip_telegram and TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
        if actionable:
            lines = [
                f"SEPA VCP EOD ({meta['generated_at']})",
                f"NIFTY 60d: {meta['nifty_60d']} | Midcap 150: {meta['midcap_status']} | Active: {len(actionable)}",
                "",
            ]
            for r in actionable[:12]:
                flags = []
                if r["raw_setup_today"]:
                    flags.append("RAW")
                if r["vol_distorted"]:
                    flags.append("50D-DIST")
                if r["extended_flag"]:
                    flags.append("EXT>20%")
                if any(f.get("risk_flag") for f in r.get("filings", [])):
                    flags.append("FILING-RISK")
                fl_str = f" [{' '.join(flags)}]" if flags else ""
                lines.append(
                    f"• {r['symbol']} ({r['status'].replace('_', ' ')}){fl_str}\n"
                    f"  LTP {r['ltp']:.2f} | Piv {r['pivot']:.2f} | SL {r['mech_sl']:.2f} (-{r['risk_pct']:.1f}%) | 1R {r['r1_trail']:.2f} | 2R {r['r2_target']:.2f}"
                )
        else:
            lines = [
                f"SEPA VCP EOD ({meta['generated_at']})",
                f"NIFTY 60d: {meta['nifty_60d']} | Midcap 150: {meta['midcap_status']}",
                "0 active VCP Handles or Breakouts today. Cash is a position.",
            ]
        if health_status != "OK":
            lines.append(f"\n⚠️ {health_message}")
        if DASHBOARD_URL:
            lines.append(f"\nOpen Desk: {DASHBOARD_URL}")
        send_telegram("\n".join(lines))

    if not args.no_browser and (DOCS_DIR / "index.html").exists():
        webbrowser.open((DOCS_DIR / "index.html").as_uri())


if __name__ == "__main__":
    main()
