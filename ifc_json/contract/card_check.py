# SPDX-License-Identifier: Apache-2.0
"""haparchida card contract kit: validation, IDs and shared normalizers.

This file belongs to the haparchida card contract kit. The kit is byte-identical
in every haparchida repository that writes or reads cards. The canonical copy is
`aec_orchestrator/contract/` in haparchida-aec-orchestrator. Never edit
a copy: change the canonical kit, then run
`haparchida-aec-orchestrator contract export --to <repo>/<package>/contract`.

Standard library only (Python >= 3.10).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

KIT_DIR = Path(__file__).resolve().parent
CARD_SCHEMA_ID = "haparchida.card/1"
REGISTRY_SCHEMA_ID = "haparchida.registry/1"
KIT_MANIFEST = "KIT.sha256"

_UTC_Z_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_NAIVE_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
EMAIL_RE = re.compile(r"[\w.%+-]+@[\w-]+(?:\.[\w-]+)*\.[^\W\d_]{2,}")  # also names and domains with umlauts
# Absolute or personal paths anywhere inside a string ("Page 2: see <home folder>/plan.pdf").
# Plain relative paths ("sheets/plan.pdf", "../x") do not match; http(s) URLs are removed first.
_ABS_PATH_RE = re.compile(
    r"(?<![\w.~/\\-])/(?:Users|home|root|var|tmp|private|Volumes|mnt|media|run/media|opt|etc)/"  # POSIX home, volume, system
    r"|(?<![A-Za-z0-9])[A-Za-z]:[\\/]"  # Windows drive: C:\ or C:/
    r"|\\\\[^\\\s]+\\"  # UNC share: \\server\
    r"|(?<![A-Za-z0-9])(?i:file:/)"  # file URL
    r"|(?<![\w.~/\\-])~[\\/]"  # home shortcut: ~/
)
_HTTP_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_USER_FOLDER_RE = re.compile(r"(?:^|[\\/])(?:Users|home)[\\/]$", re.IGNORECASE)
_FILE_NAME_RE = re.compile(r"\.[A-Za-z0-9]{1,8}(?![A-Za-z0-9])")


def has_local_path(text: str) -> bool:
    """True if `text` holds an absolute or personal file path anywhere; http(s) URLs do not count."""
    return _ABS_PATH_RE.search(_HTTP_URL_RE.sub(" ", text)) is not None


def redact_local_paths(text: str) -> str:
    """Cut every local path down to its file name ("see C:\\a b\\plan.pdf" -> "see plan.pdf").

    Folder names may contain spaces, so each line is cut from its first local path to its last
    separator. A path without a file name (a folder, a user name) becomes "[redacted-path]".
    """
    def _line(m: re.Match[str]) -> str:
        line = m.group(0)
        masked = _HTTP_URL_RE.sub(lambda u: " " * len(u.group(0)), line)
        hit = _ABS_PATH_RE.search(masked)
        if hit is None:
            return line
        cut = max(masked.rfind("/"), masked.rfind("\\")) + 1
        tail = line[cut:]
        if _USER_FOLDER_RE.search(masked[hit.start():cut]) or not _FILE_NAME_RE.search(tail):
            tail = "[redacted-path]"
        return line[:hit.start()] + tail

    return re.sub(r"[^\r\n]+", _line, text)


# --------------------------------------------------------------------------- kit files

def _load_json(name: str) -> Any:
    return json.loads((KIT_DIR / name).read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def vocab() -> dict:
    """The shared vocabulary (read-only: do not mutate the returned dict)."""
    return _load_json("vocab_v1.json")


@lru_cache(maxsize=None)
def card_schema() -> dict:
    return _load_json("card_v1.schema.json")


@lru_cache(maxsize=None)
def context_schema() -> dict:
    return _load_json("context_v1.schema.json")


def kit_file_list(kit_dir: Path | str = KIT_DIR) -> list[str]:
    """Kit files (relative POSIX paths) that KIT.sha256 must cover."""
    root = Path(kit_dir)
    out = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        if rel == KIT_MANIFEST or "__pycache__" in p.parts or p.suffix == ".pyc" or p.name == ".DS_Store":
            continue
        out.append(rel)
    return out


def compute_kit_manifest(kit_dir: Path | str = KIT_DIR) -> str:
    root = Path(kit_dir)
    lines = []
    for rel in kit_file_list(root):
        digest = hashlib.sha256((root / rel).read_bytes()).hexdigest()
        lines.append(f"{digest}  {rel}\n")
    return "".join(lines)


def kit_hash(kit_dir: Path | str = KIT_DIR) -> str:
    """SHA-256 of KIT.sha256: one value that pins the whole kit."""
    return hashlib.sha256((Path(kit_dir) / KIT_MANIFEST).read_bytes()).hexdigest()


def verify_kit(kit_dir: Path | str = KIT_DIR) -> list[str]:
    """Compare the kit files with KIT.sha256. Returns a list of problems (empty = intact)."""
    root = Path(kit_dir)
    manifest_path = root / KIT_MANIFEST
    if not manifest_path.is_file():
        return [f"missing {KIT_MANIFEST}"]
    recorded: dict[str, str] = {}
    for line in manifest_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        digest, _, rel = line.partition("  ")
        recorded[rel] = digest
    actual: dict[str, str] = {}
    for line in compute_kit_manifest(root).splitlines():
        digest, _, rel = line.partition("  ")
        actual[rel] = digest
    problems = []
    for rel in sorted(set(recorded) | set(actual)):
        if rel not in actual:
            problems.append(f"missing file: {rel}")
        elif rel not in recorded:
            problems.append(f"file not in {KIT_MANIFEST}: {rel}")
        elif recorded[rel] != actual[rel]:
            problems.append(f"changed file: {rel}")
    return problems


# --------------------------------------------------------------------------- JSON and IDs

def canonical_dumps(obj: Any) -> str:
    """Compact, key-sorted JSON used for hashing."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def json_text(obj: Any) -> str:
    """The file format for cards and registries: sorted keys, indent 2, UTF-8, trailing newline."""
    return json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def stable_hash(*parts: Any, length: int = 16) -> str:
    joined = "|".join("" if p is None else (p if isinstance(p, str) else canonical_dumps(p)) for p in parts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:length]


def doc_id_of(sha256: str) -> str:
    return (sha256 or "")[:12]


def card_id(tool: str, source_sha256: str) -> str:
    return "card_" + stable_hash(CARD_SCHEMA_ID, tool, source_sha256, length=16)


def sha256_file(path: Path | str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def bundle_sha256(input_hashes: Iterable[str]) -> str:
    """Hash of a CDE bundle: SHA-256 over the sorted input file hashes."""
    return hashlib.sha256("\n".join(sorted(h.lower() for h in input_hashes)).encode("ascii")).hexdigest()


def finalize_card(card: dict) -> dict:
    """Sort a card into its canonical order and fill card_id and doc_id. Returns the same dict."""
    producer = card.get("producer") or {}
    source = card.get("source") or {}
    if source.get("sha256"):
        source["doc_id"] = doc_id_of(source["sha256"])
        card["card_id"] = card_id(producer.get("tool", ""), source["sha256"])
    for subject in card.get("subjects", []):
        subject["claims"] = sorted(
            subject.get("claims", []),
            key=lambda c: (c.get("key", ""), c.get("evidence", ""), canonical_dumps(c.get("value"))),
        )
    card["subjects"] = sorted(card.get("subjects", []), key=lambda s: (s.get("type", ""), s.get("ref", "")))
    card["relations"] = sorted(
        {canonical_dumps(r): r for r in card.get("relations", [])}.values(),
        key=lambda r: (r.get("from", ""), r.get("rel", ""), r.get("to", "")),
    )
    card["outputs"] = sorted(card.get("outputs", []), key=lambda o: (o.get("role", ""), o.get("path", "")))
    card["warnings"] = sorted(set(card.get("warnings", [])))
    if "inputs" in source:
        source["inputs"] = sorted(source["inputs"], key=lambda i: (i.get("role", ""), i.get("filename", ""), i.get("sha256", "")))
    return card


# --------------------------------------------------------------------------- time

def _fmt_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_generated_at(explicit: str | None = None) -> str:
    """Timestamp for an output: the explicit value, else SOURCE_DATE_EPOCH, else now (UTC, with Z)."""
    if explicit:
        text = explicit.strip()
        if _DATE_RE.match(text):
            return text + "T00:00:00Z"
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"invalid --generated-at value: {explicit!r}") from exc
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return _fmt_utc(dt)
    sde = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if sde:
        if not re.fullmatch(r"[0-9]+", sde):
            raise ValueError(
                f"invalid SOURCE_DATE_EPOCH value: {sde[:40]!r} (expected whole seconds since 1970-01-01 UTC)"
            )
        try:
            return _fmt_utc(datetime.fromtimestamp(int(sde), tz=timezone.utc))
        except (OverflowError, OSError, ValueError) as exc:
            raise ValueError(f"SOURCE_DATE_EPOCH value is out of range: {sde[:40]!r}") from exc
    return _fmt_utc(datetime.now(timezone.utc))


def normalize_timestamp(raw: Any) -> tuple[str | None, dict]:
    """(value, qualifiers). Zoned input becomes RFC 3339 UTC with Z. Naive input keeps
    its wall-clock value and gets qualifiers {"tz": "unknown"}; it is never silently shifted."""
    if raw is None or str(raw).strip() == "":
        return None, {}
    text = str(raw).strip()
    if _DATE_RE.match(text):
        return text, {}
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        dt = None
        for fmt in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%Y-%m-%d %H:%M:%S"):
            try:
                dt = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        if dt is None:
            return None, {}
    if dt.tzinfo is None:
        return dt.strftime("%Y-%m-%dT%H:%M:%S"), {"tz": "unknown"}
    return _fmt_utc(dt), {}


def parse_date(raw: Any) -> str | None:
    """ISO date from 2026-11-18, 18.11.2026 or an unambiguous 18/11/2026, also with a time after it. None otherwise.
    The day is the one that is written; a time zone does not move it."""
    if raw is None:
        return None
    text = str(raw).strip()
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})(?:\b|(?=T\d))", text)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    else:
        m = re.search(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b", text)
        if m:
            d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        else:
            m = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", text)
            if not m:
                return None
            a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if a > 12 >= b:
                d, mo = a, b
            elif b > 12 >= a:
                d, mo = b, a
            else:
                return None
    try:
        return datetime(y, mo, d).strftime("%Y-%m-%d")
    except ValueError:
        return None


# --------------------------------------------------------------------------- numbers and units

def round_si(value: float, places: int = 4) -> float:
    out = round(float(value), places)
    return 0.0 if out == 0 else out


_SPACE = r"[^\S\r\n\t\f\v]"  # a space, also no-break, thin and narrow; a line break or a tab separates two values
# 1 234,5 / 1'234.50 first, then everything without spaces
_NUMBER_RE = re.compile(
    rf"[-+]?{_SPACE}*(?:[1-9]\d{{0,2}}(?:(?:{_SPACE}|['\u2019])\d{{3}})+(?!\d)(?:[.,]\d+)?|\d[\d.,]*)"
)


def parse_number(raw: Any) -> float | None:
    """Parse 21.20, 21,20, 1.234,56, 1,234.56, 1'234.56 or '1 234,5'. A single comma is a decimal comma.
    Of several separate numbers the first one counts."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    m = _NUMBER_RE.search(str(raw).replace("\u2212", "-"))
    if not m:
        return None
    num = re.sub(r"[\s'\u2019]", "", m.group(0))
    sign = -1.0 if num.startswith("-") else 1.0
    num = num.lstrip("+-").rstrip(".,")
    if "," in num and "." in num:
        if num.rfind(",") > num.rfind("."):
            num = num.replace(".", "").replace(",", ".")
        else:
            num = num.replace(",", "")
    elif num.count(",") == 1:
        num = num.replace(",", ".")
    elif num.count(",") > 1:
        num = num.replace(",", "")
    elif num.count(".") > 1:
        num = num.replace(".", "")
    try:
        return sign * float(num)
    except ValueError:
        return None


def parse_scale(raw: Any) -> int | None:
    """'1:100' or 'M 1 : 50' -> 100 / 50. Imperial scales return None."""
    if raw is None:
        return None
    m = re.search(r"(?<![\d.])1\s*:\s*(\d{1,6})(?![\d.])", str(raw))
    return int(m.group(1)) if m else None


_ELEV_RE = re.compile(
    r"(?<![A-Za-z])(?P<label>OKFF|OKFB|FFL|OKRF|OKRD|OKR|SSL|UKRD|UKD|ELEV|EL\.?)?\s*[:=]?\s*"
    rf"(?P<sign>[±+\-−]?)\s*(?P<num>\d{{1,3}}(?:(?:[.'’]|{_SPACE})\d{{3}})+,\d+|\d{{1,3}}(?:(?:[,'’]|{_SPACE})\d{{3}})+\.\d+"
    rf"|[1-9]\d{{0,2}}(?:['’]\d{{3}})+(?!\d)|[1-9]\d{{0,2}}(?:{_SPACE}\d{{3}})+(?=\s*(?:mm|cm|m)\b)"  # a space groups only before a unit
    r"|\d+(?:[.,]\d+)?)\s*(?P<unit>mm|cm|m)?(?![A-Za-z])\s*"
    r"(?P<abs>ü\.?\s*N\.?\s*H?\.?\s*N\.?|ü\.?\s*M\.?|ü\.?\s*A\.?|NHN|NN|NAP|NGF|IGN69|ODN|AOD|DHHN2016|DHHN92|EVRF2019)?",
    re.IGNORECASE,
)


def parse_elevation(raw: Any) -> dict | None:
    """'OKFF +3.20' -> {'kind': 'ffl', 'value_m': 3.2, 'raw': 'OKFF +3.20'}. Default unit is metres."""
    if raw is None:
        return None
    text = str(raw).strip()
    for m in _ELEV_RE.finditer(text):
        label, sign = m.group("label"), m.group("sign")
        if not label and not sign:
            continue
        value = parse_number(m.group("num"))
        if value is None:
            continue
        unit = (m.group("unit") or "m").lower()
        if unit == "mm" and re.fullmatch(r"[1-9]\d{0,2}[.,]\d{3}", m.group("num")):
            value *= 1000  # 3.200 mm are 3200 mm: millimetres have no three decimals
        value = value / 1000.0 if unit == "mm" else value / 100.0 if unit == "cm" else value
        if sign in ("-", "−"):
            value = -value
        kind = "relative"
        if m.group("abs"):
            kind = "absolute"
        elif label:
            kind = _lookup_in(vocab()["elevation_kinds"], label) or "elevation"
        return {"kind": kind, "value_m": round_si(value), "raw": text}
    return None


# --------------------------------------------------------------------------- text and vocabulary

_FOLD = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "ẞ": "ss"})


def normalize_text(value: Any) -> str:
    """Matching form: NFKC, camelCase split, lower case, umlauts folded, accents dropped,
    every non-alphanumeric run turned into one space."""
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value))
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)
    text = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", text)
    text = text.lower().translate(_FOLD)
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


@lru_cache(maxsize=None)
def _alias_index(table: str) -> tuple[tuple[str, str], ...]:
    spec = vocab()[table]
    pairs: dict[str, str] = {}
    for value in spec.get("enum", []):
        pairs.setdefault(normalize_text(value), value)
    for value, aliases in spec.get("aliases", {}).items():
        for alias in aliases:
            pairs[normalize_text(alias)] = value
    return tuple(sorted(pairs.items(), key=lambda kv: (-len(kv[0]), kv[0])))


def _lookup_in(groups: dict[str, list[str]], raw: Any) -> str | None:
    key = normalize_text(raw)
    for name, words in groups.items():
        if key in {normalize_text(w) for w in words}:
            return name
    return None


def lookup(table: str, raw: Any) -> str | None:
    """Exact (normalized) alias lookup in a vocabulary table."""
    key = normalize_text(raw)
    if not key:
        return None
    for alias, value in _alias_index(table):
        if alias == key:
            return value
    return None


_NEGATED_RE = re.compile(
    r"\b(?:not|never|non|no longer|(?:is|are|was|were|has|have|did|does|do)n t|nicht|kein|keine|ohne|niet|geen|pas|sans)"
    r"(?: (?:yet|been|be|fully|formally|officially|finally|noch|mehr|encore))* ?$"
)


def match_phrase(table: str, raw: Any) -> tuple[str | None, str | None]:
    """Find an alias inside free text. Longest alias wins; ties go to the earliest position.
    A negated alias ("not approved", "not yet approved") rules out its value and every shorter alias inside it.
    Returns (value, matched_alias) or (None, None)."""
    text = " " + normalize_text(raw) + " "
    if not text.strip():
        return None, None
    found: list[tuple[int, int, str, str]] = []
    negated: list[tuple[int, int, str]] = []
    for alias, value in _alias_index(table):
        pos = text.find(" " + alias + " ")
        while pos >= 0:
            if _NEGATED_RE.search(text[:pos]):
                negated.append((pos, pos + len(alias), value))
            else:
                found.append((-len(alias), pos, value, alias))
            pos = text.find(" " + alias + " ", pos + 1)
    best = min(
        (f for f in found if not any(f[2] == value or (start <= f[1] and f[1] - f[0] <= end) for start, end, value in negated)),
        default=None,
    )
    return (best[2], best[3]) if best else (None, None)


def compatible(table: str, a: Any, b: Any) -> bool:
    """Equal, or one is the parent of the other in the table hierarchy (mechanical vs mep)."""
    if a == b:
        return True
    hierarchy = vocab().get(table, {}).get("hierarchy", {})
    return hierarchy.get(a) == b or hierarchy.get(b) == a


_SUIT_RE = re.compile(r"(?<![A-Za-z0-9])(S[0-7]|A[1-9][0-9]?|B[1-9][0-9]?|CR)(?![A-Za-z0-9])", re.IGNORECASE)


def suitability_code(raw: Any) -> str | None:
    """Suitability code inside a status text ('Shared S3' -> 'S3'). Use on status fields only."""
    if raw is None:
        return None
    m = _SUIT_RE.search(str(raw))
    return m.group(1).upper() if m else None


def status_from_suitability(code: str | None) -> str | None:
    if not code:
        return None
    code = code.upper()
    table = vocab()["suitability"]["status_by_prefix"]
    if code in table:
        return table[code]
    return table.get(code[0])


def discipline_from_role(code: Any, table: str = "generic", overrides: dict | None = None) -> str | None:
    """Discipline for an ISO 19650 role code, from a role-code table plus project overrides."""
    if code is None:
        return None
    key = str(code).strip().upper()
    if overrides and key in {k.upper() for k in overrides}:
        return {k.upper(): v for k, v in overrides.items()}[key]
    return vocab()["role_code_tables"].get(table, {}).get("codes", {}).get(key)


def document_type_from_iso_type(code: Any, overrides: dict | None = None) -> str | None:
    if code is None:
        return None
    key = str(code).strip().upper()
    if overrides and key in overrides:
        value = overrides[key]
        return value[0] if isinstance(value, (list, tuple)) else value
    return vocab()["document_type"]["iso_type_codes"].get(key)


# --------------------------------------------------------------------------- ISO 19650 names

_ISO_FIELDS = ("project", "originator", "volume", "level", "type", "role", "number")
_ISO_RE = re.compile(r"^([A-Z0-9]+)-([A-Z0-9]+)-([A-Z0-9]+)-([A-Z0-9]+)-([A-Z0-9]+)-([A-Z0-9]+)-([A-Z0-9]+)$")
_REV_SUFFIX_RE = re.compile(
    r"^(?P<base>.+?)(?:_(?:rev(?:ision)?|index|ind)?[_ .-]?|[ -](?:rev(?:ision)?|index|ind)[_ .-]?)"
    r"(?P<rev>[A-Z]\d{1,3}(?:\.\d{1,2})?|[A-Z])$",
    re.IGNORECASE,
)


def container_key(value: Any) -> str:
    """Comparison form of a container ID: trimmed and upper case."""
    return str(value or "").strip().upper()


def pseudonymize_actor(raw_actor: Any, contractual_role: str = "unknown", salt: str | None = None) -> str | None:
    """Return a salted pseudonym preserving contractual role: `role:<role>#<12hex>`.

    Without an explicit, non-empty project salt the result is None: a hash with a public or
    missing salt can be reversed with a list of names. Callers then keep the role only.
    """
    if not str(salt or "").strip():
        return None
    role = normalize_text(contractual_role).replace(" ", "_") or "unknown"
    valid_roles = set(vocab().get("contractual_role", {}).get("enum", ()))
    if valid_roles and role not in valid_roles:
        role = "unknown"
    text = str(raw_actor or "").strip().lower()
    digest = hashlib.sha256(f"{salt}:{role}:{text}".encode("utf-8")).hexdigest()[:12]
    return f"role:{role}#{digest}"


def parse_iso19650(value: Any, *, custom_regex: str | None = None) -> dict | None:
    """Split a 7-field ISO 19650 container name (or custom project regex with named groups); None if non-matching."""
    key = container_key(value)
    if custom_regex:
        m_custom = re.match(custom_regex, key)
        if m_custom and m_custom.groupdict():
            return {k: v for k, v in m_custom.groupdict().items() if v is not None}
    m = _ISO_RE.match(key)
    return dict(zip(_ISO_FIELDS, m.groups())) if m else None


def container_from_filename(filename: str) -> tuple[str, str | None]:
    """(container_id, revision) from a file name: 'X_C01.pdf' -> ('X', 'C01'), 'X_RevC.pdf' -> ('X', 'C')."""
    stem = re.sub(r"\.[A-Za-z0-9]{1,6}$", "", Path(str(filename)).name.strip())
    if parse_iso19650(stem):
        return stem, None
    m = _REV_SUFFIX_RE.match(stem)
    if m and m.group("base").strip():
        return m.group("base").strip(), m.group("rev").upper()
    return stem, None


# --------------------------------------------------------------------------- levels

def _level_words() -> list[tuple[str, str]]:
    words = vocab()["level_code"]["words"]
    pairs = [(normalize_text(w), cls) for cls, ws in words.items() for w in ws]
    return sorted(pairs, key=lambda p: (-len(p[0]), p[0]))


# "Haus 2 OG 3": the 2 counts buildings, not storeys
_BUILDING_NUMBER_RE = re.compile(
    r"\b(?:haus|gebaeude|gebaeudeteil|bauteil|bt|bauabschnitt|ba|trakt|block|turm|halle|treppenhaus|aufgang|stiege|fluegel|building|bldg|tower|wing|gebouw|blok|batiment|edificio|bygning) \d{1,3}\b"
)


def _token_number(token: str) -> int | None:
    m = re.fullmatch(r"(\d{1,3})(?:st|nd|rd|th|e|er|te|ste)?", token)
    if m:
        return int(m.group(1))
    return vocab()["level_code"]["ordinal_words"].get(token)


def parse_level_label(raw: Any, *, convention: str = "european") -> dict:
    """Map a storey label to a UK-NA-style level code.

    Returns {"code", "ambiguous", "rule", "confidence", "number"}. Ambiguous labels
    (Dachgeschoss, 'Level 1', foundation, Galerie) return code None and ambiguous True:
    the orchestrator resolves them by elevation order or asks the user.
    When `convention="us"`, English ordinal floors ('1st floor', 'First floor') shift by -1
    so 1st floor maps to `00` (ground).
    """
    out = {"code": None, "ambiguous": False, "rule": "unrecognized", "confidence": None, "number": None}
    raw_str = str(raw or "").strip()
    # French R+N / R-N / SS-N and Italian/Spanish P1 / S1 shorthands
    m_fr_up = re.fullmatch(r"R\s*\+\s*(\d{1,2})", raw_str, re.IGNORECASE)
    if m_fr_up:
        n = int(m_fr_up.group(1))
        out.update(code=f"{n:02d}", rule="fr.r_plus", confidence="high", number=n)
        return out
    m_fr_dn = re.fullmatch(r"(?:R\s*[-\u2212]\s*|SS\s*[-\u2212]?\s*)(\d{1,2})", raw_str, re.IGNORECASE)
    if m_fr_dn and int(m_fr_dn.group(1)) > 0:
        n = int(m_fr_dn.group(1))
        out.update(code=f"B{n}", rule="fr.r_minus", confidence="high", number=-n)
        return out
    m_neg = re.fullmatch(r"\s*[-\u2212]\s*(\d{1,2})\s*", raw_str)
    if m_neg and int(m_neg.group(1)) > 0:
        out.update(code=f"B{int(m_neg.group(1))}", rule="number_negative", confidence="medium", number=-int(m_neg.group(1)))
        return out
    text = re.sub(r"\b(\d{1,2})(og|ug|eg|kg|dg)\b", r"\1 \2", normalize_text(raw))
    if not text:
        out["rule"] = "empty"
        return out
    compact = text.replace(" ", "").upper()
    if re.fullmatch(vocab()["level_code"]["pattern"], compact):
        out.update(code=compact, rule="code", confidence="high")
        return out
    tokens = text.split()
    if len(tokens) == 1 and re.fullmatch(r"\d{1,2}", tokens[0]):
        out.update(code=f"{int(tokens[0]):02d}", rule="number_only", confidence="medium", number=int(tokens[0]))
        return out

    rest = " ".join(_BUILDING_NUMBER_RE.sub(" ", text).split())
    if re.search(r"\d", rest) or not re.search(r"\d\.\s*[^\W\d]", raw_str):  # "Haus 2.OG" is the 2nd storey of the house
        text = rest
    tokens = text.split()
    padded = " " + text + " "
    best = None
    for phrase, cls in _level_words():
        pos = padded.find(" " + phrase + " ")
        if pos >= 0:
            cand = (-len(phrase), pos, cls, phrase)
            if best is None or cand < best:
                best = cand
    if best is None:
        return out
    _, pos, cls, phrase = best
    before = padded[:pos].split()
    after = padded[pos + len(phrase) + 2:].split()
    number = None
    if before:
        number = _token_number(before[-1])
    if number is None and after:
        number = _token_number(after[0])
    if number is None and len(tokens) <= 3:
        for tok in tokens:
            number = _token_number(tok)
            if number is not None:
                break
    out["number"] = number

    if cls == "roof":
        out.update(code="RF", rule="word.roof", confidence="high")
    elif cls == "ground":
        out.update(code="00", rule="word.ground", confidence="high")
    elif cls == "basement":
        out.update(code=f"B{min(number or 1, 99)}", rule="word.basement", confidence="high")
    elif cls == "mezzanine":
        out.update(code=f"M{min(number or 1, 99)}", rule="word.mezzanine", confidence="medium")
    elif cls == "upper":
        if number is None:
            out.update(code="01", ambiguous=True, rule="word.upper_without_number", confidence="low")
        elif phrase in ("floor", "storey", "story"):
            shifted = max(0, number - 1) if convention == "us" else number
            out.update(code=f"{shifted:02d}", rule="word.upper_ordinal_en", confidence="medium")
        else:
            out.update(code=f"{number:02d}", rule="word.upper", confidence="high")
    else:
        out.update(ambiguous=True, rule=f"word.{cls}", confidence="low")
    return out


# --------------------------------------------------------------------------- schema validation (subset)

_ANNOTATIONS = {"$schema", "$id", "title", "description", "$defs", "default", "examples", "$comment"}
_SUPPORTED = {"$ref", "type", "required", "properties", "additionalProperties", "enum", "const", "pattern", "items", "minItems"}


def _is_type(value: Any, name: str) -> bool:
    if name == "null":
        return value is None
    if name == "boolean":
        return isinstance(value, bool)
    if name == "integer":
        return (isinstance(value, int) and not isinstance(value, bool)) or (isinstance(value, float) and value.is_integer())
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if name == "string":
        return isinstance(value, str)
    if name == "array":
        return isinstance(value, list)
    if name == "object":
        return isinstance(value, dict)
    raise ValueError(f"unsupported JSON Schema type: {name}")


def _json_equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    return a == b


def _resolve_ref(root: dict, ref: str) -> dict:
    if not ref.startswith("#/"):
        raise ValueError(f"only local $ref values are supported: {ref}")
    node: Any = root
    for part in ref[2:].split("/"):
        node = node[part.replace("~1", "/").replace("~0", "~")]
    return node


def validate_schema(instance: Any, schema: dict, root: dict | None = None, path: str = "$") -> list[str]:
    """Validate against the JSON Schema keyword subset the kit uses. Unknown keywords raise."""
    root = schema if root is None else root
    unknown = set(schema) - _SUPPORTED - _ANNOTATIONS
    if unknown:
        raise ValueError(f"unsupported JSON Schema keywords at {path}: {sorted(unknown)}")
    errors: list[str] = []
    if "$ref" in schema:
        errors += validate_schema(instance, _resolve_ref(root, schema["$ref"]), root, path)
    if "const" in schema and not _json_equal(instance, schema["const"]):
        errors.append(f"{path}: expected {schema['const']!r}")
    if "enum" in schema and not any(_json_equal(instance, e) for e in schema["enum"]):
        errors.append(f"{path}: {instance!r} is not one of {schema['enum']!r}")
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is_type(instance, t) for t in types):
            errors.append(f"{path}: expected type {'/'.join(types)}")
            return errors
    if isinstance(instance, dict):
        for key in schema.get("required", []):
            if key not in instance:
                errors.append(f"{path}: missing required key '{key}'")
        props = schema.get("properties", {})
        for key, value in instance.items():
            if key in props:
                errors += validate_schema(value, props[key], root, f"{path}.{key}")
            elif "additionalProperties" in schema:
                extra = schema["additionalProperties"]
                if extra is False:
                    errors.append(f"{path}: unexpected key '{key}'")
                elif isinstance(extra, dict):
                    errors += validate_schema(value, extra, root, f"{path}.{key}")
    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errors.append(f"{path}: fewer than {schema['minItems']} items")
        if isinstance(schema.get("items"), dict):
            for i, item in enumerate(instance):
                errors += validate_schema(item, schema["items"], root, f"{path}[{i}]")
    if isinstance(instance, str) and "pattern" in schema and not re.search(schema["pattern"], instance):
        errors.append(f"{path}: {instance!r} does not match {schema['pattern']}")
    return errors


def _iter_strings(obj: Any, path: str = "$"):
    if isinstance(obj, str):
        yield path, obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _iter_strings(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _iter_strings(v, f"{path}[{i}]")


def _check_claim_value(key: str, claim: dict, where: str) -> list[str]:
    spec = vocab()["claim_keys"].get(key)
    if spec is None:
        return []
    errors = []
    value = claim.get("value")
    kind = spec["type"]
    if value is not None:
        ok = True
        if kind == "string":
            ok = isinstance(value, str)
        elif kind == "enum":
            ok = value in vocab()[spec["table"]]["enum"]
        elif kind == "pattern":
            ok = isinstance(value, str) and re.fullmatch(vocab()[spec["table"]]["pattern"], value) is not None
        elif kind == "number":
            ok = _is_type(value, "number")
        elif kind == "integer":
            ok = isinstance(value, int) and not isinstance(value, bool)
        elif kind == "integer_list":
            ok = isinstance(value, list) and all(isinstance(v, int) and not isinstance(v, bool) for v in value)
        elif kind == "date":
            ok = isinstance(value, str) and _DATE_RE.match(value) is not None
        elif kind == "datetime":
            naive_ok = (claim.get("qualifiers") or {}).get("tz") == "unknown" and isinstance(value, str) and _NAIVE_TS_RE.match(value)
            ok = isinstance(value, str) and (_UTC_Z_RE.match(value) is not None or bool(naive_ok))
        elif kind == "sha256":
            ok = isinstance(value, str) and _SHA256_RE.match(value) is not None
        if not ok:
            errors.append(f"{where}: value {value!r} is not a valid {kind} for '{key}'")
    expected_unit = spec.get("unit")
    if claim.get("unit") != expected_unit:
        errors.append(f"{where}: unit for '{key}' must be {expected_unit!r}")
    return errors


def validate_card(card: Any) -> list[str]:
    """Schema plus semantic checks for one card. Returns a list of problems (empty = valid)."""
    errors = validate_schema(card, card_schema())
    if errors:
        return errors
    producer, source = card["producer"], card["source"]
    if card["card_id"] != card_id(producer["tool"], source["sha256"]):
        errors.append("$.card_id: does not match sha256(schema|tool|source.sha256)")
    if source["doc_id"] != doc_id_of(source["sha256"]):
        errors.append("$.source.doc_id: must be the first 12 characters of source.sha256")
    refs = [s["ref"] for s in card["subjects"]]
    if len(refs) != len(set(refs)):
        errors.append("$.subjects: subject refs must be unique")
    claim_keys = vocab()["claim_keys"]
    for si, subject in enumerate(card["subjects"]):
        for ci, claim in enumerate(subject["claims"]):
            where = f"$.subjects[{si}].claims[{ci}]"
            key = claim["key"]
            if key.startswith("x."):
                continue
            spec = claim_keys.get(key)
            if spec is None:
                errors.append(f"{where}: unknown claim key '{key}' (use x.<tool>.<name> for extensions)")
                continue
            if subject["type"] not in spec["subjects"]:
                errors.append(f"{where}: key '{key}' is not allowed on a {subject['type']} subject")
            errors += _check_claim_value(key, claim, where)
    ref_set = set(refs)
    for ri, rel in enumerate(card["relations"]):
        for end in ("from", "to"):
            if rel[end] not in ref_set:
                errors.append(f"$.relations[{ri}].{end}: '{rel[end]}' is not a subject ref in this card")
    for where, text in _iter_strings(card):
        if EMAIL_RE.search(text):
            errors.append(f"{where}: e-mail addresses are not allowed in cards")
        if has_local_path(text):
            errors.append(f"{where}: absolute paths are not allowed in cards")
    return errors


def validate_context(registry: Any) -> list[str]:
    """Schema check for the registry view that converters read with --context."""
    return validate_schema(registry, context_schema())
