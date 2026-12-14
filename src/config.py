"""Where a feed lives and what it is called.

The engine holds code only. A feed (config/, data/, archive/, README.md) is a
separate directory: TRAWL_HOME if set, else the current directory. The reusable
workflows set TRAWL_HOME to the calling repository's checkout.
"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(os.environ.get("TRAWL_HOME") or Path.cwd()).resolve()

# The template's profile carries this line until Set up replaces it; runs skip such a feed.
PLACEHOLDER = "<!-- trawl:placeholder -->"

FEED_DEFAULTS = {
    "title": "trawl",
    "description": "New papers screened daily against config/profile.md.",
    "timezone": "UTC",       # the feed's day starts at midnight here
    "language": "en",        # en, or a language name (Finnish, Chinese) for the written lines
}


def load_cfg() -> dict:
    import yaml

    f = ROOT / "config" / "sources.yaml"
    if not f.exists():
        raise SystemExit(f"no {f}: set TRAWL_HOME to the feed's directory, or run from it")
    cfg = yaml.safe_load(f.read_text())
    cfg["feed"] = {**FEED_DEFAULTS, **(cfg.get("feed") or {})}
    return cfg


GRADES = ("core", "high", "medium")


def shown_grades(cfg: dict) -> list[str]:
    """The grades a feed lists, from `show` in sources.yaml; Core and High unless it says otherwise.

    Core and High are always graded and kept; `show` only decides what is listed, so it
    can be changed back and forth. Medium is graded only while `show` includes it.
    """
    show = [g for g in (cfg.get("show") or ["core", "high"]) if g in GRADES]
    return show or ["core", "high"]


def language_text() -> dict:
    """The feed's own wording for its language (config/language.yaml), or {} to use the engine's English."""
    f = ROOT / "config" / "language.yaml"
    if not f.exists():
        return {}
    import yaml
    return yaml.safe_load(f.read_text()) or {}


def is_placeholder() -> bool:
    f = ROOT / "config" / "profile.md"
    return f.exists() and PLACEHOLDER in f.read_text()


def feed() -> dict:
    return load_cfg()["feed"]


def _tz_tables() -> tuple[dict[str, list[str]], dict[str, str]]:
    """({country code: its zones, main first}, {country code: country name}) from the system's tz tables."""
    import zoneinfo

    for d in [Path(p) for p in zoneinfo.TZPATH]:
        if (d / "zone.tab").exists() and (d / "iso3166.tab").exists():
            zone_tab, iso_tab = (d / "zone.tab").read_text(), (d / "iso3166.tab").read_text()
            break
    else:
        try:
            from importlib.resources import files
            base = files("tzdata") / "zoneinfo"
            zone_tab, iso_tab = (base / "zone.tab").read_text(), (base / "iso3166.tab").read_text()
        except Exception:
            return {}, {}
    zones: dict[str, list[str]] = {}
    for line in zone_tab.splitlines():
        parts = line.split("\t")
        if len(parts) >= 3 and not line.startswith("#"):
            zones.setdefault(parts[0], []).append(parts[2])
    names = {}
    for line in iso_tab.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and not line.startswith("#"):
            names[parts[0]] = parts[1]
    return zones, names


COUNTRY_ALIASES = {"uk": "GB", "england": "GB", "scotland": "GB", "wales": "GB", "greatbritain": "GB",
                   "unitedkingdom": "GB", "usa": "US", "us": "US", "america": "US", "unitedstates": "US",
                   "holland": "NL", "southkorea": "KR", "korea": "KR", "russia": "RU", "czechia": "CZ",
                   "vietnam": "VN", "iran": "IR", "taiwan": "TW"}
CITY_ALIASES = {"beijing": "Asia/Shanghai", "delhi": "Asia/Kolkata", "newdelhi": "Asia/Kolkata",
                "mumbai": "Asia/Kolkata", "bangalore": "Asia/Kolkata", "washington": "America/New_York",
                "boston": "America/New_York", "sanfrancisco": "America/Los_Angeles", "seattle": "America/Los_Angeles",
                "bern": "Europe/Zurich", "geneva": "Europe/Zurich", "ottawa": "America/Toronto",
                "canberra": "Australia/Sydney", "wellington": "Pacific/Auckland", "munich": "Europe/Berlin",
                "barcelona": "Europe/Madrid", "milan": "Europe/Rome", "gothenburg": "Europe/Stockholm",
                "turku": "Europe/Helsinki", "espoo": "Europe/Helsinki", "aarhus": "Europe/Copenhagen",
                "oxford": "Europe/London", "edinburgh": "Europe/London",
                "heidelberg": "Europe/Berlin", "hongkong": "Asia/Hong_Kong", "kyoto": "Asia/Tokyo",
                "osaka": "Asia/Tokyo", "seoul": "Asia/Seoul", "shenzhen": "Asia/Shanghai",
                "guangzhou": "Asia/Shanghai", "wuhan": "Asia/Shanghai", "nanjing": "Asia/Shanghai",
                "hangzhou": "Asia/Shanghai"}


def _same_clock(zones: list[str]) -> bool:
    """Whether all the zones keep the same time in winter and in summer (Germany's two do)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    for month in (1, 7):
        t = datetime(2026, month, 15, 12)
        if len({ZoneInfo(z).utcoffset(t) for z in zones}) > 1:
            return False
    return True


def resolve_timezone(text: str) -> tuple[str | None, str, list[str]]:
    """(IANA timezone, how the text was read, suggestions) for what a reader typed.

    Takes an IANA name in any case, a city (Helsinki, new york), a country with one
    timezone (Finland), or a whole-hour offset (UTC+2, GMT-5). A country with several
    timezones, or a name close to several cities, gives suggestions and no timezone.
    """
    import difflib
    import re
    import unicodedata
    from zoneinfo import available_timezones

    raw = (text or "").strip()
    if not raw:
        return None, "", []
    zones = available_timezones()
    if raw in zones:
        return raw, "", []

    def read(tz: str, why: str = "") -> tuple[str, str, list[str]]:
        return tz, f"read “{raw}” as {tz}" + (f" ({why})" if why else ""), []

    key = re.sub(r"\s+", "_", raw).lower()
    low = {z.lower(): z for z in zones}
    if key in low:
        return low[key], "", []
    if key in ("utc", "gmt", "z", "zulu"):
        return read("UTC")
    m = re.fullmatch(r"(?:utc|gmt)?_?([+-])_?(\d{1,2})(?::?(\d{2}))?", key)
    if m:
        hours, minutes = int(m.group(2)), int(m.group(3) or 0)
        if minutes or hours > 14:
            return None, "", []
        if hours == 0:
            return read("UTC")
        # IANA's Etc zones count the other way round: UTC+2 is Etc/GMT-2
        return read(f"Etc/GMT{'-' if m.group(1) == '+' else '+'}{hours}",
                    "a fixed offset with no summer time; a city name follows summer time")

    def plain(s: str) -> str:
        s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
        return re.sub(r"[^a-z0-9]", "", s.lower())

    by_country, country_names = _tz_tables()
    main_zones = {z for zs in by_country.values() for z in zs}
    cities: dict[str, list[str]] = {}
    for z in sorted(zones):
        if "/" in z and not z.startswith(("Etc/", "SystemV/", "posix/", "right/")):
            cities.setdefault(plain(z.split("/")[-1]), []).append(z)
    want = plain(raw.split(",")[0])
    if want in CITY_ALIASES:
        return read(CITY_ALIASES[want])
    if want in cities:
        best = sorted(cities[want], key=lambda z: z not in main_zones)[0]
        return read(best)

    code = COUNTRY_ALIASES.get(want) or (raw.upper() if raw.upper() in by_country and len(raw) == 2 else None)
    if not code:
        for c, name in country_names.items():
            if want in (plain(name), plain(re.sub(r"\(.*?\)", "", name))):
                code = c
                break
    if code and by_country.get(code):
        zs = by_country[code]
        if len(zs) == 1 or _same_clock(zs):
            return read(zs[0])
        from datetime import datetime
        from zoneinfo import ZoneInfo
        clocks, distinct = set(), []                 # one zone per clock: New York, Chicago, Denver, ...
        for z in zs:
            c = tuple(ZoneInfo(z).utcoffset(datetime(2026, m, 15, 12)) for m in (1, 7))
            if c not in clocks:
                clocks.add(c)
                distinct.append(z)
        return None, f"{country_names.get(code, code)} has several timezones", distinct[:6]

    close = difflib.get_close_matches(want, list(cities), n=3, cutoff=0.8)
    if len(close) == 1 or (close and difflib.SequenceMatcher(None, want, close[0]).ratio() >= 0.9
                           and difflib.SequenceMatcher(None, want, close[1]).ratio() < 0.85):
        best = sorted(cities[close[0]], key=lambda z: z not in main_zones)[0]
        return read(best)
    return None, "", [sorted(cities[c], key=lambda z: z not in main_zones)[0] for c in close]


def timezone_error(text: str, why: str, suggest: list[str]) -> str:
    """The message for a timezone that could not be read."""
    msg = f"Could not read the timezone “{text}”" + (f": {why}" if why else "") + "."
    if suggest:
        msg += f" Did you mean {' / '.join(suggest)}?"
    return msg + " Write a city, e.g. Helsinki, or a name such as Europe/Helsinki."
