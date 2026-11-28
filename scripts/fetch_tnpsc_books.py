import os
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

BASE_DIR = Path("tnpsc_books")
MAX_FILE_BYTES = 95 * 1024 * 1024  # Safely under GitHub's 100 MB limit

CLASS_PAGES = {
    6: "https://www.tntextbooks.in/p/6th-books.html",
    7: "https://www.tntextbooks.in/p/7th-books.html",
    8: "https://www.tntextbooks.in/p/8th-books.html",
    9: "https://www.tntextbooks.in/p/9th-books.html",
    10: "https://www.tntextbooks.in/p/10th-books.html",
    11: "https://www.tntextbooks.in/p/11th-books.html",
    12: "https://www.tntextbooks.in/p/12th-books.html",
}

# Ordered so specific subjects match before generic terms
SUBJECT_KEYWORDS = [
    ("Social_Science", ["social science", "சமூக அறிவியல்"]),
    ("History", ["history", "வரலாறு"]),
    ("Polity", ["polity", "political science", "civics", "அரசியல்", "குடிமையியல்"]),
    ("Economics", ["economics", "economy", "பொருளாதாரம்", "பொருளியல்"]),
    ("Ethics", ["ethics", "indian culture", "அறவியல்", "இந்தியப் பண்பாடு"]),
    ("Geography", ["geography", "புவியியல்"]),
    ("Science", ["science", "அறிவியல்", "physics", "chemistry", "biology", "botany", "zoology"]),
    ("Mathematics", ["mathematics", "maths", "math", "கணிதம்"]),
    ("English", ["english"]),
    ("Tamil", ["tamil", "தமிழ்", "thirukkural", "திருக்குறள்"]),
]

TRACK_RULES = {
    "group4_vao_core": {
        6: {"Tamil", "English", "Social_Science", "History", "Polity", "Economics", "Geography", "Science", "Mathematics"},
        7: {"Tamil", "English", "Social_Science", "History", "Polity", "Economics", "Geography", "Science", "Mathematics"},
        8: {"Tamil", "English", "Social_Science", "History", "Polity", "Economics", "Geography", "Science", "Mathematics"},
        9: {"Tamil", "English", "Social_Science", "History", "Polity", "Economics", "Geography", "Science", "Mathematics"},
        10: {"Tamil", "English", "Social_Science", "History", "Polity", "Economics", "Geography", "Science", "Mathematics"},
        11: {"Tamil", "History", "Polity"},
        12: {"Tamil", "History", "Polity"},
    },
    "group1_2_core": {
        6: {"Social_Science", "History", "Polity", "Economics", "Geography", "Science", "Mathematics"},
        7: {"Social_Science", "History", "Polity", "Economics", "Geography", "Science", "Mathematics"},
        8: {"Social_Science", "History", "Polity", "Economics", "Geography", "Science", "Mathematics"},
        9: {"Social_Science", "History", "Polity", "Economics", "Geography", "Science", "Mathematics"},
        10: {"Social_Science", "History", "Polity", "Economics", "Geography", "Science", "Mathematics"},
        11: {"History", "Polity", "Economics", "Ethics", "Geography"},
        12: {"History", "Polity", "Economics", "Ethics", "Geography"},
    },
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9,ta;q=0.8",
}


def extract_google_drive_id(url: str) -> str | None:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if not any(k in host for k in ("drive.google.com", "docs.google.com", "drive.usercontent.google.com")):
        return None

    m = re.search(r"/d/([a-zA-Z0-9_-]{10,})", parsed.path)
    if m:
        return m.group(1)

    qs = parse_qs(parsed.query)
    if "id" in qs and qs["id"]:
        return qs["id"][0]
    return None


def unwrap_redirect_url(url: str) -> str:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    for key in ("url", "q", "link", "target", "redirect", "u"):
        if key in qs and qs[key]:
            candidate = unquote(qs[key][0])
            if candidate.startswith("http"):
                return candidate
    return url


def classify_subject(row_text: str, heading_text: str) -> str | None:
    # Check row text first so "Tamil Medium" in heading doesn't override "English" or "Science" in row
    for source in (row_text.lower(), heading_text.lower()):
        cleaned = re.sub(r"\b(tamil|english)\s+medium\b", "", source)
        for subject, keywords in SUBJECT_KEYWORDS:
            if any(kw in cleaned for kw in keywords):
                return subject
    return None


def detect_medium(context_text: str) -> str:
    text = context_text.lower()
    if "tamil medium" in text or "தமிழ் வழி" in text:
        return "Tamil_Medium"
    if "english medium" in text or "ஆங்கில வழி" in text:
        return "English_Medium"
    if re.search(r"[\u0B80-\u0BFF]", context_text):
        return "Tamil_Medium"
    return "English_Medium"


def matches_medium(detected_medium: str, medium_filter: str) -> bool:
    if medium_filter == "both":
        return True
    if medium_filter == "english":
        return detected_medium == "English_Medium"
    if medium_filter == "tamil":
        return detected_medium == "Tamil_Medium"
    return True


def is_allowed_for_track(class_num: int, subject: str, track: str) -> bool:
    if track == "all_6_12":
        return 6 <= class_num <= 12
    allowed_subjects = TRACK_RULES.get(track, {}).get(class_num, set())
    return subject in allowed_subjects


def sanitize_filename(name: str) -> str:
    name = unquote(name).split("?")[0]
    name = re.sub(r'[\\/*?:"<>|]+', "_", name).strip()
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    return name[:140]


def fetch_page_with_retry(session: requests.Session, page_url: str) -> str | None:
    urls_to_try = [page_url, f"{page_url}?m=1"]
    for attempt in range(3):
        for candidate_url in urls_to_try:
            try:
                resp = session.get(candidate_url, headers=HEADERS, timeout=30)
                if resp.status_code == 200 and "google.com/sorry" not in resp.url:
                    return resp.text
                print(f"  [WARN] Status {resp.status_code} on {candidate_url} (attempt {attempt + 1})")
            except Exception as exc:
                print(f"  [WARN] Request error on {candidate_url}: {exc}")
            time.sleep(3 * (attempt + 1))
    return None


def write_verified_pdf(resp: requests.Response, dest_path: Path) -> tuple[bool, str]:
    if resp.status_code != 200:
        return False, f"HTTP {resp.status_code}"

    temp_path = dest_path.with_suffix(".pdf.part")
    total_bytes = 0
    first_chunk = b""

    try:
        with open(temp_path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                if not first_chunk:
                    first_chunk = chunk[:16]
                    if b"%PDF" not in first_chunk:
                        f.close()
                        temp_path.unlink(missing_ok=True)
                        return False, f"Not PDF (starts with {first_chunk[:8]!r})"
                total_bytes += len(chunk)
                if total_bytes > MAX_FILE_BYTES:
                    f.close()
                    temp_path.unlink(missing_ok=True)
                    return False, f"Exceeds {MAX_FILE_BYTES // (1024*1024)}MB"
                f.write(chunk)

        if total_bytes < 1024:
            temp_path.unlink(missing_ok=True)
            return False, f"Too small ({total_bytes} bytes)"

        temp_path.replace(dest_path)
        return True, f"OK ({total_bytes // 1024} KB)"
    except Exception as exc:
        temp_path.unlink(missing_ok=True)
        return False, f"Write error: {exc}"


def download_google_drive_file(session: requests.Session, file_id: str, dest_path: Path) -> tuple[bool, str]:
    urls_to_try = [
        f"https://drive.google.com/uc?export=download&id={file_id}",
        f"https://drive.usercontent.google.com/download?id={file_id}&export=download",
    ]
    last_reason = "Google Drive download failed"

    for base_url in urls_to_try:
        resp = session.get(base_url, headers=HEADERS, stream=True, timeout=60, allow_redirects=True)
        content_type = resp.headers.get("Content-Type", "").lower()

        if "text/html" in content_type:
            html = resp.text
            confirm_match = re.search(r"confirm=([0-9A-Za-z_-]+)", html)
            uuid_match = re.search(r'name="uuid"\s+value="([^"]+)"', html)
            if confirm_match:
                params = {"export": "download", "id": file_id, "confirm": confirm_match.group(1)}
                if uuid_match:
                    params["uuid"] = uuid_match.group(1)
                resp = session.get(
                    "https://drive.usercontent.google.com/download",
                    params=params,
                    headers=HEADERS,
                    stream=True,
                    timeout=60,
                    allow_redirects=True,
                )
            else:
                soup = BeautifulSoup(html, "html.parser")
                form = soup.find("form")
                if form and form.get("action"):
                    action = urljoin(resp.url, form["action"])
                    inputs = {
                        inp.get("name"): inp.get("value", "")
                        for inp in form.find_all("input")
                        if inp.get("name")
                    }
                    resp = session.get(
                        action,
                        params=inputs,
                        headers=HEADERS,
                        stream=True,
                        timeout=60,
                        allow_redirects=True,
                    )

        ok, reason = write_verified_pdf(resp, dest_path)
        if ok:
            return True, reason
        last_reason = reason

    return False, last_reason


def collect_candidate_links(session: requests.Session, page_url: str, class_num: int, track: str, medium: str):
    html = fetch_page_with_retry(session, page_url)
    if not html:
        print(f"  [ERROR] Could not fetch Class {class_num} page after retries.")
        return []

    soup = BeautifulSoup(html, "html.parser")
    content_root = soup.find("div", class_="post-body") or soup.find("article") or soup

    current_heading = ""
    anchor_entries = []

    for el in content_root.find_all(["h1", "h2", "h3", "h4", "h5", "p", "table"], recursive=True):
        if el.name in ("h1", "h2", "h3", "h4", "h5"):
            txt = el.get_text(" ", strip=True)
            if txt:
                current_heading = txt
        elif el.name == "p":
            txt = el.get_text(" ", strip=True)
            if txt and any(k in txt.lower() for k in ("medium", "வழி", "term", "edition")):
                current_heading = f"{current_heading} | {txt}".strip(" |")
        elif el.name == "table":
            caption = el.find("caption")
            table_heading = f"{current_heading} | {caption.get_text(' ', strip=True)}".strip(" |") if caption else current_heading
            for tr in el.find_all("tr"):
                cells = [td.get_text(" ", strip=True) for td in tr.find_all(["td", "th"])]
                row_text = " ".join(cells)
                for a_tag in tr.find_all("a", href=True):
                    anchor_entries.append((a_tag, table_heading, row_text, cells))

    candidates = []
    for a_tag, sec_heading, row_text, cells in anchor_entries:
        link_text = a_tag.get_text(" ", strip=True)
        # Skip explicit EPUB buttons before downloading
        if "epub" in link_text.lower():
            continue

        raw_href = unwrap_redirect_url(urljoin(page_url, a_tag["href"].strip()))
        if not raw_href.startswith("http"):
            continue
        if raw_href.lower().endswith((".zip", ".rar", ".7z", ".epub")):
            continue

        subject = classify_subject(row_text, sec_heading)
        if not subject or not is_allowed_for_track(class_num, subject, track):
            continue

        detected_medium = detect_medium(f"{sec_heading} | {row_text}")
        if not matches_medium(detected_medium, medium):
            continue

        label_source = cells[0] if (cells and cells[0].lower() not in ("download", "pdf", "epub", "view")) else row_text
        link_label = label_source or link_text or f"class_{class_num}_{subject}"
        candidates.append((detected_medium, subject, link_label, raw_href))

    print(f"  Matched {len(candidates)} PDF candidate links for track={track!r}, medium={medium!r}.")
    return candidates


def resolve_and_download(session: requests.Session, url: str, dest_path: Path) -> tuple[bool, str]:
    drive_id = extract_google_drive_id(url)
    if drive_id:
        return download_google_drive_file(session, drive_id, dest_path)

    resp = session.get(url, headers=HEADERS, stream=True, timeout=60, allow_redirects=True)
    ctype = resp.headers.get("Content-Type", "").lower()

    if "text/html" not in ctype:
        return write_verified_pdf(resp, dest_path)

    embedded_drive = extract_google_drive_id(resp.url)
    if embedded_drive:
        return download_google_drive_file(session, embedded_drive, dest_path)

    m = re.search(r"https://(?:drive|docs)\.google\.com/[^\s\"'<>]+", resp.text)
    if m:
        ed_id = extract_google_drive_id(m.group(0))
        if ed_id:
            return download_google_drive_file(session, ed_id, dest_path)

    return False, f"HTML page without PDF/Drive link ({resp.url})"


def main():
    track = os.getenv("TARGET_TRACK", "all_6_12").strip()
    medium = os.getenv("MEDIUM_FILTER", "both").strip()

    session = requests.Session()
    downloaded_count = 0
    seen_urls = set()

    for class_num, page_url in CLASS_PAGES.items():
        print(f"\n=== Class {class_num}: {page_url} ===")
        candidates = collect_candidate_links(session, page_url, class_num, track, medium)

        for detected_medium, subject, label, url in candidates:
            if url in seen_urls:
                continue
            seen_urls.add(url)

            out_dir = BASE_DIR / f"Class_{class_num:02d}" / detected_medium / subject
            out_dir.mkdir(parents=True, exist_ok=True)

            drive_id = extract_google_drive_id(url)
            safe_name = sanitize_filename(
                f"Class{class_num}_{detected_medium}_{subject}_{label}_{drive_id or abs(hash(url)) % 100000}"
            )
            dest_path = out_dir / safe_name

            if dest_path.exists() and dest_path.stat().st_size > 1024:
                continue

            print(f"  -> [{detected_medium} | {subject}] {label[:50]}")
            try:
                ok, reason = resolve_and_download(session, url, dest_path)
            except Exception as exc:
                ok, reason = False, f"Request error: {exc}"

            if ok:
                downloaded_count += 1
                print(f"     SAVED: {dest_path} ({reason})")
            else:
                dest_path.unlink(missing_ok=True)
                print(f"     SKIPPED: {reason}")

            time.sleep(0.25)

        # Pause briefly between class pages to avoid Blogger/Google 429 rate limits
        time.sleep(2.5)

    print(f"\nSummary: Verified PDFs downloaded = {downloaded_count}")


if __name__ == "__main__":
    main()
