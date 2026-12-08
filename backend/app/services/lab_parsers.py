"""
Parser dei referti di laboratorio per formato.

I referti reali non hanno "nome valore unita' riferimento" sulla stessa riga:

- Synlab: nome esame su una riga ("s - GLUCOSIO"), metodo sulla successiva,
  valore + unita' + riferimento + valore precedente sulla terza;
- Bionet: unita', valore e poi il NOME dell'esame (valore prima del nome);
- visite diabetologiche ASL: tabella a gruppi di quattro righe
  (data, esame, unita', valore) interrotta dalle intestazioni di pagina.

Questo modulo riconosce il formato dal testo e applica il parser adatto.
Se il formato non e' riconosciuto usa un parser generico riga per riga, con
filtri che scartano intestazioni, indirizzi, telefoni e partite IVA.

Le funzioni lavorano solo su testo: non toccano database o file, cosi' sono
testabili senza dipendenze (vedi backend/tests/test_lab_parsers.py).
"""
from __future__ import annotations

import logging
import re
import shutil
import subprocess
from datetime import date
from pathlib import Path

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Estrazione testo da PDF
# ---------------------------------------------------------------------------


def extract_pdf_text(path: Path) -> str:
    """
    Testo di un PDF nell'ordine in cui e' stato scritto.

    Preferisce `pdftotext -raw` (poppler-utils): mantiene l'ordine dei flussi
    di testo, su cui si basano i parser per formato. Se pdftotext non e'
    installato usa PyMuPDF.
    """
    exe = shutil.which("pdftotext")
    if exe:
        try:
            out = subprocess.run(
                [exe, "-raw", "-enc", "UTF-8", str(path), "-"],
                capture_output=True,
                timeout=60,
                check=True,
            )
            text = out.stdout.decode("utf-8", errors="replace")
            if text.strip():
                return text
        except (subprocess.SubprocessError, OSError) as exc:
            logger.warning("pdftotext fallito su %s: %s. Uso PyMuPDF.", path, exc)

    import fitz  # import locale: non serve ai test sul solo testo

    doc = fitz.open(str(path))
    try:
        return "\n".join(page.get_text("text") for page in doc)
    finally:
        doc.close()


# ---------------------------------------------------------------------------
# Numeri, unita', riferimenti
# ---------------------------------------------------------------------------

_NUM = r"[-+]?\d+(?:[.,]\d+)*"
_NUM_RE = re.compile(rf"^{_NUM}$")
_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b")


def to_number(token: str) -> float | None:
    """
    Converte un numero in formato italiano o inglese.

    "1,05" -> 1.05, "5.040.000" -> 5040000, "0.20" -> 0.2, "1.027" -> 1027,
    "<30" -> 30.
    """
    t = (token or "").strip().lstrip("<>≤≥*").strip()
    if not t:
        return None
    if not re.fullmatch(r"[-+]?\d+(?:[.,]\d+)*", t):
        return None
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"[-+]?\d{1,3}(?:\.\d{3})+", t):
        t = t.replace(".", "")
    try:
        return float(t)
    except ValueError:
        return None


def parse_date(text: str) -> date | None:
    m = _DATE_RE.search(text or "")
    if not m:
        return None
    d, mth, y = (int(g) for g in m.groups())
    if y < 100:
        y += 2000
    try:
        return date(y, mth, d)
    except ValueError:
        return None


_UNIT_RE = re.compile(
    r"^(?:%|‰|[0-9a-zA-Zµμ/]*[/^*][\w/^*.,²³µμ-]*|"
    r"fL|fl|pg|g|mg|kg|cm|mmHg|mmhg|U/L|mU/L|UI/L|IU/L|ng/mL|G\.S\.D\.)$"
)


def looks_like_unit(token: str) -> bool:
    t = (token or "").strip()
    if not t or _NUM_RE.match(t):
        return False
    if _UNIT_RE.match(t):
        return True
    low = t.lower()
    return low in {"fl", "pg", "mg", "g", "kg", "cm", "mmhg", "kg/m²", "kg/m2", "%"}


_RANGE_PATTERNS = [
    # "70 - 100", "3,90 - 10,20", "12,6 - 45,2", "Da 4 a 6"
    (re.compile(rf"(?:^|\s|da\s)({_NUM})\s*(?:[-–]|a)\s*({_NUM})(?:\s|$)", re.I), "range"),
    (re.compile(rf"fino\s+a\s+({_NUM})", re.I), "max"),
    (re.compile(rf"[<≤]\s*=?\s*({_NUM})"), "max"),
    (re.compile(rf"[>≥]\s*=?\s*({_NUM})"), "min"),
]


def parse_reference(text: str) -> tuple[float | None, float | None, str | None]:
    """Riferimento da testo libero: '70 - 100', '< 34', '≥ 40', 'Fino a 42'."""
    rs = (text or "").strip()
    if not rs:
        return None, None, None
    for rx, kind in _RANGE_PATTERNS:
        m = rx.search(rs)
        if not m:
            continue
        if kind == "range":
            lo, hi = to_number(m.group(1)), to_number(m.group(2))
            if lo is not None and hi is not None and lo <= hi:
                return lo, hi, rs
            continue
        val = to_number(m.group(1))
        if val is None:
            continue
        return (None, val, rs) if kind == "max" else (val, None, rs)
    return None, None, rs


def compute_flag(value: float | None, rmin: float | None, rmax: float | None) -> str | None:
    if value is None:
        return "unknown"
    if rmin is not None and value < rmin:
        return "below_range"
    if rmax is not None and value > rmax:
        return "above_range"
    if rmin is None and rmax is None:
        return None
    return "normal"


# ---------------------------------------------------------------------------
# Nomi degli esami -> codice canonico
# ---------------------------------------------------------------------------

# Regole in ordine: la prima che corrisponde vince. Ogni regola e' una lista di
# parole che devono comparire tutte nel nome normalizzato (maiuscolo, senza
# punteggiatura). Le piu' specifiche stanno prima.
_CODE_RULES: list[tuple[tuple[str, ...], str, str]] = [
    (("HBA1C", "IFCC"), "hba1c_ifcc", "Emoglobina glicata (IFCC)"),
    (("GLICOSILATA", "IFCC"), "hba1c_ifcc", "Emoglobina glicata (IFCC)"),
    (("HBA1C",), "hba1c", "Emoglobina glicata"),
    (("GLICATA",), "hba1c", "Emoglobina glicata"),
    (("GLICOSILATA",), "hba1c", "Emoglobina glicata"),
    (("COLESTEROLO", "NON", "HDL"), "cholesterol_non_hdl", "Colesterolo non HDL"),
    (("LDL",), "ldl", "Colesterolo LDL"),
    (("HDL",), "hdl", "Colesterolo HDL"),
    (("COLESTEROLO",), "cholesterol_total", "Colesterolo totale"),
    (("TRIGLICERIDI",), "triglycerides", "Trigliceridi"),
    (("GLUCOSIO",), "glucose", "Glucosio"),
    (("GLICEMIA",), "glucose", "Glucosio"),
    (("INSULINA",), "insulin", "Insulina"),
    (("CREATININ",), "creatinine", "Creatinina"),
    (("FILTRATO",), "egfr", "eGFR"),
    (("EGFR",), "egfr", "eGFR"),
    (("CLEARANCE",), "creatinine_clearance", "Clearance creatinina"),
    (("AZOTEMIA",), "urea", "Urea"),
    (("UREA",), "urea", "Urea"),
    (("ACIDO", "URICO"), "uric_acid", "Acido urico"),
    (("GOT",), "ast", "AST (GOT)"),
    (("AST",), "ast", "AST (GOT)"),
    (("OSSALACETICA",), "ast", "AST (GOT)"),
    (("GPT",), "alt", "ALT (GPT)"),
    (("ALT",), "alt", "ALT (GPT)"),
    (("PIRUVICA",), "alt", "ALT (GPT)"),
    (("GAMMA", "GT"), "ggt", "GGT"),
    (("GGT",), "ggt", "GGT"),
    (("AMILAS",), "amylase", "Amilasi"),
    (("LIPAS",), "lipase", "Lipasi"),
    (("OMOCISTEINA",), "homocysteine", "Omocisteina"),
    (("VITAMINA", "B12"), "vitamin_b12", "Vitamina B12"),
    (("VITAMINA", "B6"), "vitamin_b6", "Vitamina B6"),
    (("VITAMINA", "D"), "vitamin_d", "Vitamina D (25-OH)"),
    (("FOLAT",), "folate", "Folati"),
    (("ACIDO", "FOLICO"), "folate", "Folati"),
    (("TSH",), "tsh", "TSH"),
    (("FT4",), "ft4", "FT4"),
    (("FT3",), "ft3", "FT3"),
    (("FERRITINA",), "ferritin", "Ferritina"),
    (("SIDEREMIA",), "iron", "Ferro"),
    (("MICROALBUMIN",), "microalbuminuria", "Microalbuminuria"),
    (("PROTEINA", "C", "REATTIVA"), "pcr", "PCR"),
    (("GLOBULI", "BIANCHI"), "wbc", "Leucociti"),
    (("LEUCOCITI",), "wbc", "Leucociti"),
    (("WBC",), "wbc", "Leucociti"),
    (("GLOBULI", "ROSSI"), "rbc", "Globuli rossi"),
    (("RBC",), "rbc", "Globuli rossi"),
    (("EMATOCRITO",), "hematocrit", "Ematocrito"),
    (("MCHC",), "mchc", "MCHC"),
    (("CONC", "EMOGLOBINA"), "mchc", "MCHC"),
    (("MCH",), "mch", "MCH"),
    (("EMOGLOBINA", "CORPUSCOLARE"), "mch", "MCH"),
    (("MCV",), "mcv", "MCV"),
    (("RDW",), "rdw", "RDW"),
    (("MPV",), "mpv", "MPV"),
    (("PIASTRINE",), "platelets", "Piastrine"),
    (("PLT",), "platelets", "Piastrine"),
    (("EMOGLOBINA",), "hemoglobin", "Emoglobina"),
    (("HGB",), "hemoglobin", "Emoglobina"),
    (("NEUTROFILI",), "neutrophils", "Neutrofili"),
    (("LINFOCITI",), "lymphocytes", "Linfociti"),
    (("MONOCITI",), "monocytes", "Monociti"),
    (("EOSINOFILI",), "eosinophils", "Eosinofili"),
    (("BASOFILI",), "basophils", "Basofili"),
    (("PESO",), "weight", "Peso"),
    (("BMI",), "bmi", "BMI"),
    (("PRESSIONE", "SISTOLICA"), "bp_systolic", "Pressione sistolica"),
    (("PRESSIONE", "DIASTOLICA"), "bp_diastolic", "Pressione diastolica"),
    (("CIRCONFERENZA", "VITA"), "waist", "Circonferenza vita"),
    (("ALTEZZA",), "height", "Altezza"),
]

_UNIT_ALIASES = {
    "gr/dL": "g/dL",
    "gr/dl": "g/dL",
    "mmoli/mol": "mmol/mol",
    "IU/L": "U/L",
    "UI/L": "U/L",
    "mg/dl": "mg/dL",
    "Kg/m²": "kg/m²",
    "μmol/L": "µmol/L",
}

_SPECIMEN_PREFIX_RE = re.compile(r"^(?:[a-z]{1,3})\s+-\s+", re.I)


def normalize_name(raw: str) -> str:
    s = _SPECIMEN_PREFIX_RE.sub("", raw or "")
    s = s.upper()
    s = re.sub(r"[^A-Z0-9À-Ü]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    # "H.D.L." -> "HDL", "L.D.L." -> "LDL"
    return re.sub(r"\b([A-Z]) ([A-Z]) ([A-Z])\b", r"\1\2\3", s)


def _slug(raw: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (raw or "").lower()).strip("_")
    return s[:64] or "exam"


_fallback_normalizer = None


def set_fallback_normalizer(fn) -> None:
    """
    Normalizzatore usato quando le regole non riconoscono il nome, ad es.
    quello di extraction.py tollerante agli errori OCR ("CREATIN1NA").
    Deve restituire (codice, nome, confidenza).
    """
    global _fallback_normalizer
    _fallback_normalizer = fn


def canonical_exam(raw: str) -> tuple[str, str, float]:
    """(codice, nome visualizzato, confidenza) per il nome di un esame."""
    norm = normalize_name(raw)
    words = set(norm.split())
    for keys, code, display in _CODE_RULES:
        if all((k in words) or (len(k) > 4 and k in norm) for k in keys):
            return code, display, 0.95
    cleaned = _SPECIMEN_PREFIX_RE.sub("", raw or "").strip()
    if _fallback_normalizer is not None:
        try:
            code, display, conf = _fallback_normalizer(cleaned)
            if conf > 0.5:
                return code, display, conf
        except Exception:  # il fallback non deve mai bloccare l'estrazione
            logger.exception("Normalizzatore di fallback fallito su %r", cleaned)
    return _slug(cleaned), cleaned[:128] or "Esame", 0.5


def _item(
    name: str,
    value: float | None,
    unit: str | None,
    ref_text: str | None,
    *,
    value_text: str | None = None,
    method: str | None = None,
    previous: tuple[float | None, date | None] | None = None,
    code_prefix: str = "",
    confidence: float | None = None,
) -> dict:
    code, display, conf = canonical_exam(name)
    if code_prefix:
        code = f"{code_prefix}{code}"[:64]
        display = f"{display} (urine)" if code_prefix == "urine_" else display
    rmin, rmax, rtext = parse_reference(ref_text or "")
    notes = None

    # Riferimenti a fasce (Synlab): "< 30 Carenza" per la vitamina D e
    # "Iperomocisteina moderata 15-30" non sono intervalli di normalita'.
    # "< 3,4 Carenza": la soglia indica il minimo, non il massimo.
    m_def = re.search(rf"[<≤]\s*({_NUM})\s*(carenza|deficit|insufficien)", rtext or "", re.I)
    if m_def:
        rmin, rmax = to_number(m_def.group(1)), None
    if code == "homocysteine" and rtext and "iperomocisteina" in rtext.lower():
        rmin, rmax = None, 15.0
    if code == "vitamin_d":
        if unit and "nmol" in unit.lower() and value is not None:
            notes = f"Convertito da {fmt(value)} nmol/L"
            value = round(value / 2.496, 1)
            unit = "ng/mL"
        if rtext and re.search(r"carenza|insufficien", rtext, re.I):
            rmin, rmax = 30.0, None

    # Conteggi in /mmc (Bionet) -> unita' SI usate dagli altri laboratori,
    # cosi' i grafici nel tempo restano confrontabili.
    if unit and unit.lower() == "/mmc" and value is not None:
        factor, unit = (1e6, "10^12/L") if code == "rbc" else (1e3, "10^9/L")
        notes = f"Convertito da {fmt(value)} /mmc"
        value = round(value / factor, 3)
        rmin = None if rmin is None else round(rmin / factor, 3)
        rmax = None if rmax is None else round(rmax / factor, 3)

    if unit:
        unit = _UNIT_ALIASES.get(unit, unit)

    prev_val, prev_date = previous or (None, None)
    return {
        "test_code": code,
        "test_name_original": name.strip()[:255],
        "test_name_normalized": display[:128],
        "value_numeric": value,
        "value_text": value_text,
        "unit": unit,
        "reference_min": rmin,
        "reference_max": rmax,
        "reference_text": rtext,
        "flag": compute_flag(value, rmin, rmax) if value_text is None else None,
        "method": (method or None) and method[:128],
        "confidence": confidence if confidence is not None else conf,
        "previous_value_numeric": prev_val,
        "previous_date": prev_date,
        "notes": notes,
    }


def fmt(v: float) -> str:
    return f"{v:g}".replace(".", ",")


# ---------------------------------------------------------------------------
# Riconoscimento formato
# ---------------------------------------------------------------------------


def detect_format(text: str) -> str:
    t = text or ""
    low = t.lower()
    if "synlab" in low and re.search(r"analisi\s+risultati\s+u\.\s*m\.", low):
        return "synlab"
    if "bionet" in low or ("determinazioni richieste" in low and "valori di riferimento" in low):
        return "bionet"
    if "esami ematochimici" in low and re.search(r"\bdata\s*\n\s*esame\s*\n\s*um\s*\n\s*valore", low):
        return "asl_visit"
    return "generic"


# ---------------------------------------------------------------------------
# Synlab
# ---------------------------------------------------------------------------

_SYNLAB_SKIP = re.compile(
    r"^(tel\.|www\.|codice fiscale|data di nascita|data prelievo|data checkin|data referto|"
    r"medico:|cliente:|sig\.|synlab|ati synlab|ragione sociale|p\.iva|ver\.\s|analisi risultati|"
    r"il direttore|firmato|referto sottoscritto|la copia|sostieni|dona il|nota:|stadio|tabella|"
    r"pazienti con|il calcolo|negli stadi|limiti decisionali|per soggetti|il limite|\[|\-{5,}|_{5,}|"
    r"attenzione|italiana di|l.eventuale|quale il gold)",
    re.I,
)
_SYNLAB_SECTION_RE = re.compile(r"^[a-z]{1,3}\s+-\s+(.+)$", re.I)
_SYNLAB_PREV_RE = re.compile(rf"\s+({_NUM}|\S+)\s+(\d{{2}}/\d{{2}}/\d{{2,4}})\s*$")
_SYNLAB_SINGLE_RE = re.compile(
    rf"^(?P<name>[A-Za-zÀ-ÿ][\wÀ-ÿ .()'/-]*?[A-Za-zÀ-ÿ0-9)])\s+(?P<val>{_NUM})\s+(?P<rest>.*)$"
)
_SYNLAB_VALUE_RE = re.compile(rf"^\*?\s*(?P<cmp>[<>≤≥])?\s*(?P<val>{_NUM})(?:\s+(?P<rest>.*))?$")


def _split_previous(rest: str) -> tuple[str, tuple[float | None, date | None] | None]:
    m = _SYNLAB_PREV_RE.search(rest or "")
    if not m:
        return rest, None
    return rest[: m.start()].strip(), (to_number(m.group(1)), parse_date(m.group(2)))


def _unit_and_ref(rest: str) -> tuple[str | None, str]:
    rest = (rest or "").strip()
    if not rest:
        return None, ""
    first, _, tail = rest.partition(" ")
    if looks_like_unit(first):
        return first, tail.strip()
    return None, rest


def parse_synlab(text: str) -> list[dict]:
    lines = [ln.strip() for ln in (text or "").splitlines()]
    items: list[dict] = []
    pending: str | None = None
    method: str | None = None
    section = ""
    pct_block = False
    seen_codes: set[str] = set()

    def add(name, val, rest, cmp_=None):
        rest, prev = _split_previous(rest or "")
        unit, ref = _unit_and_ref(rest)
        prefix = "urine_" if section == "urine" else ""
        it = _item(name, val, unit, ref, method=method, previous=prev, code_prefix=prefix)
        if pct_block and unit == "%" and not it["test_code"].endswith("_pct"):
            it["test_code"] = f"{it['test_code']}_pct"
            it["test_name_normalized"] = f"{it['test_name_normalized']} %"
        if cmp_:
            it["value_text"] = f"{cmp_}{fmt(val)}"
        if it["test_code"] in seen_codes:
            return
        seen_codes.add(it["test_code"])
        items.append(it)

    i = 0
    while i < len(lines):
        ln = lines[i]
        i += 1
        if not ln or ln == "*" or _SYNLAB_SKIP.match(ln):
            continue
        low = ln.lower()
        if low.startswith("metodo:"):
            method = ln.split(":", 1)[1].strip()
            continue
        if low in {"valori percentuali", "formula leucocitaria"}:
            pct_block = True
            continue
        if low == "valori assoluti":
            pct_block = False
            continue

        sec = _SYNLAB_SECTION_RE.match(ln)
        if sec:
            name = sec.group(1).strip()
            # Nome su due righe: "s - COLESTEROLO LDL (DETERMINAZIONE" + "INDIRETTA)"
            if name.count("(") > name.count(")") and i < len(lines) and lines[i].endswith(")"):
                name = f"{name} {lines[i].strip()}"
                i += 1
            method = None
            upper = name.upper()
            if "URINE" in upper:
                section, pending = "urine", None
                continue
            section = ""
            if "EMOCROMOCITOMETRICO" in upper:
                pending, pct_block = None, False
                continue
            # valore sulla stessa riga del nome?
            m_same = re.match(rf"^(?P<name>.*?\D)\s+(?P<val>{_NUM})\s+(?P<rest>.*)$", name)
            if m_same and looks_like_unit(m_same.group("rest").split(" ")[0]):
                add(m_same.group("name"), to_number(m_same.group("val")), m_same.group("rest"))
                pending = None
            else:
                pending = name
            continue

        if pending:
            mv = _SYNLAB_VALUE_RE.match(ln)
            if mv:
                add(pending, to_number(mv.group("val")), mv.group("rest") or "", mv.group("cmp"))
                pending = None
                continue
            # riga non numerica dopo il nome: commento, si continua ad aspettare
            continue

        ms = _SYNLAB_SINGLE_RE.match(ln)
        if ms:
            rest = ms.group("rest")
            unit_tok = rest.split(" ")[0] if rest else ""
            if looks_like_unit(unit_tok):
                add(ms.group("name"), to_number(ms.group("val")), rest)
    return items


# ---------------------------------------------------------------------------
# Bionet
# ---------------------------------------------------------------------------

_BIONET_METHODS = re.compile(
    r"^(colorimetrica|cinetica|cinetica enzimatica|enzimatica colorimetrica|enzimatica|"
    r"immunoturbidimetria|hplc|contatore elettronico|chemiluminescenza|eclia|clia|"
    r"turbidimetria|potenziometria|nefelometria)$",
    re.I,
)
_BIONET_SKIP = re.compile(
    r"^(valori di riferimento|determinazioni richieste|pagina|a\.s\.l\.|via |data di nascita|"
    r"salerno li|privato|reparto|dr\.|\(\d)",
    re.I,
)
_BIONET_NAME_UNIT_RE = re.compile(
    r"^(?P<name>[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ .()'-]*?)\s+(?P<unit>%|/mmc|gr/dL|g/dL|fL|pg|mmol/mol|G\.S\.D\.)$"
)
_BIONET_INLINE_RE = re.compile(
    rf"^(?P<name>[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ .()'-]*?)\s+(?P<val>{_NUM})\s+(?P<ref>(?:{_NUM}\s*-\s*{_NUM}|fino a\s+{_NUM}|<\s*{_NUM}).*)$",
    re.I,
)


def _is_upper_name(ln: str) -> bool:
    letters = re.sub(r"[^A-Za-zÀ-ÿ]", "", ln)
    return len(letters) >= 3 and letters.upper() == letters and not _NUM_RE.match(ln)


def parse_bionet(text: str) -> list[dict]:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    items: list[dict] = []
    seen: set[str] = set()
    section = ""

    def add(it: dict):
        if it["test_code"] in seen:
            return
        seen.add(it["test_code"])
        items.append(it)

    i = 0
    n = len(lines)
    while i < n:
        ln = lines[i]
        if _BIONET_SKIP.match(ln):
            i += 1
            continue
        up = ln.upper()
        if up == "URINE":
            section = "urine"
        elif up in {"ESAME EMOCROMOCITOMETRICO", "MICROALBUMINURIA"}:
            section = "" if up == "ESAME EMOCROMOCITOMETRICO" else section

        # A) unita' / valore / NOME / metodo / riferimento
        if (
            i + 2 < n
            and looks_like_unit(ln)
            and to_number(lines[i + 1]) is not None
            and _NUM_RE.match(lines[i + 1])
            and _is_upper_name(lines[i + 2])
        ):
            unit, val = ln, to_number(lines[i + 1])
            j = i + 2
            name_parts = []
            while j < n and _is_upper_name(lines[j]) and not _BIONET_METHODS.match(lines[j]):
                name_parts.append(lines[j])
                j += 1
            method = None
            if j < n and _BIONET_METHODS.match(lines[j]):
                method = lines[j]
                j += 1
            ref = lines[j] if j < n else ""
            name = " ".join(name_parts)
            if name.upper() not in {"URINE"}:
                prefix = "urine_" if section == "urine" and "MICROALBUMIN" not in name.upper() else ""
                add(_item(name, val, unit, ref, method=method, code_prefix=prefix))
            i = j + 1
            continue

        # B) "Nome unita'" / "valore riferimento"
        m = _BIONET_NAME_UNIT_RE.match(ln)
        if m and i + 1 < n:
            mv = re.match(rf"^({_NUM})(?:\s+(.*))?$", lines[i + 1])
            if mv:
                name = m.group("name")
                unit = m.group("unit")
                if unit == "%" and name.lower() in {"neutrofili", "eosinofili", "basofili", "linfociti", "monociti"}:
                    it = _item(name, to_number(mv.group(1)), unit, mv.group(2) or "")
                    it["test_code"] += "_pct"
                    it["test_name_normalized"] += " %"
                    add(it)
                elif not (name.lower() == "emoglobina" and unit == "%"):  # percentuale interna dello strumento
                    add(_item(name, to_number(mv.group(1)), unit, mv.group(2) or ""))
                i += 2
                continue

        # C) "Neutrofili 5.800 2.200 - 4.800"
        m = _BIONET_INLINE_RE.match(ln)
        if m and section != "urine":
            add(_item(m.group("name"), to_number(m.group("val")), "/mmc", m.group("ref")))
        i += 1
    return items


# ---------------------------------------------------------------------------
# Visite diabetologiche ASL (tabella data/esame/unita'/valore)
# ---------------------------------------------------------------------------

_ASL_HEADER = re.compile(
    r"(?i:^(azienda sanitaria|asl salerno|visita prenotata|\d+\s*-\s*ds|2-?\s*ds|paziente:|copia di|documento firmato))"
    r"|^[A-Z0-9 .'()/-]*\b(EQUIPE|DIABETOLOGIA)\b[A-Z0-9 .'()/-]*$",
)


def parse_asl_visit(text: str, visit_date: date | None) -> tuple[list[dict], int]:
    """
    Restituisce (valori misurati il giorno della visita, n. valori riportati
    da esami di altre date). Questi ultimi sono di solito copie dei referti di
    laboratorio: non li duplichiamo con la data sbagliata.
    """
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    lines = [ln for ln in lines if not _ASL_HEADER.match(ln)]
    try:
        start = next(
            k for k in range(len(lines) - 3)
            if lines[k].lower() == "data" and lines[k + 1].lower() == "esame"
            and lines[k + 2].lower() == "um" and lines[k + 3].lower() == "valore"
        ) + 4
    except StopIteration:
        return [], 0

    items: list[dict] = []
    skipped = 0
    seen: set[str] = set()
    k = start
    while k + 3 < len(lines):
        d = parse_date(lines[k]) if re.fullmatch(r"\d{1,2}/\d{1,2}/\d{4}", lines[k]) else None
        if d is None:
            break
        name, unit, raw_val = lines[k + 1], lines[k + 2], lines[k + 3]
        k += 4
        val = to_number(raw_val)
        if val is None:
            continue
        if visit_date is not None and d != visit_date:
            skipped += 1
            continue
        it = _item(name, val, unit, "")
        if it["test_code"] in seen:
            continue
        seen.add(it["test_code"])
        items.append(it)
    return items, skipped


# ---------------------------------------------------------------------------
# Parser generico (fallback, anche per OCR)
# ---------------------------------------------------------------------------

_GENERIC_SKIP = re.compile(
    r"\b(tel|fax|via|viale|piazza|p\.?\s?iva|c\.?f\.?|codice|cap|pag|pagina|data|nato|nata|"
    r"richiesta|referto n|cliente|medico|sede|capitale|rea|www|email|e-mail|anni|sesso|cartella|"
    r"prescrizione|ore)\b",
    re.I,
)
_GENERIC_LINE_RE = re.compile(
    rf"^(?P<name>[A-Za-zÀ-ÿ][\wÀ-ÿ .,()'/\[\]-]*?[A-Za-zÀ-ÿ0-9)\]])\s*[:=]?\s+(?P<cmp>[<>≤≥])?\s*(?P<val>{_NUM})\s*(?P<pct>%)?(?:\s+(?P<rest>.*))?$"
)
_DOSE_UNITS = {"mg", "g", "mcg", "ui", "ml", "cp", "cpr", "fl."}
_STATUS_WORDS = {"negativo", "positivo", "reattivo", "non reattivo", "assente", "presente"}


def parse_generic(text: str) -> list[dict]:
    items: list[dict] = []
    seen: set[str] = set()
    for raw in (text or "").splitlines():
        ln = re.sub(r"\s+", " ", raw).strip()
        if len(ln) < 4 or len(ln) > 160:
            continue
        m = _GENERIC_LINE_RE.match(ln)
        if not m:
            continue
        name = m.group("name").strip(" .:-")
        if len(re.sub(r"[^A-Za-zÀ-ÿ]", "", name)) < 2 or len(name) > 60 or len(name.split()) > 6:
            continue
        if _GENERIC_SKIP.search(name):
            continue
        rest = (m.group("rest") or "").strip()
        rest, prev = _split_previous(rest)
        unit = "%" if m.group("pct") else None
        ref = rest
        if unit is None:
            unit, ref = _unit_and_ref(rest)
        # "mg", "g", "cp" da soli sono dosi di farmaci, non unita' di laboratorio
        if unit and unit.lower() in _DOSE_UNITS:
            continue
        code, _display, conf = canonical_exam(name)
        # senza unita' accettiamo solo esami riconosciuti: evita indirizzi, numeri di pratica, ecc.
        if unit is None and conf < 0.75:
            continue
        it = _item(name, to_number(m.group("val")), unit, ref, previous=prev,
                   confidence=conf if unit else min(conf, 0.8))
        if it["test_code"] in seen:
            continue
        seen.add(it["test_code"])
        items.append(it)
    return items


# ---------------------------------------------------------------------------
# Data del documento
# ---------------------------------------------------------------------------

_DATE_HINTS = [
    re.compile(r"data\s+prelievo:?\s*(\d{1,2}/\d{1,2}/\d{2,4})", re.I),
    re.compile(r"data\s+esame/prelievo:?\s*(\d{1,2}/\d{1,2}/\d{2,4})", re.I),
    re.compile(r"\bli,?\s*(\d{1,2}/\d{1,2}/\d{4})", re.I),
    re.compile(r"data e ora visita:?\s*(\d{1,2}/\d{1,2}/\d{4})", re.I),
    re.compile(r"salerno,\s*(\d{1,2}/\d{1,2}/\d{4})", re.I),
    re.compile(r"visita prenotata per il\s*(\d{1,2}/\d{1,2}/\d{4})", re.I),
    re.compile(r"data\s+(?:referto|accettazione|esame):?\s*(\d{1,2}/\d{1,2}/\d{2,4})", re.I),
]


def find_document_date(text: str) -> date | None:
    for rx in _DATE_HINTS:
        m = rx.search(text or "")
        if m:
            d = parse_date(m.group(1))
            if d:
                return d
    return None


# ---------------------------------------------------------------------------
# Punto d'ingresso
# ---------------------------------------------------------------------------


def parse_document_text(text: str) -> tuple[list[dict], dict]:
    """
    Riconosce il formato e restituisce (valori, metadati).
    metadati: format, document_date, skipped_reported_values.
    """
    fmt_name = detect_format(text)
    doc_date = find_document_date(text)
    skipped = 0
    try:
        if fmt_name == "synlab":
            items = parse_synlab(text)
        elif fmt_name == "bionet":
            items = parse_bionet(text)
        elif fmt_name == "asl_visit":
            items, skipped = parse_asl_visit(text, doc_date)
        else:
            items = parse_generic(text)
    except Exception:  # un referto strano non deve bloccare il caricamento
        logger.exception("Parser %s fallito, uso il generico.", fmt_name)
        items = []

    if not items and fmt_name != "generic":
        logger.info("Parser %s senza risultati, provo il generico.", fmt_name)
        items = parse_generic(text)
        fmt_name = f"{fmt_name}+generic"

    return items, {
        "format": fmt_name,
        "document_date": doc_date,
        "skipped_reported_values": skipped,
    }
