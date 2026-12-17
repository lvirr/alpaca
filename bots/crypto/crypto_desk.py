"""crypto_desk.py - the six-bot LLM desk, adapted for crypto on Alpaca,
with every trade vetted by the "al" day-trader skills' real trader-risk
limits and drafted as a trader-broker ticket. PAPER TRADING ONLY. Nothing
is ever placed without a human typing "yes" inside Claude (trader-broker's
approve step) - this script only ever drafts a ticket and notifies you; it
never submits an order to Alpaca itself.

IMPORTANT, confirmed against Alpaca's own docs: Alpaca does NOT support
bracket orders (entry+stop+target as one order) for crypto - only plain
market/limit/stop_limit orders. So unlike the stock desk, a crypto BUY
ticket here is an ENTRY ORDER ONLY. The stop and target you see in the
ticket are tracked in trader_crypto/plan.json for risk accounting (trader-
risk still enforces your max-loss and reward:risk rules against them) but
are NOT attached to the order at the broker. Once an entry fills, there is
no automatic protective stop - you must watch the position yourself
(trader-alerts can ping you at the stop/target price) and place a second,
separate SELL ticket when it's time to get out. Treat a filled crypto
position as needing active attention, not "set and forget".

Bots: Scanner, News, Entry/Exit, Risk (opinion), Skeptic, Desk Lead - same
roles as grok_desk.py / the original crypto_desk.py, but:
  - market data comes from Alpaca's crypto data API (works from Romania;
    the old Binance path is gone, and Binance order placement in the
    previous version of this file was never actually implemented anyway)
  - every Desk Lead BUY is sized here (fractional qty - trader-budget's
    sizer only does whole shares, which rounds every crypto trade to 0)
    against the same kind of hard dollar limits trader-budget enforces for
    stocks, then vetted by trader-risk/check.py and drafted as a
    trader-broker ticket (ticket.py show), using trader_crypto/config.json
    (a separate budget/limits file from the stock desk's trader/config.json)
  - a passing trade is posted to Telegram and left sitting as READY - you
    approve it from inside Claude (Claude Desktop/Code, Alpaca MCP tool set
    to "Needs approval"), the same gate the stock system uses

LLM: the six bots run through the Anthropic Messages API (Claude Haiku 5.5 by
default). No web or X search tool is configured, so the News and Skeptic bots
work only from the market data table and the chat so far - they are told not
to claim any search.

Needs, in a .env file next to this one (see .env.example):
  ANTHROPIC_API_KEY           Anthropic API key (Claude Console)
  ALPACA_API_KEY              Alpaca PAPER key (data + for your own checks)
  ALPACA_SECRET_KEY           Alpaca PAPER secret
  TELEGRAM_BOT_TOKEN          BotFather token (optional - console-only if unset)
  TELEGRAM_CHAT_ID            the chat/group to post to (optional)
  DESK_MODEL                  default claude-haiku-5-5 (any Claude model ID)
  SKEPTIC_MODEL               default = DESK_MODEL
  EVERY_MIN                   default 30 (minutes between meetings)

Run: python3 crypto_desk.py   (Ctrl+C to stop; runs 24/7, crypto never closes)
"""

import datetime
import json
import math
import os
import re
import subprocess
import sys
import time

import anthropic
import requests
from dotenv import load_dotenv

BASE = os.path.dirname(os.path.abspath(__file__))              # .../alpaca/bots/crypto
AL_ROOT = os.path.abspath(os.path.join(BASE, "..", ".."))      # .../alpaca
SKILLS = os.path.join(AL_ROOT, ".claude", "skills")
TRADER_CRYPTO = os.path.join(AL_ROOT, "trader_crypto")
STATE_DIR = os.path.join(TRADER_CRYPTO, "state")

load_dotenv(os.path.join(BASE, ".env"))

ALPACA_KEY = os.getenv("ALPACA_API_KEY", "")
ALPACA_SECRET = os.getenv("ALPACA_SECRET_KEY", "")
ALPACA_DATA = "https://data.alpaca.markets/v1beta3/crypto/us"
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TG_CHAT = os.getenv("TELEGRAM_CHAT_ID", "")
ANTHROPIC_KEY = os.getenv("ANTHROPIC_API_KEY", "")
MODEL = os.getenv("DESK_MODEL", "claude-haiku-5-5")
SKEPTIC_MODEL = os.getenv("SKEPTIC_MODEL", MODEL)
MAX_TOKENS = 16000  # non-streaming limit; leaves room for adaptive thinking
BRIEF_RULES = ("\n\nOUTPUT RULES (the reply is read on a phone): plain text only, no "
               "markdown (no **, no #, no tables). At most 4 short lines, about 60 words "
               "in total, no preamble or sign-off. The Desk Lead's TRADES: line and its "
               "JSON list are the exception and must follow the format above exactly.")
EVERY_MIN = int(os.getenv("EVERY_MIN", "30"))

SYMBOLS = ["BTC/USD", "ETH/USD", "SOL/USD", "XRP/USD"]

CONFIG = os.path.join(TRADER_CRYPTO, "config.json")
PLAN = os.path.join(TRADER_CRYPTO, "plan.json")
ORDERS = os.path.join(TRADER_CRYPTO, "orders.json")
PORTFOLIO = os.path.join(TRADER_CRYPTO, "portfolio.json")
RISK_OUT = os.path.join(STATE_DIR, "risk.json")
BROKER_STATE = os.path.join(STATE_DIR, "broker.json")

# The __main__ block refuses to start the loop when ANTHROPIC_API_KEY is empty,
# so no request is ever sent without a key.
claude = anthropic.Anthropic(api_key=ANTHROPIC_KEY or None, timeout=600)


# ---------------------------------------------------------------- Alpaca crypto data

def alpaca_headers():
    return {"APCA-API-KEY-ID": ALPACA_KEY, "APCA-API-SECRET-KEY": ALPACA_SECRET}


def alpaca_snapshots(symbols):
    """Latest trade/quote + today's and yesterday's daily bar, per symbol."""
    if not ALPACA_KEY or not ALPACA_SECRET:
        raise RuntimeError("ALPACA_API_KEY / ALPACA_SECRET_KEY are not set in .env")
    r = requests.get(f"{ALPACA_DATA}/snapshots", headers=alpaca_headers(),
                      params={"symbols": ",".join(symbols)}, timeout=30)
    if not r.ok:
        raise RuntimeError("Alpaca data said %s: %s" % (r.status_code, r.text[:200]))
    return r.json().get("snapshots", {})


def volume_table():
    snaps = alpaca_snapshots(SYMBOLS)
    rows = ["symbol | price | 24h change % | 24h volume"]
    for sym in SYMBOLS:
        s = snaps.get(sym) or {}
        daily = s.get("dailyBar") or {}
        prev = s.get("prevDailyBar") or {}
        trade = s.get("latestTrade") or {}
        price = trade.get("p") or daily.get("c")
        prev_close = prev.get("c")
        if price is None:
            rows.append("%s | no data | - | -" % sym)
            continue
        chg = ((price - prev_close) / prev_close * 100) if prev_close else 0.0
        vol = daily.get("v", 0)
        rows.append("%s | %.4f | %+.1f%% | %.2f" % (sym, price, chg, vol))
    return "\n".join(rows)


# ---------------------------------------------------------------- bots

def load_prompts():
    with open(os.path.join(BASE, "crypto_prompts.json"), encoding="utf-8") as f:
        return json.load(f)


def post(name, text, tg_text=None):
    """Print and log the full text to desk_log.txt; post tg_text (a compact
    version, if given) to Telegram."""
    msg = "[%s]\n%s" % (name, text)
    print("\n" + msg)
    with open(os.path.join(BASE, "desk_log.txt"), "a", encoding="utf-8") as f:
        f.write("\n%s %s\n" % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), msg))
    tg_msg = "[%s]\n%s" % (name, tg_text if tg_text is not None else text)
    if TG_TOKEN and TG_CHAT:
        try:
            r = requests.post("https://api.telegram.org/bot%s/sendMessage" % TG_TOKEN,
                               data={"chat_id": TG_CHAT, "text": tg_msg[:4000]}, timeout=30)
            if not r.ok:
                print("Telegram error:", r.text[:200])
        except requests.RequestException as e:
            print("Telegram error:", e)


def ask(prompt, chat, model=MODEL):
    r = claude.messages.create(
        model=model,
        max_tokens=MAX_TOKENS,
        system=prompt + BRIEF_RULES,
        messages=[{"role": "user", "content": chat}])
    if r.stop_reason == "refusal":
        return "NO ANSWER (the model declined this request)"
    # Adaptive thinking blocks are not returned as text; keep only the answer.
    return "".join(b.text for b in r.content if b.type == "text").strip()


# ---------------------------------------------------------------- the al pipeline

def run_skill(skill, script, args):
    """Run one of al's trader-* scripts as a subprocess. Never raises on a
    non-zero exit - the caller decides what a failure means."""
    path = os.path.join(SKILLS, skill, script)
    proc = subprocess.run([sys.executable, "-I", path] + args, cwd=AL_ROOT,
                           capture_output=True, text=True, timeout=60)
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def load_config():
    with open(CONFIG, encoding="utf-8") as f:
        return json.load(f)


def size_crypto_entry(entry, stop, cfg):
    """Fractional-qty sizing, the same hard-limit logic trader-budget uses
    for stocks (max loss per trade, position cap, max order, cash buffer -
    the smallest one wins), but as a float instead of floored to a whole
    share. trader-budget's own sizer can't be reused here: it always
    floors to whole shares, which rounds every crypto trade to 0."""
    risk_per_unit = entry - stop
    if risk_per_unit <= 0:
        return 0.0, "stop is not below entry"
    budget = float(cfg.get("budget") or 0)
    buf_pct = float(cfg.get("cash_buffer_pct") or 0)
    available = budget * (1 - buf_pct / 100.0)
    caps = []
    max_loss = cfg.get("max_loss_per_trade_usd")
    if max_loss:
        caps.append(float(max_loss) / risk_per_unit)
    pos_pct = cfg.get("max_position_pct")
    if pos_pct:
        caps.append(budget * float(pos_pct) / 100.0 / entry)
    max_order = cfg.get("max_order_usd")
    if max_order:
        caps.append(float(max_order) / entry)
    caps.append(available / entry)
    qty = round(min(caps), 6) if caps else 0.0
    if qty * entry < float(cfg.get("min_order_usd") or 0) - 0.005:
        return 0.0, "sized order is under min_order_usd"
    return max(qty, 0.0), None


def route_through_al(trade, now):
    """Size, risk-check and draft a ticket for one Desk Lead BUY. Never
    places anything - that step only happens when you approve the ticket
    inside Claude. See the module docstring: this is an entry-only order,
    not a bracket (Alpaca doesn't support bracket orders for crypto)."""
    symbol = str(trade.get("symbol", "")).upper()
    if "/" not in symbol:
        symbol = symbol + "/USD"
    entry, stop, target = float(trade["entry"]), float(trade["stop"]), float(trade["target"])
    cfg = load_config()

    qty, refusal = size_crypto_entry(entry, stop, cfg)
    if refusal or qty <= 0:
        post("SYSTEM", "%s: no order (%s)." % (symbol, refusal or "sized to 0 - raise the budget "
                                                "or pick a closer stop"))
        return

    os.makedirs(STATE_DIR, exist_ok=True)
    order = {
        "symbol": symbol, "side": "buy", "qty": "%.6f" % qty, "type": "limit",
        "limit_price": "%.2f" % entry, "time_in_force": "gtc",
        "plan": {"entry": entry, "stop": stop, "target": target,
                 "setup": "crypto-desk", "entry_time": now.strftime("%H:%M"),
                 "reason": trade.get("reason", "")},
    }
    with open(ORDERS, "w", encoding="utf-8") as f:
        json.dump([order], f, indent=2)

    rc, out, err = run_skill("trader-risk", "check.py",
                              ["--orders", ORDERS, "--config", CONFIG,
                               "--portfolio", PORTFOLIO, "--state", BROKER_STATE,
                               "--out", RISK_OUT])
    post("RISK CHECK (%s)" % symbol, (out or err)[:1500])

    rc, out, err = run_skill("trader-broker", "ticket.py",
                              ["show", "--orders", ORDERS, "--config", CONFIG,
                               "--risk", RISK_OUT, "--state", BROKER_STATE])
    post("ORDER TICKET - entry only, needs your yes in Claude "
         "(/trader-broker approve; set a stop alert once filled)",
         (out or err)[:1800])


# ---------------------------------------------------------------- one meeting

def compact_for_telegram(text, max_chars=800):
    """Fit a bot's reply on one phone screen: plain text, no markdown, no runs
    of blank lines, cut at a whole line if it is still longer than max_chars."""
    t = re.sub(r"\*\*|__|`", "", text)
    t = re.sub(r"^[ \t]*#+[ \t]*", "", t, flags=re.M)
    kept, prev_blank = [], False
    for line in t.splitlines():
        line = line.rstrip()
        blank = not line.strip()
        if blank and prev_blank:
            continue
        prev_blank = blank
        kept.append(line)
    t = "\n".join(kept).strip()
    if len(t) > max_chars:
        cut = t[:max_chars]
        if "\n" in cut:
            cut = cut[:cut.rfind("\n")]
        t = cut.rstrip() + " ..."
    return t


def format_lead_for_telegram(lead_msg):
    """Show the Desk Lead's TRADES list as one readable line per symbol instead
    of a raw JSON array. Display only: the script still parses the JSON from
    the original message, so trading decisions are unchanged."""
    if "TRADES:" not in lead_msg:
        return compact_for_telegram(lead_msg, 400)
    head, _, tail = lead_msg.rpartition("TRADES:")
    head = compact_for_telegram(head, 400)
    try:
        plan_list = json.loads(tail[tail.index("["): tail.rindex("]") + 1])
    except ValueError:
        return compact_for_telegram(lead_msg, 400)
    lines = []
    for t in plan_list:
        sym = t.get("symbol", "?")
        act = str(t.get("action", "?")).upper()
        reason = t.get("reason") or ""
        if act == "BUY":
            lines.append("%s  BUY  entry %s | stop %s | target %s\n    %s"
                         % (sym, t.get("entry"), t.get("stop"), t.get("target"), reason))
        else:
            lines.append("%s  %s%s" % (sym, act, ("  - " + reason) if reason else ""))
    if not lines:
        return head.rstrip() + "\n\nTRADES: none"
    return head.rstrip() + "\n\nTRADES:\n" + "\n".join(lines)


def run_round():
    now = datetime.datetime.now()
    chat = ("Time: %s local. Crypto trades 24/7, no market hours.\n\n"
            "MARKET DATA\n%s" % (now.strftime("%Y-%m-%d %H:%M"), volume_table()))
    P = load_prompts()
    msg = ""
    for name, key, model in [
            ("SCANNER", "scanner", MODEL),
            ("NEWS", "news", MODEL),
            ("ENTRY/EXIT", "entry_exit", MODEL),
            ("RISK", "risk", MODEL),
            ("SKEPTIC", "skeptic", SKEPTIC_MODEL),
            ("DESK LEAD", "lead", MODEL)]:
        msg = ask(P[key], chat, model)
        tg = format_lead_for_telegram(msg) if key == "lead" else compact_for_telegram(msg)
        post(name, msg, tg_text=tg)
        chat += "\n\n[%s]\n%s" % (name, msg)

    try:
        tail = msg[msg.rindex("TRADES:") + 7:]
        plan_list = json.loads(tail[tail.index("["): tail.rindex("]") + 1])
    except ValueError:
        post("SYSTEM", "No valid trade list from Desk Lead. Nothing done this round.")
        return

    for t in plan_list:
        if t.get("action") == "BUY":
            route_through_al(t, now)


if __name__ == "__main__":
    if not ANTHROPIC_KEY:
        sys.exit("ANTHROPIC_API_KEY is not set in bots/crypto/.env - add your Anthropic key and run again.")
    print("Crypto desk started (Alpaca paper data, al risk/budget/ticket pipeline). "
          "Ctrl+C to stop.")
    while True:
        try:
            run_round()
        except Exception as e:
            post("SYSTEM", "Error: %s" % e)
        time.sleep(EVERY_MIN * 60)
