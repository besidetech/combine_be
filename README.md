# COMBINE

Pipeline Python parametrica per WDP e BGP, con frontend React in `../combine_fe`.
L'immagine backend include gli esempi in `data/reference`; non dipende dalla
cartella dei sorgenti originali. MATLAB, GAMS e CPLEX non sono necessari a runtime.
Nessuna integrazione blockchain. Nessun commit effettuato.

Per il collaudo dall'interfaccia, con dati pronti e risultati attesi, vedi la
[Guida pratica per testare COMBINE](docs/GUIDA_TEST_COMBINE.md).

## Avvio

Per la **VPS Besidetech** seguire la sezione dedicata al ramo `develop`.
Per il **deploy da registry** usare [compose.deploy.yaml](compose.deploy.yaml), descritto sotto:
richiede soltanto immagini, configurazione e PostgreSQL. Il seguente avvio locale
riutilizza invece il PostgreSQL Electro già presente sulla macchina di sviluppo.

Prerequisiti locali: Docker Desktop con Compose v2.24.4 o successivo, Python 3 per lo script
di provisioning e il container Electro originale `electro-local-postgres` già presente.

```bash
cd combine_be
bash scripts/start.sh dev
```

Lo script avvia **quel container**, attende PostgreSQL, crea il ruolo `combine_app`
senza privilegi amministrativi e lo schema `combine_db`, collega PostgreSQL alla
rete interna `combine-database`, applica le migrazioni e avvia API, worker e frontend.
Non crea un secondo PostgreSQL e non tocca le tabelle Electro. Se il container
originale manca, si ferma senza tentare di ricrearlo sul volume esistente.

- Frontend: <http://localhost:8081>
- API e documentazione interattiva: <http://localhost:8001/docs>
- OpenAPI: <http://localhost:8001/openapi.json>, copia versionabile in `docs/openapi.json`.
- Healthcheck pubblico: <http://localhost:8001/health>.

Le credenziali applicative sono generate in `.env` ignorato da Git, con permessi
0600; conservare questo file per i successivi avvii. Non viene usata la password
Electro nelle immagini COMBINE. `API_PORT` e `HTTP_PORT` sono configurabili in `.env`.
Le porte pubblicate sono limitate al loopback.

API e worker montano i sorgenti Python; Vite monta `src`, `index.html` e la sua
configurazione. Modificare codice attiva Uvicorn reload, riavvio del worker e HMR,
**senza rebuild**. Dipendenze, Dockerfile e configurazione delle immagini richiedono
rebuild. Non occorre rilanciare lo script per modificare i sorgenti.

```bash
# Stato e log
docker compose -f compose.yaml -f compose.dev.yaml ps
docker compose -f compose.yaml -f compose.dev.yaml logs -f api worker

# Arresta COMBINE, preservando dati e PostgreSQL Electro
docker compose -f compose.yaml -f compose.dev.yaml down

# Produzione locale: frontend statico con reverse proxy Nginx
bash scripts/start.sh prod
```

Gli artefatti e i file originali sono persistiti come `bytea` in PostgreSQL; il
volume `combine_storage` ospita i file temporanei dei processi solver. Il backup
funzionale deve includere lo schema `combine_db` e il suo ruolo. Non usare `down -v`
su stack Electro. Il frontend non è collegato alla rete database. Tutti i processi
applicativi girano senza root, con capability rimosse e `no-new-privileges`.

## VPS Besidetech sul ramo `develop`

Il workflow aggiorna i sorgenti backend e avvia API e worker. Gestire manualmente
`docker-compose.yml` e `.env` in `/home/besidetech/combine`. La pipeline lascia
entrambi invariati. Per una nuova installazione usare come riferimento il
[Compose](deploy/vps/docker-compose.yml) e [l’esempio di configurazione](deploy/vps/.env.example).
Impostare la URL PostgreSQL con password codificata e permessi 600 sul file `.env`.

Al primo deploy pubblicare prima il backend. La pipeline compila una sola
immagine per API (8994) e worker. L'API esegue Alembic prima di FastAPI.
Se manca `combine_db`, il ruolo delle migrazioni deve poter creare schemi
nel database. In alternativa predisporre lo schema con il proprietario corretto.
Il worker parte dopo il controllo di salute dell'API. Il deploy frontend è
indipendente e compila `./combine_fe/code` per la porta 8993.

## Installazione su server da registry

Preparare le immagini dai due repository e trasferirle tramite il proprio registry
o `docker save`/`docker load`:

```bash
docker build --target production -t your-registry/combine-api:1.0.0 .
docker build --target production -t your-registry/combine-frontend:1.0.0 ../combine_fe
```

Sul server servono **solo** `compose.deploy.yaml`, un `.env.deploy` derivato da
`.env.deploy.example` e le due immagini. Il Compose server non contiene build,
mount dei sorgenti, nomi di container Electro o percorsi del computer di sviluppo.
`DATABASE_URL` può puntare al PostgreSQL scelto sul server e al relativo database.
Far predisporre un ruolo applicativo dedicato e lo schema `combine_db` di sua
proprietà (per esempio `CREATE SCHEMA combine_db AUTHORIZATION combine_app;`).
La tabella versioni e tutte le migrazioni rimangono in questo schema.

```bash
docker compose --env-file .env.deploy -f compose.deploy.yaml run --rm --no-deps migrate
docker compose --env-file .env.deploy -f compose.deploy.yaml up -d api worker frontend
```

Il frontend statico raggiunge l'API tramite reverse proxy. I container persistenti hanno nomi stabili:
`combine-be`, `combine-fe` e `combine-worker`. Il servizio migrazioni è nel profilo
`tools`: lo script di avvio lo esegue con `run --rm`, senza lasciare un container
terminato. La creazione di nuove migrazioni richiede di ripetere quel comando.

Il worker è su una rete distinta da quella del frontend. L'API non pubblica porte nel Compose server.
`HTTP_BIND`/`HTTP_PORT` configurano l'esposizione del frontend; un eventuale proxy
HTTPS del server può inoltrare richieste a quella porta. Realm/client Keycloak
sono comunicati dal backend al frontend e l'upstream del proxy usa `KEYCLOAK_URL`
all'avvio, senza ricompilare il frontend. Il login locale resta selezionabile
con `AUTH_MODE=local` e `LOCAL_AUTH_SECRET`.

I dati dimostrativi sono parte dell'immagine; sono facoltativi per le elaborazioni.
Nuovi input e risultati sono conservati nel database, separati dagli esempi inclusi.

## Accesso e primo utilizzo

**Accesso temporaneo attuale:** `admin` / `admin`, con `AUTH_MODE=local` nel `.env`.
Il backend verifica le credenziali ed emette un token locale firmato, valido per
8 ore, usando `LOCAL_AUTH_SECRET` generato nel `.env`. Non contatta Keycloak e i
controlli di appartenenza/proprietà dei dati rimangono attivi. L'identità stabile
è `combine-local-admin`; i suoi dati restano associati a questa identità.

Per ripristinare Keycloak, impostare `AUTH_MODE=keycloak` in `.env` e ricreare API
e worker con `docker compose -f compose.yaml -f compose.dev.yaml up -d --no-build api worker`.
Il frontend rileva la modalità tramite `/api/v1/auth/config`; il login locale e
tutti i token locali vengono disabilitati quando è attiva la modalità Keycloak.

In modalità Keycloak, login con le credenziali Electro esistenti: server `https://auth.besidetech.it`,
realm `electro-test`, client pubblico `combine` con Direct Access Grants attivo e Client Authentication disattivata.
Il flusso di accesso e rinnovo riprende il login Electro. I token sono conservati
nella sessione del browser e inviati come Bearer. Il backend verifica firma RS256,
scadenza, issuer e client richiedente `azp` (di default `combine`). Il controllo di `aud` è disattivato.
Le API richiedono un token anche in modalità locale.

1. In **Dati e comunità**, creare un’aggregazione. Il creatore ne è aggregatore.
   Aggiungere i prosumer usando il loro `sub` Keycloak, assegnando il ruolo locale.
2. In **Prepara offerte · BGP**, scegliere **BGP-Q · Quantità**, **BGP-P · Prezzi**
   oppure **Percorso completo**. Ogni scheda ha parametri pertinenti e accetta dati
   nuovi, riferimenti congelati, Excel/.inc e input salvati. BGP-P espone la scelta
   acquisto/vendita; i dati salvati conservano la direzione originaria.
   Dal risultato BGP-Q, **Continua con BGP-P** apre i prezzi orari usando le quantità
   già calcolate: `POST /api/v1/runs/{run_id}/price` ne congela il risultato e mantiene
   il collegamento alla richiesta originale, senza eseguire di nuovo BGP-Q.
   Il percorso completo esegue invece entrambe le fasi in sequenza.
3. Nei risultati completi, le schede **Quantità**, **Prezzi** (con alternative orarie)
   e **Conferma offerte** separano le due fasi. Selezionare le proposte e
   usare **Conferma offerte**. Prima della conferma non esiste nessuna offerta
   BGP nel catalogo. Le conferme ripetute o simultanee restituiscono le stesse
   offerte, grazie a lock PostgreSQL e vincolo univoco `proposal_id`.
4. L’aggregatore apre **Mercato locale · WDP**, recupera le offerte per ora e
   sceglie quelle da valutare. Il catalogo ordina gli acquisti per prezzo
   decrescente e le vendite per prezzo crescente, con ordine stabile nei pareggi.
5. **Storico richieste** permette di riaprire input, risultati e artefatti,
   annullare lavori attivi o rilanciare una richiesta conclusa in una nuova riga.

I dati sono separati per aggregazione e proprietario. Gli aggregatori vedono il
catalogo dell’aggregazione; i prosumer vedono solo le proprie offerte. Input e
richieste rimangono privati al proprietario, anche per gli altri aggregatori.
Le appartenenze sono verificate nel DB su ogni operazione.

## Dati e scenari

La normale elaborazione accetta nuovi dati con `POST /api/v1/inputs/prepare`,
disponibile anche nella scheda **Nuovi dati** del frontend. Il contratto è in
OpenAPI. Non richiede Excel o include GAMS:

- `model=wdp`: `offers` con ID, prosumer, direzione, quantità minima/massima e
  prezzo. Le offerte sono ordinate per priorità economica e gli ID applicativi
  rimangono nei risultati.
- `model=bgp1`: `energy` con domanda, rinnovabile, tariffe, carichi e accumuli.
  Profili 1D per un giorno tipo o 2D giorni×periodi; numero di periodi e dispositivi
  ricavato dai dati. Liste di carichi/accumuli vuote sono ammesse.
- `model=bgp2`: `prices` con media, dispersione, tariffa, frazioni beta e direzione.
  `scenarios.count` e probabilità sono configurabili.

Esempio completamente indipendente dai dati dimostrativi:

```json
{
  "aggregation_id": "ID-DELLA-TUA-AGGREGAZIONE",
  "model": "bgp1",
  "deterministic": true,
  "energy": {
    "demand": [1, 2, 1],
    "renewable": [0, 0, 0],
    "purchase_tariffs": [0.3, 0.2, 0.3],
    "sale_tariffs": [0.1, 0.1, 0.1]
  }
}
```

Le richieste BGP selezionano il primo giorno tipo e il primo accumulo disponibile
quando non vengono specificati. Con nessun accumulo viene usato `storage=0`,
che disabilita l'accumulo anche quando esistono altre opzioni. I soli esempi
consegnati suggeriscono giorno 3/accumulo 5, per riprodurne il risultato noto.
La selezione riguarda un sistema di accumulo alla volta, come nel modello BGP.

Gli Excel sono letti tramite gli intervalli denominati originali, seguendone il
foglio effettivo. Non viene eseguito Excel: le formule devono avere valori nella
cache del workbook (come i file forniti). Celle vuote, range mancanti, dimensioni
incompatibili, valori non finiti e indici fuori dominio producono errori espliciti.

Il formato interno `Dataset` conserva insiemi ordinati, alias, dimensioni,
parametri indicizzati e scalari. Gli indici composti usano `t1.g3.s1`. Il parser
`.inc` interpreta solo dati, non esegue codice GAMS né include esterni. Supporta
i set a intervalli, alias, scalari, parametri e tabelle 2D/3D dei file consegnati.
`export_inc` produce gli stessi dati nel formato testuale; `compare` confronta
insiemi, alias, dimensioni, indici e valori con tolleranze dichiarate.

Le risorse DB (anagrafiche, dispositivi, profili, tariffe, previsioni) possono essere
salvate e selezionate come aggiornamenti espliciti dei parametri del dataset:

```json
{
  "parameters": {
    "dd": {"k1": 1.2},
    "pacq": {"g3.t1": 0.18},
    "d": {"t1.g3.s1": 0.2}
  }
}
```

`resource_ids` specifica quali risorse applicare, nell’ordine richiesto. Parametri
e indici sconosciuti vengono respinti. Payload anagrafici senza `parameters` sono
conservati come inventario e non modificano il modello. La richiesta congela i
valori applicati, impedendo che aggiornamenti successivi cambino un risultato.

La generazione BGP usa NumPy `default_rng(seed)`: domanda e rinnovabile sono
moltiplicate per `1 + 0.1 N(0,1)`; i prezzi sono `media + sigma N(0,1)`.
Si possono generare da 1 a 1000 scenari, con probabilità anche non uniformi,
dispersioni e seed configurabili. Il valore 50 è un default modificabile.
Importando Excel, `scenario_count` sostituisce il named range; per la fase prezzi,
in assenza di override, si legge `scenari` dal workbook se presente.
Stesso seed
Python implica stessi dati Python, **non** gli stessi campioni MATLAB.

`scenario_generation` in `POST /runs` rigenera esplicitamente gli scenari energetici,
congelando nello snapshot quelli realmente usati. Senza questa opzione gli
scenari caricati sono conservati. Se la base contiene già scenari, si usa il loro
profilo medio ponderato come centro della nuova generazione. Il frontend espone
questa scelta, le probabilità e il numero di scenari prezzo per ora.

Il modello supporta un insieme di scenari completi con decisioni di acquisto/
vendita comuni e accumulo per scenario, come il GAMS BGP. Non implementa equazioni
arbitrarie di altri programmi MATLAB/GAMS, né un albero multistadio con nuovi
vincoli di non anticipatività. Dimensioni e parametri sono variabili entro questo
contratto, con validazione e limiti di tempo: un'istanza può essere infeasible,
illimitata o raggiungere il timeout, senza produrre un falso risultato positivo.
L'editor dell'orizzonte supporta 1–1000 periodi orari; non garantisce che tutte le
combinazioni di dimensioni rientrino nei limiti di memoria e tempo del server.

Ogni richiesta conserva dataset effettivo, parametri, seed, provenienza dei file,
hash, risorse applicate, versione del modello, stato, tempi, errori e risultati.
Gli artefatti includono originali, `snapshot.json`, `runtime.json` con versioni
delle librerie/hash dei sorgenti, `input.inc`, `effective.inc`, scenari prezzo per
ora, `result.json` e log. I download sono protetti dagli stessi controlli della
richiesta. Le modifiche frontend creano un nuovo input e conservano il collegamento
all’Excel/.inc iniziale.

## Worker e stati

La coda è la tabella `combine_db.runs`. Il worker usa un advisory lock PostgreSQL
per garantire concorrenza uno, più `FOR UPDATE SKIP LOCKED` per il prelievo. API e
worker sono processi separati. Ogni calcolo gira in un processo figlio terminabile,
senza transazioni DB aperte nel solver; il supervisore aggiorna l’heartbeat.

Stati: `queued`, `running`, `succeeded`, `infeasible`, `unbounded`, `timeout`,
`failed`, `cancel_requested`, `cancelled`, `interrupted`. Timeout o soluzioni non
ottimali non vengono pubblicati come successi. Il limite HiGHS è espresso in
secondi; il supervisore concede fino a 10 secondi aggiuntivi per avvio/chiusura.
Al riavvio il nuovo proprietario del lock marca i lavori precedenti ancora attivi
come interrotti. Il retry è esplicito e conserva il collegamento `parent_id`.

## Verifiche riproducibili

Python 3.12; in ambiente locale, per esempio con `uv`:

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements-dev.txt
.venv/bin/alembic upgrade head
.venv/bin/python -m scripts.verify_reference

# Fermare il worker live durante i test della coda, poi riavviarlo.
docker compose -f compose.yaml -f compose.dev.yaml stop worker
.venv/bin/python -m pytest -q
docker compose -f compose.yaml -f compose.dev.yaml start worker

# Con stack di sviluppo avviato: testa worker, riavvio e hot reload.
.venv/bin/python -m scripts.verify_runtime
```

I test DB creano dati con identità univoche e rimuovono solo i propri record;
non usano reset, truncate o drop dello schema condiviso. `verify_runtime` riavvia
soltanto API e worker COMBINE e ripristina i file usati per verificare reload/HMR.
Per aggiornare la copia OpenAPI: `python -m scripts.export_openapi`.

Suite conclusiva: **41 test backend** e **4 test frontend** superati; controllo
Alembic senza nuove operazioni e audit npm con zero vulnerabilità.
Esiti numerici e differenze deliberate: [docs/FIDELITY.md](docs/FIDELITY.md).
Evidenza runtime: [docs/runtime-verification.json](docs/runtime-verification.json).
Il proxy di discovery Keycloak è stato verificato dal vivo; firma/issuer/scadenza
sono testati con chiavi RSA di test. Un login reale con credenziali utente e la
verifica visiva nel browser rimangono da eseguire: la connessione al browser
integrato non è disponibile in questa sessione. I test applicativi usano
un’identità sostitutiva solo tramite dependency override nei test, assente dal
runtime. Il login locale admin/admin è verificato dal vivo. La build TypeScript/Vite e i target Docker sviluppo/produzione sono stati
verificati, inclusi HTTP frontend e reverse proxy API/Keycloak.
