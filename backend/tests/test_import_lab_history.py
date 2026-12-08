"""Test delle parti pure dello script di import storico (nessun database)."""
import importlib.util
from datetime import date
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("import_lab_history", BACKEND / "scripts" / "import_lab_history.py")
imp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(imp)


def test_lettura_e_raggruppamento(tmp_path):
    csv_file = tmp_path / "storico.csv"
    csv_file.write_text(
        "data,codice,gruppo,esame,valore,unita,rif_min,rif_max,fonte\n"
        "2026-09-17,hba1c,Glicemia,HbA1c,5.5,%,,6.5,Referto Synlab 17/09/2026\n"
        "2026-09-17,glucosio,Glicemia,Glicemia a digiuno,78,mg/dL,70,100,Referto Synlab 17/09/2026\n"
        "2026-09-23,peso,Corpo,Peso,124,kg,,,Visita 23/09/2026\n"
        "2026-09-23,ldl_custom,Lipidi,LDL diretto,\"51,4\",mg/dL,,70,Visita 23/09/2026\n"
        "data-sbagliata,hdl,Lipidi,HDL,36,mg/dL,40,,X\n",
        encoding="utf-8",
    )
    rows = imp.read_rows(csv_file)
    assert len(rows) == 4
    by_code = {r["code"]: r for r in rows}
    assert by_code["glucose"]["rmin"] == 70 and by_code["glucose"]["rmax"] == 100
    assert by_code["hba1c"]["rmin"] is None and by_code["hba1c"]["rmax"] == 6.5
    assert by_code["weight"]["value"] == 124
    assert by_code["ldl_custom"]["value"] == 51.4  # decimale con virgola

    groups = imp.group_rows(rows)
    assert list(groups) == [
        (date(2026, 9, 17), "Referto Synlab 17/09/2026"),
        (date(2026, 9, 23), "Visita 23/09/2026"),
    ]


def test_flag_e_chiave_idempotente():
    assert imp._flag(56, 12, 53) == "above_range"
    assert imp._flag(36, 40, None) == "below_range"
    assert imp._flag(5.5, None, 6.5) == "normal"
    items = [{"code": "a", "value": 1.0}, {"code": "b", "value": 2.0}]
    k1 = imp._import_key(date(2026, 1, 1), "X", items)
    k2 = imp._import_key(date(2026, 1, 1), "X", list(reversed(items)))
    assert k1 == k2
