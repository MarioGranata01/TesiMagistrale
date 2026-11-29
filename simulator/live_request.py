import argparse
import json
from http.client import HTTPException
from math import isfinite
from time import perf_counter

from agent.adage_engine import ModelProfile, NodeState, Task, choose_placement
from agent.chat_endpoint import SENTIMENT_INSTRUCTIONS, SENTIMENT_LABELS, chat_target, complete_chat
from agent.task_classifier import TASK_CLASSES


CLASSIFICATION_INSTRUCTIONS = (
    "Leggi la frase come un'istruzione da etichettare. Il tuo compito è identificare le priorità "
    "operative espresse dall'utente. Urgenza significa subito, il prima possibile o in tempo reale. "
    "Accuratezza significa una richiesta esplicita di alta precisione, accuratezza o affidabilità. "
    "Usa standard per una richiesta ordinaria, tempo_reale per la sola urgenza, alta_precisione "
    "per la sola accuratezza e tempo_reale_alta_precisione per entrambe. "
    "Esempi: 'Valuta il tono del messaggio' è standard. "
    "'Valuta al volo il tono del messaggio' è tempo_reale. "
    "'Valuta il tono del messaggio con grande precisione' è alta_precisione. "
    "'Valuta subito il tono del messaggio con grande precisione' è tempo_reale_alta_precisione. "
    "Restituisci un oggetto JSON con la chiave classe."
)
CLASSIFICATION_SCHEMA = {
    "type": "object",
    "properties": {"classe": {"type": "string", "enum": list(TASK_CLASSES)}},
    "required": ["classe"],
    "additionalProperties": False,
}

DEMO_REQUESTS = (
    ("Classifica il sentiment di questo commento.", "standard"),
    ("Mi serve subito il sentiment di questo commento.", "tempo_reale"),
    ("Classifica il sentiment di questo commento con la massima accuratezza.", "alta_precisione"),
    ("Dammi subito il sentiment di questo commento con la massima accuratezza.", "tempo_reale_alta_precisione"),
)
DEMO_TEXT = "Il servizio è stato rapido e il personale molto disponibile."


def run_request(args, instruction: str, text: str, expected: str | None) -> dict:
    started = perf_counter()
    result = {
        "richiesta": instruction,
        "classe_attesa": expected,
        "modalita": "pilota" if args.pilot else "vincolata",
        "stato": "errore",
        "nodo_assegnato": None,
        "nodo_usato": None,
        "endpoint_usato": None,
        "id_risposta": None,
        "sentiment": None,
    }
    try:
        classification = complete_chat(
            args.endpoint, args.model, CLASSIFICATION_INSTRUCTIONS, instruction, response_schema=CLASSIFICATION_SCHEMA,
        )
        classification_ms = (perf_counter() - started) * 1000
        result.update(
            endpoint_classificatore=classification.endpoint,
            classificazione_ms=round(classification_ms, 2),
        )
        response = json.loads(classification.content)
        label = response.get("classe") if isinstance(response, dict) else None
        if not isinstance(label, str) or label not in TASK_CLASSES:
            raise ValueError(f"Il classificatore ha restituito una classe sconosciuta: {label!r}.")
        result["classe"] = label

        requirements = TASK_CLASSES[label]
        result.update(
            deadline_ms=requirements.deadline_ms,
            qualita_minima=requirements.minimum_quality,
            accuratezza_profilo=args.accuracy,
        )

        node, model = args.node, args.model
        if not args.pilot:
            if args.estimated_ms is None:
                return dict(result, stato="rinviato", motivo="Profilo del nodo da misurare.")
            profile = ModelProfile(node, model, args.estimated_ms, 0, 0, args.accuracy, 0)
            worker = NodeState(node, 0, 0, 0, frozenset({model}))
            task = Task("sentiment", instruction, len(text.encode("utf-8")) / 1_000_000, node)
            placement = choose_placement(task, requirements, (profile,), {node: worker}, classification_ms)
            if placement is None:
                return dict(result, stato="rinviato", motivo="Il profilo non rispetta i requisiti.")
            node, model = placement.profile.node, placement.profile.model

        result["nodo_assegnato"] = node
        reply = complete_chat(args.endpoint, model, SENTIMENT_INSTRUCTIONS, text, max_tokens=20)
        elapsed_ms = (perf_counter() - started) * 1000
        result.update(
            nodo_usato=node,
            endpoint_usato=reply.endpoint,
            modello_richiesto=model,
            modello_risposta=reply.model,
            id_risposta=reply.response_id,
            inferenza_ms=round(reply.latency_ms, 2),
            totale_ms=round(elapsed_ms, 2),
            in_tempo=elapsed_ms <= requirements.deadline_ms,
        )
        sentiment = reply.content.strip().casefold()
        if sentiment not in SENTIMENT_LABELS:
            raise ValueError(f"Il modello ha restituito un sentiment non valido: {reply.content!r}.")
        result.update(stato="completato", sentiment=sentiment)
    except (OSError, HTTPException, ValueError) as error:
        result["motivo"] = str(error)
    return result


def print_result(result: dict) -> None:
    print(f"\n{result['richiesta']}")
    if "endpoint_classificatore" in result:
        print(f"  Classificatore: {result['endpoint_classificatore']} in {result['classificazione_ms']:.2f} ms")
    if "classe" in result:
        expected = result["classe_attesa"]
        check = f" (attesa: {expected})" if expected else ""
        print(f"  Classe dedotta: {result['classe']}{check}")
    if "deadline_ms" in result:
        print(f"  Requisiti: {result['deadline_ms']:g} ms, qualità minima {result['qualita_minima']:.2f}")
        accuracy = result["accuratezza_profilo"]
        print("  Accuratezza del profilo: da misurare" if accuracy is None else f"  Accuratezza del profilo: {accuracy:.2f}")
    print(f"  Esito: {result['stato']} ({result['modalita']})")
    print(f"  Nodo assegnato: {result['nodo_assegnato'] or 'nessuno'}")
    print(f"  Nodo usato: {result['nodo_usato'] or 'nessuno'}")
    if result["nodo_usato"] is not None:
        print(f"  Endpoint che ha risposto: {result['endpoint_usato']}")
        print(f"  Modello: {result['modello_risposta'] or result['modello_richiesto']}")
        if result["id_risposta"]:
            print(f"  ID risposta del server: {result['id_risposta']}")
        timing = "entro la deadline" if result["in_tempo"] else "oltre la deadline"
        print(f"  Inferenza {result['inferenza_ms']:.2f} ms, totale {result['totale_ms']:.2f} ms ({timing})")
    if result["sentiment"] is not None:
        print(f"  Sentiment: {result['sentiment']}")
    if "motivo" in result:
        print(f"  Motivo: {result['motivo']}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Classifica una richiesta e avvia il sentiment sul nodo assegnato")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--demo", action="store_true", help="Prova le quattro richieste sullo stesso commento")
    source.add_argument("--request", help="Istruzione in linguaggio naturale")
    parser.add_argument("--text", help="Commento da classificare con --request")
    parser.add_argument("--url", default="http://127.0.0.1:8080", help="Indirizzo del server di inferenza")
    parser.add_argument("--model", default="qwen2.5-local", help="Modello esposto dal server")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--pilot", action="store_true", help="Esegui una misura sul nodo configurato")
    modes.add_argument("--estimated-ms", type=float, help="Latenza profilata di una richiesta al modello")
    parser.add_argument("--accuracy", type=float, help="Accuratezza profilata, tra 0 e 1")
    parser.add_argument("--json", action="store_true", help="Stampa la traccia delle richieste in JSON")
    args = parser.parse_args()

    if args.request is not None and (not args.request.strip() or not args.text or not args.text.strip()):
        parser.error("--request richiede un'istruzione e --text con il commento.")
    if args.demo and args.text is not None:
        parser.error("I quattro casi di --demo usano lo stesso testo predefinito.")
    if (args.estimated_ms is None) != (args.accuracy is None):
        parser.error("--estimated-ms e --accuracy devono essere forniti insieme.")
    if args.estimated_ms is not None and (
        not isfinite(args.estimated_ms) or args.estimated_ms <= 0 or not 0 <= args.accuracy <= 1
    ):
        parser.error("La latenza deve essere positiva e finita e l'accuratezza deve essere tra 0 e 1.")

    try:
        args.endpoint, args.node = chat_target(args.url)
    except ValueError as error:
        parser.error(str(error))

    cases = DEMO_REQUESTS if args.demo else ((args.request, None),)
    text = DEMO_TEXT if args.demo else args.text
    results = [run_request(args, instruction, text, expected) for instruction, expected in cases]
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        for result in results:
            print_result(result)
    return int(any(
        result["stato"] == "errore"
        or (result["classe_attesa"] is not None and result.get("classe") != result["classe_attesa"])
        for result in results
    ))


if __name__ == "__main__":
    raise SystemExit(main())
