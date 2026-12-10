"""Sales summaries. Imports pricing from the sibling package when it is on the path."""


def gross_total(lines: list[dict]) -> float:
    return round(sum(line["amount"] for line in lines), 2)


def summary(lines: list[dict]) -> dict:
    return {"count": len(lines), "gross": gross_total(lines)}
