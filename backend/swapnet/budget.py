"""A daily ceiling on what KindRed's AI calls may cost (Amazon Bedrock, Polly, Translate), so a busy demo can't run up a
bill. Every call adds its estimated cost to today's counter in the kv store (swapnet/kv.py); once the day's total
passes KINDRED_AI_DAILY_USD (default $0.10, about $3 a month at most) the calls stop until midnight UTC and the app
falls back to what it does without a model: rule-based answers, English text, the browser's own voice.

Prices are per AWS's public on-demand list for ap-south-1 (rounded up), overridable by environment variable."""
import os
import time

from swapnet import kv

DAILY_USD = float(os.getenv("KINDRED_AI_DAILY_USD", "0.10"))

# USD per million tokens (Bedrock) or characters (Polly, Translate)
PRICES = {
    "bedrock:openai.gpt-oss-120b-1:0": (0.18, 0.72),
    "bedrock:openai.gpt-oss-20b-1:0": (0.09, 0.36),
    "bedrock:default": (1.00, 5.00),
    "polly:standard": float(os.getenv("KINDRED_PRICE_POLLY_STANDARD", "4.0")),
    "polly:neural": float(os.getenv("KINDRED_PRICE_POLLY_NEURAL", "16.0")),
    "translate": float(os.getenv("KINDRED_PRICE_TRANSLATE", "15.0")),
}


class OverBudget(RuntimeError):
    pass


def _key() -> str:
    return "kindred:ai:spend:" + time.strftime("%Y-%m-%d", time.gmtime())


def spent_today() -> float:
    try:
        return kv.number(_key())
    except Exception:
        return 0.0


def check() -> None:
    """Raise OverBudget if today's AI spend has reached the ceiling."""
    if DAILY_USD <= 0:
        raise OverBudget("AI features are switched off (KINDRED_AI_DAILY_USD=0)")
    if spent_today() >= DAILY_USD:
        raise OverBudget(f"today's AI budget (${DAILY_USD:.2f}) is used up; it resets at midnight UTC")


def charge(usd: float) -> float:
    try:
        return kv.incr(_key(), round(usd, 6), ttl=3 * 86400)
    except Exception:
        return 0.0


def tokens(model: str, input_tokens: int, output_tokens: int) -> float:
    pin, pout = PRICES.get(f"bedrock:{model}", PRICES["bedrock:default"])
    usd = (input_tokens * pin + output_tokens * pout) / 1e6
    charge(usd)
    return usd


def chars(service: str, n: int) -> float:
    usd = n * PRICES[service] / 1e6
    charge(usd)
    return usd


def status() -> dict:
    return {"daily_usd": DAILY_USD, "spent_today_usd": round(spent_today(), 4)}
