"""Search the public catalog in English, Hindi or Hinglish."""
import asyncio
import json
import re

import ai
from database import claim_throttle
from pricing import quote
from promotions import CONTACT, analyse, normal

VOCABULARY = {
    "करंट": "current", "समसामयिकी": "current", "समसामयिक": "current", "अफेयर्स": "affairs",
    "प्रीलिम्स": "prelims", "प्रारंभिक": "prelims", "मुख्य": "mains", "वैकल्पिक": "optional",
    "दर्शनशास्त्र": "philosophy", "दर्शन": "philosophy", "राजव्यवस्था": "polity",
    "भूगोल": "geography", "अर्थव्यवस्था": "economy", "गणित": "mathematics",
    "इतिहास": "history", "नीतिशास्त्र": "ethics", "सीसैट": "csat", "हिंदी": "hindi",
    "हिन्दी": "hindi", "अंग्रेजी": "english", "अंग्रेज़ी": "english", "हिंग्लिश": "hinglish",
}
STOP = {"the","ias","upsc","batch","course","for","and","classes","notes","with","specific",
        "preparation","new","other","all","kindly","english","hindi","hinglish","medium","both"}
LANGUAGES = {"hindi", "english", "hinglish"}


def terms(text):
    result = set(normal(CONTACT.sub(" ", text)).split())
    return {VOCABULARY.get(word, word) for word in result if len(word) > 1}


async def rank(words, rows, uid):
    """The provider sees only matched catalog vocabulary and public names."""
    if len(rows) < 2 or not ai.ai_available() or not await claim_throttle(f"rank:{uid}", 30):
        return rows
    known = {r["code"]: r for r in rows}
    request = {"keywords": sorted(words), "candidates": {k: r["source_name"] for k, r in known.items()}}
    try:
        raw = await asyncio.wait_for(ai.call_llm(
            "Sort candidate batch codes by relevance. Return only a JSON array of codes from candidates.",
            [{"role": "user", "content": json.dumps(request, ensure_ascii=False)}],
            max_tokens=140, temperature=0), timeout=6)
        ranked = json.loads(raw)
        if not isinstance(ranked, list):
            return rows
        codes = [k for k in ranked if isinstance(k, str) and k in known]
        return [known[k] for k in dict.fromkeys(codes + list(known))]
    except (TypeError, ValueError, TimeoutError):
        return rows


def budget_limit(query):
    # Only explicit budget or currency expressions qualify. An exam year alone is not a budget.
    amount = r"([0-9]{1,6}(?:,[0-9]{3})?(?:\.[0-9]{1,2})?)"
    unit = r"(?:₹|rs\.?|inr|रु\.?|रुपये|रुपए)"
    query = query.casefold()
    patterns = [rf"(?:budget|under|up to|upto|at most|maximum|max|बजट)\s*(?:of|is|है|में|का|:)?\s*{unit}?\s*{amount}",
                rf"{amount}\s*(?:{unit}\s*)?(?:tak\b|तक|से कम|के अंदर|or less)",
                rf"{unit}\s*{amount}"]
    for pattern in patterns:
        match = re.search(pattern, query)
        if match:
            return float(match.group(1).replace(",", ""))
    return None


async def search(query, rows, uid):
    selected = analyse(query, rows).selected
    keywords = terms(query)
    languages = keywords & LANGUAGES
    query_terms = keywords - STOP
    budget = budget_limit(query)
    prices = {}
    if budget is not None:
        from batches import priced
        prices = {r["id"]:r for r in await priced(rows, uid)}
    catalog_terms = set()
    scores = []
    evidence = set()
    for r in rows:
        topics = terms(" ".join(f"{key} {label}" for path in r["paths"] for key, label in path))
        if budget is not None:
            catalog_terms |= terms(r["source_name"]) | topics
        if selected and r["code"] not in selected:
            continue
        q = prices.get(r["id"]) or quote(r)
        if budget is not None and (q["match"]=="related" or q["price"] is None or q["price"]>budget or q.get("remaining")==0):
            continue
        medium = q["medium"].lower()
        if languages and medium not in languages and not (medium == "both" and languages & {"hindi", "english"}):
            continue
        title = terms(r["source_name"])
        common = (title | topics) & query_terms
        if not selected and budget is None and (not common or (common <= {"2027","2028","2026"} and not languages)):
            continue
        evidence |= common
        score = 3*len(title & query_terms) + len(topics & query_terms)
        scores.append((score, q["match"] == "exact", r))
    scores.sort(key=lambda x: (-x[0], -int(x[1]), x[2]["code"]))
    if budget is not None and not selected and catalog_terms & query_terms:
        scores = [x for x in scores if x[0]]
    ranked = await rank(evidence | languages, [r for _, _, r in scores[:8]], uid)
    return ranked[:5]
