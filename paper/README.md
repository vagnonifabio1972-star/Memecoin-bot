# Paper trading LIVE — Fabio Vagnoni (SOLO SOLDI FINTI)
Nessun ordine reale, nessun collegamento a broker. Avviato il 4/12/2026 alle 22:06 (ora italiana).

## Comandi
    /home/box/trade-bot-paper/watchdog.sh                       # avvia se fermo, altrimenti dice "in esecuzione" (riprende da state.json)
    /home/box/trade-bot-paper/venv/bin/python /home/box/trade-bot-paper/report.py            # report di oggi in italiano
    /home/box/trade-bot-paper/venv/bin/python /home/box/trade-bot-paper/report.py --data 2026-12-07
    tail -f /home/box/trade-bot-paper/logs/paper.log             # log dei cicli
    kill $(cat /home/box/trade-bot-paper/paper.pid)              # ferma il loop (lo stato resta)
Ripartire da zero: fermare il loop, spostare state.json altrove, lanciare watchdog.sh.

## File
- `paper.py` loop live (bot: DataFeed, Scanner, RiskManager, ExitManager, Accountant). Usa `bots.py` (copia da ../trade-bot-sim).
- `state.json` stato persistente (cassa, posizioni aperte con entrata/stop/obiettivi, chiuse, ordini, equity a ogni ciclo, errori dati, daily = limite di perdita giornaliera). Scrittura atomica.
- `paper.pid`, `paper.lock` (flock: impossibile avere due istanze), `logs/paper.log`, `logs/watchdog.log`, `logs/nohup.out`.
- `test_catchup.py` test sintetici del recupero barre perse (stop su barra persa, stessa barra stop+obiettivo, barra dell'ingresso, ordine globale dei posti, finestra 7 giorni, nessun recupero a cicli regolari). `state.backup-AAAAMMGG.json` e `backups/` = copie di sicurezza prima delle modifiche.
- `test_replay.py` riesegue il codice live sulle ultime barre 1h reali in uno stato temporaneo; `test_exits.py` test sintetico delle uscite (solo logica).

## Regole
- Capitale virtuale 400 € in un'unica cassa; max 100 € per operazione (99 € investiti + 1 € commissione); max 4 posizioni; una sola posizione per titolo; min 50 € di cassa per aprire.
- Universo: crypto BTC-EUR, ETH-EUR, SOL-EUR (24/7); azioni AAPL, NVDA, MSFT, AMZN, TSLA (USD, convertite con EURUSD=X; 15:30-22:00 ora italiana); ETF Xetra VWCE.DE, SXRV.DE (Nasdaq-100), IS3N.DE (EM) (9:00-17:30).
- Barre: 1 ora (Yahoo, storico 60 gg). Ciclo ogni 15 minuti.
- Ingresso (Scanner): sulla barra 1h appena CHIUSA, chiusura = massimo delle ultime 20 barre 1h e sopra la media mobile di 50 barre 1h. Segnale valutato una volta per barra; acquisto al prezzo corrente + slippage. Se più segnali, priorità a chi è più sopra la media.
  Perché 20/50 su 1h: per le azioni ≈ 3 / 7 giorni di borsa, per le crypto ≈ 20 / 50 ore: abbastanza veloce ("dinamismo") senza reagire al rumore dei 15 minuti, e coerente col backtest giornaliero 20/50.
- Stop iniziale: entrata − max(2×ATR(14) su 1h, distanza minima). Distanza minima: crypto 4%, azioni 3%, ETF 2% — 2×ATR orario da solo sarebbe ~1-2%, troppo vicino rispetto ai costi (4 € a giro = 4% su 100 €).
- Dopo la prima vendita parziale: stop a pareggio (entrata + 2 € di commissioni sulla quantità rimasta). Poi trailing max(2×ATR, distanza minima) sotto la chiusura 1h più alta; lo stop non scende mai.
- Vendite a scaglioni: crypto e azioni 50% a +10%, 25% a +20%; ETF 50% a +5%, 25% a +10%; ultimo 25% solo con il trailing.
- Stop e obiettivi controllati a ogni ciclo (15 min) sul prezzo corrente, solo con mercato aperto e dato fresco (≤ 90 min); se stop e obiettivo coincidono vale lo stop. Un'apertura sotto lo stop vende al primo prezzo disponibile.
- Costi: 1 € per ordine, slippage 0,25% crypto / 0,10% azioni-ETF per ogni eseguito. Tasse: stima 26% sul realizzato netto positivo, solo nel report (non tolte dalla cassa).
- Dati solo reali: Yahoo Finance (yfinance); per le crypto il prezzo spot è preso da Coinbase se entro il 5% da Yahoo. Se un dato manca o è vecchio, quel titolo salta il ciclo e l'errore va in log e in state.json. Se manca il cambio EURUSD, le azioni USA saltano il ciclo.

## Recupero barre perse (catch-up, dal 8/12/2026)
Il computer viene sospeso quando nessun agente lo usa: il processo resta vivo (stesso pid) ma non fa nulla finché è congelato, quindi i cicli da 15 min saltano. Niente cron/routine extra (non pesano sul piano). Soluzione: a ogni ciclo, per ogni titolo, le barre 1h CHIUSE perse dall'ultima elaborata (`state.json → last_bar`) vengono rielaborate in ordine cronologico, tutti i titoli insieme (così i 4 posti sono assegnati come in diretta):
- Solo barre in orario di mercato del titolo (crypto sempre), finestra massima 7 giorni (`CATCHUP_DAYS`).
- Uscite sulle posizioni aperte: stop controllato sul MINIMO della barra, obiettivi sul MASSIMO; se nella stessa barra valgono entrambi, vale lo stop. Esecuzione allo stop (se la barra apre già sotto lo stop: all'apertura) o al prezzo dell'obiettivo, con slippage e 1 € di commissione. Trailing/breakeven aggiornati con la chiusura/ATR di quella barra, come nel ciclo live. La barra in cui è avvenuto l'acquisto (inizia prima dell'ingresso) non vale per le uscite.
- Ingressi: segnale sulla chiusura della barra, acquisto alla chiusura + slippage, se c'è un posto libero (max 4) e almeno 50 € di cassa; a pari barra priorità al segnale più forte. L'ultima barra chiusa, se il titolo è negoziabile ora, resta al ciclo live normale (acquisto al prezzo corrente).
- Ordini e posizioni creati dal recupero hanno l'orario storico della barra (fine barra, ora italiana) e il suffisso "(recupero)" nella causale, quindi il report li mostra nel giorno giusto.
- Con cicli regolari (nessuna barra persa) il recupero non fa nulla: il comportamento resta quello di prima.
- Limiti: dati orari Yahoo con buchi (barre mancanti) non possono essere recuperati; l'esecuzione intrabarra è approssimata (stop/obiettivo esattamente al livello, senza sapere l'ordine reale dei prezzi nella barra); le finestre già saltate PRIMA del 8/12/2026 sera (es. 7/12 20:21 → 8/12 20:15) non sono state rielaborate (ripartenza dall'ultima barra salvata).

## Limite di perdita giornaliera (blocco giornaliero, dal 12/12/2026)
- Costante `DAILY_LOSS_LIMIT_EUR = 12.0` in `paper.py`. Approvato da Fabio; solo soldi finti.
- Per ogni giorno di calendario italiano (Europe/Rome) si registra l'equity di inizio giornata = ultima equity registrata del giorno precedente (alla prima attivazione: ultima equity salvata di un giorno precedente). Equity = cassa + posizioni valutate all'ultimo prezzo; le commissioni pagate sono già tolte dalla cassa.
- Se l'equity scende di 12 € o più sotto quella di inizio giornata, scatta il **blocco giornaliero**: nessun NUOVO acquisto fino al giorno italiano successivo. Le posizioni aperte continuano a essere gestite normalmente (stop, vendite a scaglioni, pareggio, trailing). Il giorno dopo il bot riparte libero.
- Controllo dopo le uscite e l'aggiornamento dei prezzi, prima dei nuovi ingressi, e di nuovo a fine ciclo. Vale anche nel recupero barre perse (`catch_up`): lì il giorno è quello dell'orario della barra (fine barra, ora italiana; una barra che finisce esattamente a mezzanotte appartiene al giorno che si chiude).
- Un segnale saltato per il blocco non viene recuperato dopo: si compra solo se un segnale c'è ancora su una barra successiva, a blocco finito.
- Stato in `state.json → daily` (day, start_equity, equity, loss, min_equity, blocked, blocked_at, limit_eur). Nel log: "nuovo giorno ...", "BLOCCO GIORNALIERO ...", "ingresso ... NON eseguito: blocco giornaliero", e in ogni riga di ciclo "blocco giornaliero ATTIVO/no". `report.py` mostra una riga con lo stato del blocco di oggi.
- Test: `test_daily_limit.py` (soglia, cambio giorno a mezzanotte italiana, ciclo live, recupero nello stesso giorno e oltre mezzanotte). Scrive il log in una cartella temporanea.

## Da tarare più avanti (non attivo)
Su barre 1h un +10% è raro: la maggior parte delle uscite sarà di stop. Variante da valutare dopo qualche settimana: obiettivi più vicini (es. crypto/azioni +3%/+6%, ETF +1,5%/+3%) o un ingresso più selettivo. Il replay delle ultime settimane (test_replay.py, mercato in calo, nov 2026) ha chiuso quasi tutto in stop: −31% in 40 giorni, 41 € di commissioni.

## Limiti
- Festività non a calendario: gestite dal controllo "dato vecchio". Orari Xetra/USA fissi (niente pre/after-market).
- Yahoo: quote ETF Xetra e azioni USA possono essere ritardate fino a ~15 min; l'ultima barra 1h è parziale.
- Il loop gira sul box: se il box viene sostituito o riavviato, il processo si ferma → lanciare watchdog.sh (lo stato riprende da state.json). Non c'è cron sul box.
