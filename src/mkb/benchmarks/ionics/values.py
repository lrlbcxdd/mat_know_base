"""Conservative comparison views. Never rewrite a submitted measurement."""
import math
import re
from collections import Counter
from decimal import Decimal, InvalidOperation

FIELDS = ("composition", "temperature", "conductivity")
SUB = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")
SUP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺", "0123456789-+")
NUMBER = r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
ELEMENTS = set("""H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn Ga Ge
As Se Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La Ce Pr Nd Pm Sm Eu Gd Tb Dy Ho
Er Tm Yb Lu Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Po At Rn Fr Ra Ac Th Pa U Np Pu Am Cm Bk Cf Es Fm Md No Lr
Rf Db Sg Bh Hs Mt Ds Rg Cn Nh Fl Mc Lv Ts Og""".split())


def _component(text):
    """Parse one component without reducing empirical ratios or flattening mixtures."""
    tokens = re.findall(r"[A-Z][a-z]?|\d+(?:\.\d+)?|[()]", text)
    if not tokens or "".join(tokens) != text:
        raise ValueError
    stack = [Counter()]
    coefficient = Decimal(tokens[0]) if tokens[0][0].isdigit() else Decimal(1)
    i = int(tokens[0][0].isdigit())
    while i < len(tokens):
        token = tokens[i]
        i += 1
        if token == "(":
            stack.append(Counter())
            continue
        if token == ")" and len(stack) > 1 and stack[-1]:
            group = stack.pop()
        elif token in ELEMENTS:
            group = {token: 1}
        else:
            raise ValueError
        multiplier = Decimal(1)
        if i < len(tokens) and tokens[i][0].isdigit():
            multiplier = Decimal(tokens[i])
            i += 1
        if multiplier <= 0:
            raise ValueError
        for element, count in group.items():
            stack[-1][element] += multiplier * count
    if len(stack) != 1 or not stack[0] or coefficient <= 0:
        raise ValueError
    return coefficient, tuple(sorted(stack[0].items()))


def formula(value):
    if not isinstance(value, str) or len(value) > 512:
        return None
    text = "".join(value.translate(SUB).split()).replace("⋅", "·")
    try:
        return tuple(sorted(_component(c) for c in text.split("·")))
    except (ValueError, InvalidOperation):
        return None


def temperature(value):
    text = "".join(str(value).lower().split()).replace("−", "-")
    if text in {"rt", "室温", "roomtemperature"}:
        return "RT"
    match = re.fullmatch(rf"([+-]?{NUMBER})(°c|℃|k)?", text)
    if match:
        number = Decimal(match[1])
        if number.is_zero() or -100 <= number.adjusted() <= 6:
            number -= Decimal("273.15") if match[2] == "k" else 0
            if number > Decimal("-273.15"):
                return number
    return None


def conductivity(value):
    text = str(value).strip().replace("−", "-").replace("μ", "µ")
    text = re.sub(r"10([⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹]+)", lambda m: "10^" + m[1].translate(SUP), text)
    text = text.replace("⁻¹", "^-1")
    text = re.sub(r"\s*[×x*]\s*10\^\s*", "e", text)
    match = re.fullmatch(rf"\+?({NUMBER})\s*((?:m|µ|u)?S(?:/(?:cm|m)|\s*·?\s*(?:cm|m)\^?-1))?", text)
    if not match:
        return None
    number = Decimal(match[1])
    if number <= 0 or not -300 <= number.adjusted() <= 300:
        return None
    unit = match[2] or "S/cm"
    scale = {"m": -3, "µ": -6, "u": -6}.get(unit[0], 0)
    return number.scaleb(scale if "cm" in unit else scale - 2)


def triple(row):
    return formula(row.get("composition")), temperature(row.get("temperature")), conductivity(row.get("conductivity"))


def diagnostics(rows):
    """Return derived data and reviewer guidance separately from original snapshots."""
    seen, issues, logs = {}, [], []
    for index, row in enumerate(rows, 1):
        key = triple(row)
        value = key[2]
        logs.append(math.log10(float(value)) if value else None)
        errors = [name for name, parsed in zip(FIELDS, key) if parsed is None]
        kind = row.get("conductivity_type")
        total, bulk = (row.get(f"{name}_conductivity") for name in ("total", "bulk"))
        if kind not in ("total", "bulk", "unspecified") or (
            (total is not None and (kind != "total" or conductivity(total) != value))
            or (kind == "total" and total is None)
            or (kind == "bulk" and (bulk is None or conductivity(bulk) != value))
            or (kind == "unspecified" and bulk is not None)
            or (bulk is not None and conductivity(bulk) is None)
        ):
            errors.append("check Total/Bulk and type against source")
        if row.get("value_basis") not in ("measured", "fitted", "interpolated", "extrapolated", "reported_unspecified"):
            errors.append("value_basis")
        if not row.get("source"):
            errors.append("source")
        if None not in key:
            if key in seen:
                errors.append(f"same triple as row {seen[key]}, verify sample conditions before merging")
            seen[key] = index
        if errors:
            issues.append({"row": index, "check": errors})
    return {"issues": issues, "log10_conductivity": logs}
