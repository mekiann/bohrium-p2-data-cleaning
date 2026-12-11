#!/usr/bin/env python3
"""Shared helpers for the research-data-cleaning skill. Stdlib only.

Design rules enforced here:
- Original values are never destroyed: every helper returns (value, note)
  or leaves the raw string available to the caller for the change log.
- Missing is classified, never silently filled. A true 0 stays 0.
- Encoding repair is a fixed, auditable map, not a guess.
"""
import csv
import io
import json
import math
import re
import unicodedata
from pathlib import Path

# ---------------------------------------------------------------- missing ---
# class -> exact tokens (case-insensitive, after strip). Order matters:
# check below-detection-limit pattern before generic tokens.
MISSING_LEXICON = {
    "not_detected": ["nd", "n.d.", "n/d", "not detected", "not-detected",
                     "未检出", "未检测", "无检出"],
    "below_detection_limit": ["bdl", "below detection limit", "<lod", "≤lod",
                              "低于检出限", "低于检测限", "<检出限"],
    "not_measured": ["na", "n/a", "n.a.", "not measured", "not applicable",
                     "未测", "未测定", "不适用", "—", "–", "-", "--", "/"],
    "entry_missing": ["", "?", "??", "unknown", "missing", "缺失", "未知",
                      "null", "none", "nan", ".", ".."],
    "invalid_sentinel": ["-999", "-9999", "-999.0", "999", "9999", "99999",
                         "-99", "32767", "-32768"],
}
_TOKEN_TO_CLASS = {}
for _cls, _toks in MISSING_LEXICON.items():
    for _t in _toks:
        _TOKEN_TO_CLASS[_t.lower()] = _cls

_BELOW_LIMIT_RE = re.compile(r"^\s*[<≤]\s*([0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?)\s*$")
_ABOVE_LIMIT_RE = re.compile(r"^\s*[>≥]\s*([0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?)\s*$")


def classify_missing(raw, extra_sentinels=None):
    """Return (missing_class or None, limit_value or None).

    missing_class is one of not_detected / below_detection_limit /
    above_range_limit / not_measured / entry_missing / invalid_sentinel.
    A numeric 0 (or '0', '0.0') is a true value -> (None, None).
    """
    if raw is None:
        return "entry_missing", None
    s = str(raw).strip()
    m = _BELOW_LIMIT_RE.match(s)
    if m:
        return "below_detection_limit", float(m.group(1))
    m = _ABOVE_LIMIT_RE.match(s)
    if m:
        return "above_range_limit", float(m.group(1))
    if extra_sentinels:
        for tok, cls in extra_sentinels.items():
            if s.lower() == str(tok).strip().lower():
                return cls, None
    cls = _TOKEN_TO_CLASS.get(s.lower())
    if cls:
        return cls, None
    return None, None


# --------------------------------------------------------------- encoding ---
# UTF-8 bytes mis-decoded as latin-1/cp1252, then re-saved: the classic
# storage fault in transcribed tables. Fixed map, applied longest-first.
MOJIBAKE_MAP = {
    "Î¼": "µ", "Âµ": "µ", "Î¼g": "µg", "Â°": "°", "â‰¤": "≤", "â‰¥": "≥",
    "â€“": "–", "â€”": "—", "â€™": "'", "â€œ": '"', "â€\u009d": '"',
    "Ã©": "é", "Ã¨": "è", "Ã±": "ñ", "Ã¼": "ü", "Ã¶": "ö", "Ã¤": "ä",
    "Â±": "±", "Ã—": "×", "â†’": "→", "Â ": " ",
}
_MOJIBAKE_KEYS = sorted(MOJIBAKE_MAP, key=len, reverse=True)


def repair_mojibake(s):
    """Return (repaired, [fault descriptions]). Only known patterns."""
    faults = []
    out = s
    for k in _MOJIBAKE_KEYS:
        if k in out:
            faults.append(f"mojibake {k!r}->{MOJIBAKE_MAP[k]!r}")
            out = out.replace(k, MOJIBAKE_MAP[k])
    if "\ufffd" in out:
        faults.append("replacement_char U+FFFD present (unrecoverable bytes)")
    return out, faults


def normalize_text(s):
    """Fullwidth->halfwidth, NBSP->space, collapse whitespace, strip.
    Returns (normalized, changed_bool). Does not change case or digits'
    meaning; fullwidth digits become ASCII digits (same value)."""
    if s is None:
        return "", False
    raw = str(s)
    out = unicodedata.normalize("NFKC", raw)
    out = out.replace("\u00a0", " ").replace("\u3000", " ")
    out = re.sub(r"[ \t]+", " ", out).strip()
    return out, (out != raw)


def normalize_key(s):
    """Key normalization for duplicate detection: text-normalized,
    case-folded, internal spaces removed around separators."""
    out, _ = normalize_text(s)
    out = out.casefold()
    out = re.sub(r"\s*([-_/])\s*", r"\1", out)
    return out


# ---------------------------------------------------------------- numbers ---
_NUM_RE = re.compile(
    r"^\s*([-+]?[0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?)\s*(.*?)\s*$")


def parse_number(raw, decimal_comma=False):
    """Parse a numeric cell that may carry thousands separators, a percent
    sign, a trailing unit, +/- uncertainty, or a range.

    Returns dict: {value, unit_suffix, kind, note} where kind is one of
    number / percent / mean_sd / range / unparseable. value is float|None.
    Nothing is rounded here; precision loss is the caller's to log.
    """
    s, _ = normalize_text(raw)
    if s == "":
        return {"value": None, "unit_suffix": "", "kind": "unparseable",
                "note": "empty"}
    # mean ± sd  (aggregate tables): keep both, value = mean
    m = re.match(r"^([-+]?[0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?)\s*±\s*"
                 r"([0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?)\s*(.*?)$", s)
    if m:
        return {"value": float(m.group(1)), "sd": float(m.group(2)),
                "unit_suffix": m.group(3), "kind": "mean_sd",
                "note": "mean±sd aggregate; sd preserved separately"}
    # range a-b / a~b (only when both sides numeric and no leading sign)
    m = re.match(r"^([0-9]*\.?[0-9]+)\s*[-~–]\s*([0-9]*\.?[0-9]+)\s*(.*?)$", s)
    if m and float(m.group(1)) <= float(m.group(2)):
        return {"value": None, "low": float(m.group(1)),
                "high": float(m.group(2)), "unit_suffix": m.group(3),
                "kind": "range", "note": "range value; not collapsed to a point"}
    t = s
    if decimal_comma and re.match(r"^[-+]?[0-9]+,[0-9]+$", t):
        t = t.replace(",", ".")
    # thousands separators: 1,234.5 or 1 234.5 (space already collapsed)
    t2 = re.sub(r"(?<=\d),(?=\d{3}(\D|$))", "", t)
    t2 = re.sub(r"(?<=\d) (?=\d{3}(\D|$))", "", t2)
    pct = t2.endswith("%")
    if pct:
        t2 = t2[:-1].strip()
    m = _NUM_RE.match(t2)
    if not m:
        return {"value": None, "unit_suffix": "", "kind": "unparseable",
                "note": f"not numeric: {s!r}"}
    val = float(m.group(1))
    note = ""
    if t2 != s:
        note = "thousands separator removed"
    if pct:
        note = (note + "; " if note else "") + "percent sign; value kept as percent-points"
    return {"value": val, "unit_suffix": m.group(2),
            "kind": "percent" if pct else "number", "note": note}


def format_number(v, sig=None):
    """Format without inventing precision: repr-shortest, or fixed sig figs
    only when the dictionary/workorder asks for it."""
    if v is None:
        return ""
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return ""
    if sig:
        return f"{v:.{sig}g}"
    if v == int(v) and abs(v) < 1e15:
        return str(int(v))
    return repr(v)


# ------------------------------------------------------------------- units ---
# factor to canonical unit of the dimension. Affine (temperature) separate.
UNIT_TABLE = {
    "concentration_mass_volume": {  # canonical mg/L
        "mg/l": 1.0, "mg·l-1": 1.0, "µg/ml": 1.0, "μg/ml": 1.0,
        "ug/ml": 1.0, "mcg/ml": 1.0, "µg/l": 0.001, "μg/l": 0.001,
        "ug/l": 0.001, "g/l": 1000.0, "mg/ml": 1000.0, "ng/ml": 0.001,
        "ng/l": 1e-6, "kg/m3": 1000.0, "kg/m³": 1000.0,
    },
    "mass": {"mg": 1.0, "g": 1000.0, "kg": 1e6, "µg": 0.001, "μg": 0.001,
             "ug": 0.001, "ng": 1e-6, "t": 1e9},
    "volume": {"ml": 1.0, "l": 1000.0, "µl": 0.001, "μl": 0.001,
               "ul": 0.001, "m3": 1e6, "m³": 1e6},
    "length": {"mm": 1.0, "cm": 10.0, "m": 1000.0, "km": 1e6,
               "µm": 0.001, "μm": 0.001, "um": 0.001, "nm": 1e-6},
    "pressure": {"kpa": 1.0, "pa": 0.001, "mpa": 1000.0, "bar": 100.0,
                 "mmhg": 0.133322, "atm": 101.325},
    "fraction": {"%": 1.0, "percent": 1.0, "fraction": 100.0,
                 "‰": 0.1, "permil": 0.1},
    "molar_concentration": {"mmol/l": 1.0, "mol/l": 1000.0,
                            "µmol/l": 0.001, "μmol/l": 0.001,
                            "umol/l": 0.001, "nmol/l": 1e-6},
}
CANONICAL = {"concentration_mass_volume": "mg/L", "mass": "mg",
             "volume": "mL", "length": "mm", "pressure": "kPa",
             "fraction": "%", "molar_concentration": "mmol/L"}
_UNIT_INDEX = {}
for _dim, _tab in UNIT_TABLE.items():
    for _u, _f in _tab.items():
        _UNIT_INDEX[_u] = (_dim, _f)


def canonical_unit_key(u):
    s, _ = normalize_text(u)
    s = s.replace("μ", "µ").replace(" ", "")
    return s.casefold()


def convert_unit(value, from_unit, to_unit):
    """Return (converted, factor, dimension) or (None, None, reason).
    Reversible: caller records factor + original in the mapping table.
    Temperature is affine and handled explicitly."""
    f = canonical_unit_key(from_unit)
    t = canonical_unit_key(to_unit)
    if f == t:
        return value, 1.0, "identical"
    temp = {"°c": "c", "℃": "c", "c": "c", "°f": "f", "℉": "f", "f": "f",
            "k": "k", "kelvin": "k"}
    if f in temp and t in temp:
        c = {"c": value, "f": (value - 32) * 5 / 9, "k": value - 273.15}[temp[f]]
        out = {"c": c, "f": c * 9 / 5 + 32, "k": c + 273.15}[temp[t]]
        return out, None, "temperature(affine)"
    if f not in _UNIT_INDEX:
        return None, None, f"unknown source unit {from_unit!r}"
    if t not in _UNIT_INDEX:
        return None, None, f"unknown target unit {to_unit!r}"
    dim_f, fac_f = _UNIT_INDEX[f]
    dim_t, fac_t = _UNIT_INDEX[t]
    if dim_f != dim_t:
        return None, None, f"dimension mismatch {dim_f} vs {dim_t}"
    factor = fac_f / fac_t
    return value * factor, factor, dim_f


# ---------------------------------------------------------------------- IO ---
def read_table(path):
    """Read CSV/TSV/semicolon table with encoding + delimiter detection.
    Returns (rows:list[dict], fieldnames, meta). Never guesses silently:
    meta records encoding tried, delimiter, and any decode faults."""
    p = Path(path)
    raw = p.read_bytes()
    meta = {"path": str(p), "bytes": len(raw), "encoding": None,
            "delimiter": None, "decode_faults": []}
    text = None
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw.decode(enc)
            meta["encoding"] = enc
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw.decode("latin-1")
        meta["encoding"] = "latin-1(fallback,lossy-risk)"
        meta["decode_faults"].append(
            "utf-8/gb18030 decode failed; latin-1 fallback used, "
            "non-ASCII cells need human confirmation")
    if "\ufffd" in text:
        meta["decode_faults"].append(
            f"{text.count(chr(0xfffd))} U+FFFD replacement chars in source")
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
        delim = dialect.delimiter
    except csv.Error:
        delim = "\t" if p.suffix.lower() in (".tsv", ".txt") else ","
    meta["delimiter"] = delim
    reader = csv.DictReader(io.StringIO(text), delimiter=delim)
    fieldnames = [f if f is not None else "" for f in (reader.fieldnames or [])]
    rows = []
    ragged = 0
    for r in reader:
        if None in r and r[None]:
            ragged += 1
        rows.append({k: ("" if v is None else v) for k, v in r.items()
                     if k is not None})
    meta["ragged_rows"] = ragged
    meta["n_rows"] = len(rows)
    meta["n_cols"] = len(fieldnames)
    return rows, fieldnames, meta


def write_csv(path, rows, fieldnames):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fieldnames})


def write_json(path, obj):
    Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def quantiles(vals):
    """Median/IQR/MAD without statistics-module surprises on small n."""
    if not vals:
        return None
    s = sorted(vals)
    n = len(s)

    def q(p):
        if n == 1:
            return s[0]
        pos = p * (n - 1)
        lo, hi = int(math.floor(pos)), int(math.ceil(pos))
        if lo == hi:
            return s[lo]
        return s[lo] + (s[hi] - s[lo]) * (pos - lo)

    med = q(0.5)
    mad = sorted(abs(v - med) for v in s)
    mad_med = mad[n // 2] if n % 2 else (mad[n // 2 - 1] + mad[n // 2]) / 2
    return {"n": n, "min": s[0], "q1": q(0.25), "median": med, "q3": q(0.75),
            "max": s[-1], "iqr": q(0.75) - q(0.25), "mad": mad_med,
            "mean": sum(s) / n}
