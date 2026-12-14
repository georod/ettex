#!/usr/bin/env python3
"""Sanity checks for fest.csv (or pois.csv). Prints things to REVIEW; it never changes the file.

Usage:  python3 check_data.py data/fest.csv
Needs:  pandas, numpy
"""
import re
import sys
from datetime import date

import numpy as np
import pandas as pd

path = sys.argv[1] if len(sys.argv) > 1 else "../data/fest.csv"
df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
num = lambda c: pd.to_numeric(df[c], errors="coerce") if c in df else pd.Series(np.nan, index=df.index)
town = "code" if "code" in df else "gid"
issues = []


def flag(title, rows, cols):
    rows = list(rows)
    if rows:
        issues.append((title, df.loc[rows, [c for c in cols if c in df]].head(15)))


# 1. Text hygiene: leading/trailing/double spaces, mixed capitalization of the same word
for c in df.columns:
    bad = df.index[df[c].str.contains(r"^\s|\s$|\s{2,}", regex=True)]
    flag(f"Extra spaces in '{c}'", bad, [town, c])
for c in ["conmemoracion", "commemoration", "clima", "climate", "categoria", "category", "province", "provincia", "canton"]:
    if c in df:
        key = df[c].str.lower().str.replace(r"\s+", " ", regex=True).str.strip()
        variants = df.groupby(key)[c].nunique()
        flag(f"Spelling/case variants in '{c}'", df.index[key.isin(variants[variants > 1].index)], [town, c])

# 2. Spanish/English pairs should map one-to-one
for es, en in [("conmemoracion", "commemoration"), ("clima", "climate"), ("categoria", "category")]:
    if es in df and en in df:
        n = df.groupby(df[es].str.strip())[en].nunique()
        flag(f"'{es}' has more than one '{en}'", df.index[df[es].str.strip().isin(n[n > 1].index)], [town, es, en])
        n = df.groupby(df[en].str.strip())[es].nunique()
        flag(f"'{en}' has more than one '{es}'", df.index[df[en].str.strip().isin(n[n > 1].index)], [town, es, en])

# 3. Coordinates inside Ecuador (mainland + Galapagos)
lon, lat = num("lon"), num("lat")
flag("Coordinates missing or outside Ecuador", df.index[~(lon.between(-92.5, -74.5) & lat.between(-5.2, 1.6))], [town, "canton", "lon", "lat"])

# 4. Duplicates and consistency within a town
if "id" in df:
    flag("Duplicate id", df.index[df["id"].duplicated(keep=False)], ["id", town, "canton"])
if "conmemoracion" in df:
    flag("Same town + commemoration listed twice", df.index[df.duplicated([town, "conmemoracion"], keep=False)], [town, "canton", "conmemoracion", "date"])
env = [c for c in ["lon", "lat", "altitude", "code_kg", "mean_temp", "mean_prec"] if c in df]
for c in env:
    n = df.groupby(town)[c].nunique()
    flag(f"Rows of the same town disagree on '{c}'", df.index[df[town].isin(n[n > 1].index)], [town, "canton", c])

# 5. Dates (English 'date' column) and agreement with the Spanish 'fecha'
if "date" in df:
    months = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]
    meses = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]

    def parse(s, names):
        t = s.lower()
        m = next((i + 1 for i, n in enumerate(names) if n in t), None)
        nums = re.findall(r"\d+", t)
        d = next((int(x) for x in nums if len(x) <= 2), None)
        y = next((int(x) for x in nums if len(x) == 4), None)
        return (m, d, y) if m and d and y else None

    en_d = df["date"].map(lambda s: parse(s, months))
    flag("Unreadable 'date'", df.index[en_d.isna()], [town, "canton", "date"])
    flag("Year outside 1500-today", df.index[en_d.map(lambda x: bool(x) and not 1500 <= x[2] <= date.today().year)], [town, "canton", "date"])
    if "fecha" in df:
        es_d = df["fecha"].map(lambda s: parse(s, meses))
        flag("'fecha' and 'date' disagree", df.index[(en_d != es_d) & en_d.notna()], [town, "canton", "fecha", "date"])

# 6. Climate ranges (precipitation in cm, temperature in deg C)
for kind, lo, mid, hi in [("temp", "min_temp", "mean_temp", "max_temp"), ("prec", "min_prec", "mean_prec", "max_prec")]:
    a, b, c = num(lo), num(mid), num(hi)
    flag(f"{kind}: min <= mean <= max violated", df.index[(a > b) | (b > c)], [town, "canton", lo, mid, hi])
flag("Temperature outside -5 to 35 C", df.index[~num("mean_temp").between(-5, 35) & num("mean_temp").notna()], [town, "canton", "mean_temp"])
flag("Precipitation above 100 cm/month (check units)", df.index[num("max_prec") > 100], [town, "canton", "max_prec"])

# 7. Temperature should fall with elevation: flag towns far from the fitted line
alt, t = num("altitude"), num("mean_temp")
ok = alt.notna() & t.notna()
if ok.sum() >= 8:
    slope, icpt = np.polyfit(alt[ok], t[ok], 1)
    res = t - (slope * alt + icpt)
    cut = max(3.0, 3 * 1.4826 * np.nanmedian(np.abs(res[ok] - np.nanmedian(res[ok]))))
    out = df.index[ok & (res.abs() > cut)]
    flag(f"Mean temperature far from the elevation trend (> {cut:.1f} C; trend {slope * 1000:.1f} C per 1000 m)", out, [town, "canton", "altitude", "mean_temp", "code_kg"])

# 8. Koppen code vs temperature (rough rules): A = coolest month >= 18 C; Cfc/Cwc = cold summer
if "code_kg" in df:
    k = df["code_kg"].str.strip()
    flag("Tropical (A) code but coolest month < 18 C", df.index[k.str.startswith("A") & (num("min_temp") < 18)], [town, "canton", "code_kg", "min_temp"])
    flag("Cold-summer code (Cfc/Cwc) but warmest month > 13 C", df.index[k.isin(["Cfc", "Cwc"]) & (num("max_temp") > 13)], [town, "canton", "code_kg", "max_temp", "altitude"])
    flag("Cool code (C/D/E) with very warm mean (> 22 C)", df.index[~k.str.startswith("A") & k.ne("") & (num("mean_temp") > 22)], [town, "canton", "code_kg", "mean_temp"])

# 9. Spanish vs English climate wording (dry winter vs dry summer)
if "clima" in df and "climate" in df:
    dry_es = df["clima"].str.contains("invierno seco", case=False)
    dry_en = df["climate"].str.contains("dry summer", case=False)
    flag("'invierno seco' translated as 'dry summer'", df.index[dry_es & dry_en], ["clima", "climate", "code_kg"])

print(f"{path}: {len(df)} rows, {df[town].nunique()} towns/places\n")
if not issues:
    print("No issues found.")
for title, rows in issues:
    print("== " + title)
    print(rows.to_string())
    print()
