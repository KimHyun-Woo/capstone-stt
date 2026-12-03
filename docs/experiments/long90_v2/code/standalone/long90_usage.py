"""Vertex HTTP attempt accounting under the standalone experiment's configured rates."""

TOKEN_FIELDS = ("prompt_tokens", "audio_tokens", "text_tokens", "output_tokens", "thoughts_tokens")
BILLED_FIELDS = ("prompt_tokens", "output_tokens", "thoughts_tokens")


def _count(value):
    return value if type(value) is int and value >= 0 else None


def http_attempt(status, body, elapsed_ms, error=None):
    usage = body.get("usageMetadata") if isinstance(body, dict) else None
    attempt = dict.fromkeys(TOKEN_FIELDS)
    attempt.update(http_status=status, elapsed_ms=elapsed_ms, usage_issue=error)
    if not isinstance(usage, dict):
        attempt["usage_issue"] = error or "missing_usage_metadata"
        return attempt
    keys = ("promptTokenCount", "candidatesTokenCount", "thoughtsTokenCount")
    for field, key in zip(BILLED_FIELDS, keys):
        attempt[field] = _count(usage.get(key))
    details = usage.get("promptTokensDetails")
    if isinstance(details, list):
        for item in details:
            if isinstance(item, dict) and item.get("modality") in ("AUDIO", "TEXT"):
                count = _count(item.get("tokenCount"))
                if count is not None:
                    field = item["modality"].lower() + "_tokens"
                    attempt[field] = (attempt[field] or 0) + count

    total = _count(usage.get("totalTokenCount"))
    attempt["total_tokens"] = total
    subtotal = sum(attempt[k] or 0 for k in BILLED_FIELDS)
    # Protobuf JSON may omit zero-valued counters. A matching explicit total
    # proves omitted components are zero; the model's thinking budget cannot.
    if total is not None and total == subtotal:
        for field, key in zip(BILLED_FIELDS, keys):
            if key not in usage:
                attempt[field] = 0
    if any(key in usage and _count(usage[key]) != 0 for key in ("cachedContentTokenCount", "toolUsePromptTokenCount")):
        attempt["usage_issue"] = "unsupported_pricing_category"
    elif "totalTokenCount" in usage and (total is None or total < subtotal):
        attempt["usage_issue"] = "inconsistent_token_total"
    elif any(attempt[k] is None for k in BILLED_FIELDS):
        attempt["usage_issue"] = "incomplete_token_counts"
    elif "totalTokenCount" in usage and total != subtotal:
        attempt["usage_issue"] = "inconsistent_token_total"
    else:
        attempt["usage_issue"] = None
    return attempt


def calc_krw_2026(prompt_tok, out_tok, thk_tok, opts):
    usd = prompt_tok * opts.in_usd_per_1m + (out_tok + thk_tok) * opts.out_usd_per_1m
    return usd * opts.usd_krw / 1_000_000


def cost_summary(attempts, opts, clova_ref_krw, dur_ms):
    unknown = sum(a["usage_issue"] is not None for a in attempts)
    tokens = []
    for key in TOKEN_FIELDS:
        counts = [a[key] for a in attempts if a[key] is not None]
        tokens.append(sum(counts) if counts or not attempts else None)
    # Contradictory totals have no reliable monetary value. Keep their raw
    # counters in the attempt record for inspection.
    usable = [a for a in attempts if a["usage_issue"] not in ("inconsistent_token_total", "unsupported_pricing_category")
              and any(a[k] is not None for k in BILLED_FIELDS)]
    p, o, t = (sum(a[k] or 0 for a in usable) for k in BILLED_FIELDS)
    amount = calc_krw_2026(p, o, t, opts)
    reported = round(amount, 6) if usable or not attempts else None
    ratio = amount / clova_ref_krw * 100
    return {
        "total_api_calls": len(attempts), "unknown_usage_attempts": unknown,
        "cost_status": ("complete" if not unknown else "partial" if usable else "unknown"),
        "tokens_prompt_audio_text_out_thk": tokens,
        "reported_krw_2026": reported, "krw_2026": None if unknown else reported,
        "krw_per_min_2026": round(amount * 60000 / dur_ms, 6) if not unknown and dur_ms else None,
        "krw_2027_ref": None if unknown else round(amount * 2, 6),
        "clova_full_ref_krw": clova_ref_krw,
        "cost_ratio_vs_clova_2026_pct": None if unknown else round(ratio, 2),
        "savings_vs_clova_pct": None if unknown else round(100 - ratio, 2),
    }
