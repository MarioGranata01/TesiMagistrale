import argparse
import json
import platform
from http.client import HTTPException
from pathlib import Path
from time import perf_counter

from agent.chat_endpoint import SENTIMENT_INSTRUCTIONS, SENTIMENT_LABELS, chat_target, complete_chat
from agent.task_classifier import read_sentiment_classification, request_sentiment_classification
from simulator.workflow import load_workflow, prepare_graph


REQUIREMENTS_SOURCES = ("json", "llm")


def run_workflow(
    path: Path,
    endpoint: str,
    model: str,
    node: str,
    *,
    requirements_source: str = "json",
) -> dict:
    if requirements_source not in REQUIREMENTS_SOURCES:
        raise ValueError("La fonte dei requisiti deve essere json o llm.")
    workflow_id, tasks = load_workflow(path)
    graph = prepare_graph(tasks)
    client = platform.node() or "client"
    workflow_started = perf_counter()
    completed_at = {}
    results = {}

    while ready := graph.get_ready():
        for task_id in ready:
            task = tasks[task_id]
            ready_at = max((completed_at[dep] for dep in task.dependencies), default=workflow_started)
            started = perf_counter()
            result = {"stato": "completato", "deadline_ms": task.deadline_ms, "risultato": None}
            if task.request is None:
                result.update(
                    risultato={dep: results[dep]["risultato"] for dep in task.dependencies},
                    nodo_usato=client,
                )
            else:
                reference = task.request.limits
                result.update(
                    fonte_requisiti=requirements_source,
                    deadline_riferimento_ms=reference.deadline_ms,
                    qualita_minima_riferimento=reference.minimum_quality,
                    qualita_minima=reference.minimum_quality,
                    classificazione_ms=0.0,
                    nodo_usato=None,
                )
                phase = "sentiment"
                try:
                    if requirements_source == "llm":
                        phase = "requisiti"
                        result.update(deadline_ms=None, qualita_minima=None, classificazione_ms=None)
                        classification_started = perf_counter()
                        classification = request_sentiment_classification(endpoint, model, task.request.description)
                        result.update(
                            classificazione_ms=round((perf_counter() - classification_started) * 1000, 2),
                            endpoint_classificatore=classification.endpoint,
                            id_risposta_classificatore=classification.response_id,
                        )
                        inferred = read_sentiment_classification(classification)
                        result.update(
                            classe=inferred.label,
                            deadline_ms=inferred.requirements.deadline_ms,
                            qualita_minima=inferred.requirements.minimum_quality,
                        )

                    phase = "sentiment"
                    reply = complete_chat(endpoint, model, SENTIMENT_INSTRUCTIONS, task.input_text, max_tokens=20)
                    label = reply.content.strip().casefold()
                    if label not in SENTIMENT_LABELS:
                        raise ValueError(f"Il modello ha restituito un sentiment non valido: {reply.content!r}.")
                    result.update(
                        risultato=label,
                        nodo_usato=node,
                        endpoint_usato=reply.endpoint,
                        modello=reply.model or model,
                        id_risposta=reply.response_id,
                        inferenza_ms=round(reply.latency_ms, 2),
                    )
                except (OSError, HTTPException, ValueError) as error:
                    result.update(stato="errore", fase_errore=phase, motivo=str(error))

            finished = perf_counter()
            latency_ms = (finished - ready_at) * 1000
            result.update(attesa_ms=round((started - ready_at) * 1000, 2), latenza_ms=round(latency_ms, 2))
            results[task_id] = result
            if result["stato"] == "completato":
                result["in_tempo"] = latency_ms <= result["deadline_ms"]
                if task.request is not None:
                    result["in_tempo_riferimento"] = latency_ms <= task.deadline_ms
                completed_at[task_id] = finished
                graph.done(task_id)

    for task_id, task in tasks.items():
        if task_id not in results:
            results[task_id] = {
                "stato": "in_attesa",
                "deadline_ms": task.deadline_ms,
                "risultato": None,
                "dipendenze_mancanti": [dep for dep in task.dependencies if dep not in completed_at],
            }

    return {
        "workflow": workflow_id,
        "stato": "completato" if len(completed_at) == len(tasks) else "incompleto",
        "fonte_requisiti": requirements_source,
        "nodo_configurato": node,
        "endpoint_configurato": endpoint,
        "totale_ms": round((perf_counter() - workflow_started) * 1000, 2),
        "tasks": results,
    }


def print_workflow(result: dict) -> None:
    print(f"Workflow {result['workflow']} · esecuzione pilota")
    print(f"Endpoint configurato: {result['endpoint_configurato']} ({result['nodo_configurato']})")
    print(f"Fonte dei requisiti: {result.get('fonte_requisiti', 'json').upper()}")
    for task_id, task in result["tasks"].items():
        if task["stato"] == "in_attesa":
            print(f"[IN ATTESA] {task_id} attende {', '.join(task['dipendenze_mancanti'])}.")
            continue
        if task["stato"] == "errore":
            print(f"[ERRORE] {task_id} ({task.get('fase_errore', 'esecuzione')}). {task['motivo']}")
            continue

        value = task["risultato"]
        if isinstance(value, dict):
            value = json.dumps(value, ensure_ascii=False)
        timing = "entro" if task["in_tempo"] else "oltre"
        print(
            f"[COMPLETATO] {task_id} → {value} su {task['nodo_usato']}. "
            f"{task['latenza_ms']:.2f} ms da pronto ({timing} la deadline di {task['deadline_ms']} ms)."
        )
        if "classe" in task:
            print(
                f"  Classe {task['classe']} in {task['classificazione_ms']:.2f} ms "
                f"· qualità minima {task['qualita_minima']:.2f}"
            )
        if task.get("id_risposta"):
            print(f"  Modello {task['modello']} · risposta {task['id_risposta']}")
    print(f"Workflow {result['stato']} in {result['totale_ms']:.2f} ms.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Esegui un workflow JSON di sentiment e aggrega le risposte")
    parser.add_argument("--workflow", required=True, type=Path, help="File JSON del workflow")
    parser.add_argument("--url", default="http://127.0.0.1:8080", help="Indirizzo del server")
    parser.add_argument("--model", default="qwen2.5-local", help="Modello esposto dal server")
    parser.add_argument(
        "--requirements", choices=REQUIREMENTS_SOURCES, default="json",
        help="Origine delle deadline e delle soglie di qualità dei task di sentiment",
    )
    parser.add_argument("--json", action="store_true", help="Stampa risultati e tempi in JSON")
    args = parser.parse_args()
    try:
        endpoint, node = chat_target(args.url)
        result = run_workflow(args.workflow, endpoint, args.model, node, requirements_source=args.requirements)
    except (OSError, ValueError) as error:
        parser.exit(2, f"Errore nel workflow: {error}\n")

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print_workflow(result)
    return int(result["stato"] != "completato")


if __name__ == "__main__":
    raise SystemExit(main())
