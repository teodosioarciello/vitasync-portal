"""
Test del motore di estrazione per formato (app/services/lab_parsers.py).

Le fixture in tests/fixtures/referti/ riproducono la struttura del testo che
`pdftotext -raw` estrae dai referti reali (Synlab, Bionet, visite ASL), ma con
paziente e valori inventati: il repository e' pubblico e non deve contenere
dati sanitari di nessuno. Non servono database ne' PyMuPDF.

Esecuzione:  cd backend && python -m pytest tests -q
"""
from __future__ import annotations

import importlib.util
from datetime import date
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "referti"

# Carica il modulo dal file: cosi' il test non importa app/__init__ e le sue
# dipendenze (database, OCR).
_spec = importlib.util.spec_from_file_location(
    "lab_parsers", BACKEND / "app" / "services" / "lab_parsers.py"
)
lp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lp)


def parse(name: str):
    text = (FIXTURES / name).read_text(encoding="utf-8")
    items, meta = lp.parse_document_text(text)
    return {it["test_code"]: it for it in items}, meta


def check(items: dict, code: str, value: float, unit: str | None = None,
          rmin: float | None = "skip", rmax: float | None = "skip", flag: str | None = "skip"):
    assert code in items, f"{code} non estratto; trovati: {sorted(items)}"
    it = items[code]
    assert it["value_numeric"] == pytest.approx(value), (code, it["value_numeric"])
    if unit is not None:
        assert it["unit"] == unit, (code, it["unit"])
    if rmin != "skip":
        assert it["reference_min"] == (None if rmin is None else pytest.approx(rmin)), (code, it["reference_min"])
    if rmax != "skip":
        assert it["reference_max"] == (None if rmax is None else pytest.approx(rmax)), (code, it["reference_max"])
    if flag != "skip":
        assert it["flag"] == flag, (code, it["flag"])


# --- numeri e riferimenti ---------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("1,05", 1.05), ("5.040.000", 5040000), ("0.20", 0.2), ("13,9", 13.9),
    ("<30", 30), ("137,8", 137.8), ("abc", None), ("", None),
])
def test_to_number(raw, expected):
    assert lp.to_number(raw) == expected


@pytest.mark.parametrize("raw,lo,hi", [
    ("70 - 100", 70, 100), ("< 34", None, 34), ("≥ 40", 40, None),
    ("Fino a 42", None, 42), ("Da 4 a 6", 4, 6), ("<150 Rischio basso", None, 150),
    ("Valore desiderabile < 116", None, 116), ("3,90 - 10,20", 3.9, 10.2),
])
def test_parse_reference(raw, lo, hi):
    rmin, rmax, _ = lp.parse_reference(raw)
    assert rmin == lo and rmax == hi


# --- riconoscimento formato e data -----------------------------------------

@pytest.mark.parametrize("name,fmt,day", [
    ("synlab_esempio_completo.txt", "synlab", date(2024, 3, 14)),
    ("synlab_esempio_vitamine_pancreas.txt", "synlab", date(2024, 11, 5)),
    ("bionet_esempio.txt", "bionet", date(2023, 2, 20)),
    ("asl_visita_tabella.txt", "asl_visit", date(2024, 4, 18)),
    ("asl_visita_testo_libero.txt", "generic", date(2023, 6, 12)),
])
def test_format_and_date(name, fmt, day):
    _, meta = parse(name)
    assert meta["format"] == fmt
    assert meta["document_date"] == day


# --- Synlab ---------------------------------------------------------------

def test_synlab_chimica():
    items, _ = parse("synlab_esempio_completo.txt")
    # nome, metodo e valore su tre righe, con "*" di segnalazione in mezzo
    check(items, "glucose", 104, "mg/dL", 70, 100, "above_range")
    check(items, "hba1c", 6.2, "%", None, 6.5, "normal")
    check(items, "hba1c_ifcc", 44, "mmol/mol", None, 48)
    check(items, "urea", 33, "mg/dL", 19, 49)
    check(items, "creatinine", 0.88, "mg/dL", 0.7, 1.3)
    check(items, "egfr", 104)
    check(items, "ast", 21, "U/L", None, 34, "normal")
    check(items, "alt", 61, "U/L", None, 55, "above_range")
    check(items, "cholesterol_total", 182, rmax=200)
    check(items, "hdl", 42, rmin=40, flag="normal")
    check(items, "triglycerides", 131, rmax=150)
    check(items, "homocysteine", 16.4, rmax=15, flag="above_range")


def test_synlab_emocromo_riga_singola_e_precedente():
    items, _ = parse("synlab_esempio_completo.txt")
    check(items, "wbc", 6.42, "10^9/L", 3.9, 10.2)
    check(items, "rbc", 5.12, "10^12/L")
    check(items, "hemoglobin", 15.1, "g/dL", 13.5, 17.2)  # non la riga in g/L
    check(items, "platelets", 274, "10^9/L", 150, 370)
    check(items, "mchc", 31.0, flag="below_range")
    check(items, "neutrophils_pct", 58.2, "%")
    check(items, "neutrophils", 3.74, "10^9/L")
    assert items["wbc"]["previous_value_numeric"] == pytest.approx(7.15)
    assert items["wbc"]["previous_date"] == date(2023, 10, 2)


def test_synlab_vitamina_d_convertita_in_ng_ml():
    items, _ = parse("synlab_esempio_completo.txt")
    check(items, "vitamin_d", 25.0, "ng/mL", 30, None, "below_range")
    assert "nmol" in items["vitamin_d"]["notes"]


def test_synlab_urine_non_si_confondono_con_il_sangue():
    items, _ = parse("synlab_esempio_completo.txt")
    check(items, "urine_glucose", 0.0)
    check(items, "urine_wbc", 3)
    assert items["glucose"]["value_numeric"] == pytest.approx(104)
    assert items["wbc"]["value_numeric"] == pytest.approx(6.42)


def test_synlab_nome_su_due_righe_vitamine_pancreas():
    items, _ = parse("synlab_esempio_vitamine_pancreas.txt")
    check(items, "ldl", 94, "mg/dL", None, 116, "normal")
    check(items, "lipase", 71, "U/L", 12, 53, "above_range")
    check(items, "amylase", 64, rmax=118)
    check(items, "insulin", 11, rmax=25)
    check(items, "vitamin_b6", 49.0, rmin=12.6, rmax=45.2, flag="above_range")
    check(items, "vitamin_b12", 352, rmin=211, rmax=911, flag="normal")
    # "< 3,4 Carenza" e' una soglia minima
    check(items, "folate", 7.2, rmin=3.4, rmax=None, flag="normal")


def test_synlab_ignora_intestazioni_e_indirizzi():
    items, _ = parse("synlab_esempio_completo.txt")
    bad_words = ("tel.", "via ", "p.iva", "pag.", "data ", "codice", "synlab", "sede", "stadio")
    junk = [i["test_name_original"] for i in items.values()
            if any(w in i["test_name_original"].lower() for w in bad_words)]
    assert junk == []
    unknown = [c for c, i in items.items() if i["confidence"] < 0.9 and not c.startswith("urine_")]
    assert unknown == []


# --- Bionet ----------------------------------------------------------------

def test_bionet_valore_prima_del_nome():
    items, _ = parse("bionet_esempio.txt")
    check(items, "glucose", 97, "mg/dL", 60, 110)
    check(items, "hba1c", 6.4, "%", 4, 6, "above_range")
    check(items, "hba1c_ifcc", 46, "mmol/mol")
    check(items, "creatinine", 0.94)
    check(items, "cholesterol_total", 212, flag="above_range")
    check(items, "hdl", 44)  # "COLESTEROLO H.D.L." non e' il colesterolo totale
    check(items, "triglycerides", 189, flag="above_range")
    check(items, "ast", 19, "U/L", None, 42)  # nome su due righe
    check(items, "alt", 33, "U/L", None, 40)
    check(items, "amylase", 48)
    check(items, "lipase", 31, rmax=67)
    check(items, "microalbuminuria", 0.82, rmax=2)


def test_bionet_emocromo_in_unita_si():
    items, _ = parse("bionet_esempio.txt")
    check(items, "wbc", 6.9, "10^9/L", 4.8, 10.8)
    check(items, "rbc", 5.23, "10^12/L", 4.7, 6.1)
    check(items, "platelets", 245, "10^9/L")
    check(items, "hemoglobin", 15.2, "g/dL")  # non "Emoglobina %"
    check(items, "neutrophils", 4.2, "10^9/L")
    check(items, "neutrophils_pct", 61.0, "%")
    assert "/mmc" in items["wbc"]["notes"]


# --- Visite diabetologiche ASL ---------------------------------------------

def test_asl_visita_solo_misure_del_giorno():
    items, meta = parse("asl_visita_tabella.txt")
    check(items, "weight", 98.5, "kg")
    check(items, "bmi", 31.09)
    check(items, "bp_systolic", 135, "mmHg")
    check(items, "bp_diastolic", 85, "mmHg")  # dopo l'intestazione di pagina
    check(items, "waist", 108, "cm")
    # gli esami di laboratorio riportati con un'altra data non vengono duplicati
    assert "hba1c" not in items and "triglycerides" not in items
    assert meta["skipped_reported_values"] == 3


def test_asl_testo_libero():
    items, _ = parse("asl_visita_testo_libero.txt")
    check(items, "hba1c", 6.6, "%")
    assert set(items) == {"hba1c"}  # non "metformina 500"


# --- Parser generico (formati sconosciuti e OCR) ---------------------------

def test_generico_righe_semplici_e_filtri():
    text = "\n".join([
        "REFERTO",
        "GLUCOSIO 95 mg/dL 70 - 100",
        "GOT (AST) 22 U/L 0 - 35",
        "HbA1c 5.4 % 4.0 - 6.0",
        "COLESTEROLO LDL 110 mg/dL < 130",
        "Via Roma 12",
        "Tel. 089 123456",
        "P.IVA 01234567890",
        "Paracetamolo 1000 mg",
        "Dicloreum 150 mg cp 1 al giorno",
    ])
    items, meta = lp.parse_document_text(text)
    codes = {i["test_code"]: i for i in items}
    assert meta["format"] == "generic"
    assert set(codes) == {"glucose", "ast", "hba1c", "ldl"}
    assert codes["ldl"]["reference_max"] == 130


def test_parser_che_fallisce_non_blocca(monkeypatch):
    def boom(_text):
        raise RuntimeError("formato inatteso")
    monkeypatch.setattr(lp, "parse_synlab", boom)
    text = (FIXTURES / "synlab_esempio_completo.txt").read_text(encoding="utf-8")
    items, meta = lp.parse_document_text(text)
    assert meta["format"].startswith("synlab")
