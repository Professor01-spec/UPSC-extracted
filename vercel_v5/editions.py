"""Catalog presentation independent of immutable source names and enrollment IDs."""
import re
from course_seed_data import COURSE_SEED

SEED={row[0]:row for row in COURSE_SEED}
YEAR=re.compile(r"(?<!\d)20(?:2[0-9]|3[0-9])(?:\s*(?:[/|+–-])\s*(?:20)?[23]\d)*(?!\d)")
MONTH=re.compile(r"\b(?:June|December)\s+(?=20\d\d)",re.I)

def edition(name,paths=()):
    seed=SEED.get(name)
    tags=set(seed[5] if seed else ())
    tags.update(p[-1][0] for p in paths if p)
    # Current Affairs was also tagged Foundation by a legacy migration.
    foundation=bool(re.search(r"\bfoundation\b",name,re.I) or
                    ("upsc_foundation" in tags and "upsc_ca" not in tags))
    target="2027–28" if foundation else "2027"
    title=YEAR.sub("",MONTH.sub("",name))
    title=re.sub(r"\(\s*\)|\b(?:both|all)\s+(?=—)|^\s*(?:both|all)\s+"," ",title,flags=re.I)
    title=re.sub(r"\s+[—–|]\s+[—–|]\s+"," — ",title)
    title=re.sub(r"\s+"," ",title).strip(" –—|+/")
    if re.match(r"^20\d\d",name) and paths:
        title=paths[0][-1][1]+" · "+title
    title=title or "Study batch"
    return title,target

def display(name,paths=()):
    title,target=edition(name,paths)
    return f"{title} · Target {target}"
