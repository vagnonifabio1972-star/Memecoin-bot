# Desk meme coin Solana — SOLO SOLDI FINTI

Questa è una **simulazione**. Il programma usa solo prezzi pubblici e **400 € finti**.
Non c'è un wallet, non ci sono chiavi e non parte nessuno swap. In questo repository non va messo nessun secret.

Gira su **GitHub Actions**, circa ogni 5 minuti. Per un repository pubblico i runner standard (`ubuntu-latest`) sono gratuiti.

## Come si avvia
Il file `.github/workflows/desk.yml` parte da solo con il cron `*/5 * * * *` e si può lanciare a mano da Actions → Desk (simulazione) → Run workflow.
Ogni corsa fa `python desk.py --once` (un solo ciclo) e, se qualcosa è cambiato, salva `state.json`, `journal.jsonl` e `last_run.txt` con l'utente `github-actions[bot]`.

GitHub a volte ritarda il cron di qualche minuto. Se dall'ultimo ciclo sono passati **più di 10 minuti**, quel ciclo non apre posizioni nuove. Se ci sono posizioni aperte, rilegge le candele da 1 minuto di GeckoTerminal e applica le uscite dopo (vendite segnate «recupero»). Se nella stessa candela si toccano stop e obiettivo, vince lo stop.

Il cron è in UTC, ma conta lo stesso istante ogni 5 minuti. La giornata (perdita massima, contatori) si chiude a **mezzanotte di Roma** (`Europe/Rome`).

I test (`.github/workflows/test.yml`) partono a ogni push del codice.

## Cosa fa un ciclo
1. **Osservatore**: token del momento da DexScreener (boost e profili) e GeckoTerminal (pool di tendenza e nuovi).
2. **Controlli rapidi**: scarta i pool più giovani di 2 ore, con liquidità sotto 50.000 $, volume 24h sotto 100.000 $, senza scambi negli ultimi 5 minuti, con quotazione vecchia, o con lo stesso simbolo di un token più liquido.
3. **Segnale**: prezzo in salita a 1 ora e a 5 minuti (non oltre +80% in 1 ora), volume degli ultimi 5 minuti sopra la media oraria, più acquisti che vendite.
4. **Controlli sul segnale**: impatto sul prezzo oltre 1%, ticker copiato, RugCheck (stampare o congelare i token, primi 10 possessori oltre il 30% esclusi i pool, pericolo segnalato). Se RugCheck non risponde, il token è scartato. Niente doppioni (stesso token nell'ultima ora, o uscito da meno di 6 ore).
5. **Rischio**: massimo 25 € a operazione, massimo 4 posizioni, una per token. Se nella giornata di Roma le perdite realizzate arrivano a 20 €, non compra più fino al giorno dopo.
6. **Acquisto simulato**: riprende il prezzo un attimo prima. Se si è mosso più del 3%, annulla. Slittamento stimato dalla liquidità e commissione dell'1% per lato. Cambio EUR/USD da Coinbase, riserva Frankfurter (BCE).
7. **Uscite**: stop a −15%; a +30% vende metà e porta lo stop al pareggio; sul resto, stop mobile al 20% sotto il massimo; dopo 24 ore vende comunque.

In un ciclo di recupero non ci sono ingressi nuovi.

## Come leggere `state.json`
Apri il file, oppure lancia `python mc_report.py` (oggi, ora di Roma) o `python mc_report.py --data 2026-12-12`.

- `cash`: euro finti ancora liquidi. `capital`: 400 € di partenza. `fees`: commissioni stimate finora.
- `positions`: operazioni aperte (simbolo, prezzi, stop, quantità). Lista vuota = nessuna posizione.
- `closed`: operazioni chiuse, con `pnl_eur` (guadagno o perdita in euro finti).
- `fills`: ultimi acquisti e vendite simulati.
- `last_cycle`: orario italiano dell'ultimo ciclo. `cycles`: quanti cicli ha fatto. `fx_last`: dollari per 1 euro.
- `days`: un blocco per giorno di Roma (`AAAA-MM-GG`), tenuto per 14 giorni.
  - `candidates`: quante volte un candidato è stato esaminato quel giorno (ogni ciclo conta di nuovo).
  - `vetoed`: quanti scarti per motivo. I numeri più alti sono i motivi più frequenti.
  - `no_signal`: ha passato i controlli rapidi ma non il segnale di slancio.
  - `signals`, `entries`, `expired`, `exits`, `realized_eur`: segnali, ingressi, ordini annullati, uscite, risultato realizzato.

Il numero già salvato per oggi, prima del passaggio a GitHub Actions, conta i token diversi visti fino a quel momento. Dai cicli successivi ogni esame si somma.

`last_run.txt` è una riga sull'ultimo ciclo. I log lunghi stanno in `logs/` e non vanno su git.

## Journal
`journal.jsonl` riceve solo gli eventi che contano, una riga JSON ciascuno, solo in aggiunta: segnale (`REVIEWED`), scarto di un segnale con i motivi (`VETOED`), importo approvato (`SIZED`), acquisto simulato (`CONFIRMED`), annullato (`EXPIRED`), vendita (`EXIT`), chiusura (`CLOSED`).

Gli scarti di routine (pool giovane, poca liquidità, e così via) non riempiono il journal. Restano nei contatori di `state.json`, e `mc_report.py` mostra comunque i conteggi del giorno e i motivi più frequenti.

## In locale
`python desk.py --once` fa un ciclo e esce. `python desk.py --loop` ripete ogni 5 minuti sul computer: su GitHub Actions non serve, fa tutto il workflow.
I percorsi (`state.json`, `journal.jsonl`, `logs/`, `last_run.txt`) sono nella cartella del programma.

Test: `python -m unittest tests.test_desk`

## Limiti
Le meme coin sono il mercato più rischioso: molti token crollano o sono truffe. Qui si muovono solo soldi finti.
Lo slittamento è una stima (pool 50/50) e le commissioni sono fissate all'1% per lato. RugCheck è un servizio gratuito e può non rispondere: in quel caso il token viene scartato.

## Paper trading (altro bot)
Nella cartella `paper/` c'è un secondo bot, anche lui solo con soldi finti e senza broker: crypto, azioni USA ed ETF, un ciclo ogni 15 minuti. Si legge `paper/README.md`. Il suo stato è `paper/state.json`, separato da questo desk.
