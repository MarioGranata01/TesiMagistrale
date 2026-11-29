import argparse
import json
import platform
from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path

from agent.chat_endpoint import SENTIMENT_INSTRUCTIONS, SENTIMENT_LABELS as LABELS, complete_chat
from simulator.workflow import load_workflow


def request_sentiment(endpoint: str, model: str, text: str) -> tuple[str, float]:
    reply = complete_chat(endpoint, model, SENTIMENT_INSTRUCTIONS, text, max_tokens=20)
    return reply.content, reply.latency_ms


def main() -> int:
    parser = argparse.ArgumentParser(description="Prova di sentiment su un testo del workflow")
    parser.add_argument("--workflow", required=True, type=Path, help="File JSON del workflow")
    parser.add_argument("--task", required=True, help="ID del task da provare")
    parser.add_argument("--expected", required=True, choices=LABELS, help="Etichetta di riferimento")
    parser.add_argument("--model", required=True, help="Nome del modello esposto dal server")
    parser.add_argument("--url", default="http://127.0.0.1:8080", help="Indirizzo del server")
    args = parser.parse_args()

    endpoint = args.url.rstrip("/") + "/v1/chat/completions"
    try:
        workflow_id, tasks = load_workflow(args.workflow)
        if args.task not in tasks:
            raise ValueError(f"Il workflow non contiene il task {args.task}.")
        task = tasks[args.task]
        if task.input_text is None:
            raise ValueError(f"Il task {args.task} non è una classificazione testuale.")
        timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        raw_response, latency_ms = request_sentiment(endpoint, args.model, task.input_text)
    except (OSError, HTTPException, ValueError) as error:
        parser.exit(2, f"Errore durante la prova: {error}\n")

    label = raw_response.strip().casefold()
    observed = label if label in LABELS else None
    matches = observed == args.expected
    record = {
        "timestamp_utc": timestamp,
        "workflow": workflow_id,
        "task": args.task,
        "client": platform.node(),
        "endpoint": endpoint,
        "model": args.model,
        "expected_label": args.expected,
        "observed_label": observed,
        "raw_response": raw_response,
        "request_latency_ms": round(latency_ms, 2),
        "matches_expected": matches,
    }
    print(json.dumps(record, ensure_ascii=False, indent=2))
    return 0 if matches else 1


if __name__ == "__main__":
    raise SystemExit(main())
