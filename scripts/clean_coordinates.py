#!/usr/bin/env python3
"""Stage 1 - repair and validate the coordinates in the service-provider CSV (nothing is geocoded online yet).

Usage:
    python3 clean_coordinates.py service_providers.csv ../data/fest.csv stage1_out

  service_providers.csv : your file (columns latitud, longitud, provincia, canton, calle_principal, ... as in the sample)
  fest.csv              : used only as a gazetteer of Ecuadorian cantons (canton, province, lon, lat) to standardize the
                          spelling of provincia/canton and to check that a point is near its declared canton
  stage1_out/           : created if needed

Writes
  providers_stage1.csv  all rows + lat_fix, lon_fix (max 5 decimals), coord_status, coord_note, canton_std, province_std, ...
  to_geocode.csv        rows without a usable coordinate, with cleaned street fields, ready for the geocoding stage

coord_status: valid (as given) | repaired (fixed automatically, see coord_note) | suspect (usable but far from the declared
canton - review) | missing (needs geocoding)

Needs: pandas, pyproj   (pip install pandas pyproj)
"""
import math
import re
import sys
import unicodedata
from difflib import SequenceMatcher, get_close_matches
from itertools import product
from pathlib import Path

import pandas as pd
from pyproj import CRS, Transformer

MAINLAND = (-81.2, -5.1, -74.9, 1.5)         # lon_min, lat_min, lon_max, lat_max
GALAPAGOS = (-92.2, -1.6, -89.0, 1.8)
TOL_KM = 120                                 # a point must lie within this distance of its declared canton's reference point
DECIMALS = 5

# Projections found in Ecuadorian data. "TM Quito" is the Quito municipality grid (central meridian -78.5, FN 10,000,000).
PROJECTIONS = {
    "TM Quito": CRS.from_proj4("+proj=tmerc +lat_0=0 +lon_0=-78.5 +k=1.0004584 +x_0=500000 +y_0=10000000 +ellps=GRS80 +units=m +no_defs"),
    "UTM 17S": CRS.from_epsg(32717), "UTM 18S": CRS.from_epsg(32718),
    "UTM 15S": CRS.from_epsg(32715), "UTM 16S": CRS.from_epsg(32716),            # Galapagos
    "UTM 17N": CRS.from_epsg(32617), "UTM 18N": CRS.from_epsg(32618),
    "Web Mercator": CRS.from_epsg(3857),
}
TRANSFORMERS = {k: Transformer.from_crs(v, 4326, always_xy=True) for k, v in PROJECTIONS.items()}
NULLS = {"NULL", "NA", "N/A", "NAN", "NONE", "NIL", "#N/A", "NO DATA", "S/D", "SD", "SIN DATO", "SIN DATOS", "-", "--", "---", "?", "\\N", "."}
PLACEHOLDER = re.compile(r"^(S/?N|S/?C|N/?A|SIN NOMBRE|SIN NUMERO|NINGUN[AO]|NO TIENE|NO EXISTE|PRINCIPAL|(CALLE|VIA|AV\.?|AVENIDA) PRINCIPAL|NORTE|SUR|ESTE|OESTE)$", re.I)


# ------------------------------------------------------------------ numbers
def in_ecuador(lat, lon):
    return any(b[0] <= lon <= b[2] and b[1] <= lat <= b[3] for b in (MAINLAND, GALAPAGOS))


def haversine(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(a))


DMS = re.compile(r"""^\s*([+-]?\d{1,3})\s*[°º*]\s*(\d{1,2})\s*['′’´`*]\s*(\d{1,2}(?:[.,]\d+)?)\s*(?:["″”*']{1,2})?\s*([NSEWOnsewo])?\s*$""")


DMS_DECIMAL_MIN = re.compile(r"""^\s*([+-]?\d{1,3})\s*[\u00b0\u00ba]\s*(\d{1,2})(?:[.,\-](\d+))?\s*['\u2032\u2019\u00b4"\u2033\u201d*`]*\s*(NORTE|SUR|ESTE|OESTE|OE|[NSEWO])?\s*$""", re.I)


def numeric_candidates(raw):
    """Possible numeric readings of one coordinate cell: [(value, note), ...]. Empty list = nothing usable."""
    s = (raw or "").strip().replace("\u00a0", " ").replace("\u2212", "-")
    if not s:
        return []
    m = DMS.match(s)
    if m:
        d, mi, se = int(m.group(1)), int(m.group(2)), float(m.group(3).replace(",", "."))
        v = abs(d) + mi / 60 + se / 3600
        if d < 0 or s.lstrip().startswith("-") or (m.group(4) or "").upper() in ("S", "W", "O"):
            v = -v
        return [(v, "degrees-minutes-seconds converted")]
    m = DMS_DECIMAL_MIN.match(s)                                     # degrees + decimal minutes, e.g. 1\u00b034.1859" SUR / 77\u00b055-0176" OE
    if m:
        mins = float(m.group(2) + "." + (m.group(3) or "0"))
        v = abs(int(m.group(1))) + mins / 60
        if m.group(1).startswith("-") or (m.group(4) or "").upper() in ("S", "SUR", "W", "O", "OE", "OESTE"):
            v = -v
        return [(v, "degrees-decimal minutes converted")]
    hem = re.search(r"([NSEWOnsewo])\s*$", s)
    c = re.sub(r"[^\d,.\-+]", "", s)
    if not re.search(r"\d", c):
        return []
    note = ""
    if "," in c and "." in c:                                       # the last separator is the decimal one
        if c.rfind(",") > c.rfind("."):
            c, note = c.replace(".", "").replace(",", "."), "comma decimal"
        else:
            c = c.replace(",", "")
    elif "," in c:
        if c.count(",") == 1:
            c, note = c.replace(",", "."), "comma decimal"
        else:
            c = c.replace(",", "")
    elif c.count(".") > 1:
        c = c.replace(".", "")
    try:
        v = float(c)
    except ValueError:
        return []
    if v == 0:
        return []
    if hem and hem.group(1).upper() in ("S", "W", "O") and v > 0:
        v = -v
    out = [(v, note)]
    digits = re.sub(r"\D", "", c)
    if "." not in c and len(digits) >= 6:                           # decimal point lost, e.g. 0216127858 -> 0.216127858
        sign = -1 if c.startswith("-") else 1
        for k in (1, 2):
            out.append((sign * float(digits[:k] + "." + digits[k:]), "decimal point restored"))
    return out


# ------------------------------------------------------------------ pair of coordinates
def pair_candidates(lat_raw, lon_raw):
    """[(cost, lat, lon, [notes])] - every plausible reading of the two cells; low cost = fewer assumptions."""
    out = []
    for (a, na), (b, nb) in product(numeric_candidates(lat_raw), numeric_candidates(lon_raw)):
        base = [n for n in (na, nb) if n]
        if abs(a) <= 90 and abs(b) <= 180:
            for sa, sb in product((1, -1), repeat=2):
                notes = base + (["latitude sign flipped"] if sa < 0 else []) + (["longitude sign flipped"] if sb < 0 else [])
                notes = list(dict.fromkeys(notes))                          # each kind of fix is named once
                out.append((len(notes), a * sa, b * sb, notes))
            for sa, sb in product((1, -1), repeat=2):
                notes = list(dict.fromkeys(base + ["latitude and longitude swapped"] + (["sign flipped"] if sa * sb < 0 else [])))
                out.append((len(notes) + 2, b * sb, a * sa, notes))
        if max(abs(a), abs(b)) > 1000:                              # looks like projected meters
            for swapped, (north, east) in ((False, (a, b)), (True, (b, a))):
                for name, tr in TRANSFORMERS.items():
                    x, y = (east, north)
                    lon, lat = tr.transform(x, y)
                    notes = list(dict.fromkeys(base + [f"projected coordinates ({name}) converted"] + (["northing/easting swapped"] if swapped else [])))
                    out.append((len(notes) + 2, lat, lon, notes))
    return out


def choose(lat_raw, lon_raw, ref):
    """ref = (lat, lon) of the declared canton or None. Returns (lat, lon, status, note) or (None, None, 'missing', reason)."""
    la, lo = (lat_raw or "").strip(), (lon_raw or "").strip()
    la, lo = ("" if la.upper() in NULLS else la), ("" if lo.upper() in NULLS else lo)
    both = re.fullmatch(r"\s*(-?\d+[.,]\d+)\s*(-\d+[.,]\d+)\s*", la)           # '-2.89535-78.997' typed into one cell
    if both:
        la, lo = both.group(1), lo or both.group(2)
    if not la and not lo:
        return None, None, "missing", "empty"
    cands = pair_candidates(la, lo)
    if not cands:
        zero = re.fullmatch(r"[0.,\s-]*", la + lo) is not None
        return None, None, "missing", "zero" if zero else f"unreadable: {la[:15]} / {lo[:15]}"
    valid = [c for c in cands if in_ecuador(c[1], c[2])]
    if not valid:
        return None, None, "missing", "outside Ecuador"
    if ref:
        # score = distance to the declared canton + a penalty of 15 km per assumption made (sign flip, swap, projection...)
        scored = sorted(((haversine(c[1], c[2], *ref) + 15 * c[0], haversine(c[1], c[2], *ref), c) for c in valid), key=lambda t: t[0])
        near = [t for t in scored if t[1] <= TOL_KM]
        if near:
            _, d, (cost, lat, lon, notes) = near[0]
            return lat, lon, "repaired" if notes else "valid", "; ".join(notes)
        plain = [t for t in scored if not any(k in n for n in t[2][3] for k in ("sign flipped", "swapped", "projected"))]
        if plain:                                                    # usable as given, but not where the canton says it should be
            _, d, (cost, lat, lon, notes) = plain[0]
            return lat, lon, "suspect", "; ".join(notes + [f"{d:.0f} km from declared canton"])
        return None, None, "missing", "outside declared canton"
    cost, lat, lon, notes = min(valid, key=lambda c: c[0])
    return lat, lon, "repaired" if notes else "valid", "; ".join(notes)


# ------------------------------------------------------------------ names
def nname(s):
    s = re.sub(r"\(.*?\)", " ", s or "")                                  # "(Pillaro, Cab Cantonal)" is dropped
    s = unicodedata.normalize("NFD", s).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\b(canton|provincia)\b", "", s).strip()


def with_short_names(d):
    """'san pedro de pelileo' can also be found as 'pelileo' (only when that short name is unique)."""
    found = {}
    for n, orig in d.items():
        m = re.match(r"^(?:san|santa|santo|santiago)\b.*? de (?!los |las |la |el )(.+)$", n)
        if m:
            found.setdefault(m.group(1), []).append(orig)
    out = dict(d)
    out.update({k: v[0] for k, v in found.items() if k not in d and len(v) == 1})
    return out


def match(name, choices, cutoff=0.82):
    n = nname(name)
    if not n:
        return None, 0.0
    if n in choices:
        return choices[n], 1.0
    close = get_close_matches(n, list(choices), n=1, cutoff=cutoff)
    return (choices[close[0]], SequenceMatcher(None, n, close[0]).ratio()) if close else (None, 0.0)


def clean_street(s):
    s = re.sub(r"\s+", " ", (s or "").strip())
    return "" if s.upper() in NULLS or PLACEHOLDER.match(s.strip(" .")) else s


# ------------------------------------------------------------------ addresses
HOUSE = re.compile(r"\b[A-Za-z]{0,2}\d{1,3}-\d{1,4}\b|\b(?:S/?N|SN)\b|\b(?:LT|LOTE|MZ|SOLAR)\.?\s*[A-Z]?\d+\b|\s\d{1,5}$", re.I)
LANDMARK = re.compile(r"\b(JUNTO|FRENTE|DIAGONAL|CERCA|DETR[AÁ]S|ATR[AÁ]S|A\s*\d+\s*(?:M|MTS|METROS)|KM\.?\s*\d)", re.I)
BLOCK = re.compile(r"\b(MZ|MZA|MANZANA|SOLAR|SL|CDLA|CIUDADELA|URB|URBANIZACI[OÓ]N|C\.C\.|LOCAL|EDIF|EDIFICIO)\b", re.I)
CONNECT = re.compile(r"\s+(?:Y|&|E(?=\s+H?I))\s+", re.I)
ABBREV = [(r"\bAV\.?\s*(?=\d)", "Avenida "), (r"\bAV\.?\s+", "Avenida "), (r"\bAVDA\.?\s*", "Avenida "), (r"\bC\.?\s*(?=\d)", "Calle "),
          (r"\bPJE\.?\s*", "Pasaje "), (r"\bGRAL\.?\s*", "General "), (r"\bMONS\.?\s*", "Monse\u00f1or "), (r"\bDR\.?\s+", "Doctor "),
          (r"\bING\.?\s+", "Ingeniero "), (r"\bCRNL\.?\s+", "Coronel "), (r"\bTTE\.?\s+", "Teniente "), (r"\bSTA\.?\s+", "Santa "),
          (r"\bCDLA\.?\s+", "Ciudadela ")]


def tidy(piece):
    """Remove house numbers, 'S/N', sector words and trailing connectors from one street fragment. Returns (street, house_no)."""
    piece = re.sub(r"\s+", " ", (piece or "").strip(" ,.;-"))
    house = HOUSE.search(piece)
    house_no = house.group(0).strip() if house and re.search(r"\d", house.group(0)) else ""
    piece = HOUSE.sub(" ", piece)
    piece = re.sub(r"\bSECTOR\b.*$", "", piece, flags=re.I)
    piece = re.sub(r"(?<=[A-Za-z])\d$", "", piece.strip())                  # 'ALFARO0' -> 'ALFARO'
    piece = re.sub(r"\s+Y$", "", piece.strip(), flags=re.I)
    return re.sub(r"\s+", " ", piece).strip(" ,.;-"), house_no


def expand_street(name):
    """'AV.11 B/CORDOVA' -> 'Avenida 11 B/CORDOVA'; helps matching against OpenStreetMap names."""
    for pat, rep_ in ABBREV:
        name = re.sub(pat, rep_, name, flags=re.I)
    return re.sub(r"\s+", " ", name).strip()


def valid_street(x):
    return len(re.findall(r"[^\W\d_]", x or "")) >= 3


def same_road(a, b):
    na, nb = (re.sub(r"\b(via|a|de|la|el)\b", " ", nname(v)).split() for v in (a, b))
    return SequenceMatcher(None, " ".join(na), " ".join(nb)).ratio() > 0.8


def kind_of(a, b):
    if valid_street(a) and valid_street(b) and not same_road(a, b):
        return "intersection"
    return "one street" if valid_street(a) or valid_street(b) else "none"


def parse_streets(c1, c2, direccion):
    """Returns dict(street_a, street_b, street_c, house_no, address_kind).
    kinds: intersection | one street | landmark/road | block address | none.  street_c = second cross street after 'ENTRE'."""
    c1, c2, d = clean_street(c1), clean_street(c2), clean_street(direccion)
    out = dict(street_a="", street_b="", street_c="", house_no="", address_kind="none")

    def between(main, rest):
        parts = CONNECT.split(rest, maxsplit=1)
        a, h = tidy(main)
        b = tidy(parts[0])[0]
        c = tidy(parts[1])[0] if len(parts) > 1 else ""
        return a, b, c, h

    text = None
    if c1 and c2:
        if re.match(r"^\s*KM\b", c2, re.I):                                  # 'VIA CERRO GATO' + 'KM 3': a road, not a crossing
            out.update(street_a=tidy(c1)[0], address_kind="landmark/road")
            return out
        if re.match(r"^ENTRE\b", c2, re.I):
            a, b, c, h = between(c1, c2[5:])
        else:
            (a, h), b, c = tidy(c1), tidy(c2)[0], ""
        out.update(street_a=a, street_b=b, street_c=c, house_no=h, address_kind=kind_of(a, b))
        return out
    text = d or c1 or c2
    if not text:
        return out
    m = re.search(r"\bENTRE\b", text, re.I)
    if m and not LANDMARK.search(text[:m.start()]):
        a, b, c, h = between(text[:m.start()], text[m.end():])
        out.update(street_a=a, street_b=b, street_c=c, house_no=h, address_kind=kind_of(a, b))
    elif CONNECT.search(text) and not LANDMARK.search(text) and not (BLOCK.search(text) and "," in text):
        a, b, c, h = between(CONNECT.split(text, maxsplit=1)[0], CONNECT.split(text, maxsplit=1)[1])
        out.update(street_a=a, street_b=b, house_no=h, address_kind=kind_of(a, b))
    elif LANDMARK.search(text):
        out.update(street_a=tidy(text)[0], address_kind="landmark/road")
    elif BLOCK.search(text):
        out.update(street_a=tidy(text)[0], address_kind="block address")
    else:
        a, h = tidy(text)
        out.update(street_a=a, house_no=h, address_kind="one street" if valid_street(a) else "none")
    return out


# ------------------------------------------------------------------ gazetteer (one reference point per canton)
ALIASES = {
    "province": ["province", "provincia", "dpa_despro", "nom_prov", "nombre_provincia", "provincia_nombre", "prov"],
    "canton": ["canton", "cant\u00f3n", "dpa_descan", "nom_canton", "nombre_canton", "canton_nombre", "cant"],
    "lon": ["lon", "long", "lng", "longitude", "longitud", "lon_dd", "coord_x", "x"],
    "lat": ["lat", "latitude", "latitud", "lat_dd", "coord_y", "y"],
}


def load_gazetteer(path):
    """Reads any CSV with province / canton / lon / lat columns (common alternative names, ; or , separators, comma decimals)."""
    for enc in ("utf-8-sig", "latin-1"):
        try:
            g = pd.read_csv(path, dtype=str, keep_default_na=False, sep=None, engine="python", encoding=enc)
            break
        except UnicodeDecodeError:
            continue
    cols = {c.strip().lower(): c for c in g.columns}
    pick = {}
    for key, names in ALIASES.items():
        hit = next((cols[n] for n in names if n in cols), None)
        if hit is None:
            sys.exit(f"Could not find a '{key}' column in {path}.\nColumns found: {list(g.columns)}\nRename one of them to '{key}'.")
        pick[key] = hit
    out = pd.DataFrame({k: g[v].str.strip() for k, v in pick.items()})
    for k in ("lat", "lon"):
        out[k] = out[k].str.replace(",", ".", regex=False)
    num = out[["lat", "lon"]].apply(pd.to_numeric, errors="coerce")
    inside = lambda a, b: sum(in_ecuador(x, y) for x, y in zip(a, b) if pd.notna(x) and pd.notna(y)) / max(len(out), 1)
    if inside(num["lat"], num["lon"]) < 0.9:
        if inside(num["lon"], num["lat"]) >= 0.9:
            out["lat"], out["lon"] = out["lon"], out["lat"]
            print("note: the gazetteer's lat and lon columns were swapped; corrected")
        else:
            sys.exit(f"The gazetteer coordinates do not look like lon/lat degrees in Ecuador (first row: {out.iloc[0]['lon']}, {out.iloc[0]['lat']}).\n"
                     "Please export longitude and latitude in WGS84 degrees.")
    return out[out["canton"] != ""].drop_duplicates(["province", "canton"])


# ------------------------------------------------------------------ main
def main(csv, gaz_csv, outdir):
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    df = pd.read_csv(csv, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    gaz = load_gazetteer(gaz_csv)
    print(f"gazetteer: {len(gaz)} cantons in {gaz['province'].nunique()} provinces" +
          ("  <- Ecuador has 221 cantons in 24 provinces; names missing here skip the canton check" if len(gaz) < 200 else ""))
    provinces = {nname(p): p for p in gaz["province"].unique()}
    cantons_by_prov = {p: with_short_names({nname(c): c for c in gaz.loc[gaz["province"] == p, "canton"]}) for p in gaz["province"].unique()}
    all_cantons = with_short_names({nname(c): c for c in gaz["canton"]})
    ref = {(r.province, r.canton): (float(r.lat), float(r.lon)) for r in gaz.itertuples()}

    res = []
    for r in df.itertuples():
        prov, _ = match(r.provincia, provinces)
        canton, score = match(r.canton, cantons_by_prov.get(prov, {}) or all_cantons)
        if canton is None and prov:                                  # province may be wrong: try every canton
            canton, score = match(r.canton, all_cantons)
            if canton:
                prov = gaz.loc[gaz["canton"] == canton, "province"].iloc[0]
        lat, lon, status, note = choose(r.latitud, r.longitud, ref.get((prov, canton)))
        d = haversine(lat, lon, *ref[(prov, canton)]) if lat is not None and (prov, canton) in ref else None
        res.append(dict(province_std=prov or "", canton_std=canton or "", canton_score=round(score, 2),
                        lat_fix=round(lat, DECIMALS) if lat is not None else "", lon_fix=round(lon, DECIMALS) if lon is not None else "",
                        coord_status=status, coord_note=note, dist_canton_km=round(d) if d is not None else ""))
    out = pd.concat([df, pd.DataFrame(res, index=df.index)], axis=1)
    key = out["lat_fix"].astype(str) + "," + out["lon_fix"].astype(str)
    out["dup_count"] = key.map(key.value_counts()).where(out["lat_fix"] != "", "")
    out["calle1"] = out["calle_principal"].map(clean_street)
    out["calle2"] = out["interseccion"].map(clean_street)
    out.to_csv(outdir / "providers_stage1.csv", index=False, encoding="utf-8")

    todo = out[out["coord_status"] == "missing"].copy()
    todo["direccion"] = todo["direccion"].map(clean_street)
    parsed = pd.DataFrame([parse_streets(r.calle1, r.calle2, r.direccion) for r in todo.itertuples()], index=todo.index)
    todo = pd.concat([todo, parsed], axis=1)
    todo["geocode_route"] = todo["address_kind"].replace("none", "name only")
    cols = ["serial_id", "nombre", "actividad", "province_std", "canton_std", "provincia", "canton", "parroquia", "calle1", "calle2",
            "direccion", "street_a", "street_b", "street_c", "house_no", "geocode_route", "coord_note"]
    todo[cols].to_csv(outdir / "to_geocode.csv", index=False, encoding="utf-8")

    flag = out["coord_status"].eq("suspect") | out["coord_note"].str.startswith("outside") | out["dup_count"].apply(lambda v: v != "" and int(v) >= 5)
    out.loc[flag, ["serial_id", "nombre", "provincia", "canton", "latitud", "longitud", "lat_fix", "lon_fix", "coord_status",
                   "coord_note", "dup_count"]].to_csv(outdir / "review.csv", index=False, encoding="utf-8")
    n = len(out)
    print(f"{n} records\n\ncoordinate status:")
    print(out["coord_status"].value_counts().to_string())
    print("\nwhat was repaired:")
    notes = out.loc[out["coord_status"].isin(["repaired", "suspect"]), "coord_note"].str.split("; ").explode().str.replace(r"\d+ km from declared canton", "far from declared canton", regex=True)
    print(notes.value_counts().to_string() if len(notes) else "  nothing")
    print("\nwhy records are missing:")
    print(todo["coord_note"].str.replace(r"unreadable.*", "unreadable text", regex=True).value_counts().to_string())
    bad = out[out["coord_note"].str.startswith("unreadable")]
    if len(bad):
        print("\nmost common unreadable latitud / longitud values (are these 'no value' markers?):")
        print(bad.groupby(["latitud", "longitud"]).size().sort_values(ascending=False).head(12).to_string())
    print("\nbest geocoding route for the missing ones:")
    print(todo["geocode_route"].value_counts().to_string())
    unmatched = out.loc[out["canton_std"] == "", "canton"].value_counts()
    print(f"\ncanton names not matched to the gazetteer: {int(unmatched.sum())} records ({len(unmatched)} different spellings)")
    print(unmatched.head(15).to_string())
    shared = out[out["dup_count"].apply(lambda v: v != "" and int(v) >= 5)]
    print(f"\nrecords sharing one identical coordinate with 4+ others (possible centroid placeholders): {len(shared)}")
    print(f"\n{int(flag.sum())} records to look at are listed in review.csv")
    print(f"files written to {outdir}/")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(*sys.argv[1:])
