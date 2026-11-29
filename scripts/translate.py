#!/usr/bin/env python3
"""Vertaal niet-Nederlandse omschrijvingen en proefnotities naar het Nederlands.

Dit is de vaste bouwstap voor taal. De functie `detect_language` herkent
Nederlands, Engels, Duits en Frans. Vertalingen staan in een cachebestand
(standaard data/vertalingen.json), geïndexeerd op de SHA-256 van de
oorspronkelijke tekst, zodat een build reproduceerbaar is:

    { "<hash>": { "lang": "de", "nl": "...", "bron": "...", "vertaaldOp": "2026-11-29" } }

Met de omgevingsvariabele DEEPL_API_KEY kan later een DeepL-vertaling worden
opgevraagd; zonder die sleutel gebruikt de build uitsluitend de cache.
Ontbrekende vertalingen worden niet geëxporteerd en leveren een waarschuwing
op. Zonder sleutel wordt geen vertaal-API aangeroepen of geïnstalleerd.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections import Counter
from datetime import date
from pathlib import Path

try:
    from sources import format_description
except ImportError:
    def format_description(text: str) -> str:
        return text

DEFAULT_CACHE = Path(__file__).resolve().parent.parent / "data" / "vertalingen.json"

# Gesloten-klasse woorden per taal. Whiskytermen (sherry, bourbon, peat) blijven
# erbuiten, omdat die in alle talen voorkomen.
_FUNC = {
    "nl": set(
        """de het een van en in op met is voor naar dat die te als om bij niet
        ook nog uit over maar dan wel deze dit door tot geen wordt zijn of aan
        na werden heeft hebben waar hun meer tot omdat tussen beide tot
        gerijpt jaren fles geuren smaak afdronk neus palet tonen aroma
        eikenhout vanille zoet fruitig rook turf vaten vat botteling
        voorgaande jaargangen rijping achtergrond""".split()
    ),
    "de": set(
        """der die das und ein eine einem einen einer ist mit von den dem des
        im auf sich zu als auch nach bei wird wurden wurde nicht für nur wie
        reifte reifung fässern fässer aromen noten verbindet verbinden etwas
        hintergrund abfüllung jahrgänge jahrgang vierteljahrhundert sorgfältig
        auswählte vermählte gestaltet vorhergehenden durch rücken interessanter
        weise torfrauch eichen vanillenoten""".split()
    ),
    "en": set(
        """the and of in to a with this that from for on is was were by as an
        into its their which has have been or at not but also than more than
        slightly carefully selected matured casks notes aromas finish nose
        palate flavour flavor colour color previous vintages bottled release
        quarter century elegant complex refined""".split()
    ),
    "fr": set(
        """le la les des une un et dans du de en qui que est sont avec pour
        par sur au aux ce cette ces il elle ne pas plus comme dont où
        vieilli fûts arômes nez bouche finale cette""".split()
    ),
}

# Extra markeringen die bijna alleen in die taal voorkomen.
_MARK = {
    "de": re.compile(
        r"(?i)\b(eine|einem|einen|einer|der|die|das|und|ist|mit|von|den|dem|"
        r"des|sich|wird|wurde|wurden|reifte|fässern|fässer|aromen|abfüllung|"
        r"jahrgang|jahrgänge|vierteljahrhundert|gestaltet|vorhergehenden|"
        r"torfrauch|vanillenoten|sorgfältig|auswählte|vermählte)\b"
    ),
    "en": re.compile(
        r"(?i)\b(the|this|that|with|from|than|which|its|their|been|were|"
        r"slightly|carefully|selected|matured|vintages?|quarter|century|"
        r"nose|palate|flavour|flavor|colour|color|finish|aromas?)\b"
    ),
    "fr": re.compile(
        r"(?i)\b(une|les|des|dans|sont|avec|pour|vieilli|fûts?|arômes?|"
        r"cette|ces|bouche|finale|embouteill)\b"
    ),
    "nl": re.compile(
        r"(?i)\b(het|een|van|met|voor|naar|dat|die|gerijpt|jaren|geuren|"
        r"smaak|afdronk|neus|tonen|wordt|werden|heeft|botteling|rijping)\b"
    ),
}

_PREAMBLE_RE = re.compile(
    r"^[\d,\.]+\s*(?:ltr\.?|cl|l|ml)\.?\s*[\d,\.]*\s*%?\s*",
    re.I,
)
_EN_FACT_RE = re.compile(
    r"(?i)\b(?:aged|years?|distilled|bottled|inaugural|release|anniversary|"
    r"edition|1st\s+fill|first\s+fill|matured|cask\s+no|barrique)\b"
)
_WORD_RE = re.compile(r"[A-Za-zÀ-ÿ']+")
_GERMAN_ORTH = re.compile(r"[ßäöüÄÖÜ]")

LANG_LABEL = {"nl": "Nederlands", "en": "Engels", "de": "Duits", "fr": "Frans"}

# DeepL-code voor de brontaal; nooit aanroepen zonder DEEPL_API_KEY.
_DEEPL_LANG = {"en": "EN", "de": "DE", "fr": "FR"}
_DEEPL_URLS = (
    "https://api-free.deepl.com/v2/translate",
    "https://api.deepl.com/v2/translate",
)


def text_hash(text: str) -> str:
    """SHA-256 van de getrimde oorspronkelijke tekst (UTF-8)."""
    return hashlib.sha256((text or "").strip().encode("utf-8")).hexdigest()


def _tokens(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower())


def detect_language(text: str) -> str | None:
    """Geef 'nl', 'en', 'de' of 'fr' terug, of None als de taal niet vaststaat.

    Korte maatregels, productnamen en teksten zonder lopend proza worden niet
    als vreemde taal aangemerkt (None): die mogen blijven staan. Alleen een
    duidelijke treffer in het Engels, Duits of Frans telt als te vertalen.
    """
    raw = (text or "").strip()
    if not raw:
        return None
    body = _PREAMBLE_RE.sub("", raw, count=1).strip()
    words = _tokens(body)
    facts = _EN_FACT_RE.findall(body)
    if len(words) < 8:
        # Korte feitelijke Engelse labels ("Distilled:", "Inaugural Release").
        if len(facts) >= 2:
            return "en"
        return None

    scores = {lang: sum(1 for w in words if w in vocab) for lang, vocab in _FUNC.items()}
    for lang, cre in _MARK.items():
        scores[lang] = scores.get(lang, 0) + len(cre.findall(body))
    if _GERMAN_ORTH.search(body):
        scores["de"] = scores.get("de", 0) + 4

    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    best, best_score = ranked[0]
    second = ranked[1][1]
    if best_score <= 0:
        return None
    if best == "nl" and best_score >= second:
        return "nl"

    # Productnaam of stub: een lidwoord plus "Cask / Sample / %" is nog geen lopende tekst.
    looks_like_title = bool(
        re.search(r"\b\d+(?:[.,]\d+)?\s*%", body)
        and re.search(r"(?i)\b(?:cl|ltr|sample)\b", body)
        and not re.search(r"(?i)\b(?:nose|neus|palate|smaak|finish|afdronk|colour|kleur)\s*:", body)
        and len(facts) < 2
        and len(body) < 160
    )
    if looks_like_title and best_score < 6:
        return None

    if best in {"en", "de", "fr"} and best_score >= 3 and best_score > second:
        return best
    if best in {"en", "de", "fr"} and best_score >= 4 and scores.get("nl", 0) <= 1:
        return best
    if (best == "en" and len(facts) >= 2) or (best == "de" and best_score >= 6):
        return best
    return None


def load_cache(path: Path | None = None) -> dict:
    path = Path(path) if path else DEFAULT_CACHE
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def save_cache(cache: dict, path: Path | None = None) -> None:
    path = Path(path) if path else DEFAULT_CACHE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(cache, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def translate_with_deepl(text: str, source_lang: str, api_key: str) -> str:
    """Roep DeepL aan. Alleen gebruiken als DEEPL_API_KEY is gezet."""
    if not api_key:
        raise RuntimeError("Geen DEEPL_API_KEY; er wordt geen API aangeroepen.")
    payload = {
        "text": [text],
        "target_lang": "NL",
        "source_lang": _DEEPL_LANG.get(source_lang, source_lang.upper()),
    }
    body = json.dumps(payload).encode("utf-8")
    last_error = None
    for url in _DEEPL_URLS:
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Authorization": "DeepL-Auth-Key %s" % api_key,
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            translations = data.get("translations") or []
            if translations and translations[0].get("text"):
                return translations[0]["text"]
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code in (403, 404, 456):
                continue
            raise
    raise RuntimeError("DeepL-vertaling mislukt: %s" % last_error)


def _lookup_or_api(text: str, lang: str, bron: str, cache: dict, api_key: str | None) -> dict | None:
    key = text_hash(text)
    entry = cache.get(key)
    if isinstance(entry, dict) and (entry.get("nl") or "").strip():
        return entry
    if not api_key:
        return None
    nl = translate_with_deepl(text, lang, api_key)
    entry = {
        "lang": lang,
        "nl": nl.strip(),
        "bron": bron or (entry or {}).get("bron") or "",
        "vertaaldOp": date.today().isoformat(),
    }
    cache[key] = entry
    return entry


def _apply_one(text: str, bron: str, cache: dict, api_key: str | None) -> tuple[str | None, str | None, str]:
    """Geef (vertaalde_of_originele_tekst, taalcode_of_None, actie) terug.

    actie is 'nl', 'vertaald', 'overgeslagen' of 'ongewijzigd'.
    Bij overgeslagen is de tekst None: niet exporteren.
    """
    text = (text or "").strip()
    if not text:
        return None, None, "ongewijzigd"
    lang = detect_language(text)
    if lang is None or lang == "nl":
        return text, None, "nl" if lang == "nl" else "ongewijzigd"
    entry = _lookup_or_api(text, lang, bron, cache, api_key)
    if entry and entry.get("nl"):
        return entry["nl"].strip(), entry.get("lang") or lang, "vertaald"
    return None, lang, "overgeslagen"


def apply_translations(
    items: list,
    cache_path: Path | None = None,
    *,
    api_key: str | None = None,
    persist_api: bool = True,
) -> Counter:
    """Zet niet-Nederlandse omschrijvingen en proefnotities om, of laat ze weg.

    Zonder DEEPL_API_KEY wordt alleen de cache gebruikt. Nieuwe DeepL-treffers
    worden terug naar de cache geschreven als persist_api waar is.
    """
    cache_path = Path(cache_path) if cache_path else DEFAULT_CACHE
    cache = load_cache(cache_path)
    if api_key is None:
        api_key = (os.environ.get("DEEPL_API_KEY") or "").strip() or None
    stats = Counter()
    warnings: list[str] = []
    cache_dirty = False
    before = len(cache)

    def handle(item, field, bron_field, flag_field, label):
        nonlocal cache_dirty
        text = (item.get(field) or "").strip()
        if not text:
            return
        bron = (item.get(bron_field) or "").strip()
        new, lang, action = _apply_one(text, bron, cache, api_key)
        stats[action] += 1
        if action == "vertaald":
            item[field] = format_description(new) or new
            if lang:
                item[flag_field] = lang
            stats["vertaald:%s" % (lang or "?")] += 1
            if len(cache) != before:
                cache_dirty = True
        elif action == "overgeslagen":
            item.pop(field, None)
            item.pop(bron_field, None)
            item.pop(flag_field, None)
            warnings.append(
                "%s %s [%s] %s"
                % (
                    label,
                    item.get("id") or item.get("naam") or "?",
                    LANG_LABEL.get(lang or "", lang or "?"),
                    bron or "(geen bron)",
                )
            )

    for item in items:
        handle(item, "omschrijving", "omschrijvingBron", "omschrijvingVertaald", "omschrijving")
        # Meerdere notities: per stuk, zodat een Nederlandse en een buitenlandse
        # notitie naast elkaar kunnen blijven bestaan.
        pieces = item.get("notities")
        if isinstance(pieces, list) and pieces:
            kept = []
            for piece in pieces:
                if not isinstance(piece, dict):
                    kept.append(piece)
                    continue
                tekst = (piece.get("tekst") or "").strip()
                if not tekst:
                    continue
                bron = (piece.get("bron") or "").strip()
                new, lang, action = _apply_one(tekst, bron, cache, api_key)
                stats["notitie:" + action] += 1
                if action == "vertaald":
                    piece = dict(piece)
                    piece["tekst"] = format_description(new) or new
                    if lang:
                        piece["vertaald"] = lang
                    kept.append(piece)
                    stats["vertaald"] += 1
                    stats["vertaald:%s" % (lang or "?")] += 1
                elif action == "overgeslagen":
                    warnings.append(
                        "proefnotitie %s [%s] %s"
                        % (
                            item.get("id") or "?",
                            LANG_LABEL.get(lang or "", lang or "?"),
                            bron or "(geen bron)",
                        )
                    )
                    stats["overgeslagen"] += 1
                else:
                    kept.append(piece)
            item["notities"] = kept
            if kept:
                item["proefnotities"] = kept[0].get("tekst") or ""
                if kept[0].get("bron"):
                    item["bronNotities"] = kept[0]["bron"]
                if kept[0].get("vertaald"):
                    item["notitiesVertaald"] = kept[0]["vertaald"]
                else:
                    item.pop("notitiesVertaald", None)
            else:
                item.pop("proefnotities", None)
                item.pop("bronNotities", None)
                item.pop("notities", None)
                item.pop("notitiesVertaald", None)
        else:
            handle(item, "proefnotities", "bronNotities", "notitiesVertaald", "proefnotitie")

    if persist_api and cache_dirty:
        save_cache(cache, cache_path)

    if warnings:
        print(
            "Niet-Nederlandse tekst zonder vertaling (niet geëxporteerd): %s"
            % len(warnings),
            file=sys.stderr,
        )
        for line in warnings:
            print("  - %s" % line, file=sys.stderr)
    return stats


def _self_check() -> int:
    samples = [
        (
            "Een kwart eeuw rijpte de Laphroaig in ex-bourbonvaten, die de "
            "Master Distiller zorgvuldig selecteerde en samenvoegde.",
            "nl",
        ),
        (
            "Ein Vierteljahrhundert reifte der Laphroaig in Ex-Bourbonfässern, "
            "die der Master Distiller sorgfältig auswählte und vermählte.",
            "de",
        ),
        (
            "Colour: Amber with dark gold highlights. Nose: Complex, yet refined, "
            "delicately peated, with fresh tempting aromas of marmalade.",
            "en",
        ),
        ("Boann Irish Whiskey Single Pot Still Marsala Cask 47% 6 CL Sample", None),
        ("The Whistler Doppelbock Rye Craft Beer Cask Finish 43% 6 CL Sample", None),
        ("0,06 ltr 52,8%\n\nDas Gestohlene Schiff, Part XIII\n\n235 bttls\n\nCask 103A\n\nBourbon Cask", None),
        ("0,06ltr. 46%", None),
        ("57,1% 0,06 ltr\n\nAged 7 Years - 2018\n\nInaugural Release", "en"),
    ]
    failed = 0
    for text, expected in samples:
        got = detect_language(text)
        if got != expected:
            print("FAIL detect %r -> %s (verwacht %s)" % (text[:60], got, expected), file=sys.stderr)
            failed += 1
    return failed


def main(argv=None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Taalcheck en vertaalcache voor whiskyteksten.")
    parser.add_argument("--check", action="store_true", help="Voer de ingebouwde detectietests uit.")
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    args = parser.parse_args(argv)
    if args.check:
        failed = _self_check()
        if failed:
            print("detect_language: %s fouten" % failed, file=sys.stderr)
            return 1
        print("detect_language: alle tests geslaagd")
        return 0
    print("Cache: %s (%s items)" % (args.cache, len(load_cache(args.cache))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
