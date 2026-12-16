#!/usr/bin/env python3
"""Find free-licensed Wikimedia photos for the towns in fest.csv.

Step 1 - find and download candidates (nothing in fest.csv changes):
    python3 fetch_wikimedia_photos.py find data/fest.csv fest_photos --limit 5     # try 5 towns first
    python3 fetch_wikimedia_photos.py find data/fest.csv fest_photos               # then all towns
  -> fest_photos/<code>.jpg  and  fest_photos/photo_candidates.csv (author, license, file page, how it was matched)

Step 2 - LOOK at the photos, delete the ones you don't want from fest_photos/, upload the rest to Cloudinary
         (folder etvx/fest, keep the file names), then:
    python3 fetch_wikimedia_photos.py apply data/fest.csv fest_photos
  -> data/fest_photos.csv with image_url, image_credit, image_license, image_source columns (all rows of a town)

How a town is matched:  osm_id (an OpenStreetMap node) -> its 'wikidata' tag -> Wikidata image (P18)
                        -> otherwise the Spanish/English Wikipedia lead image.
If the node has no wikidata tag, the town is searched by name on Wikidata and accepted only if it lies within 25 km
of your coordinates (marked 'name search' so you can double-check it).
Only CC0, public domain, CC BY and CC BY-SA photos are accepted; flags, coats of arms, maps and logos are skipped.

Needs: pandas, requests   (pip install pandas requests)
"""
import argparse
import html
import math
import re
import time
from pathlib import Path
from urllib.parse import quote, unquote

import pandas as pd
import requests

UA = "ettex-photo-finder/1.0 (https://georod.com/ettex; YOUR_EMAIL@example.com)"   # <- put your e-mail here
CLOUD, FOLDER, TRANSFORM = "zgpzyatq", "", "w_600,f_auto,q_auto"      # FOLDER is "" because the public IDs have no folder (e.g. 1701)
WIDTH = 1000                                                                          # download width in pixels
BAD_NAME = re.compile(r"flag|bandera|escudo|coat[ _-]?of[ _-]?arms|\bmap\b|mapa|locator|location|ubicaci|logo|seal|sello|diagram|\.svg$", re.I)
OK_LICENSE = re.compile(r"^(CC0|Public domain|PD[- ]|CC BY(-SA)?( \d|$))", re.I)      # NC / ND versions do not match
EXT = {"image/jpeg": ".jpg", "image/png": ".png"}
WD, COMMONS = "https://www.wikidata.org/w/api.php", "https://commons.wikimedia.org/w/api.php"
OSM_API = "https://api.openstreetmap.org/api/0.6/nodes.json"                                           # main OSM API (no Overpass needed)
RETRY = {429, 500, 502, 503, 504}

S = requests.Session()
S.headers["User-Agent"] = UA


def request(method, url, **kw):
    """HTTP request that retries when a server is busy (502/503/504/429) or the connection drops."""
    for attempt in range(1, 6):
        try:
            r = S.request(method, url, timeout=120, **kw)
            if r.status_code in RETRY:
                raise requests.HTTPError(f"{r.status_code} from {url.split('/')[2]}", response=r)
            r.raise_for_status()
            return r
        except (requests.ConnectionError, requests.Timeout, requests.HTTPError) as e:
            code = getattr(getattr(e, "response", None), "status_code", None)
            if attempt == 5 or (code and code not in RETRY):
                raise
            wait = 10 * attempt
            print(f"  {e} - waiting {wait}s and retrying ({attempt}/5)")
            time.sleep(wait)


def api(url, method="GET", **kw):
    time.sleep(0.25)                                                                  # be polite to the servers
    return request(method, url, **kw).json()


def download(url):
    time.sleep(0.25)
    return request("GET", url).content


def chunks(seq, n):
    seq = list(seq)
    return [seq[i:i + n] for i in range(0, len(seq), n)]


def haversine(lon1, lat1, lon2, lat2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(a))


def plain(s, n=90):
    s = html.unescape(re.sub(r"<[^>]+>", "", s or ""))
    return re.sub(r"\s+", " ", s).strip()[:n]


def claim(ent, prop):
    c = ent.get("claims", {}).get(prop)
    return c[0]["mainsnak"].get("datavalue", {}).get("value") if c else None


def osm_nodes(ids):
    """Tags of OSM nodes (osm_id values are nodes). If one id is gone or is not a node, the batch is split to find the others."""
    try:
        d = api(OSM_API, params={"nodes": ",".join(ids)})
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code in (404, 410):
            if len(ids) == 1:
                return {}
            mid = len(ids) // 2
            return {**osm_nodes(ids[:mid]), **osm_nodes(ids[mid:])}
        raise
    return {str(el["id"]): el.get("tags", {}) for el in d.get("elements", []) if el.get("type", "node") == "node"}


def osm_tags(ids):
    out = {}
    for ch in chunks(ids, 100):
        out.update(osm_nodes(ch))
    return out


def entities(qids):
    out = {}
    for ch in chunks(sorted(set(qids)), 50):
        d = api(WD, params=dict(action="wbgetentities", ids="|".join(ch), props="claims|sitelinks", format="json"))
        out.update(d.get("entities", {}))
    return out


def search_wikidata(name, lon, lat):
    d = api(WD, params=dict(action="wbsearchentities", search=name, language="es", type="item", limit=5, format="json"))
    ids = [x["id"] for x in d.get("search", [])]
    ents = entities(ids)
    for q in ids:
        c = claim(ents.get(q, {}), "P625")
        if c and haversine(lon, lat, c["longitude"], c["latitude"]) < 25:
            return q
    return None


def wiki_lead(lang, title):                                                            # lead image, only if it lives on Commons
    try:
        d = api(f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/" + quote(title.replace(" ", "_"), safe=""))
    except requests.RequestException:
        return None
    url = (d.get("originalimage") or d.get("thumbnail") or {}).get("source", "")
    if "/wikipedia/commons/" not in url:
        return None
    parts = url.split("/")
    return unquote(parts[-2] if "/thumb/" in url else parts[-1])


def commons_info(names):
    out = {}
    for ch in chunks(sorted(set(names)), 40):
        d = api(COMMONS, params=dict(action="query", titles="|".join("File:" + n for n in ch), prop="imageinfo",
                                     iiprop="url|extmetadata|mime|size", iiurlwidth=WIDTH, format="json", formatversion=2))
        for p in d.get("query", {}).get("pages", []):
            ii = (p.get("imageinfo") or [None])[0]
            if ii:
                out[p["title"][5:].replace("_", " ")] = ii
    return out


def find(csv, outdir, limit=None):
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    df = pd.read_csv(csv, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    towns = df.drop_duplicates("code")[["code", "osm_id", "canton", "province", "lon", "lat"]]
    if limit:
        towns = towns.head(limit)
    tags = osm_tags(towns["osm_id"].tolist())
    qid_of, how = {}, {}
    for t in towns.itertuples():
        q = tags.get(t.osm_id, {}).get("wikidata")
        if q:
            qid_of[t.code], how[t.code] = q, "osm wikidata tag"
        else:
            q = search_wikidata(t.canton, float(t.lon), float(t.lat))
            if q:
                qid_of[t.code], how[t.code] = q, "name search (check!)"
    ents = entities(qid_of.values())
    tw = towns.set_index("code")
    for code in list(qid_of):                                                          # safety: the Wikidata item must be near the town
        c = claim(ents.get(qid_of[code], {}), "P625")
        if c and haversine(float(tw.at[code, "lon"]), float(tw.at[code, "lat"]), c["longitude"], c["latitude"]) > 25:
            how[code] = f"REJECTED: {qid_of.pop(code)} is far from the coordinates"

    cands = {}                                                                         # code -> [(filename, source)]
    for code, q in qid_of.items():
        e, lst = ents.get(q, {}), []
        p18 = claim(e, "P18")
        if p18:
            lst.append((p18, "Wikidata image"))
        for lang in ("es", "en"):
            title = e.get("sitelinks", {}).get(lang + "wiki", {}).get("title")
            f = wiki_lead(lang, title) if title else None
            if f:
                lst.append((f, f"{lang}.wikipedia lead image"))
        cands[code] = [(n.replace("_", " "), s) for n, s in lst]
    info = commons_info(n for lst in cands.values() for n, _ in lst)

    rows = []
    for t in towns.itertuples():
        rec = dict(code=t.code, canton=t.canton, province=t.province, qid=qid_of.get(t.code, ""), matched_by=how.get(t.code, ""),
                   filename="", source="", commons_page="", author="", license="", license_url="", local_file="", status="none")
        for name, src in cands.get(t.code, []):
            ii = info.get(name)
            md = (ii or {}).get("extmetadata", {})
            lic = plain(md.get("LicenseShortName", {}).get("value", ""))
            if BAD_NAME.search(name):
                rec.update(status=f"rejected: flag/map/logo? ({name})")
                continue
            if not ii or ii.get("mime") not in EXT:
                rec.update(status=f"rejected: unsupported file ({name})")
                continue
            if not OK_LICENSE.match(lic):
                rec.update(status=f"rejected: license '{lic}' ({name})")
                continue
            fn = f"{t.code}{EXT[ii['mime']]}"
            (outdir / fn).write_bytes(download(ii.get("thumburl") or ii["url"]))
            rec.update(filename=name, source=src, commons_page=ii.get("descriptionurl", ""), author=plain(md.get("Artist", {}).get("value", "")),
                       license=lic, license_url=md.get("LicenseUrl", {}).get("value", ""), local_file=fn, status="ok")
            break
        rows.append(rec)
        print(f"{t.code} {t.canton:<22} {rec['status']}  {rec['matched_by']}")
    pd.DataFrame(rows).to_csv(outdir / "photo_candidates.csv", index=False, encoding="utf-8-sig")
    ok = sum(r["status"] == "ok" for r in rows)
    print(f"\n{ok} of {len(rows)} towns have a candidate photo. Review the files in {outdir}/ before uploading them.")


def apply(csv, outdir):
    outdir = Path(outdir)
    cand = pd.read_csv(outdir / "photo_candidates.csv", dtype=str, keep_default_na=False)
    cand = cand[cand["status"].eq("ok") & cand["local_file"].map(lambda f: bool(f) and (outdir / f).exists())].set_index("code")
    df = pd.read_csv(csv, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    df = df.drop(columns=[c for c in ("image_url", "image_credit", "image_license", "image_source") if c in df])
    url = lambda c: f"https://res.cloudinary.com/{CLOUD}/image/upload/" + "/".join(p for p in (TRANSFORM, FOLDER, c) if p) if c in cand.index else ""
    df["image_url"] = df["code"].map(url)
    df["image_credit"] = df["code"].map(lambda c: cand.at[c, "author"] if c in cand.index else "")
    df["image_license"] = df["code"].map(lambda c: cand.at[c, "license"] if c in cand.index else "")
    df["image_source"] = df["code"].map(lambda c: cand.at[c, "commons_page"] if c in cand.index else "")
    dst = Path(csv).with_name(Path(csv).stem + "_photos.csv")
    df.to_csv(dst, index=False, encoding="utf-8")
    print(f"{df['code'][df['image_url'] != ''].nunique()} towns have photos -> {dst}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["find", "apply"])
    ap.add_argument("csv")
    ap.add_argument("outdir")
    ap.add_argument("--limit", type=int, help="only the first N towns (for a trial run)")
    a = ap.parse_args()
    find(a.csv, a.outdir, a.limit) if a.step == "find" else apply(a.csv, a.outdir)
