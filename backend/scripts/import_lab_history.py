"""
Importa lo storico esami da un CSV come valori gia' confermati.

Serve a far partire i grafici di andamento con i dati gia' raccolti (ad
esempio quelli estratti dal Fascicolo Sanitario Elettronico), senza dover
ricaricare e confermare a mano ogni referto.

Formato del CSV (intestazione obbligatoria, separatore virgola):

    data,codice,esame,valore,unita,rif_min,rif_max,fonte

- data: AAAA-MM-GG
- codice: codice dell'esame. Sono accettati sia i codici dell'app (glucose,
  hba1c, ldl, ...) sia quelli brevi del file storico (glucosio, col_tot, ...)
- rif_min / rif_max: vuoti se non presenti
- fonte: da dove viene il valore (es. "Referto Synlab 17/09/2026"); le righe con
  stessa fonte e stessa data diventano un unico documento

Per ogni gruppo viene creato un documento PDF riassuntivo (consultabile dalla
pagina Documenti) con i valori come esami confermati. Il peso va anche nello
storico misure (WeightMeasurement, source='import'); il BMI non viene
importato perche' l'app lo calcola da peso e altezza.

Lo script e' idempotente: un gruppo gia' importato non viene duplicato.

Uso (dalla cartella del progetto, con docker compose attivo):

    docker compose exec backend python scripts/import_lab_history.py \\
        --csv data/analisi.csv --username <tuo_username>

Aggiungi --dry-run per vedere cosa verrebbe importato senza scrivere nulla.
Il CSV contiene dati sanitari: tienilo in data/ (escluso da git), non nel repository.
"""
import argparse
import csv
import hashlib
import os
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

# Codici brevi del file storico -> (codice app, nome visualizzato)
SHORT_CODES = {
    "hba1c": ("hba1c", "Emoglobina glicata"),
    "glucosio": ("glucose", "Glucosio"),
    "ins": ("insulin", "Insulina"),
    "col_tot": ("cholesterol_total", "Colesterolo totale"),
    "hdl": ("hdl", "Colesterolo HDL"),
    "ldl": ("ldl", "Colesterolo LDL"),
    "trig": ("triglycerides", "Trigliceridi"),
    "creat": ("creatinine", "Creatinina"),
    "egfr": ("egfr", "eGFR"),
    "azot": ("urea", "Urea"),
    "got": ("ast", "AST (GOT)"),
    "gpt": ("alt", "ALT (GPT)"),
    "amil": ("amylase", "Amilasi"),
    "lip": ("lipase", "Lipasi"),
    "omoc": ("homocysteine", "Omocisteina"),
    "vitd": ("vitamin_d", "Vitamina D (25-OH)"),
    "b12": ("vitamin_b12", "Vitamina B12"),
    "b6": ("vitamin_b6", "Vitamina B6"),
    "hgb": ("hemoglobin", "Emoglobina"),
    "wbc": ("wbc", "Leucociti"),
    "plt": ("platelets", "Piastrine"),
    "peso": ("weight", "Peso"),
    "bmi": ("bmi", "BMI"),
    "pas": ("bp_systolic", "Pressione sistolica"),
    "pad": ("bp_diastolic", "Pressione diastolica"),
}


def _num(raw: str | None) -> float | None:
    raw = (raw or "").strip().replace(",", ".")
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _flag(value: float | None, rmin: float | None, rmax: float | None) -> str | None:
    if value is None:
        return "unknown"
    if rmin is not None and value < rmin:
        return "below_range"
    if rmax is not None and value > rmax:
        return "above_range"
    if rmin is None and rmax is None:
        return None
    return "normal"


def read_rows(path: Path) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8-sig", newline="") as fh:
        for i, r in enumerate(csv.DictReader(fh), start=2):
            try:
                day = date.fromisoformat((r.get("data") or "").strip())
            except ValueError:
                print(f"  riga {i}: data non valida '{r.get('data')}', saltata")
                continue
            raw_code = (r.get("codice") or "").strip()
            code, display = SHORT_CODES.get(raw_code, (raw_code, (r.get("esame") or raw_code).strip()))
            value = _num(r.get("valore"))
            if not code or value is None:
                print(f"  riga {i}: codice o valore mancante, saltata")
                continue
            rows.append({
                "date": day,
                "code": code,
                "name": (r.get("esame") or display).strip() or display,
                "display": display,
                "value": value,
                "unit": (r.get("unita") or "").strip() or None,
                "rmin": _num(r.get("rif_min")),
                "rmax": _num(r.get("rif_max")),
                "source": (r.get("fonte") or "Import storico").strip(),
            })
    return rows


def group_rows(rows: list[dict]) -> dict[tuple[date, str], list[dict]]:
    groups: dict[tuple[date, str], list[dict]] = defaultdict(list)
    for r in rows:
        groups[(r["date"], r["source"])].append(r)
    return dict(sorted(groups.items()))


def _doc_type(source: str) -> str:
    low = source.lower()
    if "visita" in low:
        return "medical_letter"
    if "bioimpedenza" in low or "nutrizion" in low:
        return "nutrition_report"
    if "laboratorio" in low or "referto" in low:
        return "lab_report"
    return "other"


def _import_key(day: date, source: str, items: list[dict]) -> str:
    payload = f"{day.isoformat()}|{source}|" + "|".join(
        f"{r['code']}={r['value']}" for r in sorted(items, key=lambda x: x["code"])
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _write_summary_pdf(path: Path, day: date, source: str, items: list[dict]) -> None:
    import fitz

    path.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    page = doc.new_page()
    y = 72
    lines = [
        "VitaSync - valori importati dallo storico",
        f"Data: {day.strftime('%d/%m/%Y')}",
        f"Fonte: {source}",
        "",
    ]
    for r in items:
        ref = ""
        if r["rmin"] is not None and r["rmax"] is not None:
            ref = f"{r['rmin']:g} - {r['rmax']:g}"
        elif r["rmax"] is not None:
            ref = f"<= {r['rmax']:g}"
        elif r["rmin"] is not None:
            ref = f">= {r['rmin']:g}"
        lines.append(f"{r['display']}: {r['value']:g} {r['unit'] or ''}  {('rif. ' + ref) if ref else ''}".rstrip())
    for line in lines:
        if y > 790:
            page = doc.new_page()
            y = 72
        page.insert_text((72, y), line, fontsize=11)
        y += 18
    doc.save(str(path))
    doc.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Importa lo storico esami da CSV.")
    parser.add_argument("--csv", required=True, help="Percorso del file CSV")
    parser.add_argument("--username", default=None, help="Utente a cui importare (default: il primo creato)")
    parser.add_argument("--dry-run", action="store_true", help="Mostra cosa verrebbe importato senza scrivere")
    args = parser.parse_args()

    csv_path = Path(args.csv)
    if not csv_path.exists():
        print(f"File non trovato: {csv_path}")
        return 1

    rows = read_rows(csv_path)
    groups = group_rows(rows)
    print(f"{len(rows)} valori in {len(groups)} documenti.")

    if args.dry_run:
        for (day, source), items in groups.items():
            print(f"  {day} | {source} | " + ", ".join(f"{r['code']}={r['value']:g}" for r in items))
        return 0

    from app.core.config import settings
    from app.db import models  # noqa: F401
    from app.db.models import Document, LabTest, User
    from app.db.session import SessionLocal
    from app.db.weight_models import WeightMeasurement
    from app.services.family import ensure_family_and_self_patient

    storage_root = Path(settings.local_storage_path)

    db = SessionLocal()
    try:
        if args.username:
            user = db.query(User).filter(User.username == args.username).first()
            if not user:
                print(f"Utente '{args.username}' non trovato.")
                return 1
        else:
            user = db.query(User).order_by(User.created_at.asc()).first()
        if not user:
            print("Nessun utente nel DB.")
            return 1

        _, patient = ensure_family_and_self_patient(db, user)
        print(f"Utente: {user.username} - Paziente: {patient.display_name}")

        imported_docs = imported_values = skipped = weights = 0
        for (day, source), items in groups.items():
            key = _import_key(day, source, items)
            exists = (
                db.query(Document)
                .filter(
                    Document.patient_id == patient.id,
                    Document.metadata_json["import_key"].astext == key,
                )
                .first()
            )
            if exists:
                skipped += 1
                continue

            lab_items = [r for r in items if r["code"] not in {"weight", "bmi"}]
            weight_items = [r for r in items if r["code"] == "weight"]

            for w in weight_items:
                dup = (
                    db.query(WeightMeasurement)
                    .filter(
                        WeightMeasurement.patient_id == patient.id,
                        WeightMeasurement.measured_at == day,
                    )
                    .first()
                )
                if dup is None:
                    db.add(WeightMeasurement(
                        patient_id=patient.id,
                        measured_at=day,
                        weight_kg=w["value"],
                        source="import",
                        notes=f"Import storico: {source}"[:500],
                        created_by_user_id=user.id,
                    ))
                    weights += 1

            if lab_items:
                storage_key = f"_import/storico-{day.isoformat()}-{key[:10]}.pdf"
                pdf_path = storage_root / storage_key
                _write_summary_pdf(pdf_path, day, source, items)
                document = Document(
                    patient_id=patient.id,
                    uploaded_by_user_id=user.id,
                    title=source[:255],
                    document_type=_doc_type(source),
                    source_filename=f"storico-{day.isoformat()}.pdf",
                    storage_key=storage_key,
                    mime_type="application/pdf",
                    size_bytes=os.path.getsize(pdf_path),
                    sha256=hashlib.sha256(pdf_path.read_bytes()).hexdigest(),
                    document_date=day,
                    processing_status="completed",
                    ai_status="disabled",
                    metadata_json={
                        "import_key": key,
                        "imported_from": csv_path.name,
                        "extraction_source": "import",
                        "extracted_count": len(lab_items),
                    },
                )
                db.add(document)
                db.flush()
                for r in lab_items:
                    db.add(LabTest(
                        document_id=document.id,
                        patient_id=patient.id,
                        test_code=r["code"][:64],
                        test_name_original=r["name"][:255],
                        test_name_normalized=r["display"][:128],
                        value_numeric=r["value"],
                        unit=r["unit"],
                        reference_min=r["rmin"],
                        reference_max=r["rmax"],
                        flag=_flag(r["value"], r["rmin"], r["rmax"]),
                        confidence=1.0,
                        confirmed_by_user=True,
                        user_corrected=False,
                        notes=f"Import storico: {source}"[:1000],
                    ))
                    imported_values += 1
                imported_docs += 1
            db.commit()

        print(
            f"Importati {imported_values} valori in {imported_docs} documenti, "
            f"{weights} misure di peso. Gruppi gia' presenti: {skipped}."
        )
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
