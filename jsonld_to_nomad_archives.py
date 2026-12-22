#!/usr/bin/env python3
"""
Convert RDF-compatible JSON-LD TrainingResource descriptions into NOMAD *.archive.json files.

Input:
  - a folder with *.jsonld files, OR
  - a .zip containing *.jsonld files (e.g. RDF.zip)

Output:
  - one *.archive.json per input JSON-LD file, written into --outdir
  - a JSONL log file (one line per file) with status + warnings

Target schema:
  nomad_training_resources.schema_packages.schema_package.TrainingResource

Naming:
  - data.title stays clean (no "(Format)")
  - data.entry_name = "<title> (<format>)"
  - metadata.entry_name = "<title> (<format>)" for NOMAD UI entry name
  - output filename is derived from the title + format:
        <title_slug>_(<FormatToken>).archive.json
    Example:
        fairmat_tutorials_1_exploring_data_with_nomad_(VideoFile).archive.json
  - YouTube playlists get the tag "YouTube Playlist" and "(YouTubePlaylist)" in the filename

Notes:
  - YouTube links are written in the short form the plugin uses, for example
    https://www.youtube.com/watch?v=<id>, in identifiers and in relations.
  - NOMAD expects the suffix ".archive.json" (or ".archive.yaml") for archive mainfiles.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
import zipfile
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib.parse import parse_qs, urlencode, urlparse


SCHEMA_QN = "nomad_training_resources.schema_packages.schema_package.TrainingResource"

# Allowed values in the JSON-LD files
ALLOWED_INSTRUCTIONAL = {"Tutorial", "HowTo", "Explanation", "Reference", "Undefined"}
ALLOWED_EDUCATIONAL = {"Beginner", "Intermediate", "Advanced", "Undefined"}
ALLOWED_LRT = {
    "FAIRmatTutorial",
    "NOMADDocumentation",
    "GitRepo",
    "NOMADExamples",
    "SelfLearning",
    "Undefined",
}
ALLOWED_FORMAT = {
    "Video File",
    "Technical Article",
    "Presentation Document",
    "Software Application",
    "Source Code",
    "Undefined",
}
ALLOWED_LICENSE = {
    "CC0",
    "CC BY",
    "MIT License",
    "Apache License 2.0",
    "GNU GPLv3",
    "Undefined",
}
ALLOWED_SUBJECT = {
    "General NOMAD",
    "Publish",
    "Explore",
    "Analyze",
    "ELN",
    "API",
    "Oasis Customization",
    "Oasis Installation",
    "Oasis Configuration",
    "NOMAD Plugins",
    "Develop NOMAD",
    "NeXus",
    "General RDM",
    "Scientific Use Cases",
    "CAMELS",
    "NOMAD CAMELS",
    "NOMAD Encyclopedia",
    "AI",
    "Undefined",
}

# JSON-LD tokens that have a different label in the plugin (schema_package.py enums)
LABEL_MAP = {
    "HowTo": "How To",
    "FAIRmatTutorial": "FAIRmat Tutorial",
    "NOMADDocumentation": "NOMAD Documentation",
    "GitRepo": "Git Repo",
    "NOMADExamples": "NOMAD Examples",
    "SelfLearning": "Self Learning",
}

PLAYLIST_TAG = "YouTube Playlist"

# Relations keys observed in RDF JSON-LD
REL_KEY_MAP = {
    "schema:sameAs": "sameAs",
    "schema:isPartOf": "isPartOf",
    "schema:hasPart": "hasPart",
    "schema:isFormatOf": "isFormatOf",
    "schema:hasFormat": "hasFormat",
    "schema:isReplacedBy": "isReplacedBy",
    "schema:replaces": "replaces",
    "schema:isReferencedBy": "isReferencedBy",
    "schema:references": "references",
    "schema:isBasedOn": "isBasedOn",
}

# Map RDF-ish JSON-LD tokens into your human enum labels
FORMAT_MAP = {
    "schema:VideoObject": "Video File",
    "VideoObject": "Video File",
    "schema:TechArticle": "Technical Article",
    "TechArticle": "Technical Article",
    "schema:SoftwareSourceCode": "Source Code",
    "SoftwareSourceCode": "Source Code",
    # extras
    "schema:PresentationDigitalDocument": "Presentation Document",
    "PresentationDigitalDocument": "Presentation Document",
    "schema:SoftwareApplication": "Software Application",
    "SoftwareApplication": "Software Application",
}

LICENSE_MAP = {
    "https://creativecommons.org/publicdomain/zero/1.0/": "CC0",
    "https://creativecommons.org/licenses/by/4.0/": "CC BY",
    "https://opensource.org/licenses/MIT": "MIT License",
    "https://www.apache.org/licenses/LICENSE-2.0": "Apache License 2.0",
    # allow already-normalized labels too
    "CC0": "CC0",
    "CC BY": "CC BY",
    "MIT License": "MIT License",
    "Apache License 2.0": "Apache License 2.0",
    "GNU GPLv3": "GNU GPLv3",
    "Undefined": "Undefined",
}

FORMAT_TOKEN_MAP = {
    "Video File": "VideoFile",
    "Technical Article": "TechnicalArticle",
    "Presentation Document": "PresentationDocument",
    "Software Application": "SoftwareApplication",
    "Source Code": "SourceCode",
    "Undefined": "Undefined",
}


# Copied from schema_package.py in nomad-training-resources, so that links come out
# the same as in the plugin.
_YOUTUBE_VIDEO_ID_RE = re.compile(r'^[A-Za-z0-9_-]{11}$')


def _canonicalize_youtube_url(url: str) -> str | None:
    if url is None:
        return None
    s = url.strip()
    if s == '':
        return None

    if not (s.startswith('http://') or s.startswith('https://')):
        if (
            s.startswith('youtu.be/')
            or s.startswith('www.youtube.com/')
            or s.startswith('youtube.com/')
            or s.startswith('m.youtube.com/')
            or s.startswith('music.youtube.com/')
        ):
            s = 'https://' + s
        else:
            return None

    try:
        u = urlparse(s)
    except Exception:
        return None

    host = (u.netloc or '').lower()
    if not host:
        return None

    is_youtube = ('youtube.com' in host) or ('youtu.be' in host)
    if not is_youtube:
        return None

    qs = parse_qs(u.query)
    path = u.path or ''

    playlist_id = None
    if 'list' in qs and qs['list']:
        playlist_id = (qs['list'][0] or '').strip() or None

    video_id = None
    if 'v' in qs and qs['v']:
        video_id = (qs['v'][0] or '').strip() or None

    if video_id is None and 'youtu.be' in host:
        seg = path.strip('/').split('/')[0] if path.strip('/') else ''
        video_id = seg.strip() or None

    if video_id is None:
        parts = [p for p in path.split('/') if p]
        if len(parts) >= 2 and parts[0] in {'shorts', 'embed', 'live', 'v'}:
            video_id = (parts[1] or '').strip() or None

    if video_id is not None and not _YOUTUBE_VIDEO_ID_RE.match(video_id):
        video_id = None

    if video_id:
        return f'https://www.youtube.com/watch?{urlencode({"v": video_id})}'

    if playlist_id:
        return f'https://www.youtube.com/playlist?{urlencode({"list": playlist_id})}'

    return None


def _canonicalize_identifier(url: str | None) -> str | None:
    if url is None:
        return None
    s = url.strip()
    if s == '':
        return s

    yt = _canonicalize_youtube_url(s)
    if yt is not None:
        return yt

    return s


def slugify(text: str) -> str:
    """
    Filesystem-safe slug:
      - ASCII
      - lowercase
      - non-alnum -> underscore
      - collapse underscores
    """
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    text = text.lower()
    text = re.sub(r"[^a-z0-9]+", "_", text)
    text = re.sub(r"_+", "_", text).strip("_")
    return text


def _extract_strings(v: Any) -> List[str]:
    """
    Extract strings from common JSON-LD shapes:
      - "string"
      - {"@value": "..."}
      - {"@id": "..."} / {"id": "..."}
      - list of any of the above
    """
    out: List[str] = []

    def handle(x: Any) -> None:
        if x is None:
            return
        if isinstance(x, str):
            s = x.strip()
            if s:
                out.append(s)
            return
        if isinstance(x, (int, float, bool)):
            out.append(str(x))
            return
        if isinstance(x, dict):
            for key in ("@value", "value", "label", "name"):
                if key in x and isinstance(x[key], (str, int, float, bool)):
                    s = str(x[key]).strip()
                    if s:
                        out.append(s)
                    return
            for key in ("@id", "id", "identifier", "url"):
                if key in x and isinstance(x[key], str):
                    s = x[key].strip()
                    if s:
                        out.append(s)
                    return
            return
        if isinstance(x, list):
            for y in x:
                handle(y)

    handle(v)

    uniq: List[str] = []
    for s in out:
        if s not in uniq:
            uniq.append(s)
    return uniq


def _normalize_enum_list(
    raw_value: Any,
    *,
    allowed: set,
    field_name: str,
    warnings: List[str],
) -> List[str]:
    vals = _extract_strings(raw_value)
    if not vals:
        warnings.append(f"{field_name}: missing/empty -> set ['Undefined']")
        return ["Undefined"]

    unknown = [v for v in vals if v not in allowed]
    if unknown:
        warnings.append(f"{field_name}: unknown values dropped -> {unknown}")

    cleaned = [v for v in vals if v in allowed]
    if not cleaned:
        warnings.append(f"{field_name}: no valid values remain -> set ['Undefined']")
        return ["Undefined"]

    if "Undefined" in cleaned and len(cleaned) > 1:
        cleaned = [v for v in cleaned if v != "Undefined"]
        warnings.append(f"{field_name}: removed 'Undefined' because other values exist")

    return cleaned


def _normalize_format(raw_value: Any, warnings: List[str]) -> List[str]:
    raw = _extract_strings(raw_value)
    if not raw:
        warnings.append("format: missing/empty -> set ['Undefined']")
        return ["Undefined"]

    mapped: List[str] = []
    unknown: List[str] = []
    for r in raw:
        m = FORMAT_MAP.get(r)
        if m:
            mapped.append(m)
        elif r in ALLOWED_FORMAT:
            mapped.append(r)
        else:
            unknown.append(r)

    uniq: List[str] = []
    for v in mapped:
        if v not in uniq:
            uniq.append(v)

    if unknown:
        warnings.append(f"format: unknown values -> {unknown}")

    if not uniq:
        warnings.append("format: no known values -> set ['Undefined']")
        return ["Undefined"]

    if "Undefined" in uniq and len(uniq) > 1:
        uniq = [v for v in uniq if v != "Undefined"]
        warnings.append("format: removed 'Undefined' because other values exist")

    return uniq


def _normalize_license(raw_value: Any, warnings: List[str]) -> List[str]:
    raw = _extract_strings(raw_value)
    if not raw:
        warnings.append("license: missing/empty -> set ['Undefined']")
        return ["Undefined"]

    mapped: List[str] = []
    unknown: List[str] = []
    for r in raw:
        m = LICENSE_MAP.get(r)
        if m:
            mapped.append(m)
        elif r in ALLOWED_LICENSE:
            mapped.append(r)
        else:
            unknown.append(r)

    uniq: List[str] = []
    for v in mapped:
        if v not in uniq:
            uniq.append(v)

    if unknown:
        warnings.append(f"license: unknown values -> {unknown}")

    if not uniq:
        warnings.append("license: no known values -> set ['Undefined']")
        return ["Undefined"]

    if "Undefined" in uniq and len(uniq) > 1:
        uniq = [v for v in uniq if v != "Undefined"]
        warnings.append("license: removed 'Undefined' because other values exist")

    return uniq


def _normalize_keywords(raw_value: Any) -> List[str]:
    return _extract_strings(raw_value)


def _get_first_str(d: Dict[str, Any], keys: List[str], default: Optional[str] = None) -> Optional[str]:
    for k in keys:
        if k in d and d[k] not in (None, "", [], {}):
            vals = _extract_strings(d[k])
            if vals:
                return vals[0]
            if isinstance(d[k], str) and d[k].strip():
                return d[k].strip()
    return default


def _build_relations(d: Dict[str, Any]) -> List[Dict[str, Any]]:
    rels: List[Dict[str, Any]] = []
    for jsonld_key, rel_type in REL_KEY_MAP.items():
        if jsonld_key not in d:
            continue
        if d[jsonld_key] in (None, "", [], {}):
            continue
        targets = _extract_strings(d[jsonld_key])
        for t in targets:
            rels.append({"relation_type": rel_type, "target_identifier": _canonicalize_identifier(t)})
    return rels


def _format_token_for_filename(fmt_list: List[str]) -> str:
    fmt = next((f for f in fmt_list if f != "Undefined"), "Undefined")
    token = FORMAT_TOKEN_MAP.get(fmt, fmt.replace(" ", ""))
    token = re.sub(r"[^A-Za-z0-9]+", "", token)
    return token or "Undefined"


def _build_display_name(title: str, fmt_list: List[str]) -> str:
    fmt_for_name = next((f for f in fmt_list if f != "Undefined"), "Undefined")
    return f"{title} ({fmt_for_name})"


@dataclass
class LogLine:
    input_file: str
    output_file: Optional[str]
    status: str
    title: Optional[str]
    identifier: Optional[str]
    data_name: Optional[str]
    entry_name: Optional[str]
    warnings: List[str]
    error: Optional[str] = None


def iter_jsonld_from_zip(zip_path: Path) -> Iterator[Tuple[str, Dict[str, Any]]]:
    with zipfile.ZipFile(zip_path, "r") as z:
        for member in z.namelist():
            if member.endswith("/"):
                continue
            if not member.lower().endswith(".jsonld"):
                continue
            with z.open(member) as f:
                obj = json.load(f)
            yield member, obj


def iter_jsonld_from_dir(dir_path: Path) -> Iterator[Tuple[str, Dict[str, Any]]]:
    for p in sorted(dir_path.rglob("*.jsonld")):
        with p.open("r", encoding="utf-8") as f:
            obj = json.load(f)
        rel = str(p.relative_to(dir_path))
        yield rel, obj


def convert_one(obj: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    warnings: List[str] = []

    title = _get_first_str(obj, ["dct:title", "schema:name", "title", "name"])
    identifier = _get_first_str(obj, ["identifier", "schema:identifier", "@id", "id"])
    if not title:
        raise ValueError("missing title (dct:title / schema:name / title / name)")
    if not identifier:
        raise ValueError("missing identifier (identifier / schema:identifier / id)")
    identifier = _canonicalize_identifier(identifier)

    description = _get_first_str(obj, ["dct:description", "schema:description", "description"], default="") or ""
    if not description.strip():
        warnings.append("description: missing/empty")

    language = _get_first_str(obj, ["language", "schema:inLanguage", "inLanguage"], default="en") or "en"

    date_created = _get_first_str(obj, ["schema:dateCreated", "dateCreated", "dct:created"], default=None)
    date_modified = _get_first_str(obj, ["schema:dateModified", "dateModified", "dct:modified"], default=None)

    instructional = _normalize_enum_list(
        obj.get("instructionalMethod"),
        allowed=ALLOWED_INSTRUCTIONAL,
        field_name="instructional_method",
        warnings=warnings,
    )
    educational = _normalize_enum_list(
        obj.get("educationalLevel"),
        allowed=ALLOWED_EDUCATIONAL,
        field_name="educational_level",
        warnings=warnings,
    )
    lrt = _normalize_enum_list(
        obj.get("learningResourceType"),
        allowed=ALLOWED_LRT,
        field_name="learning_resource_type",
        warnings=warnings,
    )

    instructional = [LABEL_MAP.get(v, v) for v in instructional]
    lrt = [LABEL_MAP.get(v, v) for v in lrt]

    fmt = _normalize_format(obj.get("format"), warnings)
    lic = _normalize_license(obj.get("schema:license") if "schema:license" in obj else obj.get("license"), warnings)

    subject = _normalize_enum_list(
        obj.get("subject"),
        allowed=ALLOWED_SUBJECT,
        field_name="subject",
        warnings=warnings,
    )

    keywords = _normalize_keywords(obj.get("keywords") if "keywords" in obj else obj.get("keyword"))

    display_name = _build_display_name(title, fmt)

    relations = _build_relations(obj)

    data: Dict[str, Any] = {
        "m_def": SCHEMA_QN,
        "entry_name": display_name,  # "<title> (<format>)"
        "title": title,  # clean title
        "identifier": identifier,
        "language": language,
        "description": description,
        "instructional_method": instructional,
        "educational_level": educational,
        "learning_resource_type": lrt,
        "format": fmt,
        "license": lic,
        "subject": subject,
        "keyword": keywords,
    }

    if date_created:
        data["date_created"] = date_created
    if date_modified:
        data["date_modified"] = date_modified
    if relations:
        data["relations"] = relations
    if "youtube.com/playlist" in identifier:
        data["tags"] = [PLAYLIST_TAG]

    archive: Dict[str, Any] = {
        "metadata": {"entry_name": display_name},
        "data": data,
    }

    return archive, warnings


def _pick_output_path(outdir: Path, title: str, fmt_list: List[str], is_playlist: bool = False) -> Path:
    title_slug = slugify(title) or "resource"
    fmt_token = "YouTubePlaylist" if is_playlist else _format_token_for_filename(fmt_list)

    base = f"{title_slug}_({fmt_token})"
    # Keep filenames under typical 255 character limits.
    # Reserve space for suffix + extension.
    max_base_len = 200
    if len(base) > max_base_len:
        base = base[:max_base_len].rstrip("_")

    candidate = outdir / f"{base}.archive.json"
    if not candidate.exists():
        return candidate

    # Avoid overwriting on collisions
    i = 2
    while True:
        cand = outdir / f"{base}__{i}.archive.json"
        if not cand.exists():
            return cand
        i += 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Convert RDF JSON-LD -> NOMAD *.archive.json files")
    parser.add_argument("input", help="Input folder or ZIP (e.g. RDF.zip)")
    parser.add_argument("--outdir", default="nomad_archives", help="Output directory")
    parser.add_argument("--log", default="import_log.jsonl", help="Path to JSONL log file")
    parser.add_argument("--limit", type=int, default=0, help="If >0, only convert first N files (testing)")
    args = parser.parse_args()

    input_path = Path(args.input).expanduser().resolve()
    outdir = Path(args.outdir).expanduser().resolve()
    outdir.mkdir(parents=True, exist_ok=True)
    log_path = Path(args.log).expanduser().resolve()
    log_path.parent.mkdir(parents=True, exist_ok=True)

    if input_path.is_file() and input_path.suffix.lower() == ".zip":
        iterator = iter_jsonld_from_zip(input_path)
    elif input_path.is_dir():
        iterator = iter_jsonld_from_dir(input_path)
    else:
        print(f"ERROR: input must be a directory or a .zip file: {input_path}", file=sys.stderr)
        return 2

    n_total = n_ok = n_warn = n_fail = 0

    with log_path.open("w", encoding="utf-8") as logf:
        for rel_name, obj in iterator:
            n_total += 1
            if args.limit and n_total > args.limit:
                break

            try:
                archive, warnings = convert_one(obj)

                title = archive["data"].get("title") or "resource"
                fmt_list = archive["data"].get("format") or ["Undefined"]
                is_playlist = PLAYLIST_TAG in archive["data"].get("tags", [])
                out_file = _pick_output_path(outdir, title, fmt_list, is_playlist)

                with out_file.open("w", encoding="utf-8") as f:
                    json.dump(archive, f, ensure_ascii=False, indent=2)

                status = "OK" if not warnings else "OK_WITH_WARNINGS"
                if status == "OK":
                    n_ok += 1
                else:
                    n_warn += 1

                ll = LogLine(
                    input_file=rel_name,
                    output_file=str(out_file),
                    status=status,
                    title=archive["data"].get("title"),
                    identifier=archive["data"].get("identifier"),
                    data_name=archive["data"].get("entry_name"),
                    entry_name=archive.get("metadata", {}).get("entry_name"),
                    warnings=warnings,
                )
                logf.write(json.dumps(asdict(ll), ensure_ascii=False) + "\n")

            except Exception as e:
                n_fail += 1
                ll = LogLine(
                    input_file=rel_name,
                    output_file=None,
                    status="FAILED",
                    title=None,
                    identifier=None,
                    data_name=None,
                    entry_name=None,
                    warnings=[],
                    error=str(e),
                )
                logf.write(json.dumps(asdict(ll), ensure_ascii=False) + "\n")

    print("=== Conversion summary ===")
    print(f"Input:  {input_path}")
    print(f"Output: {outdir}")
    print(f"Log:    {log_path}")
    print(f"Files processed: {n_total}")
    print(f"  OK:            {n_ok}")
    print(f"  OK_WITH_WARN:  {n_warn}")
    print(f"  FAILED:        {n_fail}")

    return 0 if n_fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())