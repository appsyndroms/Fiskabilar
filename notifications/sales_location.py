"""Gemensam visning av annonsens handlare och ort i mejl."""


def sales_location(bil: dict) -> str:
    def text(value):
        value = " ".join(value.split()) if isinstance(value, str) else ""
        return "" if value.casefold() in {"nan", "none", "null"} else value

    dealer, city = text(bil.get("dealer")), text(bil.get("plats"))
    if dealer:
        return "Försäljningsställe: " + " · ".join(v for v in (dealer, city) if v)
    return f"Försäljningsort: {city}" if city else ""
