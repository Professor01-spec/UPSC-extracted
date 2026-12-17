"""Read-only price estimates. Never accept an amount supplied by a client."""
from verified_catalog import REVIEWED, HIDDEN


def quote(row, discount=0):
    code = row["code"]
    ref = REVIEWED.get(code, {})
    base = row["price"]
    net = max(1, base-max(0, discount)) if base and discount else base
    extra = None
    if net is not None:
        if 300 <= net < 500:
            extra = 30
        elif 500 <= net <= 1000:
            extra = 50
    return dict(row, list_price=base, price=net, upi_fee=extra,
                description=ref.get("summary", ""), brochure=bool(ref.get("pdf")))


def visible(rows):
    return [r for r in rows if r["code"] not in HIDDEN]
