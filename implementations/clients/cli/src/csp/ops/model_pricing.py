"""Model token prices."""

# Prices in USD per 1M tokens. Verified 2026-04-26 against https://www.anthropic.com/pricing.
# Add new model IDs here when Anthropic releases them; retired aliases are kept for
# historical cost records that reference them.
# Source: BerriAI/litellm@6a1f81b9f8bd, last synced 2026-11-13
PRICING: dict[str, dict[str, float]] = {
    "claude-opus-4-7": {"input": 5.0, "output": 25.0, "cache_read": 0.5},
    "claude-opus-4-6": {"input": 5.0, "output": 25.0, "cache_read": 0.5},
    "claude-sonnet-4-6": {"input": 3.0, "output": 15.0, "cache_read": 0.3},
    "claude-sonnet-4-5-20250929": {"input": 3.0, "output": 15.0, "cache_read": 0.3},
    "claude-haiku-4-5-20251001": {"input": 1.0, "output": 5.0, "cache_read": 0.1},
    "claude-opus-4-8": {"input": 5.0, "output": 25.0, "cache_read": 0.5},
    "claude-fable-5": {"input": 10.0, "output": 50.0, "cache_read": 1.0},
    "claude-sonnet-5": {"input": 2.0, "output": 10.0, "cache_read": 0.2},
    "claude-opus-5": {"input": 5.0, "output": 25.0, "cache_read": 0.5},
    "claude-mythos-5": {"input": 10.0, "output": 50.0, "cache_read": 1.0},
    "claude-fable-5-1": {"input": 10.0, "output": 50.0, "cache_read": 0.25},
    "claude-mythos-5-1": {"input": 10.0, "output": 50.0, "cache_read": 0.25},
    "claude-haiku-5-5": {"input": 0.1, "output": 0.5, "cache_read": 0.01},
    "claude-opus-5-5": {"input": 4.0, "output": 20.0, "cache_read": 0.2},
    "claude-sonnet-5-5": {"input": 2.0, "output": 10.0, "cache_read": 0.1},
    "claude-fable-5-2": {"input": 8.0, "output": 40.0, "cache_read": 0.2},
    "claude-mythos-5-2": {"input": 8.0, "output": 40.0, "cache_read": 0.2},
}
