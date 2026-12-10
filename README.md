# Scanner verticali

Strumento di studio: cerca le azioni la cui salita ripida è **appena iniziata** e manda un avviso su Telegram.
Non esegue ordini e non ha accesso ad alcun conto.

- `verticali.py` — scanner (notizie 8-K dalla SEC, prezzi a 5 minuti da Yahoo, regola, conferma, avviso, verifica a 10 e 30 minuti)
- `verticali_config.json` — soglie e filtri
- `universo.csv` — simboli sorvegliati oltre all'elenco completo delle azioni USA
- `test_verticali.py` — prove della logica senza rete

Segreti del repository: `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID`, `SEC_CONTATTO`.
Avvio manuale: **Actions → Scanner verticali → Run workflow**.
Per fermarlo: **Actions → Scanner verticali → ⋯ → Disable workflow**.
