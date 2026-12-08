# Estrazione dei valori dai referti

Il riconoscimento dei referti (`backend/app/services/lab_parsers.py`) lavora per formato.

## Come funziona

1. **Testo del PDF**: `pdftotext -raw` (pacchetto `poppler-utils`, installato nel Dockerfile del backend), che conserva l'ordine in cui il laboratorio ha scritto il referto. Se manca si usa PyMuPDF. I PDF scansionati e le foto passano dall'OCR (Tesseract) come prima.
2. **Riconoscimento del formato** dal testo:
   - **Synlab**: nome esame (`s - GLUCOSIO`), metodo e valore su righe diverse; emocromo e urine su riga singola; colonna "Precedente" letta come valore precedente.
   - **Bionet**: unità e valore *prima* del nome dell'esame; conteggi in /mmc convertiti in 10^9/L (10^12/L per i globuli rossi).
   - **Visite diabetologiche ASL**: tabella data/esame/unità/valore. Si importano solo le misure del giorno della visita (peso, BMI, pressione, circonferenza vita); gli esami riportati con altre date sono copie dei referti di laboratorio e non vengono duplicati.
   - **Generico**: una riga per esame ("GLUCOSIO 95 mg/dL 70 - 100"). Scarta intestazioni, indirizzi, telefoni, partite IVA e dosi di farmaci; senza unità accetta solo esami riconosciuti.
3. **Nomi → codici** con regole per parole chiave (es. "EMOGLOBINA GLICATA (HbA1c)" e "Emoglobina Glicosilata" → `hba1c`), poi il normalizzatore tollerante agli errori OCR di `extraction.py`.
4. **Data del documento**: se non è stata indicata al caricamento, viene letta dal referto (data prelievo, data visita).
5. Riferimenti a fasce: "< 30 Carenza" (vitamina D, folati) diventa un minimo; "Iperomocisteina moderata 15-30" diventa massimo 15. La vitamina D in nmol/L è convertita in ng/mL.

I valori restano **bozze** finché non li confermi nella pagina di revisione del documento.

## Aggiungere un nuovo laboratorio

1. Estrai il testo: `pdftotext -raw referto.pdf -`.
2. Se le righe sono "nome valore unità riferimento", il parser generico basta. Altrimenti aggiungi un riconoscitore in `detect_format` e un parser come `parse_synlab`.
3. Salva il testo **anonimizzato** in `backend/tests/fixtures/referti/` e aggiungi un test in `backend/tests/test_lab_parsers.py`. Non mettere mai nel repository PDF o testi con nome, codice fiscale o indirizzo.

## Test

```bash
cd backend
pip install -r requirements-dev.txt
python -m pytest tests -q
```

oppure nel container: `docker compose exec backend sh -c "pip install pytest && python -m pytest tests -q"`.

## Import dello storico

Per caricare valori già raccolti (es. dal Fascicolo Sanitario Elettronico) senza ricaricare ogni referto:

```bash
# metti il CSV in ./data (cartella esclusa da git)
docker compose exec backend python scripts/import_lab_history.py --csv data/analisi.csv --username <utente> --dry-run
docker compose exec backend python scripts/import_lab_history.py --csv data/analisi.csv --username <utente>
```

Formato e dettagli nell'intestazione di `backend/scripts/import_lab_history.py`. L'import è idempotente.

Dopo l'aggiornamento ricostruisci il backend per installare `poppler-utils`: `docker compose build backend && docker compose up -d backend`. I documenti già caricati si possono rielaborare con il pulsante di estrazione.
