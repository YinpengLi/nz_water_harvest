#fix licencing
#fix digest for datafiles

import pandas as pd
import requests
from pathlib import Path
import uuid 
import hashlib
from url_cleaner import UrlCleaner
from urllib.parse import urldefrag, urlparse, urljoin
from datetime import timezone, datetime
import mimetypes
from bs4 import BeautifulSoup
import yaml 
import json
import fitz
from digest_generator import run_digest
from dataclasses import dataclass, asdict
from pypdf import PdfReader
from io import BytesIO
import re
import zipfile
SOURCE_FILE = Path(r"sources\sources.csv")
MANIFEST_CSV = Path(r"outputs\manifest.csv")
CONFIG_PATH = Path(r"config.yml")
EXTRACTED_LINK_PATH = Path(r"data\extracted\links")
EXTRACTED_TEXT_PATH = Path(r"data\extracted\text")
SUMMARY_CSV_PATH = Path(r"logs\summary.csv")

with open(CONFIG_PATH, "r", encoding="utf-8") as f:
    config = yaml.safe_load(f)

HEADERS = {
            "User-Agent": config["network"]["user_agent"],
            "Accept": "*/*",
        }
CONTENT_TYPE_MAP = {
    "application/pdf": "literature",

    "text/html": "page",

    "text/csv": "dataset",
    "application/csv": "dataset",
    "application/vnd.ms-excel": "dataset",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "dataset",

    "application/geo+json": "dataset",
    "application/json": "dataset",
    "application/x-gpkg": "dataset",

    "application/zip": "dataset",
    "application/x-zip-compressed": "dataset",

    "application/xml": "api",
}

LICENCE_PATTERNS = {
    "CC-BY-4.0": ["creativecommons.org/licenses/by/4.0", "cc by 4.0"],
    "CC-BY-3.0": ["creativecommons.org/licenses/by/3.0"],
    "CC-BY-NC": ["creativecommons.org/licenses/by-nc"],
    "NZ Government Open Access": ["crown copyright", "new zealand government"],
    "LINZ Open Data": ["linz data service licence"],
    "LAWA Terms": ["terms of use", "lawa terms"],
}


DEFAULT_ROW = {
    "record_id": "",
    "source_id": "",
    "source_name": "",
    "record_type": "",
    "url": "",
    "domain": "",
    "downloaded_at_utc": "",
    "local_path": "",
    "file_name": "",
    "file_ext": "",
    "bytes": "",
    "sha256": "",
    "http_status" : "",
    "licence": "",
    "text_extracted_ok": "",
    "digest_ran" : ""
}

DEFAULT_SUMMARY_ROW = {
    "run_id": "",
    "started_at_utc": "",
    "finished_at_utc": "",
    "total_attempted": "",
    "total_successful": "",
    "total_failed": "",
    "total_new_records": "",
    "total_duplicates": "",
    "licence_unknown_count": "",
    "unknown_record_type_count": "",
    "digest_generated_count": ""
}


@dataclass
class RunStats:
    run_id: int = 0
    started_at_utc: str = ""
    finished_at_utc: str = ""
    total_attempted: int = 0
    total_successful: int = 0
    total_failed: int = 0
    total_new_records: int = 0
    total_duplicates: int = 0
    licence_unknown_count: int = 0
    unknown_record_type_count: int = 0
    digest_generated_count: int = 0

    def as_dict(self):
        return self.__dict__

c = UrlCleaner()

def canonicalise_url(url):
    url = url.lower()
    url = url.rstrip("/")
    url = c.clean(url)
    url, frag = urldefrag(url)
    return url

def make_source_id(url):
    return hashlib.sha1(url.encode("utf-8")).hexdigest()
    
def find_record_type(response, url):
    ct = (response.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()


    ct_main = ct.split(";")[0].strip()

    if ct_main in CONTENT_TYPE_MAP:
        rt = CONTENT_TYPE_MAP[ct_main]
    else:
        suffix = Path(urlparse(url).path).suffix.lower()
        if suffix == ".pdf":
            rt = "literature"
        elif suffix in {".csv", ".xlsx", ".xls", ".zip", ".geojson", ".gpkg", ".json"}:
            rt = "dataset"
        elif suffix in {".html", ".htm"}:
            rt = "page"
        else:
            rt = "unknown"

    head = response.content[:8]
    if head.startswith(b"%PDF-"):
        return "literature"
    if response.content[:100].lstrip().startswith(b"<!doctype html") or b"<html" in response.content[:200].lower():
        return "page"

    return rt

def find_licence_html(response):

    link = response.headers.get("Link", "")
    soup = BeautifulSoup(response.text, "html.parser")

    for part in link.split(","):
        if 'rel="license"' in part or "rel=license" in part:
            return part.strip()

    licence_link = response.headers.get("Content-License")
    if licence_link:
        return licence_link
    tag = soup.find("link", rel=lambda v: v and "license" in v.lower())
    a = soup.find("a", rel=lambda v: v and "license" in v.lower(), href=True)
    if a:
        return a["href"].strip()

    if tag and tag.get("href"):
        return tag["href"].strip()

    text_lower = response.text.lower()

    for licence_name, patterns in LICENCE_PATTERNS.items():
        if any(p in text_lower for p in patterns):
            print("yay")

            return licence_name
    return "unknown"
def find_licence_pdf(response):
    
    #reader = PdfReader("file.pdf")
    #meta = reader.metadata

    #rights = meta.get("/Rights") if meta else None
    try:
        reader = PdfReader(BytesIO(response.content))
        meta = reader.metadata

        if not meta:
            return "unknown"#, "pdf_no_metadata", "unknown", {}

        fields_to_check = ["/Rights", "/Subject", "/Author", "/Producer", "/Creator"]

        meta_text = ""
        for field in fields_to_check:
            value = meta.get(field)
            if value:
                meta_text += str(value).lower() + " "

        for licence_name, patterns in LICENCE_PATTERNS.items():
            if any(p in meta_text for p in patterns):
                print("yay")

                return licence_name#, "pdf_metadata_match", "medium", {"field_text": meta_text}

        return "unknown"#, "pdf_metadata_no_match", "unknown", {}

    except Exception as e:
        return "unknown"#, "pdf_metadata_error", "unknown", {"error": str(e)}
    
def detect_licence_from_pdf_text(response, max_pages_each_end=2):
    if b"%PDF" not in response.content[:1024]:
        return "unknown"

    try:
        reader = PdfReader(BytesIO(response.content))
        n = len(reader.pages)
        idxs = list(range(min(n, max_pages_each_end))) + list(range(max(0, n-max_pages_each_end), n))
        idxs = sorted(set(idxs))

        text = ""
        for i in idxs:
            text += (reader.pages[i].extract_text() or "").lower() + "\n"

        # also detect licence URLs directly
        if "creativecommons.org/licenses/" in text:
            return "cc"

        for licence_name, patterns in LICENCE_PATTERNS.items():
            if any(p in text for p in patterns):
                return licence_name

        return "unknown"
    except Exception:
        return "unknown"


def upsert_row(df, row):
    if row["record_type"] == "dataset":
        print("WWWWWWWWWWWWWWWWWWWWWWWWWWWWWWWWW")
    file_hash = row.get("sha256", "")
    if file_hash:
        sha_col = df["sha256"].fillna("").astype(str).str.strip()
        hit = df.index[sha_col == file_hash]
        if len(hit) > 0:
            i = hit[0]
            # Only update empty fields (do not overwrite human-edited values)
            for k, v in row.items():
                if k not in df.columns:
                    continue
                if (str(df.loc[i, k]).strip() == "nan" or str(df.loc[i, k]).strip() == "") and str(v).strip() != "":
                    df.loc[i, k] = v
            return df

    # fallback: source_path match
    """
    sp = row.get("source_id", "")
    hit = df.index[df["source_id"] == sp] if sp else []
    if len(hit) > 0:
        i = hit[0]
        for k, v in row.items():
            if k not in df.columns:
                continue
            if str(df.loc[i, k]).strip() == "" and str(v).strip() != "":
                df.loc[i, k] = v
        return df
    """
    # insert new row
    base = {c: "" for c in df.columns}
    base.update(DEFAULT_ROW)
    base.update(row)
    if row["record_type"] == "dataset":
        print("EBKJEBDKBJHBJHEBFJBJEBjheb")
    return pd.concat([df, pd.DataFrame([base])], ignore_index=True)


LICENCE_PATTERNS = {
    "CC-BY-4.0": [
        "creativecommons.org/licenses/by/4.0",
        "cc by 4.0",
        "creative commons attribution 4.0",
    ],
    "CC-BY-3.0": [
        "creativecommons.org/licenses/by/3.0",
        "cc by 3.0",
    ],
    "CC-BY-NC": [
        "creativecommons.org/licenses/by-nc",
        "attribution-noncommercial",
    ],
    "NZ Government Open Access": [
        "crown copyright",
        "new zealand government",
        "creative commons attribution", 
        "reuse permitted",
    ],
    "LINZ Data Service licence": [
        "linz data service licence",
        "toitū te whenua",
    ],
}

DOMAIN_DEFAULT_LICENCE = {
    # only use as low-confidence fallback
    "data.govt.nz": "CC-BY-4.0",
    "data.linz.govt.nz": "LINZ Data Service licence",
    "stats.govt.nz": "NZ Government Open Access",
    "environment.govt.nz": "NZ Government Open Access",
}


def _scan_text_for_licence(text: str):
    t = (text or "").lower()
    for name, pats in LICENCE_PATTERNS.items():
        if any(p in t for p in pats):
            return name
    return None


def detect_licence_from_headers(response):
    # Rare but easy
    link = response.headers.get("Link", "") or ""
    if "rel=" in link.lower() and "license" in link.lower():
        return {"licence": link.strip(), "method": "http_header_link", "confidence": "high", "evidence": {"Link": link}}

    content_lic = response.headers.get("Content-License") or response.headers.get("License")  # non-standard
    if content_lic:
        return {"licence": content_lic.strip(), "method": "http_header_license", "confidence": "medium", "evidence": {"header": content_lic}}

    return None


def detect_licence_from_html(html: str):
    if not html:
        return None

    soup = BeautifulSoup(html, "html.parser")

    # <link rel="license" href="...">
    tag = soup.find("link", rel=re.compile("license", re.I))
    if tag and tag.get("href"):
        href = tag["href"].strip()
        # classify if CC link
        found = _scan_text_for_licence(href)
        return {"licence": found or href, "method": "html_rel_license", "confidence": "high", "evidence": {"href": href}}

    # anchor links to CC pages
    for a in soup.find_all("a", href=True):
        href = a["href"].lower()
        found = _scan_text_for_licence(href)
        if found:
            return {"licence": found, "method": "html_anchor_cc", "confidence": "high", "evidence": {"href": a["href"]}}

    # full text scan
    found = _scan_text_for_licence(soup.get_text(" "))
    if found:
        return {"licence": found, "method": "html_text_scan", "confidence": "medium", "evidence": {"match": found}}

    return None


def detect_licence_from_portal_meta(portal_meta: dict):
    """
    Accepts CKAN / ArcGIS / similar JSON dict if you have it.
    """
    if not portal_meta:
        return None

    # CKAN common fields
    for k in ("license_id", "license_title", "license_url"):
        if portal_meta.get(k):
            lic = portal_meta.get("license_title") or portal_meta.get("license_id") or portal_meta.get("license_url")
            return {"licence": lic, "method": "portal_meta_ckan", "confidence": "high", "evidence": {k: portal_meta.get(k)}}

    # ArcGIS common fields
    for k in ("licenseInfo", "accessInformation", "rights"):
        v = portal_meta.get(k)
        if isinstance(v, str) and v.strip():
            found = _scan_text_for_licence(v)
            return {"licence": found or v.strip(), "method": "portal_meta_arcgis", "confidence": "medium", "evidence": {"field": k}}

    # Generic metadata text scan
    flat = json.dumps(portal_meta, ensure_ascii=False).lower()
    found = _scan_text_for_licence(flat)
    if found:
        return {"licence": found, "method": "portal_meta_text_scan", "confidence": "medium", "evidence": {"match": found}}

    return None


def detect_licence_from_zip(file_path: Path, max_bytes_each: int = 200_000):
    """
    Look for LICENSE/TERMS/README/metadata files inside zip and scan text.
    """
    try:
        with zipfile.ZipFile(file_path, "r") as z:
            names = z.namelist()

            # prioritize likely licence files
            candidates = [n for n in names if re.search(r"(license|licence|terms|readme|metadata)", n, re.I)]
            candidates = candidates[:20]  # cap

            for name in candidates:
                try:
                    data = z.read(name)
                    if not data:
                        continue
                    chunk = data[:max_bytes_each]
                    text = chunk.decode("utf-8", errors="ignore")
                    found = _scan_text_for_licence(text)
                    if found:
                        return {
                            "licence": found,
                            "method": "zip_sidecar_scan",
                            "confidence": "medium",
                            "evidence": {"file_in_zip": name},
                        }
                except Exception:
                    continue
    except Exception:
        return None

    return None


def detect_licence_for_datafile(
    *,
    url: str,
    file_path: Path,
    response=None,          # optional requests.Response
    portal_meta: dict = None,
    landing_html: str = None,
):
    """
    Returns dict: {licence, method, confidence, evidence}
    """
    # 1) portal metadata (best)
    r = detect_licence_from_portal_meta(portal_meta)
    if r:
        return r

    # 2) headers (if available)
    if response is not None:
        r = detect_licence_from_headers(response)
        if r:
            return r

    # 3) landing page html (if available)
    r = detect_licence_from_html(landing_html)
    if r:
        return r

    # 4) sidecar inside zip
    if file_path.suffix.lower() == ".zip":
        r = detect_licence_from_zip(file_path)
        if r:
            return r

    # 5) low-confidence domain default
    netloc = urlparse(url).netloc.lower()
    for dom, lic in DOMAIN_DEFAULT_LICENCE.items():
        if netloc == dom or netloc.endswith("." + dom):
            return {"licence": lic, "method": "domain_default", "confidence": "low", "evidence": {"netloc": netloc}}

    # 6) unknown
    return {"licence": "unknown", "method": "not_found", "confidence": "unknown", "evidence": {"netloc": netloc}}
def process_file(response, url, record_type, manifest_df, stats):
    stats.total_successful +=1
    text_extracted_ok = False
    sha256_hash = hashlib.sha256(response.content).hexdigest()
    record_id = str(uuid.uuid4())
    source_name = canonicalise_url(url)
    source_id = make_source_id(source_name)
    
    domain = urlparse(response.url).netloc
    ct = (response.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    ext = (
        mimetypes.guess_extension(ct) if ct else None
    ) or Path(urlparse(response.url).path).suffix.lower() or ".bin"
    if ext == ".bin":
        stats.total_failed +=1
        return None, None
    file_name = f"{domain.replace(".","")}_{source_id}_{datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")}{ext}"
    if record_type == "literature" or record_type == "dataset":
        local_path = r"data\raw\{}\{}".format(record_type, file_name)
    else:
        local_path = r"data\raw\{}".format(file_name)
    n_bytes = len(response.content)
    licence = ""
    if ext == ".html" or ext == ".htm":
        licence = find_licence_html(response)
    if ext == ".pdf":
        licence = find_licence_pdf(response)
        if licence == "":
            licence = detect_licence_from_pdf_text(response)
    if record_type == "dataset":
        licence = detect_licence_for_datafile(
            url=url,
            file_path=Path(local_path),
        )
    
    #else:
    #    licence = ""
    if licence == "unknown" or licence =="":
        stats.licence_unknown_count +=1
    
    downloaded_at_utc = ""
    if sha256_hash not in manifest_df["sha256"].values:
        stats.total_new_records +=1
        if record_type == "literature" or record_type == "dataset":
            print(record_type)
            with open(r"data\raw\{}\{}".format(record_type, file_name), "wb") as f:
                f.write(response.content)
            if record_type == "literature":
                blocks = extract_text_pdf(r"data\raw\{}\{}".format(record_type, file_name))
                
                json_path = r"{}/{}.jsonl".format(EXTRACTED_TEXT_PATH, file_name)
                text_extracted_ok = write_json_file(blocks,json_path)
                
        else:
            with open(r"data\raw\{}".format(file_name), "wb") as f:
                f.write(response.content)
        downloaded_at_utc = datetime.now(timezone.utc).isoformat()
        print("File downloaded successfully")
        
    else:
        print("File already downloaded.")
        stats.total_duplicates += 1
    
    row = {
        "record_id": record_id,
        "source_id": source_id,
        "source_name": source_name,
        "record_type": record_type,
        "url": url,
        "domain": domain,
        "downloaded_at_utc": downloaded_at_utc,
        "local_path": local_path,
        "file_name": file_name,
        "file_ext": ext,
        "bytes": n_bytes,
        "sha256": sha256_hash,
        "http_status" : response.status_code,
        "licence": licence,
        "text_extracted_ok": text_extracted_ok,
        "digest_ran": False
    }
    
    return row, file_name

def getURL(page):
    start_link = page.find("a href")
    if start_link == -1:
        return None, 0
    start_quote = page.find('"', start_link)
    end_quote = page.find('"', start_quote + 1)
    url = page[start_quote +1: end_quote]
    return url, end_quote

def extract_text_pdf(file_path):
    #print("-----TEXT EXTRACTED OK")
    doc = fitz.open(file_path)
    blocks = []
    for i in range(doc.page_count):
        txt = doc.load_page(i).get_text("text").strip()
        if txt:
            blocks.append({"page": i + 1, "text": txt})
    return blocks

def write_json_file(contents, json_path):
    try:
        with open(json_path, 'w') as json_file:
            json.dump(contents, json_file, indent=4) # Using indent for human-readable formatting
        print(f"Text successfully saved to {json_path}")
        text_extracted_ok = True
    except IOError as e:
        print(f"Error saving file: {e}")
        text_extracted_ok = False
    return text_extracted_ok

def log_file(stats):
    summary_df = pd.read_csv(SUMMARY_CSV_PATH)
    row = asdict(stats)
    summary_df = pd.concat([summary_df, pd.DataFrame([row])], ignore_index=True)
    summary_df.to_csv(SUMMARY_CSV_PATH, index = False, encoding="utf-8")

def traverse_html(file_name, url, response, manifest_df, stats, visited_pages=None):
    if visited_pages is None:
        visited_pages = set()

    if url in visited_pages:
        return manifest_df
    visited_pages.add(url)

    all_links = []
    filtered_links = []

    page = response.text 

    while True:
        hyperlink_url, n = getURL(page)

        if not hyperlink_url or not n or n <= 0:
            break

        page = page[n:]

        if hyperlink_url in all_links or hyperlink_url == "/":
            continue

        all_links.append(hyperlink_url)
        stats.total_attempted += 1
        print(f"{url}/{hyperlink_url.strip()}")
        try:
            child_resp = requests.get(urljoin(url, hyperlink_url), headers=HEADERS, timeout=90, allow_redirects=True)
        except Exception as e:
            print(e)
            stats.total_failed += 1
            continue

        record_type = find_record_type(child_resp, hyperlink_url)

        if record_type != "unknown":
            row, hyper_link_file_name = process_file(child_resp, urljoin(url, hyperlink_url), record_type, manifest_df, stats)
            if row["record_type"] == "dataset":
                print("YESSSSS")
            if row:
                manifest_df = upsert_row(manifest_df, row)
                filtered_links.append(hyperlink_url)
        else:
            stats.unknown_record_type_count += 1

        #if record_type == "page":
        #    manifest_df = traverse_html(
        #        hyper_link_file_name, hyperlink_url, child_resp, manifest_df, stats, visited_pages
        #    )

    result_object = {
        "source_page": url,
        "discovered_at_utc": datetime.now(timezone.utc).isoformat(),
        "total_links_found": len(all_links),
        "filtered_links_count": len(filtered_links),
        "filtered_links": filtered_links,
    }
    json_path = rf"{EXTRACTED_LINK_PATH}/{file_name}.jsonl"
    write_json_file(result_object, json_path)

    return manifest_df

def main():
    stats = RunStats()
    stats.run_id = str(datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    stats.started_at_utc = str(datetime.now(timezone.utc).isoformat())
    df = pd.read_csv(SOURCE_FILE)
    manifest_df = pd.read_csv(MANIFEST_CSV, dtype=str)
    
    #for i in range(len(df["url"])):
    i = 6
    stats.total_attempted +=1 
    url = df["url"][i]
    

    response = requests.get(url.strip(), headers=HEADERS, timeout=90, allow_redirects=True)
    
    print(url)
    if response.status_code == 200:
        record_type = find_record_type(response, url)
        if record_type != "unknown":
            row, file_name = process_file(response, url, record_type, manifest_df, stats)
            if row:
                manifest_df = upsert_row(manifest_df, row)
        else:
            stats.unknown_record_type_count +=1         
        if record_type == "page":
            print("provided url is an html/page")
            manifest_df = traverse_html(file_name, url, response,manifest_df, stats)
    else:
        print("Failed to process file")
        print(response.status_code)
        stats.total_failed +=1

    manifest_df.to_csv(MANIFEST_CSV, index=False, encoding="utf-8")
    stats.digest_generated_count = run_digest()
    stats.finished_at_utc = str(datetime.now(timezone.utc).isoformat())
    log_file(stats)

if __name__ == "__main__":
    main()