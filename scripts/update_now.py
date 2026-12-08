# update_now.py
#
# Builds the data for the "now" page of the website:
#   - his 5 most-played albums in the last 30 days (from last.fm)
#   - the last 5 films he watched (from Letterboxd)
#   - the book(s) he is currently reading (from his Fable "Currently Reading" list)
#
# It writes the result to data/now.json (the source copy) and to
# docs/data/now.json (the copy the live site reads).
#
# If one source fails (site down, page changed, no API key), that section
# keeps whatever it showed before, so the page never goes blank.
#
# Runs automatically on GitHub once a week (see .github/workflows/update-now.yml).
# Uses only the Python standard library, so nothing needs installing.

import html
import json
import os
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

# ---------- Settings ----------
LASTFM_USER = "alefrydman"
LETTERBOXD_USER = "alejandrofrydm"
FABLE_LIST_URL = "https://fable.co/book-list/9cb9f4cc-acf6-4d19-83fc-52ffd2721247"
HOW_MANY = 5

OUTPUT_FILES = ["data/now.json", "docs/data/now.json"]

# A normal browser-like header; some sites refuse requests without one
HEADERS = {"User-Agent": "Mozilla/5.0 (personal website now-page updater)"}


def download(url):
    """Download a web page and return its text."""
    request = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8")


# ---------- 1. Start from the previous data (used if a source fails) ----------
previous = {"albums": [], "films": [], "books": []}
if os.path.exists("data/now.json"):
    with open("data/now.json", encoding="utf-8") as f:
        previous = json.load(f)

albums = previous.get("albums", [])
films = previous.get("films", [])
books = previous.get("books", [])
last_book = previous.get("last_book")   # the book he finished most recently
problems = []


# ---------- 2. Albums from last.fm ----------
# Uses last.fm's free API. The key is stored as a GitHub secret (LASTFM_API_KEY).
# Shows his 5 most-played albums over the last 30 days (rolling window).


def count_album_plays(since_timestamp):
    """Download every track played since the given time and count plays per album."""
    plays = {}   # (artist, album) -> number of plays
    images = {}  # (artist, album) -> cover image link
    page = 1
    total_pages = 1
    while page <= total_pages and page <= 25:   # 25 pages x 200 tracks is plenty
        query = urllib.parse.urlencode({
            "method": "user.getrecenttracks",
            "user": LASTFM_USER,
            "api_key": api_key,
            "format": "json",
            "limit": 200,
            "from": since_timestamp,
            "page": page,
        })
        data = json.loads(download("https://ws.audioscrobbler.com/2.0/?" + query))
        total_pages = int(data["recenttracks"]["@attr"]["totalPages"])

        for track in data["recenttracks"]["track"]:
            artist = track["artist"]["#text"]
            album = track["album"]["#text"]
            if album == "":
                continue   # skip tracks with no album name
            key = (artist, album)
            plays[key] = plays.get(key, 0) + 1
            # The last image in the list is the largest one
            if key not in images and track.get("image"):
                images[key] = track["image"][-1].get("#text", "")
        page = page + 1
    return plays, images


api_key = os.environ.get("LASTFM_API_KEY", "")
if api_key == "":
    problems.append("last.fm: no LASTFM_API_KEY set, kept previous albums")
else:
    try:
        # Count album plays over the last 30 days (a rolling window,
        # so the list never resets at the start of a month)
        now = datetime.now(timezone.utc)
        thirty_days_ago = int(now.timestamp()) - 30 * 24 * 60 * 60
        plays, images = count_album_plays(thirty_days_ago)

        # Sort albums from most to least played and keep the top 5
        top = sorted(plays.items(), key=lambda pair: pair[1], reverse=True)[:HOW_MANY]

        new_albums = []
        for (artist, album), count in top:
            link = ("https://www.last.fm/music/" + urllib.parse.quote_plus(artist)
                    + "/" + urllib.parse.quote_plus(album))
            new_albums.append({
                "title": album,
                "artist": artist,
                "plays": count,
                "image": images.get((artist, album), ""),
                "url": link,
            })

        if len(new_albums) > 0:
            albums = new_albums
        else:
            problems.append("last.fm: no albums found, kept previous albums")
    except Exception as error:
        problems.append("last.fm failed: " + str(error))


# ---------- 3. Films from Letterboxd ----------
# Letterboxd has a public RSS feed of his diary. Each diary entry has the
# film title, year and a poster image.
try:
    feed = download("https://letterboxd.com/" + LETTERBOXD_USER + "/rss/")
    root = ET.fromstring(feed)
    namespace = {"letterboxd": "https://letterboxd.com"}

    new_films = []
    for item in root.iter("item"):
        title = item.findtext("letterboxd:filmTitle", default="", namespaces=namespace)
        year = item.findtext("letterboxd:filmYear", default="", namespaces=namespace)
        # Lists and other non-film entries have no film title; skip them
        if title == "":
            continue

        # The poster is the first <img src="..."> inside the description
        description = item.findtext("description", default="")
        poster_match = re.search(r'<img src="([^"]+)"', description)
        poster = poster_match.group(1) if poster_match else ""

        link = item.findtext("link", default="")

        # The director is not in the feed, so read it from the film's own page,
        # e.g. https://letterboxd.com/film/barry-lyndon/ has
        # <meta name="twitter:data1" content="Stanley Kubrick">.
        # If we already looked it up last week, reuse that instead.
        director = ""
        for old in previous.get("films", []):
            if old.get("url") == link and old.get("director"):
                director = old["director"]
        if director == "":
            slug_match = re.search(r"/film/([^/]+)/", link)
            if slug_match:
                try:
                    film_page = download("https://letterboxd.com/film/" + slug_match.group(1) + "/")
                    director_match = re.search(r'<meta name="twitter:data1" content="([^"]*)"', film_page)
                    if director_match:
                        director = html.unescape(director_match.group(1))
                except Exception:
                    pass   # no director is fine; the year still shows

        new_films.append({
            "title": title,
            "year": year,
            "director": director,
            "image": poster,
            "url": link,
        })
        if len(new_films) == HOW_MANY:
            break

    if len(new_films) > 0:
        films = new_films
    else:
        problems.append("Letterboxd: no films found, kept previous films")
except Exception as error:
    problems.append("Letterboxd failed: " + str(error))


# ---------- 4. Book(s) from Fable ----------
# Fable has no public API, so we read his public "Currently Reading" list page.
# Each book on the page looks like:
#   <article ... aria-label="TITLE"> ... href="/book/..." ... src="COVER" ...
#   <h3 ...>TITLE</h3><p title="AUTHORS">AUTHORS</p> ... </article>
try:
    page = download(FABLE_LIST_URL)
    cards = re.findall(r'<article[^>]*aria-label="([^"]+)"(.*?)</article>', page, flags=re.S)

    new_books = []
    for title, card in cards:
        link_match = re.search(r'href="(/book/[^"]+)"', card)
        cover_match = re.search(r'src="(https://img\.fablecdn\.net/[^"?]+)', card)
        authors_match = re.search(r'<p[^>]*title="([^"]+)"', card)

        # Fable lists translators and introducers too; keep only the first name
        author = ""
        if authors_match:
            author = html.unescape(authors_match.group(1)).split(",")[0].strip()

        new_books.append({
            "title": html.unescape(title),
            "author": author,
            "image": (cover_match.group(1) + "?w=300") if cover_match else "",
            "url": ("https://fable.co" + link_match.group(1)) if link_match else FABLE_LIST_URL,
        })

    # An empty list can be real (he finished a book), so we accept it
    # only if the page clearly loaded (it shows the list's name).
    if len(new_books) > 0 or "Currently Reading" in page:
        # "Last book read": Fable's Finished list isn't in reading order,
        # so we remember it ourselves. Any book that was "currently reading"
        # last week but isn't anymore is the book he just finished.
        new_titles = [b["title"] for b in new_books]
        for old_book in books:
            if old_book["title"] not in new_titles:
                last_book = old_book
        books = new_books
    else:
        problems.append("Fable: page did not look right, kept previous books")
except Exception as error:
    problems.append("Fable failed: " + str(error))


# ---------- 5. Save ----------
# Only change the "updated" date when something actually changed,
# so the job doesn't make a new commit every week for nothing.
nothing_changed = (albums == previous.get("albums") and films == previous.get("films")
                   and books == previous.get("books")
                   and last_book == previous.get("last_book"))
if nothing_changed and previous.get("updated"):
    updated = previous["updated"]
else:
    updated = datetime.now(timezone.utc).strftime("%Y-%m-%d")

result = {
    "updated": updated,
    "albums": albums,
    "films": films,
    "books": books,
    "last_book": last_book,
}

for path in OUTPUT_FILES:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
        f.write("\n")

# Print a short report (shows up in the GitHub Actions log)
print("Albums:", len(albums), "| Films:", len(films), "| Books:", len(books))
for problem in problems:
    print("Note:", problem)

# Never fail the job just because one source had a bad week
sys.exit(0)
