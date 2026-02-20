import re
import json
from pathlib import Path
from datetime import datetime, timezone
import pandas as pd
import yaml
EXTRACTED_TEXT_PATH = Path(r"data\extracted\text")
MANIFEST_CSV = Path(r"outputs\manifest.csv")


TAG_RULES = {
  "water_quality": ["nitrate", "phosphorus", "drp", "turbidity", "e. coli", "ecoli", "clarity"],
  "water_quantity": ["flow", "low flow", "minimum flow", "allocation", "abstraction", "take", "groundwater level"],
  "policy": ["nps-fm", "national policy statement", "limits", "targets"],
  "irrigation": ["irrigation", "irrigated", "pivot", "scheme"],
}

DATE_COL_CANDIDATES = ["date","datetime","time","sample_date","obs_date","timestamp"]

UNIT_PATTERNS = [
    r"\bmg\/l\b", r"\bmg\/L\b", r"\bµg\/l\b", r"\b%(\b|$)",
    r"\bm3\/s\b", r"\bm³\/s\b", r"\bl\/s\b", r"\bmm\b", r"\bkm\b"
]

QUANT_HINTS = ["trend", "increase", "decrease", "median", "mean", "percentile", "exceed", "limit", "target"]

def score_tags(text: str, tag_rules: dict, top_n: int = 6):
    t = (text or "").lower()
    scores = {tag: sum(1 for kw in kws if kw.lower() in t) for tag, kws in tag_rules.items()}
    tags = [k for k, v in sorted(scores.items(), key=lambda x: x[1], reverse=True) if v > 0][:top_n]
    return tags, scores

def infer_tnfd_relevance(text: str):
    t = (text or "").lower()
    rel = set()
    if any(w in t for w in ["allocation", "minimum flow", "abstraction", "water take", "consent"]):
        rel.update(["Dependency", "Risk"])
    if any(w in t for w in ["nitrate", "phosphorus", "e. coli", "turbidity", "ecological", "macroinvertebrate"]):
        rel.update(["Impact", "Risk"])
    if any(w in t for w in ["drought", "low flow", "water scarcity"]):
        rel.update(["Risk", "Dependency"])
    return sorted(rel) if rel else ["unknown"]

def split_sentences(text: str):
    # simple; good enough for v0
    return re.split(r"(?<=[\.\!\?])\s+", text.strip())

def extract_quant_statements(pages):
    hits = []
    unit_re = re.compile("|".join(UNIT_PATTERNS), flags=re.IGNORECASE)
    num_re = re.compile(r"(?<!\w)(-?\d+(\.\d+)?)(?!\w)")

    for p in pages:
        page_no = p.get("page", 1)
        txt = p.get("text", "")
        for sent in split_sentences(txt):
            s_low = sent.lower()
            if num_re.search(sent) and (unit_re.search(sent) or any(h in s_low for h in QUANT_HINTS)):
                # keep it short
                snippet = sent.strip()
                if len(snippet) > 350:
                    snippet = snippet[:347] + "..."
                hits.append({
                    "page": page_no,
                    "snippet": snippet
                })
    # De-duplicate snippets
    seen = set()
    out = []
    for h in hits:
        key = (h["page"], h["snippet"])
        if key not in seen:
            seen.add(key)
            out.append(h)
    return out[:12]  # cap for readability

def find_limitations(text: str):
    t = (text or "").lower()
    cues = []
    for kw in ["limitation", "uncertainty", "provisional", "confidence", "bias", "assumption"]:
        if kw in t:
            cues.append(kw)
    return sorted(set(cues))[:8]
import re
from urllib.parse import urlparse

# --- Minimal NZ region aliases (extend anytime) ---
NZ_REGION_ALIASES = {
    "northland": "Northland",
    "auckland": "Auckland",
    "waikato": "Waikato",
    "bay of plenty": "Bay of Plenty",
    "bop": "Bay of Plenty",
    "gisborne": "Gisborne",
    "hawke's bay": "Hawke's Bay",
    "hawkes bay": "Hawke's Bay",
    "taranaki": "Taranaki",
    "manawatu-whanganui": "Manawatū-Whanganui",
    "manawatu whanganui": "Manawatū-Whanganui",
    "manawatu": "Manawatū-Whanganui",
    "whanganui": "Manawatū-Whanganui",
    "wellington": "Wellington",
    "tasman": "Tasman",
    "nelson": "Nelson",
    "marlborough": "Marlborough",
    "west coast": "West Coast",
    "canterbury": "Canterbury",
    "otago": "Otago",
    "southland": "Southland",
}

def _full_text_from_pages(pages) -> str:
    """
    pages can be:
      - list[dict] with key 'text'
      - pandas DataFrame (optional)
    """
    # If a DataFrame accidentally gets passed in
    if hasattr(pages, "to_dict"):
        pages = pages.to_dict(orient="records")
    return "\n".join((p.get("text") or "") for p in pages)


def find_regions(text: str, max_regions: int = 5):
    """
    Returns: (regions_list, evidence_counts)
    regions_list ordered by frequency.
    """
    t = (text or "").lower()
    counts = {}

    # match longer phrases first (e.g., "bay of plenty" before "bop")
    aliases = sorted(NZ_REGION_ALIASES.keys(), key=len, reverse=True)

    for alias in aliases:
        # avoid partial matches: "otago," "otago." etc.
        pattern = r"(?<!\w)" + re.escape(alias) + r"(?!\w)"
        n = len(re.findall(pattern, t))
        if n > 0:
            canon = NZ_REGION_ALIASES[alias]
            counts[canon] = counts.get(canon, 0) + n

    if not counts:
        return [], {}

    ordered = [r for r, _ in sorted(counts.items(), key=lambda x: x[1], reverse=True)]
    return ordered[:max_regions], counts


def find_spatial_scope(url: str, pages) -> tuple[str, str, str, dict]:
    """
    Returns: (scope, method, confidence, evidence)
    scope in: site|catchment|regional|national|unknown

    Uses ONLY text + url heuristics so it works inside your digest generator.
    """
    text = _full_text_from_pages(pages)
    blob = (text + "\n" + (url or "")).lower()

    # Strong cues
    if re.search(r"\bnew zealand\b|\bnational\b|\baotearoa\b", blob):
        return "national", "text_cue", "low", {"matched": "national cue"}

    if re.search(r"\bcatchment\b|\bsubcatchment\b|\bwatershed\b|\bdrainage basin\b", blob):
        return "catchment", "text_cue", "low", {"matched": "catchment cue"}

    if re.search(r"\bmonitoring site\b|\bsampling site\b|\bstation\b|\bgauge\b|\bbore\b", blob):
        return "site", "text_cue", "low", {"matched": "site cue"}

    # Region geoparse implies at least regional
    regions, counts = find_regions(text)
    if regions:
        # If one region dominates heavily, confidence slightly higher
        top_region = regions[0]
        top_count = counts.get(top_region, 0)
        total = sum(counts.values()) or 1
        dominance = top_count / total
        conf = "medium" if dominance >= 0.6 else "low"
        return "regional", "text_geoparse", conf, {"regions": regions, "counts": counts, "dominance": dominance}

    # URL domain hint (weak)
    try:
        netloc = urlparse(url).netloc.lower()
    except Exception:
        netloc = ""

    if any(netloc.endswith(d) for d in ["environment.govt.nz", "stats.govt.nz", "lawa.org.nz", "data.govt.nz", "data.linz.govt.nz", "niwa.co.nz"]):
        return "national", "domain_hint", "low", {"netloc": netloc}

    return "unknown", "unknown", "unknown", {}

def generate_literature_digest(record, pages, tag_rules):
    full_text = "\n".join(p["text"] for p in pages)
    tags, tag_scores = score_tags(full_text, tag_rules, top_n=6)
    tnfd = infer_tnfd_relevance(full_text)
    quant = extract_quant_statements(pages)
    regions, region_counts = find_regions(full_text)
    scope, scope_method, scope_conf, scope_ev = find_spatial_scope(record.get("url",""), pages)

    limitations = find_limitations(full_text)

    digest = {
        "record_id": record["record_id"],
        "url": record["url"],
        "domain": record.get("domain", ""),
        "sha256": record.get("sha256", ""),
        "downloaded_at_utc": record.get("downloaded_at_utc", ""),
        "title": record.get("title", ""),
        "topic_tags": tags,
        "topic_tag_scores": tag_scores,
        "tnfd_relevance": tnfd,
        "quantitative_highlights": quant,
        "geography_regions": regions,
        "data_spatial_scope": scope,
        "data_spatial_scope_method": scope_method,
        "data_spatial_scope_confidence": scope_conf,
        "data_spatial_scope_evidence": scope_ev,
        "limitations_cues": limitations,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "method": "rules_v0"

    }
    return digest
def summarise_dataset(df):
    summary = {}

    summary["row_count"] = len(df)
    summary["column_count"] = len(df.columns)
    summary["columns"] = list(df.columns)

    summary["dtypes"] = {col: str(dtype) for col, dtype in df.dtypes.items()}

    summary["missing_ratio"] = {
        col: round(df[col].isna().mean(), 3)
        for col in df.columns
    }

    return summary
DATE_COL_CANDIDATES = [
    "date", "datetime", "time",
    "sample_date", "obs_date", "timestamp"
]

def detect_temporal_range(df):

    for c in df.columns:
        if c.lower() in DATE_COL_CANDIDATES:
            s = pd.to_datetime(df[c], errors="coerce", utc=True)
            if s.notna().any():
                return {
                    "start": str(s.min().date()),
                    "end": str(s.max().date()),
                    "column": c
                }

    return None
def detect_spatial_fields(df):

    lower_cols = [c.lower() for c in df.columns]

    lat_candidates = ["lat", "latitude"]
    lon_candidates = ["lon", "longitude"]

    lat_col = next((c for c in df.columns if c.lower() in lat_candidates), None)
    lon_col = next((c for c in df.columns if c.lower() in lon_candidates), None)

    if lat_col and lon_col:
        return {
            "type": "point",
            "lat_column": lat_col,
            "lon_column": lon_col
        }

    if any("catchment" in c for c in lower_cols):
        return {"type": "catchment_id"}

    if any("site" in c for c in lower_cols):
        return {"type": "site_id"}

    return None

def numeric_summary(df):

    num_cols = df.select_dtypes(include="number").columns

    stats = {}
    for col in num_cols:
        stats[col] = {
            "min": float(df[col].min()),
            "max": float(df[col].max()),
            "mean": float(df[col].mean())
        }

    return stats

def generate_datafile_digest(file_path):
    df = load_dataset(file_path)
    summary = summarise_dataset(df)
    temporal_range = detect_temporal_range(df)
    spatial_fields = detect_spatial_fields(df)
    numeric_summary = numeric_summary(df)
    digest = {
        "summary": summary,
        "temporal_range": temporal_range,
        "spatial_fields": spatial_fields,
        "numeric_summary": numeric_summary
    }
    return digest

def load_dataset(file_path):
    file_path = Path(file_path)
    ext = file_path.suffix.lower()

    if ext == ".csv":
        return pd.read_csv(file_path)
    elif ext == ".xlsx" or ext == ".xls":
        return pd.read_excel(file_path)
    elif ext == ".json":
        return pd.read_json(file_path)
    elif ext == "jsonl" or ext == ".ndjson":
        return pd.read_json(file_path, lines = True)
    return None

def save_digest_json(digest: dict, out_dir: Path):
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{digest['record_id']}.json"
    path.write_text(json.dumps(digest, ensure_ascii=False, indent=2), encoding="utf-8")
    return path

def save_digest_yaml(digest: dict, output_dir: Path):
    output_dir.mkdir(parents=True, exist_ok=True)

    record_id = digest.get("record_id", "unknown_record")
    output_path = output_dir / f"{record_id}.yml"

    with open(output_path, "w", encoding="utf-8") as f:
        yaml.safe_dump(
            digest,
            f,
            allow_unicode=True,
            sort_keys=False
        )

    return output_path

def run_digest():
    generated_digests = 0
    manifest_df = pd.read_csv(MANIFEST_CSV)
    for i in range(len(manifest_df["file_name"])):
        if manifest_df["record_type"][i] == "literature" or manifest_df["record_type"][i] == "page":
            if manifest_df["text_extracted_ok"][i] == True and manifest_df["digest_ran"][i] != True:
                file_name = manifest_df["file_name"][i]
                print(file_name)
                row_series = manifest_df.iloc[i]
                extracted_text_file = r"{}/{}.jsonl".format(EXTRACTED_TEXT_PATH, file_name)
                extracted_text = pd.read_json(path_or_buf = extracted_text_file)
                pages = extracted_text.to_dict(orient="records")

                digest = generate_literature_digest(row_series.to_dict(), pages, TAG_RULES)
                out_path = save_digest_yaml(digest, Path("outputs/digests"))
                manifest_df.loc[i, "digest_ran"] = True
                generated_digests +=1
                
                print(out_path)
        elif manifest_df["record_type"][i] == "datafile":
            if manifest_df["digest_ran"][i] != True:
                print("hip hip hooray")
                file_path = manifest_df["local_path"][i]
                digest = generate_datafile_digest(file_path)
                out_path = save_digest_yaml(digest, Path("outputs/digests"))
                manifest_df.loc[i, "digest_ran"] = True
                generated_digests +=1
                
                print(out_path)
    manifest_df.to_csv(MANIFEST_CSV, index = False, encoding = "utf-8")
    return generated_digests


