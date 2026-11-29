#!/usr/bin/env python3
"""Zet het tabblad Overzicht uit whisky_overzicht.xlsx om naar data.json.

Het Excel-bestand blijft de bron. Persoonlijke kolommen zoals
'Past bij smaak' en 'Toelichting smaak' worden bewust weggelaten.
Lege cellen worden null; de tekst 'onbekend' blijft staan zoals in de bron.
Er wordt niets verzonnen of aangevuld.

Optioneel worden productomschrijvingen uit descriptions.json als
'omschrijving', 'omschrijvingBron' en 'afbeelding' meegenomen, en proefnotities
uit notes.json alleen als dat veld in de bron nog leeg is.

Samples van dezelfde whisky in 3 cl en 6 cl worden tot één rij samengevoegd.
Alleen zekere matches (zelfde naam na het weghalen van de samplemaat, plus
dezelfde ABV en leeftijd). Oude id's blijven bereikbaar via 'redirects'.

Onafhankelijke bottelaars worden herkend aan een zekere treffer in naam,
regio of opmerkingFles en als veld 'ib' meegenomen. Er wordt nooit geraden.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import unicodedata
from collections import Counter
from datetime import date
from pathlib import Path

import openpyxl

# Kolommen die niet in de publieke data mogen.
SKIP_COLUMNS = {
    "Past bij smaak",
    "Toelichting smaak",
}

# Excel-kop → JSON-veld.
COLUMN_MAP = {
    "Naam": "naam",
    "Sample beschikbaar": "sampleBeschikbaar",
    "Sample-grootte": "inhoud",
    "Sampleprijs (€)": "prijsSample",
    "Whiskysite-link": "sampleLink",
    "ABV %": "abv",
    "Regio/stijl": "regio",
    "Vattype": "vattype",
    "Ongekoeld gefilterd": "ncf",
    "Kleurstof": "kleurstof",
    "Rookniveau": "rook",
    "Proefnotities kort": "proefnotities",
    "Bron proefnotities": "bronNotities",
    "WB-status": "wbStatus",
    "WB-ID": "wbId",
    "WB-link": "wbLink",
    "WB-score": "score",
    "WB-stemmen": "stemmen",
    "Reden WB-status": "wbReden",
    "Whiskyfun-score": "whiskyfunScore",
    "Whiskyfun-link": "whiskyfunLink",
    "Distiller-score + smaakprofiel": "distillerScore",
    "Distiller-link": "distillerLink",
    "Goedkoopste winkel": "winkel",
    "Flesprijs (€)": "flesPrijs",
    "Flesgrootte": "flesGrootte",
    "Fles-link": "flesLink",
    "Op voorraad": "opVoorraad",
    "Gecontroleerd op": "gecontroleerdOp",
    "Tweede goedkoopste winkel": "tweedeWinkel",
    "Tweede prijs (€)": "tweedePrijs",
    "Tweede link": "tweedeLink",
    "Opmerking fles": "opmerkingFles",
}

NUMBER_FIELDS = {
    "prijsSample",
    "abv",
    "score",
    "flesPrijs",
    "tweedePrijs",
}

INTEGER_FIELDS = {"stemmen"}

AGE_RE = re.compile(
    r"(?i)\b(\d{1,2})\s*(?:years?\s*old|jaar(?:\s*oud)?|yo)\b"
)


def slugify(text):
    """Stabiele, leesbare URL-slug: letters/cijfers en koppeltekens."""
    normalized = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    slug = re.sub(r"[^a-z0-9]+", "-", stripped.lower()).strip("-")
    return slug or "whisky"


def extract_age(name):
    """Leeftijd alleen als die letterlijk in de naam staat, anders weglaten."""
    if not name:
        return None
    match = AGE_RE.search(name)
    if not match:
        return None
    age = int(match.group(1))
    if age < 1 or age > 80:
        return None
    return age


def unique_key(item):
    return "|".join([
        item.get("sampleLink") or "",
        item.get("flesLink") or "",
        item.get("wbId") or "",
        item.get("naam") or "",
        item.get("inhoud") or "",
    ])


def assign_ids(items):
    used = set()
    for item in items:
        base = slugify(item["naam"])
        slug = base
        if slug in used:
            suffix = hashlib.sha1(unique_key(item).encode("utf-8")).hexdigest()[:6]
            slug = "%s-%s" % (base, suffix)
            n = 2
            while slug in used:
                slug = "%s-%s-%s" % (base, suffix, n)
                n += 1
        used.add(slug)
        # id vooraan zetten voor leesbaarheid in ruwe JSON-tools.
        # De berekende slug wint altijd, ook als het item al een oude id had.
        ordered = {"id": slug}
        age = extract_age(item.get("naam"))
        if age is not None:
            ordered["leeftijd"] = age
        ordered.update(item)
        ordered["id"] = slug
        if age is not None:
            ordered["leeftijd"] = age
        item.clear()
        item.update(ordered)


def clean_text(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def clean_number(value, integer=False):
    if value is None or value == "":
        return None
    if isinstance(value, str):
        text = value.strip().replace(",", ".")
        if not text:
            return None
        value = float(text)
    number = float(value)
    if integer:
        return int(round(number))
    if number.is_integer():
        return int(number)
    return number


def row_to_item(header_index, values):
    item = {}
    for excel_name, json_name in COLUMN_MAP.items():
        raw = values[header_index[excel_name]]
        if json_name in INTEGER_FIELDS:
            value = clean_number(raw, integer=True)
        elif json_name in NUMBER_FIELDS:
            value = clean_number(raw)
        else:
            value = clean_text(raw)
            if json_name == "gecontroleerdOp" and raw is not None and not isinstance(raw, str):
                # Datums als 22-11-2026 laten staan zoals in het bestand,
                # of formatteren als die als datum binnenkomen.
                try:
                    value = raw.strftime("%d-%m-%Y")
                except AttributeError:
                    value = clean_text(raw)
        if value is not None:
            item[json_name] = value
    return item


def build(xlsx_path: Path) -> dict:
    workbook = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    if "Overzicht" not in workbook.sheetnames:
        raise SystemExit("Tabblad 'Overzicht' ontbreekt in %s" % xlsx_path)
    sheet = workbook["Overzicht"]
    rows = sheet.iter_rows(values_only=True)
    header = next(rows)
    header = [str(h).strip() if h is not None else "" for h in header]

    missing = [name for name in COLUMN_MAP if name not in header]
    if missing:
        raise SystemExit("Ontbrekende kolommen in Overzicht: %s" % ", ".join(missing))

    unexpected_personal = [name for name in SKIP_COLUMNS if name not in header]
    # Geen fout als ze ontbreken; wel overslaan als ze er wel staan.
    header_index = {name: i for i, name in enumerate(header)}

    items = []
    for values in rows:
        if values is None or all(v is None or str(v).strip() == "" for v in values):
            continue
        naam = clean_text(values[header_index["Naam"]])
        if not naam:
            continue
        items.append(row_to_item(header_index, values))
    workbook.close()

    for item in items:
        if "Past bij smaak" in item or "pastBijSmaak" in item:
            raise SystemExit("Persoonlijke kolom is per ongeluk meegenomen.")

    assign_ids(items)
    ids = [item["id"] for item in items]
    if len(ids) != len(set(ids)):
        raise SystemExit("Dubbele id's bij het genereren van slugs.")

    return {
        "generatedAt": date.today().isoformat(),
        "count": len(items),
        "items": items,
    }


SIZE_TRAIL_RE = re.compile(
    r"(?:[\s\-–—]*(?:\d+(?:[.,]\d+)?\s*cl(?:\s*sample)?|sample|monster|proefmonster))+\s*$",
    re.I,
)
SIZE_VALUE_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*cl", re.I)
UNKNOWN_RE = re.compile(r"^onbekend\b", re.I)
VOLUME_PREAMBLE_RE = re.compile(
    r"^0[.,]0\d\s*ltrs?\.?\s*(?:\d+[.,]?\d*\s*%\s*)?(?:\n+)?",
    re.I,
)
EMPTY_CONTAINER_RE = re.compile(
    r"lege/.empty sample fles|lege sample fles|empty sample bottle",
    re.I,
)
WB_STATUS_RANK = {
    "exact": 4,
    "labelversie": 3,
    "andere versie": 2,
    "nog niet opgezocht": 1,
    "niet van toepassing": 0,
}


def strip_sample_markers(naam):
    """Haal alleen een trailing samplemaat (3 cl, 6 cl, sample) van de naam."""
    text = (naam or "").strip()
    cleaned = SIZE_TRAIL_RE.sub("", text).strip(" -–—")
    return re.sub(r"\s+", " ", cleaned)


def normalize_name_key(naam):
    text = strip_sample_markers(naam).lower()
    text = text.replace("&", "and")
    text = re.sub(r"[“”\"'`]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def parse_sample_size(item):
    """Normalizeer '3 cl' / '3,0 cl' naar een canonieke grootte-string, of None."""
    text = " ".join(part for part in (item.get("inhoud"), item.get("naam")) if part)
    match = SIZE_VALUE_RE.search(text)
    if not match:
        return None
    raw = match.group(1).replace(",", ".")
    value = float(raw)
    if value.is_integer():
        number = str(int(value))
    else:
        number = raw.rstrip("0").rstrip(".") if "." in raw else raw
    return "%s cl" % number


def size_sort_key(inhoud):
    match = SIZE_VALUE_RE.search(inhoud or "")
    if not match:
        return (1, inhoud or "")
    return (0, float(match.group(1).replace(",", ".")))


def is_missing(value):
    if value is None or value == "":
        return True
    if isinstance(value, str) and UNKNOWN_RE.match(value.strip()):
        return True
    return False


def is_empty_container(item):
    reden = (item.get("wbReden") or "").lower()
    if "lege fles" in reden or "geen whisky-sample" in reden:
        return True
    return bool(EMPTY_CONTAINER_RE.search(item.get("naam") or ""))


def group_key(item):
    return (normalize_name_key(item.get("naam")), item.get("abv"), item.get("leeftijd"))


def richness(item):
    score = 0
    for key, value in item.items():
        if key in {"id", "aliases", "samples"}:
            continue
        if not is_missing(value):
            score += 1
    if item.get("afbeelding"):
        score += 3
    if item.get("omschrijving"):
        score += 2
    if item.get("score") is not None:
        score += 2
    if item.get("flesPrijs") is not None:
        score += 2
    if item.get("stemmen"):
        score += item["stemmen"] / 1000.0
    status = (item.get("wbStatus") or "").strip().lower()
    score += WB_STATUS_RANK.get(status, 0) * 0.1
    return score


def pick_value(left, right, field):
    a, b = left.get(field), right.get(field)
    if is_missing(a) and not is_missing(b):
        return b
    if is_missing(b) and not is_missing(a):
        return a
    if field == "omschrijving" and isinstance(a, str) and isinstance(b, str):
        return a if len(a) >= len(b) else b
    if field == "stemmen" and a is not None and b is not None:
        return a if a >= b else b
    if field == "score":
        sa, sb = left.get("stemmen") or 0, right.get("stemmen") or 0
        if sa != sb:
            return a if sa > sb else b
    if field == "wbStatus":
        ra = WB_STATUS_RANK.get(str(a or "").strip().lower(), 0)
        rb = WB_STATUS_RANK.get(str(b or "").strip().lower(), 0)
        return a if ra >= rb else b
    return a if not is_missing(a) else b


def sample_entry(item):
    entry = {}
    inhoud = parse_sample_size(item) or item.get("inhoud")
    if inhoud:
        entry["inhoud"] = inhoud
    if item.get("prijsSample") is not None:
        entry["prijsSample"] = item["prijsSample"]
    if item.get("sampleLink"):
        entry["sampleLink"] = item["sampleLink"]
    if item.get("id"):
        entry["id"] = item["id"]
    if item.get("naam"):
        entry["naam"] = item["naam"]
    return entry


def attach_samples_array(item):
    if item.get("samples"):
        return
    if item.get("sampleBeschikbaar") == "nee" and item.get("prijsSample") is None and not item.get("sampleLink"):
        return
    entry = {}
    if item.get("inhoud"):
        entry["inhoud"] = item["inhoud"]
    if item.get("prijsSample") is not None:
        entry["prijsSample"] = item["prijsSample"]
    if item.get("sampleLink"):
        entry["sampleLink"] = item["sampleLink"]
    if entry:
        item["samples"] = [entry]


def merge_group(rows):
    """Voeg zekere 3 cl/6 cl-rijen samen; behoud de rijkste overige velden."""
    ordered = sorted(rows, key=lambda item: size_sort_key(parse_sample_size(item) or item.get("inhoud") or ""))
    base = max(ordered, key=richness)
    merged = dict(base)
    for other in ordered:
        if other is base:
            continue
        for field in other.keys():
            if field in {"id", "naam", "inhoud", "prijsSample", "sampleLink", "samples", "aliases"}:
                continue
            merged[field] = pick_value(merged, other, field)
            # pick_value uses merged as left, so also fill from other when left is missing
            if is_missing(merged.get(field)) and not is_missing(other.get(field)):
                merged[field] = other[field]
        # paired score/stemmen: if we took the other score, take its stemmen/wb too
    # If scores came from different rows, keep the score of the row with more votes.
    best_scored = max(
        (row for row in ordered if row.get("score") is not None),
        key=lambda row: (row.get("stemmen") or 0, richness(row)),
        default=None,
    )
    if best_scored is not None:
        for field in ("score", "stemmen", "wbStatus", "wbId", "wbLink", "wbReden"):
            if field in best_scored:
                merged[field] = best_scored[field]

    samples = [sample_entry(row) for row in ordered if sample_entry(row)]
    merged["samples"] = samples
    cleaned = strip_sample_markers(base.get("naam") or "")
    if cleaned:
        merged["naam"] = cleaned
    sizes = [s.get("inhoud") for s in samples if s.get("inhoud")]
    if sizes:
        merged["inhoud"] = " / ".join(sizes)
    priced = [s for s in samples if s.get("prijsSample") is not None]
    if priced:
        cheapest = min(priced, key=lambda s: s["prijsSample"])
        merged["prijsSample"] = cheapest["prijsSample"]
        if cheapest.get("sampleLink"):
            merged["sampleLink"] = cheapest["sampleLink"]
    elif "prijsSample" in merged:
        del merged["prijsSample"]
    if any(row.get("sampleBeschikbaar") == "ja" for row in ordered):
        merged["sampleBeschikbaar"] = "ja"
    if merged.get("omschrijving") and len(rows) > 1:
        stripped = VOLUME_PREAMBLE_RE.sub("", merged["omschrijving"], count=1).strip()
        if stripped:
            merged["omschrijving"] = stripped
    merged["aliases"] = [row["id"] for row in ordered if row.get("id")]
    return merged


def classify_group(rows):
    """Alleen zekere 3 cl + 6 cl (of andere verschillende samplematen) samenvoegen."""
    if any(is_empty_container(row) for row in rows):
        return "ambiguous", "lege flesjes of andere verpakking, geen samples van dezelfde whisky"
    sizes = [parse_sample_size(row) for row in rows]
    if any(size is None for size in sizes):
        return "ambiguous", "niet van alle rijen is een samplemaat af te leiden"
    unique = set(sizes)
    if len(unique) == 1:
        return "ambiguous", "zelfde samplemaat, mogelijk dubbele winkel-URL"
    # only merge typical sample sizes, never a 70 cl fles with a sample
    def cl_value(label):
        match = SIZE_VALUE_RE.search(label or "")
        return float(match.group(1).replace(",", ".")) if match else None
    values = [cl_value(size) for size in sizes]
    if any(v is None or v > 20 for v in values):
        return "ambiguous", "minstens één maat lijkt geen sample"
    if len(rows) == 2 and unique <= {"3 cl", "6 cl"}:
        return "merge", "3 cl en 6 cl van dezelfde whisky"
    if len(unique) == len(rows):
        return "merge", "verschillende samplematen van dezelfde whisky"
    return "ambiguous", "meer rijen dan unieke maten"


def merge_sample_sizes(payload):
    """Voeg zekere sample-paren samen en lever een redirects-mapping plus rapport."""
    items = payload["items"]
    groups = {}
    for item in items:
        groups.setdefault(group_key(item), []).append(item)

    merged_for = {}
    ambiguous = []
    merged_pairs = []
    for key, rows in groups.items():
        if len(rows) < 2:
            continue
        decision, reason = classify_group(rows)
        label = strip_sample_markers(rows[0].get("naam") or key[0])
        sizes = [parse_sample_size(row) or row.get("inhoud") or "?" for row in rows]
        info = {
            "naam": label,
            "reden": reason,
            "rijen": [
                {
                    "id": row.get("id"),
                    "naam": row.get("naam"),
                    "inhoud": parse_sample_size(row) or row.get("inhoud"),
                    "prijsSample": row.get("prijsSample"),
                    "sampleLink": row.get("sampleLink"),
                }
                for row in rows
            ],
        }
        if decision == "merge":
            merged_for[id(rows[0])] = (rows, merge_group(rows))
            for extra in rows[1:]:
                merged_for[id(extra)] = None
            merged_pairs.append(info)
        else:
            ambiguous.append(info)

    new_items = []
    for item in items:
        marker = merged_for.get(id(item), "keep")
        if marker == "keep":
            attach_samples_array(item)
            new_items.append(item)
        elif marker is None:
            continue
        else:
            _rows, merged = marker
            new_items.append(merged)

    assign_ids(new_items)
    redirects = {}
    for item in new_items:
        for old_id in item.get("aliases") or []:
            if old_id and old_id != item["id"]:
                redirects[old_id] = item["id"]

    payload["items"] = new_items
    payload["count"] = len(new_items)
    payload["redirects"] = redirects
    return {
        "merged": merged_pairs,
        "ambiguous": ambiguous,
        "before": len(items),
        "after": len(new_items),
    }


def _note_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()).strip()


def merge_notes(items, notes_path: Path) -> int:
    """Voeg proefnotities uit alle bronnen samen (ontdubbeld, bron per stuk bewaard).

    De bestaande notitie blijft de eerste en dus 'proefnotities'. Notities uit
    notes.json (hoofdtekst en extra's) komen erachter. Bij meer dan één notitie
    krijgt de rij een lijst 'notities' [{tekst, bron}].
    """
    if not notes_path or not notes_path.is_file():
        return 0
    data = json.loads(notes_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return 0
    added = 0
    for item in items:
        entry = data.get(item.get("id"))
        if not entry:
            for alias in item.get("aliases") or []:
                entry = data.get(alias)
                if entry:
                    break
        if not entry:
            continue
        pieces = []
        existing = (item.get("proefnotities") or "").strip()
        if existing and existing.lower() != "onbekend":
            pieces.append({"tekst": existing, "bron": item.get("bronNotities") or ""})
        extra_pieces = []
        for rec in [entry] + list(entry.get("extra") or []):
            text = (rec.get("text") or "").strip()
            if text:
                extra_pieces.append({"tekst": text, "bron": rec.get("sourceUrl") or rec.get("source") or ""})
        n_before = len(pieces)
        for piece in extra_pieces:
            key = _note_key(piece["tekst"])
            if not key or any(key in _note_key(p["tekst"]) or _note_key(p["tekst"]) in key for p in pieces):
                continue
            pieces.append(piece)
        if len(pieces) == n_before:
            continue
        item["proefnotities"] = pieces[0]["tekst"]
        if pieces[0]["bron"]:
            item["bronNotities"] = pieces[0]["bron"]
        if len(pieces) > 1:
            item["notities"] = pieces
        added += 1
    return added


# Winkelpagina's en tekst leveren kenmerken; hier alleen samenvoegen met lege velden.
KENMERK_DETAIL_FIELDS = (
    "vatsterkte", "natuurlijkeKleur", "nietKoudgefilterd", "singleCask", "vatNummer",
    "distillatiejaar", "bottelingsjaar", "leeftijdAfgeleid", "ppm", "ppmWaarde", "oplage",
    "firstFill", "refill", "vatSoort", "finishType", "finishDuur",
)


def rook_from_ppm(ppm: float) -> str:
    """Rookschaal uit een genoemd fenolgehalte: tot 2 geen, tot 20 licht, tot 40 medium, daarboven zwaar."""
    if ppm <= 2:
        return "geen"
    if ppm < 20:
        return "licht"
    if ppm < 40:
        return "medium"
    return "zwaar"


def merge_kenmerken(items, path: Path) -> Counter:
    """Voeg kenmerken uit kenmerken.json toe; bestaande velden (ncf, kleurstof, rook) blijven staan."""
    counts: Counter = Counter()
    if not path or not path.is_file():
        return counts
    data = json.loads(path.read_text(encoding="utf-8"))
    for item in items:
        entry = data.get(item.get("id"))
        if not entry:
            for alias in item.get("aliases") or []:
                entry = data.get(alias)
                if entry:
                    break
        if not entry:
            continue
        kenm = {k: entry[k] for k in KENMERK_DETAIL_FIELDS if k in entry}
        if not kenm:
            continue
        item["kenmerken"] = kenm
        for key in kenm:
            counts[key] += 1
        if "nietKoudgefilterd" in kenm and item.get("ncf") in (None, "", "onbekend"):
            item["ncf"] = "ja"
            counts["ncf ingevuld"] += 1
        if "natuurlijkeKleur" in kenm and item.get("kleurstof") in (None, "", "onbekend"):
            item["kleurstof"] = "nee"
            counts["kleurstof ingevuld"] += 1
        if "ppmWaarde" in kenm and item.get("rook") in (None, "", "onbekend"):
            item["rook"] = rook_from_ppm(float(kenm["ppmWaarde"]["w"]))
            item["rookBron"] = "ppm"
            counts["rook ingevuld"] += 1
    return counts


def _cl(label) -> float | None:
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*cl", str(label or ""), re.I)
    return float(m.group(1).replace(",", ".")) if m else None


def derive_price_value(items) -> Counter:
    """Prijs per cl (sample en fles) en een 'waar voor je geld'-indicatie t.o.v. de Whiskybase-score.

    De indicatie vergelijkt prijs per cl met wat bij die score gebruikelijk is (lineaire fit van
    ln(prijs/cl) op score, apart voor flessen en samples) en bestaat alleen als er een score is:
    'scherp' (meer dan 22% onder de lijn), 'prijzig' (meer dan 28% erboven), anders 'marktconform'.
    """
    import math

    counts: Counter = Counter()
    rows = []
    for item in items:
        sample_pcl = None
        samples = item.get("samples") or []
        options = [(s.get("prijsSample"), s.get("inhoud")) for s in samples] or [(item.get("prijsSample"), item.get("inhoud"))]
        for price, size in options:
            cl = _cl(size)
            if price and cl:
                value = round(price / cl, 2)
                sample_pcl = value if sample_pcl is None else min(sample_pcl, value)
        fles_cl = _cl(item.get("flesGrootte"))
        fles_pcl = round(item["flesPrijs"] / fles_cl, 2) if item.get("flesPrijs") and fles_cl else None
        if sample_pcl is not None:
            item["prijsPerClSample"] = sample_pcl
            counts["prijs per cl sample"] += 1
        if fles_pcl is not None:
            item["prijsPerClFles"] = fles_pcl
            counts["prijs per cl fles"] += 1
        if item.get("score") is not None and (fles_pcl or sample_pcl):
            basis = "fles" if fles_pcl else "sample"
            rows.append((item, basis, fles_pcl or sample_pcl))
    for basis in ("fles", "sample"):
        group = [(it, p) for it, b, p in rows if b == basis]
        if len(group) < 30:
            continue
        xs = [float(it["score"]) for it, _ in group]
        ys = [math.log(p) for _, p in group]
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        var = sum((x - mx) ** 2 for x in xs)
        if not var:
            continue
        slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / var
        for (it, p), x, y in zip(group, xs, ys):
            resid = y - (my + slope * (x - mx))
            label = "scherp" if resid < -0.25 else "prijzig" if resid > 0.25 else "marktconform"
            it["waardeVoorGeld"] = label
            it["waardeBasis"] = basis
            counts["waarde " + label] += 1
    return counts


def _field_empty(item: dict, field: str) -> bool:
    val = item.get(field)
    if val is None or val == "":
        return True
    return isinstance(val, str) and val.strip().lower().startswith("onbekend")


def merge_facts(items, facts_path: Path) -> int:
    """Vul alleen lege feiten (leeftijd, abv, vat, regio, inhoud) uit facts.json."""
    if not facts_path or not facts_path.is_file():
        return 0
    data = json.loads(facts_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return 0
    fields = ("leeftijd", "abv", "vattype", "regio", "inhoud", "flesGrootte")
    filled = 0
    for item in items:
        entry = data.get(item.get("id"))
        if not entry:
            for alias in item.get("aliases") or []:
                entry = data.get(alias)
                if entry:
                    break
        if not entry:
            continue
        for field in fields:
            if field not in entry or entry[field] in (None, ""):
                continue
            if field == "inhoud" and not _field_empty(item, "flesGrootte") and _field_empty(item, "inhoud"):
                # inhoud is de samplegrootte; flesGrootte staat al vast
                continue
            if _field_empty(item, field):
                item[field] = entry[field]
                filled += 1
    return filled


def merge_descriptions(items, descriptions_path: Path) -> tuple[int, int]:
    """Voeg letterlijke productomschrijvingen en afbeeldings-URL's toe."""
    if not descriptions_path or not descriptions_path.is_file():
        return 0, 0
    data = json.loads(descriptions_path.read_text(encoding="utf-8"))
    added = 0
    images = 0
    for item in items:
        entry = data.get(item.get("id"))
        if not entry:
            for alias in item.get("aliases") or []:
                entry = data.get(alias)
                if entry:
                    break
        if not entry:
            continue
        text = (entry.get("text") or "").strip()
        if text:
            item["omschrijving"] = text
            if entry.get("sourceUrl"):
                item["omschrijvingBron"] = entry["sourceUrl"]
            added += 1
        stub = (entry.get("stubText") or "").strip()
        if stub:
            item["stubFeiten"] = stub
            if entry.get("stubSourceUrl"):
                item["stubBron"] = entry["stubSourceUrl"]
        image = (entry.get("image") or "").strip()
        if image.startswith("https://"):
            item["afbeelding"] = image
            images += 1
    return added, images



def _price_candidates(item: dict) -> list[dict]:
    """Bestaande winkelprijzen van een rij (cheapest, tweede, flesMeer) als losse regels."""
    out = []
    if item.get("flesPrijs") is not None:
        out.append({
            "winkel": item.get("winkel"),
            "prijs": item["flesPrijs"],
            "link": item.get("flesLink"),
            "voorraad": item.get("opVoorraad"),
            "gecontroleerd": item.get("gecontroleerdOp"),
        })
    if item.get("tweedePrijs") is not None:
        out.append({
            "winkel": item.get("tweedeWinkel"),
            "prijs": item["tweedePrijs"],
            "link": item.get("tweedeLink"),
        })
    for extra in item.get("flesMeer") or []:
        if extra.get("prijs") is not None:
            out.append(dict(extra))
    return out


def merge_flesprijzen(items, prices_path: Path) -> dict:
    """Voeg winkelprijzen uit prijzen.json toe aan de bestaande flesprijs.

    De laagste leverbare prijs wordt flesPrijs (met winkel en link), de
    volgende tweedePrijs en de rest flesMeer. Een nieuwe prijs van dezelfde
    winkel vervangt de oude. Prijzen met een andere flesmaat of zonder link
    tellen niet mee. De datum waarop de prijs is gecontroleerd staat erbij.
    """
    stats = {"voor": 0, "na": 0, "nieuw": 0, "lager": 0, "prijzen": Counter()}
    if not prices_path or not prices_path.is_file():
        return stats
    data = json.loads(prices_path.read_text(encoding="utf-8")).get("items") or {}
    stats["voor"] = sum(1 for it in items if it.get("flesPrijs") is not None)
    for item in items:
        lines = data.get(item.get("id"))
        if not lines:
            for alias in item.get("aliases") or []:
                lines = data.get(alias)
                if lines:
                    break
        if not lines:
            continue
        old_price = item.get("flesPrijs")
        size = item.get("flesGrootte")
        fresh = []
        from sources import is_prijs_of_koop_verboden
        for line in lines:
            if line.get("prijs") is None or not line.get("link") or not line.get("winkel"):
                continue
            if is_prijs_of_koop_verboden(line.get("link") or ""):
                continue
            if size and line.get("grootte") and line["grootte"] != size:
                continue
            fresh.append({k: line.get(k) for k in ("winkel", "prijs", "link", "voorraad", "gecontroleerd", "grootte")})
        if not fresh:
            continue
        fresh_shops = {(l["winkel"] or "").casefold() for l in fresh}
        kept = [
            c for c in _price_candidates(item)
            if (c.get("winkel") or "").casefold() not in fresh_shops
            and not is_prijs_of_koop_verboden(c.get("link") or "")
        ]
        allc = kept + fresh
        # Leverbaar eerst, dan laagste prijs; bij gelijke prijs blijft de bestaande staan.
        allc.sort(key=lambda c: (c.get("voorraad") == "nee", c["prijs"]))
        best = allc[0]
        item["flesPrijs"] = best["prijs"]
        item["winkel"] = best["winkel"]
        item["flesLink"] = best.get("link")
        item["opVoorraad"] = best.get("voorraad") or item.get("opVoorraad")
        item["gecontroleerdOp"] = best.get("gecontroleerd") or item.get("gecontroleerdOp")
        if not item.get("flesGrootte"):
            item["flesGrootte"] = best.get("grootte") or "70 cl"
        for key in ("tweedeWinkel", "tweedePrijs", "tweedeLink"):
            item.pop(key, None)
        item.pop("flesMeer", None)
        if len(allc) > 1:
            second = allc[1]
            item["tweedeWinkel"] = second["winkel"]
            item["tweedePrijs"] = second["prijs"]
            if second.get("link"):
                item["tweedeLink"] = second["link"]
        if len(allc) > 2:
            item["flesMeer"] = [
                {"winkel": c["winkel"], "prijs": c["prijs"], **({"link": c["link"]} if c.get("link") else {})}
                for c in allc[2:]
            ]
        if old_price is None:
            stats["nieuw"] += 1
        elif best["prijs"] < old_price:
            stats["lager"] += 1
        for l in fresh:
            stats["prijzen"][l["winkel"]] += 1
    stats["na"] = sum(1 for it in items if it.get("flesPrijs") is not None)
    return stats


# Eerste zekere match wint. Specifiekere ranges staan vóór ruimere namen.
# Alleen woordgrenzen op ASCII-letters/cijfers; officiële series en
# winkelexclusives worden niet als IB getagd.
IB_RULES: list[tuple[str, str]] = [
    # Signatory Vintage
    (r"signatory(?:\s+vintage)?", "Signatory Vintage"),
    (r"symington'?s?\s+choice", "Signatory Vintage"),
    (r"spirit\s+of\s+scotland", "Signatory Vintage"),
    # Gordon & MacPhail (niet 'Gordon' of 'Discovery' alleen)
    (r"gordon\s*(?:&|and)\s*mac\s*phail", "Gordon & MacPhail"),
    (r"g\s*&\s*m", "Gordon & MacPhail"),
    (r"speymalt", "Gordon & MacPhail"),
    (r"connoisseurs'?\s+choice", "Gordon & MacPhail"),
    # Elixir Distillers-ranges (SMOS vóór 'Malts of Scotland')
    (r"single\s+malts\s+of\s+scotland", "Single Malts of Scotland"),
    (r"malts\s+of\s+scotland", "Malts of Scotland"),
    (r"elixir\s+distillers", "Elixir Distillers"),
    (r"the\s+whisky\s+trail", "Elixir Distillers"),
    (r"elements\s+of\s+islay", "Elements of Islay"),
    (r"port\s+askaig", "Port Askaig"),
    # Douglas Laing
    (r"douglas\s+laing", "Douglas Laing"),
    (r"xtra\s+old\s+particular|\bxop\b", "Douglas Laing"),
    (r"old\s+particular", "Douglas Laing"),
    (r"directors?'?\s+cut", "Douglas Laing"),
    (r"provenance", "Douglas Laing"),
    # Hunter Laing
    (r"hunter\s+laing", "Hunter Laing"),
    (r"hepburn'?s?\s+choice", "Hunter Laing"),
    (r"old\s+malt\s+cask", "Hunter Laing"),
    (r"the\s+first\s+editions?", "Hunter Laing"),
    # Cadenhead
    (r"cadenhead'?s?", "Cadenhead"),
    # Adelphi (alleen het woord Adelphi; niet official Ardnamurchan)
    (r"adelphi", "Adelphi"),
    # Boutique-y
    (r"that\s+boutique-?y(?:\s+whisky(?:\s+co(?:mpany)?)?)?", "That Boutique-y Whisky Co"),
    (r"boutique-?y\s+whisky", "That Boutique-y Whisky Co"),
    # SMWS
    (r"scotch\s+malt\s+whisky\s+society", "SMWS"),
    (r"smws", "SMWS"),
    # Berry Bros
    (r"berry\s+bros(?:thers)?(?:\s*(?:&|and)\s*rudd)?", "Berry Bros & Rudd"),
    # Blackadder + herkenbare series
    (r"blackadder", "Blackadder"),
    (r"peat\s+reek", "Blackadder"),
    (r"red\s+snake", "Blackadder"),
    (r"sherry\s+snake", "Blackadder"),
    (r"ingelred", "Blackadder"),
    # Murray McDavid
    (r"murray\s*mc\s*david", "Murray McDavid"),
    # A.D. Rattray
    (r"a\.?\s*d\.?\s*rattray", "A.D. Rattray"),
    # The Whisky Agency
    (r"(?:the\s+)?whisky\s+agency", "The Whisky Agency"),
    # Thompson Bros
    (r"thompson\s+bros(?:thers)?", "Thompson Bros"),
    # Archives / Whiskybase
    (r"whiskybase\s+(?:exclusive|bottl(?:ing|ings)?)", "Whiskybase"),
    (r"archives", "Archives"),
    # Càrn Mòr (Morrison IB-range; niet Mac Talla)
    (r"c[aàáä]rn[\s\-]*m[oòóö]r", "Càrn Mòr"),
    (r"celebration\s+of\s+the\s+cask", "Càrn Mòr"),
    # Overige herkenbare bottelaars
    (r"infrequent\s+flyers", "Infrequent Flyers"),
    (r"alistair\s+walker", "Infrequent Flyers"),
    (r"lady\s+of\s+the\s+glen", "Lady of the Glen"),
    (r"the\s+maltman", "The Maltman"),
    (r"meadowside", "The Maltman"),
    (r"wemyss(?:\s+malts)?", "Wemyss Malts"),
    (r"first\s+cask", "First Cask"),
    (r"liquid\s+treasures", "Liquid Treasures"),
    (r"living\s+souls", "Living Souls"),
    (r"fragrant\s+drops", "Fragrant Drops"),
    (r"bottle\s+dreams", "Bottle Dreams"),
    (r"watt\s+whisky", "Watt Whisky"),
    (r"hidden\s+spirits", "Hidden Spirits"),
    (r"north\s+star(?:\s+spirits)?", "North Star Spirits"),
    (r"rest\s*(?:&|and)\s*be\s+thankful", "Rest & Be Thankful"),
    (r"samaroli", "Samaroli"),
    (r"wilson\s*(?:&|and)\s*morgan", "Wilson & Morgan"),
    (r"james\s+eadie", "James Eadie"),
    (r"chapter\s+7", "Chapter 7"),
    (r"valinch\s*(?:&|and)\s*mallet", "Valinch & Mallet"),
    (r"ferg\s*(?:&|and)\s*harris", "Ferg & Harris"),
    (r"little\s+brown\s+dog", "Little Brown Dog"),
    (r"carrick\s+spirits", "Carrick Spirits"),
    (r"the\s+duchess", "The Duchess"),
    (r"dr[aàá]m[\s\-]*m[oòó]r", "Dràm Mòr"),
    (r"duncan\s+taylor", "Duncan Taylor"),
    (r"battlehill", "Duncan Taylor"),
    (r"chieftain'?s", "Chieftain's"),
    (r"hart\s+bros(?:thers)?", "Hart Brothers"),
    (r"the\s+single\s+cask", "The Single Cask"),
    (r"cooper'?s?\s+choice", "Cooper's Choice"),
    (r"finn\s+thomson", "Finn Thomson"),
    (r"dram\s*fools?", "Dramfool"),
    (r"the\s+independent\s+selection", "The Independent Selection"),
    (r"the\s+ultimate(?:\s+selection)?", "The Ultimate"),
    (r"whiskydudes", "Whiskydudes"),
    (r"brave\s+new\s+spirits", "Brave New Spirits"),
    (r"silent\s+ambassador", "Silent Ambassador"),
    (r"whisky\s+is\s+the\s+limit", "Whisky Is The Limit"),
    (r"claxton'?s", "Claxton's"),
    (r"goldfinch", "Goldfinch"),
    (r"uncharted\s+whisky(?:\s+company)?", "Uncharted Whisky Company"),
    (r"the\s+whisky\s+mercenary", "The Whisky Mercenary"),
    (r"cask\s+masters", "Cask Masters"),
    (r"cane\s*(?:&|and)\s*grain", "Cane & Grain"),
    (r"whiskynerds", "Whiskynerds"),
    (r"jack\s+wiebers?", "Jack Wiebers"),
    (r"daily\s+dram", "Daily Dram"),
    (r"hogshead\s+(?:indie|imports?)", "Hogshead Imports"),
    (r"artful\s+dodger", "Artful Dodger"),
    (r"single\s+cask\s+nation", "Single Cask Nation"),
    (r"the\s+whisky\s+jury", "The Whisky Jury"),
    (r"sansibar", "Sansibar"),
    (r"decadent\s+drinks", "Decadent Drinks"),
    (r"the\s+warehouse(?:\s+distillery)?", "The Warehouse"),
]

_IB_COMPILED = [
    (re.compile(r"(?<![A-Za-z0-9])(?:" + pat + r")(?![A-Za-z0-9])", re.I), name)
    for pat, name in IB_RULES
]


def detect_ib(item: dict) -> str | None:
    """Geef de canonieke bottelaarsnaam terug bij een zekere treffer, anders None."""
    parts = []
    for key in ("naam", "regio", "opmerkingFles"):
        val = item.get(key)
        if val:
            parts.append(str(val))
    if not parts:
        return None
    hay = " ".join(parts)
    for rx, name in _IB_COMPILED:
        if rx.search(hay):
            return name
    return None



# Speyside (M) is het merk van The Speyside Distillery (Kingussie), niet Macallan.
# Bron: https://www.whiskybase.com/whiskies/brand/90780/about
_SPEYSIDE_M_NAME = re.compile(r"(?i)\bspeyside\s*\(\s*m\s*\)")
_SPEYSIDE_M_WB = re.compile(r"(?i)speyside-m-")
SPEYSIDE_M_REGIO = "Speyside, single malt (Speyside Distillery)"


def apply_ib(items) -> Counter:
    """Zet 'ib' op items met een zekere bottelaarstreffer; laat andere ongemoeid."""
    counts: Counter = Counter()
    for item in items:
        bottler = detect_ib(item)
        if bottler:
            item["ib"] = bottler
            counts[bottler] += 1
        else:
            item.pop("ib", None)
    return counts



def apply_speyside_m(items) -> int:
    """Zet Speyside (M) op Speyside Distillery, niet op Macallan.

    Bron: https://www.whiskybase.com/whiskies/brand/90780/about
    Speyside (M) is een merk van The Speyside Distillery in Kingussie.
    """
    changed = 0
    for item in items:
        naam = item.get("naam") or ""
        link = item.get("wbLink") or ""
        if not (_SPEYSIDE_M_NAME.search(naam) or _SPEYSIDE_M_WB.search(link)):
            continue
        current = (item.get("regio") or "").strip()
        if current != SPEYSIDE_M_REGIO:
            item["regio"] = SPEYSIDE_M_REGIO
            changed += 1
    return changed


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Genereer de site-data uit het tabblad Overzicht van whisky_overzicht.xlsx."
    )
    parser.add_argument(
        "xlsx",
        type=Path,
        nargs="?",
        default=None,
        help="Pad naar whisky_overzicht.xlsx (niet in de repo; bevat persoonlijke kolommen).",
    )
    parser.add_argument(
        "--from-json",
        type=Path,
        default=None,
        help="Bestaande data.json opnieuw publiceren (compacte index, details, thumbs) zonder Excel.",
    )
    parser.add_argument(
        "--skip-thumbs",
        action="store_true",
        help="Bestaande thumbs in assets/thumbs niet opnieuw bouwen.",
    )
    parser.add_argument(
        "--thumb-cache",
        type=Path,
        default=None,
        help="Cache-map voor originele productfoto's (standaard /workspace/whisky_build/imgcache).",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Uitvoerbestand (standaard: data.json naast deze repo-root).",
    )
    parser.add_argument(
        "--descriptions",
        type=Path,
        default=None,
        help="Pad naar descriptions.json (standaard: naast het uitvoerbestand, indien aanwezig).",
    )
    parser.add_argument(
        "--notes",
        type=Path,
        default=None,
        help="Pad naar notes.json (standaard: naast het uitvoerbestand, indien aanwezig).",
    )
    args = parser.parse_args(argv)

    output = args.output
    if output is None:
        output = Path(__file__).resolve().parent.parent / "data.json"
    else:
        output = output.expanduser().resolve()

    added = images = 0
    report = {"merged": [], "ambiguous": [], "before": 0, "after": 0}

    if args.from_json:
        src = args.from_json.expanduser().resolve()
        if not src.is_file():
            raise SystemExit("Bestand niet gevonden: %s" % src)
        payload = json.loads(src.read_text(encoding="utf-8"))
        if "items" not in payload:
            raise SystemExit("Geen items in %s" % src)
        report["before"] = report["after"] = payload.get("count", len(payload["items"]))
        added = sum(1 for it in payload["items"] if it.get("omschrijving"))
        images = sum(1 for it in payload["items"] if it.get("afbeelding"))
    else:
        if args.xlsx is None:
            raise SystemExit("Geef een Excel-bestand of --from-json.")
        xlsx_path = args.xlsx.expanduser().resolve()
        if not xlsx_path.is_file():
            raise SystemExit("Bestand niet gevonden: %s" % xlsx_path)
        payload = build(xlsx_path)
        desc_path = args.descriptions
        if desc_path is None:
            desc_path = output.parent / "descriptions.json"
        else:
            desc_path = desc_path.expanduser().resolve()
        added, images = merge_descriptions(payload["items"], desc_path)
        report = merge_sample_sizes(payload)
        # Na het samenvoegen van 3/6 cl-rijen heeft het nieuwe id soms
        # pas de foto/omschrijving in descriptions.json.
        added, images = merge_descriptions(payload["items"], desc_path)
        notes_path = args.notes
        if notes_path is None:
            notes_path = output.parent / "notes.json"
        else:
            notes_path = notes_path.expanduser().resolve()
        notes_added = merge_notes(payload["items"], notes_path)
        kenm_counts = merge_kenmerken(payload["items"], output.parent / "kenmerken.json")
        if kenm_counts:
            print("Kenmerken: %s" % dict(kenm_counts), file=sys.stderr)
        if notes_added:
            print("Proefnotities aangevuld: %s" % notes_added, file=sys.stderr)
        facts_path = output.parent / "facts.json"
        facts_filled = merge_facts(payload["items"], facts_path)
        if facts_filled:
            print("Feiten aangevuld: %s velden" % facts_filled, file=sys.stderr)

    from sources import strip_foreign_shop_buy_links

    output.parent.mkdir(parents=True, exist_ok=True)

    from export_site import prepare_catalog
    catalog = prepare_catalog(payload["items"])
    payload["items"] = catalog["items"]
    payload["count"] = len(catalog["items"])
    if catalog["redirects"]:
        redirects = dict(payload.get("redirects") or {})
        redirects.update(catalog["redirects"])
        payload["redirects"] = redirects
    if catalog["verwijderd"]:
        print(
            "Geen whisky (niet geëxporteerd): %s"
            % len(catalog["verwijderd"]),
            file=sys.stderr,
        )
        for row in catalog["verwijderd"]:
            print("  - %s [%s]" % (row["naam"], row["reden"]), file=sys.stderr)
    if catalog["omgezet"]:
        print("Als fles opgenomen (geen sample): %s" % len(catalog["omgezet"]), file=sys.stderr)
        for row in catalog["omgezet"]:
            print(
                "  - %s → %s, %s €%s"
                % (row["naam"], row["naar"], row["flesGrootte"], row["flesPrijs"]),
                file=sys.stderr,
            )

    from translate import apply_translations
    tr_stats = apply_translations(payload["items"], output.parent / "data" / "vertalingen.json")
    if tr_stats:
        print("Vertalingen: %s" % dict(tr_stats), file=sys.stderr)

    price_stats = merge_flesprijzen(payload["items"], output.parent / "prijzen.json")
    if price_stats["na"]:
        print(
            "Flesprijzen: %s → %s whisky's met prijs, %s nieuw, %s lager (%s)"
            % (
                price_stats["voor"],
                price_stats["na"],
                price_stats["nieuw"],
                price_stats["lager"],
                ", ".join("%s %s" % kv for kv in price_stats["prijzen"].most_common()),
            ),
            file=sys.stderr,
        )

    value_counts = derive_price_value(payload["items"])
    if value_counts:
        print("Prijs per cl: %s" % dict(value_counts), file=sys.stderr)

    ib_counts = apply_ib(payload["items"])
    if ib_counts:
        top = ", ".join("%s %s" % (name, n) for name, n in ib_counts.most_common(8))
        print(
            "Onafhankelijke bottelingen: %s (%s)"
            % (sum(ib_counts.values()), top),
            file=sys.stderr,
        )


    speyside_m = apply_speyside_m(payload["items"])
    if speyside_m:
        print("Speyside (M): %s items naar Speyside Distillery" % speyside_m, file=sys.stderr)

    dropped_links = strip_foreign_shop_buy_links(payload["items"])
    if dropped_links:
        print("Koop- en prijslinks naar buitenlandse winkels verwijderd: %s" % dropped_links, file=sys.stderr)

    added = sum(1 for it in payload["items"] if it.get("omschrijving"))
    images = sum(1 for it in payload["items"] if it.get("afbeelding"))

    # Volledige payload blijft de bron voor de publicatie; data.json wordt
    # daarna de kleine manifest. Een kopie staat naast de uitvoer als
    # .full-data.json en wordt niet gecommit.
    full_copy = output.parent / ".full-data.json"
    full_copy.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )

    from export_site import export_site
    from thumbs import DEFAULT_CACHE

    cache = args.thumb_cache or DEFAULT_CACHE
    export_site(
        payload,
        output.parent,
        cache_dir=cache,
        skip_thumbs=args.skip_thumbs,
    )

    print(
        "Bron: %s rijen, %s met omschrijving, %s met afbeelding (kopie: %s)"
        % (payload["count"], added, images, full_copy),
        file=sys.stderr,
    )
    if not args.from_json:
        print(
            "Samples samengevoegd: %s paren (%s → %s rijen)"
            % (len(report["merged"]), report["before"], report["after"]),
            file=sys.stderr,
        )
    if report["merged"]:
        for info in report["merged"]:
            sizes = ", ".join(
                "%s%s" % (row.get("inhoud") or "?", (" " + str(row["prijsSample"])) if row.get("prijsSample") is not None else "")
                for row in info["rijen"]
            )
            print("  - %s (%s)" % (info["naam"], sizes), file=sys.stderr)
    if report["ambiguous"]:
        print("Niet samengevoegd (%s groepen):" % len(report["ambiguous"]), file=sys.stderr)
        for info in report["ambiguous"]:
            print("  - %s: %s" % (info["naam"], info["reden"]), file=sys.stderr)
            for row in info["rijen"]:
                print(
                    "      %s | %s | %s | %s"
                    % (row.get("id"), row.get("naam"), row.get("inhoud"), row.get("sampleLink") or ""),
                    file=sys.stderr,
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
