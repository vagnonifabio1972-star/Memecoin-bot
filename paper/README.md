# Paper trading — solo soldi finti

Simulazione con **400 € finti**. Non c'è un broker, non ci sono chiavi e non parte nessun ordine vero.
I prezzi arrivano da Yahoo Finance (barre di 1 ora) e, per le crypto, dallo spot di Coinbase se è vicino a Yahoo.

È un bot a parte rispetto al desk delle meme coin, che resta nella cartella principale.

## Come gira
Il file `.github/workflows/paper.yml` parte da solo ogni 15 minuti (`*/15 * * * *`, orario UTC) e si può lanciare a mano da Actions → Paper (simulazione) → Run workflow.

Ogni corsa fa `python paper/paper.py --once`: un solo ciclo. Se dall'ultimo ciclo sono passati più di 15 minuti, il programma rielabora le barre da 1 ora perse (stop e obiettivi; nella stessa barra vince lo stop). GitHub a volte ritarda il cron: quel recupero copre il buco.

Se qualcosa è cambiato, salva `paper/state.json` e `paper/last_run.txt` con l'utente `github-actions[bot]`. Lo storico del patrimonio in `equity` resta degli ultimi 30 giorni circa. Ordini, posizioni e operazioni chiuse restano tutti, perché il report li usa.

`python paper/paper.py --loop` ripete il ciclo sul computer. Su GitHub non serve.

## Come leggere il risultato
- `paper/last_run.txt`: una riga sull'ultimo ciclo (patrimonio, cassa, posizioni, blocco).
- `python paper/report.py` dalla cartella del repository, oppure `python report.py --data 2026-12-12` da dentro `paper`: riepilogo in italiano.

In `paper/state.json`:
- `cash`: euro finti ancora liquidi. `capital`: 400 € di partenza. `fees`: commissioni finora.
- `positions`: operazioni aperte (prezzo, stop, obiettivi). Lista vuota = nessuna posizione.
- `closed`: operazioni chiuse, con `pnl_eur`.
- `orders`: acquisti e vendite simulati.
- `last_cycle`: orario italiano dell'ultimo ciclo. `cycles`: quanti cicli ha fatto.
- `daily`: limite di perdita del giorno (ora di Roma). `blocked: true` = oggi non compra più.

## Regole
- Massimo 100 € a operazione (99 investiti + 1 € di commissione), massimo 4 posizioni, una per titolo. Sotto 50 € di cassa non apre.
- Titoli: BTC-EUR, ETH-EUR, SOL-EUR (sempre); AAPL, NVDA, MSFT, AMZN, TSLA (dollari, cambio EURUSD, borsa USA); ETF VWCE.DE, SXRV.DE, IS3N.DE (Xetra).
- Compra quando la barra da 1 ora appena chiusa è il massimo delle ultime 20 e sta sopra la media di 50.
- Stop iniziale: entrata meno il maggiore tra 2×ATR e una distanza minima (crypto 4%, azioni 3%, ETF 2%). Lo stop non scende mai.
- Vendite a pezzi: crypto e azioni 50% a +10% e 25% a +20%; ETF 50% a +5% e 25% a +10%. L'ultimo 25% esce solo con lo stop.
- Se in un giorno di Roma il patrimonio scende di **12 €** o più rispetto all'inizio della giornata, scatta il blocco: niente acquisti nuovi fino a domani. Le posizioni aperte restano seguite (stop, vendite, trailing).
- Commissione 1 € a ordine. Slittamento 0,25% sulle crypto e 0,10% su azioni ed ETF. Le tasse al 26% sono solo una stima nel report, non escono dalla cassa.

## Il computer di casa
La copia sul box può essere ancora accesa e scrive il suo `state.json`, diverso da questo. Qui si parte dallo stato caricato il 12/12/2026 (cassa, BTC, ETH e SOL aperti, operazioni chiuse, blocco giornaliero).

Quando vuoi un solo libro, ferma il loop sul box e non farlo ripartire:

    kill $(cat /home/box/trade-bot-paper/paper.pid)

Finché restano accesi tutti e due, i due stati divergono. GitHub non legge il file del box.

## Limiti
Festività senza calendario: se il prezzo è vecchio, quel titolo salta il ciclo. Niente pre-mercato o after-hours.
Yahoo a volte ritarda le azioni e gli ETF di circa 15 minuti. Se un dato manca, quel titolo salta il ciclo e l'errore finisce nel log e in `state.json` (ultimi 200).
