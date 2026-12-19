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


async def search(query, rows, uid):
    selected = analyse(query, rows).selected
    if selected:
        return [r for r in rows if r["code"] in selected][:5]
    keywords = terms(query)
    languages = keywords & LANGUAGES
    query_terms = keywords - STOP
    scores = []
    evidence = set()
    for r in rows:
        q = quote(r)
        medium = q["medium"].lower()
        if languages and medium not in languages and not (medium == "both" and languages & {"hindi", "english"}):
            continue
        title = terms(r["source_name"])
        topics = terms(" ".join(label for path in r["paths"] for _, label in path))
        common = (title | topics) & query_terms
        if not common or (common <= {"2027","2028","2026"} and not languages):
            continue
        evidence |= common
        score = 3*len(title & query_terms) + len(topics & query_terms)
        scores.append((score, q["match"] == "exact", r))
    scores.sort(key=lambda x: (-x[0], -int(x[1]), x[2]["code"]))
    ranked = await rank(evidence | languages, [r for _, _, r in scores[:8]], uid)
    return ranked[:5]
