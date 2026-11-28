import os
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

BASE_DIR = Path("tnpsc_books")
MAX_FILE_BYTES = 95 * 1024 * 1024  # Keep safely under GitHub's 100 MB limit

CLASS_PAGES = {
    6: "https://www.tntextbooks.in/p/6th-books.html",
    7: "https://www.tntextbooks.in/p/7th-books.html",
    8: "https://www.tntextbooks.in/p/8th-books.html",
    9: "https://www.tntextbooks.in/p/9th-books.html",
    10: "https://www.tntextbooks.in/p/10th-books.html",
    11: "https://www.tntextbooks.in/p/11th-books.html",
    12: "https://www.tntextbooks.in/p/12th-books.html",
}

SUBJECT_KEYWORDS = {
    "Tamil": ["tamil", "தமிழ்", "thirukkural", "திருக்குறள்"],
    "English": ["english"],
    "History": ["history", "வரலாறு", "social science", "சமூக அறிவியல்"],
    "Polity": ["polity", "political science", "civics", "அரசியல்", "குடிமையியல்"],
    "Economics": ["economics", "economy", "பொருளாதாரம்", "பொருளியல்"],
    "Ethics": ["ethics", "indian culture", "அறவியல்", "இந்தியப் பண்பாடு"],
    "Geography": ["geography", "புவியியல்"],
    "Science": ["science", "அறிவியல்", "physics", "chemistry", "biology", "botany", "zoology"],
    "Mathematics": ["mathematics", "maths", "math", "கணிதம்"],
}

TRACK_RULES = {
    "group4_vao_core": {
        6: {"Tamil", "English", "History", "Polity", "Economics", "Geography", "Science", "Mathematics"},
        7: {"Tamil", "English", "History", "Polity", "Economics", "Geography", "Science", "Mathematics"},
        8: {"Tamil", "English", "History", "Polity", "Economics", "Geography", "Science", "Mathematics"},
        9: {"Tamil", "English", "History", "Polity", "Economics", "Geography", "Science", "Mathematics"},
        10: {"Tamil", "English", "History", "Polity", "Economics", "Geography", "Science", "Mathematics"},
        11: {"Tamil", "History", "Polity"},
        12: {"Tamil", "History", "Polity"},
    },
    "group1_2_core": {
        6: {"History", "Polity", "Economics", "Geography", "Science", "Mathematics"},
        7: {"History", "Polity", "Economics", "Geography", "Science", "Mathematics"},
        8: {"History", "Polity", "Economics", "Geography", "Science", "Mathematics"},
        9: {"History", "Polity", "Economics", "Geography", "Science", "Mathematics"},
        10: {"History", "Polity", "Economics", "Geography", "Science", "Mathematics"},
        11: {"History", "Polity", "Economics", "Ethics", "Geography"},
        12: {"History", "Polity", "Economics", "Ethics", "Geography"},
    },
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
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


def classify_subject(context_text: str) -> str | None:
    text = context_text.lower()
    for subject, keywords in SUBJECT_KEYWORDS.items():
        if any(kw in text for kw in keywords):
            return subject
    return None


def matches_medium(context_text: str, medium_filter: str) -> bool:
    if medium_filter == "both":
        return True
    text = context_text.lower()
    has_tamil_script = bool(re.search(r"[\u0B80-\u0BFF]", context_text))
    is_tamil_medium = ("tamil medium" in text) or ("தமிழ் வழி" in text)
    is_english_medium = ("english medium" in text) or ("ஆங்கில வழி" in text)

    if medium_filter == "english":
        if is_english_medium:
            return True
        if is_tamil_medium or has_tamil_script:
            return False
        return True

    if medium_filter == "tamil":
        if is_tamil_medium or has_tamil_script:
            return True
        if is_english_medium:
            return False
        return True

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
                        return False, f"Not PDF (starts with {first_chunk[:12]!r}, url={resp.url})"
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

    return False, reason


def collect_candidate_links(session: requests.Session, page_url: str, class_num: int, track: str, medium: str):
    candidates = []
    try:
        resp = session.get(page_url, headers=HEADERS, timeout=30)
        resp.raise_for_status()
    except Exception as exc:
        print(f"  [WARN] Page fetch failed ({page_url}): {exc}")
        return candidates

    soup = BeautifulSoup(resp.text, "html.parser")
    content_root = soup.find("div", class_="post-body") or soup.find("article") or soup

    all_anchors = content_root.find_all("a", href=True)
    print(f"  Found {len(all_anchors)} total <a> links on Class {class_num} page.")

    kept = 0
    for a_tag in all_anchors:
        raw_href = unwrap_redirect_url(urljoin(page_url, a_tag["href"].strip()))
        if not raw_href.startswith("http"):
            continue

        lower_href = raw_href.lower()
        if lower_href.endswith((".zip", ".rar", ".7z", ".epub")):
            continue

        parent_row = a_tag.find_parent("tr")
        parent_block = parent_row or a_tag.find_parent(["li", "p", "div"])
        prev_heading = a_tag.find_previous(["h1", "h2", "h3", "h4", "caption"])

        row_cells = []
        if parent_row:
            row_cells = [td.get_text(" ", strip=True) for td in parent_row.find_all(["td", "th"])]

        context_parts = [
            a_tag.get_text(" ", strip=True),
            a_tag.get("title", ""),
            " ".join(row_cells),
            parent_block.get_text(" ", strip=True) if parent_block else "",
            prev_heading.get_text(" ", strip=True) if prev_heading else "",
            raw_href,
        ]
        context_text = " | ".join(part for part in context_parts if part)

        subject = classify_subject(context_text)
        if not subject:
            continue
        if not is_allowed_for_track(class_num, subject, track):
            continue
        if not matches_medium(context_text, medium):
            continue

        link_label = " ".join(row_cells[:2]).strip() or a_tag.get_text(" ", strip=True) or f"class_{class_num}_{subject}"
        candidates.append((subject, link_label, raw_href))
        kept += 1

    print(f"  Matched {kept} candidate links for track={track!r}, medium={medium!r}.")
    return candidates


def main():
    track = os.getenv("TARGET_TRACK", "all_6_12").strip()
    medium = os.getenv("MEDIUM_FILTER", "both").strip()

    session = requests.Session()
    downloaded_count = 0
    seen_urls = set()

    for class_num, page_url in CLASS_PAGES.items():
        print(f"\n=== Class {class_num}: {page_url} ===")
        candidates = collect_candidate_links(session, page_url, class_num, track, medium)

        for subject, label, url in candidates:
            if url in seen_urls:
                continue
            seen_urls.add(url)

            out_dir = BASE_DIR / f"Class_{class_num:02d}" / subject
            out_dir.mkdir(parents=True, exist_ok=True)

            drive_id = extract_google_drive_id(url)
            safe_name = sanitize_filename(
                f"{class_num}_{subject}_{label}_{drive_id or abs(hash(url)) % 100000}"
            )
            dest_path = out_dir / safe_name

            if dest_path.exists() and dest_path.stat().st_size > 1024:
                continue

            print(f"  -> [{subject}] {label[:60]} | URL: {url}")
            ok = False
            reason = "No PDF stream found"

            if drive_id:
                ok, reason = download_google_drive_file(session, drive_id, dest_path)
            else:
                try:
                    r = session.get(url, headers=HEADERS, stream=True, timeout=60, allow_redirects=True)
                    ctype = r.headers.get("Content-Type", "").lower()
                    if "text/html" in ctype:
                        embedded_drive = extract_google_drive_id(r.url)
                        if embedded_drive:
                            ok, reason = download_google_drive_file(session, embedded_drive, dest_path)
                        else:
                            m = re.search(r"https://(?:drive|docs)\.google\.com/[^\s\"'<>]+", r.text)
                            if m:
                                ed_id = extract_google_drive_id(m.group(0))
                                if ed_id:
                                    ok, reason = download_google_drive_file(session, ed_id, dest_path)
                                else:
                                    reason = f"HTML page without Drive file ID ({r.url})"
                            else:
                                reason = f"HTML page without Drive link ({r.url})"
                    else:
                        ok, reason = write_verified_pdf(r, dest_path)
                except Exception as exc:
                    reason = f"Request error: {exc}"

            if ok:
                downloaded_count += 1
                print(f"     SAVED: {dest_path} ({reason})")
            else:
                dest_path.unlink(missing_ok=True)
                print(f"     SKIPPED: {reason}")

            time.sleep(0.3)

    print(f"\nSummary: Verified PDFs downloaded = {downloaded_count}")


if __name__ == "__main__":
    main()
