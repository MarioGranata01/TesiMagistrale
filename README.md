# A²DAGE

Tesi magistrale sullo scheduling di task AI nell'Edge–Cloud Continuum. L'obiettivo è scegliere insieme **il modello di inferenza e la macchina** in base a ciò che la richiesta deve ottenere, alla latenza disponibile e al costo di esecuzione.

Lo scheduler è progettato per task AI di tipi diversi. Il nucleo della tesi è la scelta modello–macchina a partire dai requisiti del task e dallo stato delle risorse. Una pipeline video è un caso d'uso facoltativo per valutare il sistema.

Il codice di partenza per l'evoluzione dello scheduler è **ADAGE (2021)**, in Java su WorkflowSim. Il sorgente è importato in [`vendor/ADAGE`](vendor/ADAGE) come sottomodulo Git, fissato a un commit upstream preciso. Le modifiche di A²DAGE si applicano a questa copia durante la build. La demo Python esplora la classificazione e la scelta modello–nodo.

## Compilare ADAGE dal sorgente

Servono Git, Windows PowerShell 5.1 o PowerShell 7 e un JDK 11 o successivo. Dalla radice di A²DAGE, inizializza il sottomodulo e compila:

```powershell
git submodule update --init
$adageSource = (Resolve-Path ./vendor/ADAGE).Path
$adageClasses = ./upstream/build-adage.ps1
$adageClasspath = $adageClasses + [IO.Path]::PathSeparator + (Join-Path $adageSource 'lib/*')
$adageDax = Join-Path $adageSource 'config/dax/Montage_25.xml'
$adageLogs = Join-Path (Split-Path $adageClasses) 'logs/seed-1'
java '-Duser.language=en' '-Duser.country=US' -cp $adageClasspath simulation.Simulation `
    $adageDax --nodes 16 --bw 1000 --sched WORKGIVING --plan RANDOM `
    --wgmode 2 --seed 1 --log $adageLogs
```

[Lo script di build](upstream/build-adage.ps1) lascia pulito il checkout upstream e applica [la patch sul seed](upstream/0001-respect-simulation-seed.patch) nella cartella temporanea di compilazione. La patch rimuove la sovrascrittura del seed e registra nel log il valore effettivo. Per compilare il sorgente upstream con gli stessi strumenti e senza applicare la patch, passa `-Unmodified` allo script.

### Verifica della build

Con OpenJDK Temurin 21.0.12.1, due esecuzioni di Montage 25 con pianificazione `RANDOM` e seed 1 hanno assegnato i task alle stesse VM e ottenuto un makespan di 40,3515 s. Con seed 2 sono cambiate le assegnazioni e il makespan è stato di 28,55 s.

Su Montage 1.000 con `CRITICAL_PATH`, 16 VM e seed 0, le due build da sorgente, con e senza patch, hanno assegnato i task alle stesse VM e ottenuto 630,4825 s. Il JAR distribuito ha ottenuto 631,5665 s. Per confrontare una modifica ad A²DAGE con il suo controllo, usa due build da sorgente con lo stesso JDK e gli stessi argomenti. La sezione WP1 riporta separatamente i risultati del JAR distribuito.

## Workflow JSON di esempio

[`workflows/text-classification.json`](workflows/text-classification.json) descrive un workflow di classificazione del sentiment. I primi due task sono pronti da subito. Il task finale raccoglie i due risultati quando entrambe le classificazioni sono completate.

| Campo | Significato |
| --- | --- |
| `schema_version` | Versione del formato. |
| `workflow_id` | Identificativo del workflow. |
| `tasks` | Elenco dei task del workflow. |
| `id` | Identificativo univoco del task all'interno del workflow. |
| `operation` | Operazione richiesta. `text_classification` assegna un'etichetta di sentiment e `aggregate` raccoglie i risultati dei predecessori. |
| `description` | Descrizione in linguaggio naturale della richiesta. |
| `depends_on` | ID dei task che devono completarsi con successo. Un elenco vuoto indica che il task è pronto all'invio. |
| `input` | Input diretto del task. `text` è il testo da elaborare e `source_node` indica dove si trova prima dell'assegnazione. L'aggregazione riceve i risultati dei task elencati in `depends_on`. |
| `limits.deadline_ms` | Tempo massimo in millisecondi dal momento in cui il task diventa pronto. Include classificazione della richiesta, coda, eventuale trasferimento e caricamento, ed esecuzione. |
| `limits.minimum_quality` | Soglia di qualità tra 0 e 1 per i task di classificazione. Per il sentiment si usa l'accuratezza del modello su un insieme di testi con etichetta nota, calcolata come frazione di etichette corrette. |

Gli ID in `depends_on` si riferiscono a task dello stesso workflow e le dipendenze formano un grafo senza cicli. Per stimare il trasferimento del testo, la dimensione dell'input in MB si ricava dai byte UTF-8 di `input.text`, divisi per 1.000.000.

Le decisioni attese qui sotto usano i profili sintetici della demo come dati di prova. Ogni task è valutato singolarmente con i modelli già caricati e un overhead di classificazione pari a zero, per isolare la scelta modello–nodo.

| Task | Decisione attesa | Motivo |
| --- | --- | --- |
| `classifica-urgente` | `leggero` su `cloud` | I 180 ms stimati sull'edge superano la deadline di 150 ms. Sul cloud il modello leggero rispetta sia la deadline sia la qualità minima di 0,65. |
| `classifica-accurato` | `accurato` su `cloud` | Il modello leggero ha qualità stimata 0,72. Il modello accurato raggiunge 0,91 e rispetta la deadline di 500 ms. |
| `aggrega-risultati` | Pronto dopo il completamento dei due predecessori | L'aggregazione raccoglie i due risultati senza un modello di inferenza. |

Per verificare il workflow di esempio dalla radice del repository:

```powershell
python -B -m tests.test_text_workflow
```

I test caricano il JSON, controllano che l'aggregazione aspetti entrambe le classificazioni e verificano le scelte con i profili simulati. Coprono anche un task con deadline di 100 ms e qualità minima di 0,90, per il quale nessuna coppia è fattibile.

Per vedere le decisioni direttamente dall'input JSON:

```powershell
python -B -m simulator.demo --workflow workflows/text-classification.json
```

Il replay valida gli ID e le dipendenze, quindi applica i limiti espliciti del JSON con i profili sintetici. Un task di classificazione assegnato viene considerato completato ai fini delle dipendenze. L'aggregazione è indicata come pronta quando tutti i suoi predecessori risultano completati nel replay. La durata dell'aggregazione sarà misurata eseguendo il workflow.

## Prima prova reale di sentiment

Avvia `llama-server` con il modello esposto come `qwen2.5-local`. Esegui il comando dalla radice del repository per inviare al modello il testo di un task.

```powershell
python -B -m simulator.sentiment_probe --workflow workflows/text-classification.json --task classifica-urgente --expected positiva --model qwen2.5-local
```

Per il secondo testo usa `--task classifica-accurato --expected negativa`. L'etichetta attesa viene usata per il confronto dopo la risposta. Se il server usa un altro indirizzo, passalo con `--url`.

Il comando stampa un record JSON con modello, client, risposta grezza, etichetta attesa, etichetta osservata e latenza. Il tempo è misurato dal client dall'invio della richiesta alla lettura della risposta completa. Le deadline del replay si applicano alle assegnazioni simulate. Questa prova riguarda un singolo task; un errore di connessione o del formato HTTP interrompe il comando con un messaggio.

## Esecuzione reale del workflow

Con `llama-server` attivo puoi eseguire il workflow completo dalla cartella del progetto.

```powershell
python -B -m simulator.live_workflow --workflow workflows/text-classification.json
```

Il comando invia i due testi al modello in sequenza e usa i requisiti già presenti nel JSON. Il task finale raccoglie le etichette in un oggetto con gli ID dei task come chiavi. L'aggregazione avviene nel programma locale quando sono disponibili tutte le risposte valide. Se una richiesta fallisce o produce un'etichetta non valida, gli altri task indipendenti continuano e i task che dipendono da quello fallito restano in attesa.

Questa esecuzione pilota usa un endpoint reale. Misura il tempo dal momento in cui ogni task diventa pronto, compresa l'attesa dovuta all'esecuzione in sequenza. Un risultato arrivato oltre la deadline viene mostrato e può alimentare l'aggregazione. Le soglie di qualità sono riportate come requisiti del JSON. Misurare l'accuratezza del modello richiede più testi con etichetta di riferimento.

Il server predefinito è `127.0.0.1:8080` con modello `qwen2.5-local`. Le opzioni `--url` e `--model` permettono di usare un altro server. Con `--json` puoi salvare lo stato dei task, il risultato aggregato, i tempi e gli ID delle risposte.

Per far dedurre a Qwen i requisiti degli stessi due task, aggiungi `--requirements llm`.

```powershell
python -B -m simulator.live_workflow --workflow workflows/text-classification.json --requirements llm
```

Qwen legge la descrizione del task e la politica associa alla classe dedotta una deadline e una qualità minima. Il testo da elaborare viene inviato nella successiva richiesta di sentiment. L'aggregazione usa le etichette delle due risposte valide. La traccia JSON conserva anche i requisiti di riferimento, il tempo e l'ID della risposta del classificatore e l'esito rispetto alla deadline di riferimento. Per confrontare i due percorsi usa `--requirements json` e `--requirements llm` sullo stesso file e con lo stesso modello e nodo.

### Confronto ripetuto tra requisiti JSON e LLM

Con lo stesso endpoint e lo stesso modello, esegui il confronto salvando le tracce in una nuova cartella.

```powershell
python -B -m simulator.benchmark_workflow --workflow workflows/text-classification.json --url http://127.0.0.1:8081 --output "$env:USERPROFILE/Documents/Codex/TesiMagistrale/confronto-workflow"
```

Il comando fa un lancio di riscaldamento per ogni modalità e poi quattro coppie misurate. L'ordine si alterna tra JSON e LLM. Usa `--pairs` per impostare un altro numero pari di coppie. La cartella contiene una copia del workflow, la configurazione, le tracce grezze e il riepilogo. Il programma riporta le mediane sui lanci completati, verifica le deadline rispetto ai valori del JSON e conta le classi e i risultati aggregati coincidenti. I lanci di riscaldamento restano nelle tracce. Le misure in tabella usano solo le coppie successive.

## Dalla richiesta al risultato

Con `llama-server` attivo, i quattro esempi usano lo stesso commento e cambiano soltanto le istruzioni. L'LLM deduce la classe della richiesta e la restituisce come etichetta JSON. Il server deve supportare `response_format` con uno schema JSON. La politica associa a quella classe la deadline e la qualità minima, poi il modello di esecuzione restituisce il sentiment.

| Richiesta | Classe attesa | Deadline | Qualità minima |
| --- | --- | ---: | ---: |
| Classifica il sentiment di questo commento. | `standard` | 500 ms | 0,65 |
| Mi serve subito il sentiment di questo commento. | `tempo_reale` | 150 ms | 0,65 |
| Classifica il sentiment di questo commento con la massima accuratezza. | `alta_precisione` | 500 ms | 0,88 |
| Dammi subito il sentiment di questo commento con la massima accuratezza. | `tempo_reale_alta_precisione` | 150 ms | 0,88 |

Dalla radice del repository puoi provare i quattro esempi o scrivere un'istruzione tua.

```powershell
python -B -m simulator.live_request --demo --pilot
python -B -m simulator.live_request --pilot --request 'Dimmi subito il sentiment del commento.' --text 'Il servizio è stato rapido e cordiale.'
```

Il comando usa per impostazione predefinita `qwen2.5-local` su `127.0.0.1:8080`. Puoi configurare l'endpoint con `--url` e il modello con `--model`. In modalità pilota tutte le richieste vengono misurate sul nodo configurato, anche se la deadline viene superata. Con un profilo reale per quella coppia, passa la latenza con `--estimated-ms` e l'accuratezza con `--accuracy`. Lo scheduler usa questi dati e il tempo di classificazione misurato per decidere se assegnare la richiesta. Se il profilo manca o la coppia non soddisfa i requisiti, la richiesta viene rinviata.

Il programma riporta il nodo assegnato e il nodo usato dopo una risposta di inferenza ricevuta dall'endpoint. Mostra anche l'URL, il modello e, quando presente, l'ID di risposta restituito dal server. Il tempo totale misura dalla classificazione della richiesta al risultato del sentiment. Per salvare la traccia, aggiungi `--json` e reindirizza l'output a un file.

Per verificare il nodo locale mentre il server è attivo, puoi controllare il modello servito e il processo in ascolto sulla porta 8080.

```powershell
(Invoke-RestMethod 'http://127.0.0.1:8080/v1/models').data | Select-Object id
Get-NetTCPConnection -LocalPort 8080 -State Listen | ForEach-Object { Get-Process -Id $_.OwningProcess }
```

Per un indirizzo remoto, la traccia identifica l'endpoint che ha risposto. I log del server remoto permettono di verificare l'host e l'hardware che ha eseguito il modello.

## Demo Python

La traccia di esempio della demo usa richieste di rilevamento di oggetti in video, uno dei workload del piano operativo *Agentic-ADAGE*. Due modelli, un nodo edge e un nodo cloud con profili sintetici permettono di osservare le scelte dello scheduler.

1. Il classificatore traduce la descrizione della richiesta in una classe con deadline e soglia minima di qualità. Se la richiesta specifica limiti più stringenti, valgono quelli.
2. Lo scheduler stima il tempo di completamento sommando attesa in coda, trasferimento dell'input, caricamento del modello e inferenza. A questi tempi si aggiunge la durata della classificazione per verificare la deadline.
3. Tra le coppie modello–nodo compatibili che rispettano memoria, qualità e deadline, sceglie quella a costo minore. A parità di costo preferisce la più rapida. Se nessuna è fattibile, il replay registra la richiesta come rinviata.

## Avvio

Con Python 3.10 o successivo, dalla radice del repository, anche nel terminale di Visual Studio:

```powershell
python -B -m simulator.demo
```

Il comando usa solo la libreria standard. Esegue sulla stessa traccia due configurazioni:

- **Telemetria**. Lo scheduler usa lo stato dei nodi, i profili e requisiti predefiniti uguali per tutte le richieste.
- **Regole**. I requisiti predefiniti dipendono dalla classe ricavata da parole chiave nella descrizione.

Entrambe rispettano i limiti espliciti della richiesta. La demo confronta gli esiti con requisiti di riferimento assegnati a ogni richiesta nel replay. Stampa assegnazioni, deadline e soglie di qualità rispettate, costo stimato per assegnazione e tempo medio della classificazione. La qualità è un punteggio di esempio tra 0 e 1. Il costo è espresso in unità convenzionali e i tempi di esecuzione sono simulati. Il tempo di classificazione è misurato durante il replay.

Nella traccia inclusa, le regole mandano al cloud la richiesta in diretta e scelgono il modello accurato per il report. L'avviso «prima che il veicolo esca dall'inquadratura» mostra un limite delle parole chiave: viene classificato come standard e supera la deadline di riferimento.

### Classificazione con un piccolo modello linguistico

Per aggiungere la terza configurazione, avvia un server locale compatibile con `/v1/chat/completions`, per esempio `llama-server` di llama.cpp, con un modello istruito per seguire prompt. Passa il nome esposto dal server:

```powershell
python -B -m simulator.demo --slm-model nome-del-modello --slm-url http://127.0.0.1:8080
```

Il modello riceve la descrizione del task e restituisce una delle quattro classi definite nel codice. Lo scheduler verifica comunque i vincoli numerici. Se il server non risponde o l'etichetta è invalida, il classificatore ripiega sulle regole e lo segnala nell'output. Il tempo trascorso nel tentativo entra nel calcolo della deadline.

## Codice

- [`agent/adage_engine.py`](agent/adage_engine.py) contiene i profili, lo stato dei nodi e la scelta della coppia modello–nodo.
- [`agent/task_classifier.py`](agent/task_classifier.py) contiene le classi di servizio, le regole e il collegamento opzionale allo SLM.
- [`simulator/demo.py`](simulator/demo.py) definisce la traccia e confronta le configurazioni.

## Collegamento con il piano operativo

La scelta deterministica della coppia modello–nodo è un primo passo verso il ciclo rapido previsto dal piano. La classificazione delle richieste in ingresso è l'estensione proposta per la tesi. Nel ciclo cognitivo del piano lo SLM ha un'altra responsabilità: analizza cambiamenti operativi e propone aggiornamenti alle politiche da validare. La riproduzione di ADAGE su WorkflowSim, i DAG, il work giving tra agenti, le repliche e i benchmark su hardware reale appartengono alle fasi successive.

- **ADAGE originale**. La versione Java su WorkflowSim è il riferimento per cammino critico, località dei dati, work giving e replicazione. Il codice della scelta del vicino confronta il carico con il costo di trasferire i dati mancanti. [Preprint](https://scalab.dimes.unical.it/papers/pdf/ADAGE-preprint.pdf) · [Repository](https://github.com/SCAlabUnical/ADAGE) · [WorkGivingSchedulingAlgorithm.java](https://github.com/SCAlabUnical/ADAGE/blob/master/src/org/workflowsim/scheduling/WorkGivingSchedulingAlgorithm.java#L214)
- **Scheduling dei modelli e costi di comunicazione**. Il lavoro sullo scheduling congiunto di agenti e risorse esplicita i vincoli di latenza e qualità. Graph-Aware Scheduling analizza il costo di spostare i dati nella topologia edge–cloud e Maestro considera il costo di avvio di un modello. [Multi-LLM Agentic AI at the Edge](https://arxiv.org/abs/2611.20915) · [Graph-Aware Scheduling](https://www.mdpi.com/1999-5903/18/5/265) · [Maestro](https://arxiv.org/abs/2606.12950)
- **Inferenza su Jetson**. Dynamic Pipeline Scheduling cita NanoLLM come runtime di inferenza. Il piano operativo propone llama.cpp per il primo SLM. [Dynamic Pipeline Scheduling](https://doi.org/10.1049/aie2.70020) · [NanoLLM](https://github.com/dusty-nv/NanoLLM) · [Server llama.cpp](https://github.com/ggml-org/llama.cpp/tree/master/tools/server)
- **Vincoli e contesa**. DARCS esplicita i vincoli di deadline, memoria e affidabilità. MCSched studia la contesa della memoria condivisa su Jetson, da misurare quando classificatore ed executor girano sulla stessa macchina. [DARCS](https://doi.org/10.1016/j.sysarc.2026.104019) · [MCSched](https://doi.org/10.1145/3838177.3841726)

## WP1 · Prima esecuzione di ADAGE originale

### Eseguire la baseline da sorgente

Dalla radice del repository, dopo `git submodule update --init`:

```powershell
./upstream/run-wp1-baseline.ps1
```

Il comando compila ADAGE senza patch e avvia Montage 25 e Montage 1.000 con 16 VM, seed `0` e le tre modalità `wgmode` (`-1`, `0`, `2`). Per ogni configurazione verifica gli ID dei task completati nei log, escludendo `Stage-in`. Stampa il percorso dei risultati e salva `run.json` con commit, versioni Java, parametri e SHA-256 dei workflow, `results.csv` con i makespan e i log di WorkflowSim. La cartella viene creata sotto la directory temporanea. Per sceglierne la posizione, passa `-ResultsDirectory`.

Per fissare il JDK su Windows, avvia il comando indicando la cartella di Temurin usata per WP1:

```powershell
$jdk = 'C:\Program Files\Eclipse Adoptium\jdk-21.0.12.101-hotspot'
powershell.exe -NoProfile -NonInteractive -File ./upstream/run-wp1-baseline.ps1 -JavaHome $jdk
```

Il percorso va adattato alla propria installazione. La versione di riferimento è **Eclipse Temurin 21.0.12.1+1**. Con `-JavaHome`, compilatore e simulatore usano i binari di quella cartella. `run.json` registra anche i percorsi e gli hash dei binari, le versioni di PowerShell e del sistema operativo, gli argomenti della JVM e le impronte delle dipendenze. Il file `classes.sha256` contiene gli hash delle classi compilate per confrontare due build. Il nome delle eventuali variabili Java che possono aggiungere opzioni viene registrato in `java_override_variables_set`.

### Confrontare lo spareggio per ID

Usa lo stesso JDK per eseguire il sorgente originale e la variante sperimentale:

```powershell
pwsh -NoProfile -NonInteractive -File ./upstream/run-wp1-baseline.ps1 -JavaHome $jdk
pwsh -NoProfile -NonInteractive -File ./upstream/run-wp1-baseline.ps1 -JavaHome $jdk -StablePlanner
```

Con `-StablePlanner`, il runner applica [la patch di spareggio](upstream/0002-stable-planner-ties.patch) a una copia temporanea del pianificatore. Ordina i task con lo stesso valore di `LS` per ID crescente. `run.json` distingue `unmodified-source` da `stable-planner` e registra l'hash della patch quando applicata. Ogni lancio scrive i risultati in una cartella separata.

### Prova con il JAR distribuito

Il JAR originale ha completato i workflow Montage da 25 e 1.000 task in WorkflowSim. La prova usa il [commit upstream `063fa27`](https://github.com/SCAlabUnical/ADAGE/tree/063fa27d0eb0f90d123f917d7c51fd76eb153476), OpenJDK Temurin 21.0.12.1, 16 VM simulate, `bw=1000` come valore della CLI e la pianificazione `CRITICAL_PATH`.

| `wgmode` | Configurazione | Montage 25 | Montage 1.000 |
| --- | --- | ---: | ---: |
| `-1` | Decision Maker | 28,3305 s | 663,1185 s |
| `0` | Work giving senza repliche | 28,3305 s | 644,7615 s |
| `2` | Work giving con due repliche come limite | 28,3305 s | 631,5665 s |

I valori sono makespan simulati. In ogni esecuzione, gli ID distinti con stato `Success` nella tabella del log coprivano tutti i task del DAX. Il conteggio esclude il job tecnico `Stage-in`. Le due dimensioni e la configurazione a 16 VM servono a verificare la baseline operativa. Il confronto con i risultati del paper richiede di replicarne l'intero disegno sperimentale.

Da PowerShell, in una cartella di lavoro in cui `ADAGE` può essere creato:

```powershell
git clone https://github.com/SCAlabUnical/ADAGE.git
Set-Location ADAGE
git checkout --detach 063fa27d0eb0f90d123f917d7c51fd76eb153476

foreach ($size in 25, 1000) {
    foreach ($mode in -1, 0, 2) {
        java '-Duser.language=en' '-Duser.country=US' -jar simulation.jar `
            "config/dax/Montage_${size}.xml" --nodes 16 --bw 1000 `
            --sched WORKGIVING --plan CRITICAL_PATH --wgmode $mode `
            --seed 0 --log "results/montage-${size}/mode-${mode}"
        if ($LASTEXITCODE -ne 0) { throw "Simulazione fallita per Montage $size, modalità $mode" }
    }
}
```

Lo standard output del JAR riporta `makespan;backupCounter;nonBackupCounter`. Il comando usa una directory di log per ogni configurazione perché i nomi generati dal simulatore omettono `wgmode`. In questa versione `Simulation.main` imposta `simulation.seed` a `0` dopo la lettura degli argomenti. Il comportamento è presente nel sorgente e nel bytecode del JAR, quindi ripetere il comando con seed diversi non produce repliche indipendenti. [Sorgente di Simulation.java](https://github.com/SCAlabUnical/ADAGE/blob/063fa27d0eb0f90d123f917d7c51fd76eb153476/simulation/simulation/Simulation.java#L306-L323)

| File upstream | SHA-256 |
| --- | --- |
| `simulation.jar` | `ba49bcc670eae80361d3c6e52f74ea3529d45d4dee2a1ba14fe0391b40ad8cb4` |
| `config/dax/Montage_25.xml` | `20c52b9e2532972c1e252d92e5338730aaf144b9bb82f6a311abf48daf0de35b` |
| `config/dax/Montage_1000.xml` | `65e8a624a83efa74c034db67077ce6c361523cb49d032f0f2bfd9da406925557` |
