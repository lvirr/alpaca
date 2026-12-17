# The crypto desk, combined with al

What this is: your Grok 6-bot desk (Scanner, News, Entry/Exit, Risk, Skeptic,
Desk Lead), rebuilt to trade BTC/USD, ETH/USD, SOL/USD and XRP/USD on Alpaca
paper trading, with every proposed trade going through the same hard-limit
risk checks and human-approval ticket that your stock day-trader system
("al") uses. Paper only. Nothing is ever placed without you typing "yes"
inside Claude.

## Where files go

Unzip into your `alpaca` project folder (the same one QUICKSTART.md
describes), merging with what's already there:

```
alpaca/
  .claude/skills/trader-risk/check.py   <- REPLACES the installed one (see below)
  bots/crypto/crypto_desk.py            <- new, replaces the old stub
  bots/crypto/crypto_prompts.json       <- new, replaces the Binance-worded one
  bots/crypto/.env.example              <- new
  trader_crypto/config.json             <- new, crypto's own budget/limits
```

Your existing `bots/crypto/crypto_desk.py.bak`, `grok_desk.py`,
`readme.txt`, `desk_log.txt`, `sendm.py`, `share_remote.sh` are untouched.
Your stock `trader/` folder and its config are untouched.

## Two deliberate changes to vetted code - read this before you trust it

I tested this end-to-end offline (synthetic BTC trade through sizing, risk
check and ticket draft) before sending it, but I could not test it against
real Alpaca/Anthropic/Telegram credentials, so verify the first live run
carefully. Two things needed real changes, not just configuration:

1. **No bracket orders for crypto.** I checked Alpaca's own docs: Alpaca
   does not support bracket orders (entry+stop+target as one order) for
   crypto, only plain market/limit/stop_limit orders. So a crypto BUY
   ticket here is an **entry order only**. The stop and target you see in
   the ticket are tracked for risk accounting (trader-risk still enforces
   your max-loss and reward:risk rules against them) but are **not**
   attached to the order at the broker. Once an entry fills, there is no
   automatic protective stop - you have to watch the position yourself and
   place a separate SELL ticket when it's time to exit. This is a real,
   structural difference from the stock desk, not a bug to be fixed later -
   it's a limit of Alpaca's crypto order types.

2. **`trader-risk/check.py` rejected every crypto symbol by design** - it
   has a deliberate guardrail that only accepts things that look like US
   stock/ETF tickers, specifically to stop a non-stock symbol slipping
   through. I added one narrow exception: a config list called
   `"crypto_pairs"` (set in `trader_crypto/config.json` to exactly your
   four pairs) that's allow-listed past that check - everything else
   (any ticker not in that list and not a real stock symbol) is still
   rejected exactly as before. I re-ran the pack's own test suite after
   this change: 42 of 43 tests still pass; the one that doesn't is a test
   asserting the exact wording of the old rejection message, which I
   changed from "stocks and ETFs only" to "...and allow-listed crypto
   pairs only" - a cosmetic diff, not a behavior regression. No dollar
   limit, loss cap, or trade-count check was touched.

Trading dollar limits, loss caps, and trade-count caps are enforced
exactly as before - those are in `trader_crypto/config.json`, completely
separate from your stock `trader/config.json`.

## Fill in before running

**`trader_crypto/config.json`** - already conservative:
- `budget: $1,000` (separate pool from the stock desk's $5,000)
- `max_order_usd: $300`, `max_loss_per_trade_usd: $20`,
  `max_daily_loss_usd: $60`, 4 trades/day
- `no_entries_before/after` and `flat_by` are `null` - crypto trades 24/7,
  so there's no market-hours window (verified: trader-risk's own code
  treats `null` here as "this check is off", not "always blocked")
- `pdt_guard: false` - the pattern-day-trader rule is a stock/margin-account
  rule and doesn't apply to crypto

**`bots/crypto/.env.example`** - copy to `.env` in the same folder, fill in:
- `ANTHROPIC_API_KEY` - your Anthropic API key (pay-as-you-go; create it in the
  Claude Console after adding credits). Required: the desk refuses to start
  without it.
- `DESK_MODEL` / `SKEPTIC_MODEL` - default `claude-haiku-5-5`, the cheapest
  current Claude model ($0.10 input / $0.50 output per million tokens for
  prompts up to 100K tokens)
- `ALPACA_API_KEY` / `ALPACA_SECRET_KEY` - your paper keys (same ones you
  already created for the stock desk work fine here too)
- `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` - optional; without them it
  just prints to the console and `desk_log.txt`

## Running it

```bash
cd alpaca/bots/crypto
pip install --break-system-packages anthropic python-dotenv requests
python3 crypto_desk.py
```

It runs every 30 minutes (`EVERY_MIN` in `.env`), 24/7 since crypto never
closes. Each round: the six bots debate in the console/Telegram/
`desk_log.txt`, and any BUY the Desk Lead approves gets sized, risk-checked
and (if it passes) turned into a ticket - printed and posted, same as
before. **It stops there.** To actually place one: open Claude in this
project and run the trader-broker flow against `trader_crypto/` paths:

```
python3 .claude/skills/trader-broker/ticket.py show \
  --orders trader_crypto/orders.json --config trader_crypto/config.json \
  --risk trader_crypto/state/risk.json --state trader_crypto/state/broker.json
```

then reply "yes" the way you already do for stock tickets - Claude drafts
the Alpaca order and the Alpaca MCP tool (set to "Needs approval") asks you
to confirm before anything is sent.

## What I'd want you to notice before trusting this with real money

- It only trades the four pairs you named - nothing else, enforced in code
  (`crypto_pairs` in the config), not just in the prompts.
- The News and Skeptic bots have no live web or X search configured. They judge only from the price table and
  the chat so far, and their prompts forbid claiming any search. Expect most
  rounds to show NO CLEAR CATALYST, which is the intended behavior.
- It's still rule-based + an LLM debate, same honest caveat as the stock
  system: the Monte Carlo backtester and the "grade it every Friday"
  exercise from `readme.txt` apply here too, and are worth doing before you
  ever flip anything to live.
- Watch the first few rounds closely, especially whether the entry-only
  order behaves the way you expect once it fills - that's the one place
  this genuinely works differently from the stock desk.
