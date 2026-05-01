import os
import requests
import yfinance as yf
from datetime import datetime, timezone, timedelta
import time

# ─── CONFIG ───────────────────────────────────────────────
GROQ_API_KEY       = os.environ.get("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", "")
TELEGRAM_BOT_TOKEN = os.environ.get("8668438334:AAEmvSZqQtWt8BchgOGRZN_dpZztLHeMrTk", "")
TELEGRAM_CHAT_ID   = os.environ.get("1139347973", "")

# Top F&O stocks to cover
EQUITY_WATCHLIST = [
    {"name": "RELIANCE",    "ticker": "RELIANCE.NS", "lot": 250},
    {"name": "HDFCBANK",    "ticker": "HDFCBANK.NS",  "lot": 550},
    {"name": "ICICIBANK",   "ticker": "ICICIBANK.NS", "lot": 700},
    {"name": "SBI",         "ticker": "SBIN.NS",      "lot": 1500},
    {"name": "INFY",        "ticker": "INFY.NS",      "lot": 400},
    {"name": "TCS",         "ticker": "TCS.NS",       "lot": 175},
    {"name": "WIPRO",       "ticker": "WIPRO.NS",     "lot": 1500},
    {"name": "TATAMOTORS",  "ticker": "TATAMOTORS.NS","lot": 1100},
    {"name": "BAJFINANCE",  "ticker": "BAJFINANCE.NS","lot": 125},
    {"name": "AXISBANK",    "ticker": "AXISBANK.NS",  "lot": 1200},
]


# ─── STEP 1: DETECT WHICH SESSION WE ARE IN ───────────────
def get_session():
    """
    Checks current IST time and returns which
    session this run is for: morning / afternoon / evening
    """
    ist = timezone(timedelta(hours=5, minutes=30))
    now = datetime.now(ist)
    hour = now.hour
    minute = now.minute
    total_minutes = hour * 60 + minute

    # Morning: 9:00 AM – 11:00 AM IST
    if 540 <= total_minutes < 660:
        return "morning"
    # Afternoon: 11:00 AM – 2:00 PM IST
    elif 660 <= total_minutes < 840:
        return "afternoon"
    # Evening: 2:00 PM onwards
    else:
        return "evening"

def get_ist_time_str():
    ist = timezone(timedelta(hours=5, minutes=30))
    now = datetime.now(ist)
    return now.strftime("%I:%M %p IST | %a %d %b %Y")

def days_to_thursday():
    """How many days until this week's Thursday expiry"""
    ist = timezone(timedelta(hours=5, minutes=30))
    now = datetime.now(ist)
    days_ahead = 3 - now.weekday()  # Thursday = weekday 3
    if days_ahead < 0:
        days_ahead += 7
    return days_ahead if days_ahead > 0 else 0


# ─── STEP 2: SAFE DATA FETCHER (No NaN crashes) ───────────
def safe_get(value, fallback="N/A", decimals=2):
    """
    Prevents NaN/None from crashing the script.
    Like a safety net under a trapeze.
    """
    try:
        if value is None:
            return fallback
        fval = float(value)
        import math
        if math.isnan(fval) or math.isinf(fval):
            return fallback
        return round(fval, decimals)
    except:
        return fallback

def safe_price(ticker_symbol):
    """Gets current price. Returns 0 if fails."""
    try:
        ticker = yf.Ticker(ticker_symbol)
        hist = ticker.history(period="1d", interval="5m")
        if hist.empty:
            # Try fast_info as backup
            info = ticker.fast_info
            price = getattr(info, 'last_price', None)
            return safe_get(price, 0)
        return safe_get(hist['Close'].iloc[-1], 0)
    except:
        return 0


# ─── STEP 3: FETCH NSE OPTION CHAIN ───────────────────────
def get_nse_session():
    """
    NSE blocks bots. We create a fake browser session.
    Like wearing a disguise to enter a restricted area.
    """
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate, br",
        "Referer": "https://www.nseindia.com",
        "Connection": "keep-alive",
    }
    session = requests.Session()
    try:
        session.get(
            "https://www.nseindia.com",
            headers=headers,
            timeout=10
        )
        time.sleep(2)  # Wait — looks more human
    except:
        pass
    return session, headers

def fetch_option_chain(symbol="NIFTY"):
    """
    Fetches option chain for Nifty / BankNifty / MIDCPNIFTY
    Returns raw data or None if fails
    """
    session, headers = get_nse_session()
    url = (
        f"https://www.nseindia.com/api/option-chain-indices"
        f"?symbol={symbol}"
    )
    try:
        resp = session.get(url, headers=headers, timeout=15)
        if resp.status_code == 200:
            return resp.json()
    except:
        pass

    # Retry once after delay
    time.sleep(5)
    try:
        session2, headers2 = get_nse_session()
        resp = session2.get(url, headers=headers2, timeout=15)
        if resp.status_code == 200:
            return resp.json()
    except:
        pass

    return None  # Both attempts failed


# ─── STEP 4: CALCULATE PCR + MAX PAIN ─────────────────────
def calculate_metrics(chain_data):
    """
    From raw option chain → gives PCR and Max Pain.

    PCR  = Total PE OI ÷ Total CE OI
           >1.2 = Bullish | <0.8 = Bearish | middle = Neutral

    Max Pain = Strike where most option buyers LOSE money
               = Where market tends to close on expiry
    """
    result = {
        "pcr": "N/A",
        "max_pain": "N/A",
        "top_ce_wall": "N/A",
        "top_pe_wall": "N/A",
        "atm_strike": "N/A",
        "spot": "N/A",
        "oi_table": []
    }

    try:
        records = chain_data.get("records", {})
        data = records.get("data", [])
        spot = records.get("underlyingValue", 0)

        if not data or spot == 0:
            return result

        result["spot"] = safe_get(spot, "N/A", 0)

        total_ce = 0
        total_pe = 0
        pain_map = {}
        oi_rows = []

        for row in data:
            strike = row.get("strikePrice", 0)
            ce_oi = row.get("CE", {}).get("openInterest", 0) or 0
            pe_oi = row.get("PE", {}).get("openInterest", 0) or 0

            total_ce += ce_oi
            total_pe += pe_oi
            pain_map[strike] = {"ce": ce_oi, "pe": pe_oi}
            oi_rows.append({
                "strike": strike,
                "ce_oi": ce_oi,
                "pe_oi": pe_oi
            })

        # PCR
        if total_ce > 0:
            result["pcr"] = round(total_pe / total_ce, 2)

        # Max Pain
        min_pain = float("inf")
        max_pain_strike = 0
        for test in sorted(pain_map.keys()):
            loss = 0
            for s, v in pain_map.items():
                if s < test:
                    loss += v["ce"] * (test - s)
                if s > test:
                    loss += v["pe"] * (s - test)
            if loss < min_pain:
                min_pain = loss
                max_pain_strike = test
        result["max_pain"] = max_pain_strike

        # ATM Strike = closest strike to spot
        strikes = sorted(pain_map.keys())
        atm = min(strikes, key=lambda x: abs(x - spot))
        result["atm_strike"] = atm

        # Top CE wall (highest CE OI = ceiling)
        top_ce = max(oi_rows, key=lambda x: x["ce_oi"])
        result["top_ce_wall"] = top_ce["strike"]

        # Top PE wall (highest PE OI = floor)
        top_pe = max(oi_rows, key=lambda x: x["pe_oi"])
        result["top_pe_wall"] = top_pe["strike"]

        # OI Table — 6 strikes around ATM
        atm_idx = strikes.index(atm)
        start = max(0, atm_idx - 3)
        end = min(len(strikes), atm_idx + 4)
        nearby = strikes[start:end]

        for s in nearby:
            ce = pain_map[s]["ce"]
            pe = pain_map[s]["pe"]
            ce_bar = "█" * min(10, int(ce / (max(total_ce, 1) / 80)))
            pe_bar = "█" * min(10, int(pe / (max(total_pe, 1) / 80)))
            tag = ""
            if s == result["top_ce_wall"]:
                tag = "🧱 Ceiling"
            elif s == result["top_pe_wall"]:
                tag = "🛡️ Floor"
            elif s == atm:
                tag = "◀ ATM"
            oi_rows_filtered = {
                "strike": s,
                "ce_bar": ce_bar or "░",
                "pe_bar": pe_bar or "░",
                "tag": tag
            }
            result["oi_table"].append(oi_rows_filtered)

    except Exception as e:
        pass  # Return partial result, not crash

    return result

def pcr_bias(pcr):
    """Turn PCR number into plain English"""
    if pcr == "N/A":
        return "⬜ No Data"
    try:
        p = float(pcr)
        if p >= 1.3:
            return "🟢 Strongly Bullish"
        elif p >= 1.1:
            return "🟢 Bullish"
        elif p >= 0.9:
            return "🟡 Neutral"
        elif p >= 0.7:
            return "🔴 Bearish"
        else:
            return "🔴 Strongly Bearish"
    except:
        return "⬜ Unknown"


# ─── STEP 5: FETCH GLOBAL DATA ────────────────────────────
def fetch_global_data():
    """
    Gets global market prices from Yahoo Finance.
    Each one has a fallback so NaN doesn't crash.
    """
    tickers = {
        "SGX_NIFTY":  "^NSEI",
        "DOW":        "^DJI",
        "NASDAQ":     "^IXIC",
        "NIKKEI":     "^N225",
        "CRUDE":      "CL=F",
        "GOLD":       "GC=F",
        "USDINR":     "USDINR=X",
        "VIX":        "^INDIAVIX",
        "SENSEX":     "^BSESN",
    }

    result = {}
    for key, sym in tickers.items():
        try:
            t = yf.Ticker(sym)
            hist = t.history(period="2d", interval="1d")
            if not hist.empty and len(hist) >= 1:
                close = hist['Close'].iloc[-1]
                result[key] = safe_get(close, "N/A")
            else:
                result[key] = "N/A"
        except:
            result[key] = "N/A"

    return result


# ─── STEP 6: FETCH FII/DII DATA ───────────────────────────
def fetch_fii_dii():
    """Gets FII and DII buying/selling data from NSE"""
    session, headers = get_nse_session()
    try:
        url = "https://www.nseindia.com/api/fiidiiTradeReact"
        resp = session.get(url, headers=headers, timeout=15)
        if resp.status_code == 200:
            data = resp.json()
            if data and len(data) > 0:
                latest = data[0]
                fii_net = safe_get(
                    latest.get("fiiBuySellNet", 0), "N/A"
                )
                dii_net = safe_get(
                    latest.get("diiBuySellNet", 0), "N/A"
                )
                return fii_net, dii_net
    except:
        pass
    return "N/A", "N/A"


# ─── STEP 7: FETCH EQUITY STOCK PRICES ────────────────────
def fetch_equity_prices():
    """Gets current price for all F&O stocks"""
    prices = {}
    for stock in EQUITY_WATCHLIST:
        price = safe_price(stock["ticker"])
        prices[stock["name"]] = price
    return prices


# ─── STEP 8: BUILD THE SIGNAL PROMPT FOR GROQ ─────────────
def build_prompt(session_type, nifty, banknifty,
                 midcap, global_data, fii, dii,
                 equity_prices, dte):
    """
    Assembles all data into one prompt.
    Groq reads this and writes the signal.
    """
    def fmt(val, prefix="", suffix=""):
        if val == "N/A" or val == 0:
            return "N/A"
        return f"{prefix}{val}{suffix}"

    prompt = f"""
You are an expert Indian options trader and analyst.
Generate a structured options trading signal report.
Session: {session_type.upper()} | DTE: {dte}

=== MARKET DATA ===

NIFTY 50:
- Spot: {fmt(nifty['spot'])}
- PCR: {nifty['pcr']} ({pcr_bias(nifty['pcr'])})
- Max Pain: {fmt(nifty['max_pain'])}
- CE Wall: {fmt(nifty['top_ce_wall'])} | PE Floor: {fmt(nifty['top_pe_wall'])}
- ATM Strike: {fmt(nifty['atm_strike'])}

BANK NIFTY:
- Spot: {fmt(banknifty['spot'])}
- PCR: {banknifty['pcr']} ({pcr_bias(banknifty['pcr'])})
- Max Pain: {fmt(banknifty['max_pain'])}
- CE Wall: {fmt(banknifty['top_ce_wall'])} | PE Floor: {fmt(banknifty['top_pe_wall'])}

MIDCAP NIFTY:
- Spot: {fmt(midcap['spot'])}
- PCR: {midcap['pcr']} ({pcr_bias(midcap['pcr'])})
- Max Pain: {fmt(midcap['max_pain'])}

GLOBAL:
- SGX Nifty: {fmt(global_data.get('SGX_NIFTY'))}
- Dow: {fmt(global_data.get('DOW'))}
- NASDAQ: {fmt(global_data.get('NASDAQ'))}
- Nikkei: {fmt(global_data.get('NIKKEI'))}
- Crude: {fmt(global_data.get('CRUDE'), suffix=' USD')}
- Gold: {fmt(global_data.get('GOLD'), suffix=' USD')}
- USD/INR: {fmt(global_data.get('USDINR'))}
- India VIX: {fmt(global_data.get('VIX'))}
- Sensex: {fmt(global_data.get('SENSEX'))}

FII/DII (Latest):
- FII Net: {fmt(fii, prefix='₹', suffix=' Cr')}
- DII Net: {fmt(dii, prefix='₹', suffix=' Cr')}

EQUITY PRICES:
{chr(10).join([f"- {name}: ₹{price}" for name, price in equity_prices.items() if price and price != 0])}

=== YOUR TASK ===

Generate a signal report with these sections:

1. OVERALL MARKET BIAS (2 lines: bullish/bearish/neutral + reason)

2. NIFTY 50 SIGNAL
   - Direction: BUY CE / BUY PE / AVOID / WAIT
   - Strike: [ATM or near strike]
   - Entry range, Target, Stop Loss
   - Setup 1 (Safe), Setup 2 (Spread/Hedge)

3. SENSEX SIGNAL (similar format, note Sensex lot=10)

4. BANK NIFTY SIGNAL (similar format, lot=15)

5. MIDCAP NIFTY SIGNAL (note: less liquid, smaller qty)

6. TOP 3 EQUITY PICKS from watchlist
   (choose based on trend implied by price + sector)
   - Stock name, direction, strike, entry, target, SL
   - Flag if IV is likely high (earnings week)

7. RISK WARNINGS (3 bullet points max)

8. CONFIDENCE TABLE
   Format each row as:
   Instrument | Signal | Confidence% | Risk Level

Rules:
- If data is N/A, say "Data unavailable, skip this instrument"
- Keep language simple and direct
- No asterisks, no markdown, use plain text
- DTE={dte}, warn about theta if DTE < 3
- Always end with: "Not SEBI registered advice"
"""
    return prompt


# ─── STEP 9: CALL GROQ API ────────────────────────────────
def call_groq(prompt):
    """Sends prompt to Groq, gets signal text back"""
    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json"
    }
    body = {
        "model": "llama3-70b-8192",
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 3000,
        "temperature": 0.3  # Low = more consistent, less random
    }
    try:
        resp = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers=headers,
            json=body,
            timeout=30
        )
        if resp.status_code == 200:
            return resp.json()["choices"][0]["message"]["content"]
        else:
            return f"Groq error: {resp.status_code} — {resp.text[:200]}"
    except Exception as e:
        return f"Groq connection failed: {str(e)}"


# ─── STEP 10: FORMAT TELEGRAM MESSAGE ─────────────────────
def build_telegram_message(session, ist_time, dte,
                            nifty, banknifty, midcap,
                            global_data, fii, dii,
                            ai_signal):
    """
    Combines raw data header + AI signal into one
    clean Telegram message
    """
    session_emoji = {
        "morning":   "🌅",
        "afternoon": "☀️",
        "evening":   "🌙"
    }.get(session, "📊")

    session_label = {
        "morning":   "MORNING SIGNAL",
        "afternoon": "AFTERNOON SIGNAL",
        "evening":   "EVENING SIGNAL"
    }.get(session, "SIGNAL")

    # VIX label
    vix = global_data.get("VIX", "N/A")
    vix_label = "N/A"
    if vix != "N/A":
        try:
            v = float(vix)
            if v < 13:
                vix_label = f"{vix} 🟢 LOW (Options CHEAP)"
            elif v < 18:
                vix_label = f"{vix} 🟡 MODERATE"
            else:
                vix_label = f"{vix} 🔴 HIGH (Options EXPENSIVE)"
        except:
            vix_label = str(vix)

    # OI table builder
    def oi_table_str(metrics, name):
        rows = metrics.get("oi_table", [])
        if not rows:
            return f"{name} OI: Data unavailable"
        lines = [f"\n{name} OI MAP:"]
        lines.append("Strike   │ CE ████   │ PE ████   │")
        for r in rows:
            lines.append(
                f"{r['strike']:<8} │ {r['ce_bar']:<10} │"
                f" {r['pe_bar']:<10} │ {r['tag']}"
            )
        return "\n".join(lines)

    msg = f"""
╔══════════════════════════════════════╗
║  {session_emoji} {session_label}
║  🕐 {ist_time}
║  ⏳ Days to Expiry (Thu): {dte}
╚══════════════════════════════════════╝

━━━━ 🌍 GLOBAL PULSE ━━━━
🇸🇬 SGX Nifty  : {global_data.get('SGX_NIFTY', 'N/A')}
🇺🇸 Dow        : {global_data.get('DOW', 'N/A')}
🇺🇸 NASDAQ     : {global_data.get('NASDAQ', 'N/A')}
🇯🇵 Nikkei     : {global_data.get('NIKKEI', 'N/A')}
🛢️  Crude Oil  : {global_data.get('CRUDE', 'N/A')} USD
🥇 Gold        : {global_data.get('GOLD', 'N/A')} USD
💵 USD/INR     : {global_data.get('USDINR', 'N/A')}
📊 India VIX   : {vix_label}
📈 Sensex      : {global_data.get('SENSEX', 'N/A')}

━━━━ 📊 INDEX SNAPSHOT ━━━━
NIFTY 50  │ {nifty.get('spot','N/A')} │ PCR:{nifty.get('pcr','N/A')} │ MaxPain:{nifty.get('max_pain','N/A')}
BANKNIFTY │ {banknifty.get('spot','N/A')} │ PCR:{banknifty.get('pcr','N/A')} │ MaxPain:{banknifty.get('max_pain','N/A')}
MIDCAP    │ {midcap.get('spot','N/A')} │ PCR:{midcap.get('pcr','N/A')} │ MaxPain:{midcap.get('max_pain','N/A')}

{oi_table_str(nifty, 'NIFTY')}
{oi_table_str(banknifty, 'BANKNIFTY')}

━━━━ 💼 FII / DII ━━━━
FII Net : ₹{fii} Cr
DII Net : ₹{dii} Cr

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🤖 AI SIGNAL ANALYSIS:
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
{ai_signal}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
⚡ Powered by NSE + Yahoo + Groq
📵 NOT SEBI Registered Advice
"""
    return msg.strip()


# ─── STEP 11: SEND TO TELEGRAM ────────────────────────────
def send_telegram(message):
    """
    Telegram has a 4096 char limit per message.
    We split automatically if message is too long.
    """
    url = (
        f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"
        f"/sendMessage"
    )

    # Split into chunks of 4000 chars
    chunks = []
    while len(message) > 4000:
        split_at = message.rfind("\n", 0, 4000)
        if split_at == -1:
            split_at = 4000
        chunks.append(message[:split_at])
        message = message[split_at:].strip()
    chunks.append(message)

    for i, chunk in enumerate(chunks):
        payload = {
            "chat_id": TELEGRAM_CHAT_ID,
            "text": chunk,
            "parse_mode": "HTML"
        }
        try:
            resp = requests.post(url, json=payload, timeout=15)
            if resp.status_code != 200:
                print(f"Telegram error: {resp.text[:200]}")
            if i < len(chunks) - 1:
                time.sleep(1)  # Avoid spam limit
        except Exception as e:
            print(f"Telegram send failed: {e}")


# ─── MAIN: RUN EVERYTHING ─────────────────────────────────
def main():
    print("=== Options Signal Bot Starting ===")

    # 1. Detect session
    session  = get_session()
    ist_time = get_ist_time_str()
    dte      = days_to_thursday()
    print(f"Session: {session} | DTE: {dte}")

    # 2. Fetch all data (each step is independent)
    print("Fetching Nifty option chain...")
    nifty_raw  = fetch_option_chain("NIFTY")
    nifty      = calculate_metrics(nifty_raw) if nifty_raw else {}
    nifty      = nifty if nifty else {
        "spot":"N/A","pcr":"N/A","max_pain":"N/A",
        "top_ce_wall":"N/A","top_pe_wall":"N/A",
        "atm_strike":"N/A","oi_table":[]
    }

    print("Fetching BankNifty option chain...")
    bn_raw     = fetch_option_chain("BANKNIFTY")
    banknifty  = calculate_metrics(bn_raw) if bn_raw else {}
    banknifty  = banknifty if banknifty else {
        "spot":"N/A","pcr":"N/A","max_pain":"N/A",
        "top_ce_wall":"N/A","top_pe_wall":"N/A",
        "atm_strike":"N/A","oi_table":[]
    }

    print("Fetching Midcap option chain...")
    mid_raw    = fetch_option_chain("MIDCPNIFTY")
    midcap     = calculate_metrics(mid_raw) if mid_raw else {}
    midcap     = midcap if midcap else {
        "spot":"N/A","pcr":"N/A","max_pain":"N/A",
        "top_ce_wall":"N/A","top_pe_wall":"N/A",
        "at
