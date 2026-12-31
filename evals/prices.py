"""What each model costs, typed in by hand from the provider's own price page.

US dollars per million tokens: (going in, coming out, date checked, where). Update the date when you
check again. A model that isn't here shows "not known", never zero. Free tiers cost nothing until the
limit; these are the paid prices, so models can be compared fairly.
"""
PRICES = {
    ("Google", "gemini-3.5-flash-lite"): (0.30, 2.50, "2026-12-31", "ai.google.dev/gemini-api/docs/pricing"),
    ("Google", "gemini-3.1-flash-lite"): (0.25, 1.50, "2026-12-31", "ai.google.dev/gemini-api/docs/pricing"),
    ("Groq", "openai/gpt-oss-20b"): (0.17, 0.36, "2026-12-31", "console.groq.com/docs/models"),
    ("Groq", "openai/gpt-oss-120b"): (0.33, 0.71, "2026-12-31", "console.groq.com/docs/models"),
}


def cost(provider: str, model: str, tokens_in: int, tokens_out: int, done: int) -> tuple[str, str]:
    """Return the cost per 100 replies or calls, and the date the price was checked."""
    if (provider, model) not in PRICES or not done:
        return "not known", "not known"
    price_in, price_out, checked, _ = PRICES[provider, model]
    dollars = (tokens_in * price_in + tokens_out * price_out) / 1_000_000 / done * 100
    return f"${dollars:.3f}", checked
