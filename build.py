"""Construit playlist.m3u : chaînes arabes, françaises et marocaines, classées par thème."""
import csv
import io
import os
import re
from concurrent.futures import ThreadPoolExecutor

import requests

RAW = "https://raw.githubusercontent.com/iptv-org"
# L'ordre compte : une chaîne présente dans plusieurs listes garde le premier groupe.
SOURCES = [
    # Chaînes choisies : seuls les flux servis par les diffuseurs listés dans FAVOURITES sont repris.
    *[("Favoris", f"{RAW}/iptv/gh-pages/{p}.m3u") for p in (
        "countries/ma", "countries/dz", "countries/eg", "categories/news", "categories/sports")],
    ("Maroc", f"{RAW}/iptv/gh-pages/countries/ma.m3u"),
    ("Arabe", f"{RAW}/iptv/gh-pages/languages/ara.m3u"),
    ("Français", f"{RAW}/iptv/gh-pages/languages/fra.m3u"),
]
THEMES = [
    ("Actualités", {"news", "business", "weather", "legislative"}),
    ("Sport", {"sports", "auto", "outdoor"}),
    ("Enfants", {"kids", "animation", "family"}),
    ("Films et séries", {"movies", "series", "classic", "comedy"}),
    ("Documentaires et culture", {"documentary", "culture", "education", "science",
                                  "travel", "cooking", "lifestyle", "relax"}),
    ("Musique", {"music"}),
    ("Religion", {"religious"}),
    ("Généralistes", {"general", "entertainment", "public", "interactive", "shop"}),
]
ORDER = [name for name, _ in THEMES] + ["Divers"]
PAID = re.compile(r"\b(bein|osn|canal\s?\+|rmc sport|eurosport|netflix|hbo|disney|cin[eé]\+|ocs)", re.I)
RAW_SERVER = re.compile(r"^https?://\d+\.\d+\.\d+\.\d+|/(live|movie)/[^/]+/[^/]+/\d+|username=")
# Relais tiers qui rediffusent des chaînes sans en être le diffuseur.
RELAYS = re.compile(r"cdn-redge\.media/livehls/oeu/|Paradise-91/ParaTV|freem3u\.|jmp2\.uk/(?!plu-)")
# (rubrique, domaines des diffuseurs ou de leurs services gratuits)
FAVOURITES = [
    ("Maroc", r"cdn-globecast\.akamaized\.net/live/eds/2m_monde|easybroadcast\.io/abr_corp/83_medi1tv"),
    ("Algérie", r"easybroadcast\.io/abr_corp/66_al24|elheddaftv\.com"),
    ("Égypte", r"alghadtv|edgenextcdn\.net/live/bitmovin-mbc-masr"),
    ("Actualités", r"getaj\.net|thehlive\.com/AJA2|bbc_arabic_tv|live\.france24\.com/hls/live/[^/]+/F24_(AR|FR|EN)|"
                   r"cdn-euronews\.akamaized\.net/live/eds/africanews|UmxheHhUVi1ldV9FdXJvbmV3c0ZyYW5jYWlz|"
                   r"plu-61de96114757070008d33cae|live-stream\.skynewsarabia\.com/c-horizontal|asharq\.com/asharq\.m3u8|"
                   r"alarabiya\.net|dwamdstream103|francais-liveali\.cgtn|arabic-liveali\.cgtn|trtarabi"),
    ("Football et sport", r"UmFrdXRlblRWLWZyX0ZJRkFQbHVz|Vml6aW9fRklGQVBsdXNFbmdsaXNo|LEqui"),
]
# Chaînes ajoutées depuis les listes par pays : (langue, pays, domaines des éditeurs ou de leurs prestataires)
EXTRAS = [
    ("Français", ("fr", "be", "ch"),
     r"channels\.trace\.plus/|streamtv\.cdn\.dvmr\.fr|streaming01\.divercom\.be|canalalpha(ju)?\.vedge\.infomaniak"),
    ("Arabe", ("sa", "kw", "lb", "ps", "qa"),
     r"m\.live\.net\.sa|kwtktv2ta\.cdn\.mangomolo|live\.kwikmotion\.com|pbc\.furrera\.ps|"
     r"castr\.net/.*|cdn\.catiacast\.video|htvmada\.mada\.ps"),
]
MIN_CHANNELS = 200


def fetch(url):
    r = requests.get(url, timeout=60)
    r.raise_for_status()
    r.encoding = "utf-8"
    return r.text


def entries(text):
    current = []
    for line in text.splitlines():
        if line.startswith("#EXTINF"):
            current = [line]
        elif line.startswith("#") and current:
            current.append(line)
        elif line.strip() and current:
            yield current, line.strip()
            current = []


def is_dead(entry):
    """Ne retire que les flux introuvables (404/410) : le serveur GitHub est hors du Maroc,
    un refus ou un délai dépassé peut n'être qu'un blocage géographique."""
    headers = {}
    for line in entry["lines"]:
        if line.startswith("#EXTVLCOPT:http-referrer="):
            headers["Referer"] = line.split("=", 1)[1]
        elif line.startswith("#EXTVLCOPT:http-user-agent="):
            headers["User-Agent"] = line.split("=", 1)[1]
    try:
        with requests.get(entry["url"], headers=headers, timeout=10, stream=True) as r:
            return r.status_code in (404, 410)
    except requests.RequestException:
        return False


# Réalisateurs dont les films anciens sont proposés sur Wikimedia Commons (licences libres).
DIRECTORS = ["Georges Méliès", "Alice Guy", "Louis Feuillade", "Émile Cohl", "Auguste and Louis Lumière"]


def classic_films():
    """VOD : vidéos de plus d'une minute des catégories Commons « Films by <réalisateur> »."""
    films, seen = [], set()
    for director in DIRECTORS:
        try:
            r = requests.get("https://commons.wikimedia.org/w/api.php", timeout=60,
                             headers={"User-Agent": "moniptv/1.0 (https://github.com/webnour2026/moniptv)"},
                             params={"action": "query", "format": "json", "generator": "search",
                                     "gsrsearch": f'filetype:video deepcat:"Films by {director}"',
                                     "gsrnamespace": 6, "gsrlimit": 50, "prop": "videoinfo",
                                     "viprop": "url|size|derivatives"})
            r.raise_for_status()
            pages = r.json().get("query", {}).get("pages", {}).values()
        except (requests.RequestException, ValueError) as error:
            print(f"VOD {director} indisponible : {error}")
            continue
        found = 0
        for page in sorted(pages, key=lambda p: p["title"]):
            video = (page.get("videoinfo") or [{}])[0]
            if video.get("duration", 0) < 60 or not video.get("url") or video["url"] in seen:
                continue
            seen.add(video["url"])
            # Version allégée (480p ou moins) quand Commons en propose une.
            light = [d for d in video.get("derivatives", [])
                     if "webm" in d.get("type", "") and 0 < d.get("height", 0) <= 480]
            url = max(light, key=lambda d: d["height"])["src"] if light else video["url"]
            title = os.path.splitext(page["title"].split(":", 1)[1])[0].replace(",", " -")
            films.append([f'#EXTINF:-1 group-title="VOD - Classiques français",{title} ({director})', url])
            found += 1
        print(f"VOD {director} : {found} films")
    return films


def main():
    database = f"{RAW}/database/master/data"
    channels = {r["id"]: r for r in csv.DictReader(io.StringIO(fetch(f"{database}/channels.csv")))}
    blocked = {r["channel"] for r in csv.DictReader(io.StringIO(fetch(f"{database}/blocklist.csv")))}

    kept, seen = [], set()
    sources = [(language, source, None) for language, source in SOURCES]
    sources += [(language, f"{RAW}/iptv/gh-pages/countries/{country}.m3u", hosts)
                for language, countries, hosts in EXTRAS for country in countries]
    languages = ["Favoris", "Maroc", "Arabe", "Français"]
    for language, source, hosts in sources:
        for lines, url in entries(fetch(source)):
            if hosts and not re.search(hosts, url):
                continue
            info = lines[0]
            match = re.search(r'tvg-id="([^"@]*)', info)
            cid = match.group(1) if match else ""
            meta = channels.get(cid, {})
            categories = set(meta.get("categories", "").split(";"))
            name = info.rsplit(",", 1)[-1]
            if (url in seen or cid in blocked or meta.get("is_nsfw") == "TRUE" or meta.get("closed")
                    or "xxx" in categories or PAID.search(name) or RAW_SERVER.search(url)
                    or RELAYS.search(url)):
                continue
            seen.add(url)
            theme = next((t for t, keys in THEMES if categories & keys), "Divers")
            group = f'group-title="{language} - {theme}"'
            rank = ORDER.index(theme)
            if language == "Favoris":
                favourite = next(((i, label) for i, (label, pattern) in enumerate(FAVOURITES)
                                  if re.search(pattern, url)), None)
                if not favourite:
                    seen.discard(url)
                    continue
                rank = favourite[0]
                group = f'group-title="Favoris - {favourite[1]}"'
            info = re.sub(r'group-title="[^"]*"', lambda _: group, info)
            kept.append({"sort": (languages.index(language), rank, name.lower()),
                         "lines": [info] + lines[1:], "url": url})

    if os.getenv("CHECK_LINKS", "1") == "1":
        with ThreadPoolExecutor(max_workers=30) as pool:
            dead = list(pool.map(is_dead, kept))
        print(f"Liens morts retirés : {sum(dead)}")
        kept = [e for e, d in zip(kept, dead) if not d]

    if len(kept) < MIN_CHANNELS:
        raise SystemExit(f"Seulement {len(kept)} chaînes : playlist.m3u conservée")

    with open("playlist.m3u", "w", encoding="utf-8") as f:
        f.write("#EXTM3U\n")
        for e in sorted(kept, key=lambda e: e["sort"]):
            f.write("\n".join(e["lines"] + [e["url"]]) + "\n")
        for film in classic_films():
            f.write("\n".join(film) + "\n")
    # Version allégée pour les lecteurs de TV : favoris seuls, sans attributs ni options spéciales.
    with open("favoris.m3u", "w", encoding="utf-8", newline="\r\n") as f:
        f.write("#EXTM3U\n")
        for e in sorted(kept, key=lambda e: e["sort"]):
            group = re.search(r'group-title="(Favoris[^"]*)"', e["lines"][0])
            if group and ".m3u8" in e["url"]:
                name = e["lines"][0].rsplit(",", 1)[-1]
                f.write(f'#EXTINF:-1 group-title="{group.group(1)}",{name}\n{e["url"]}\n')
    print(f"Chaînes écrites : {len(kept)}")


if __name__ == "__main__":
    main()
