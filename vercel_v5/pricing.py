"""Per-user prices and public batch metadata. Never expose the PDF location."""
from verified_catalog import REVIEWED, HIDDEN


def quote(row, discount=0):
    ref = REVIEWED.get(row["code"], {})
    base = row["price"]
    net = max(1, base-max(0, discount)) if base and discount else base
    extra = None
    if net is not None:
        if 300 <= net < 500:
            extra = 30
        elif 500 <= net <= 1000:
            extra = 50
    docs = [{key: item[key] for key in ("kind","label","pages")}
            for item in ref.get("documents", [])]
    return dict(row, list_price=base, price=net, upi_fee=extra,
                medium=ref.get("medium", row.get("medium","Unknown")),
                match=ref.get("status","custom"), documents=docs,
                description=ref.get("summary", ""), brochure=any(
                    d["kind"] in ("brochure", "combined") for d in docs))


def visible(rows):
    return [r for r in rows if r["code"] not in HIDDEN]
