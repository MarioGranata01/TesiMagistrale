import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

from agent.chat_endpoint import chat_target
from agent.task_classifier import TASK_CLASSES
from simulator.live_workflow import REQUIREMENTS_SOURCES, run_workflow
from simulator.workflow import load_workflow, prepare_graph


def write_json(path: Path, data: dict) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def summarize_mode(runs: list[dict], sentiment_ids: tuple[str, ...], aggregate_ids: tuple[str, ...]) -> dict:
    completed = [run for run in runs if run["stato"] == "completato"]
    totals = [run["totale_ms"] for run in completed]
    deductions = [
        sum(run["tasks"][task_id]["classificazione_ms"] for task_id in sentiment_ids)
        for run in completed
    ]
    return {
        "lanci": len(runs),
        "completati": len(completed),
        "totale_ms_mediana": round(median(totals), 2) if totals else None,
        "totale_ms_minimo": min(totals, default=None),
        "totale_ms_massimo": max(totals, default=None),
        "deduzione_ms_mediana": round(median(deductions), 2) if deductions else None,
        "sentiment_in_tempo": sum(
            run["tasks"][task_id].get("in_tempo_riferimento", False)
            for run in runs
            for task_id in sentiment_ids
        ),
        "sentiment_previsti": len(runs) * len(sentiment_ids),
        "aggregazioni_completate": sum(
            run["tasks"][task_id]["stato"] == "completato"
            for run in runs
            for task_id in aggregate_ids
        ),
        "aggregazioni_previste": len(runs) * len(aggregate_ids),
    }


def run_benchmark(
    workflow: Path,
    endpoint: str,
    model: str,
    node: str,
    output_dir: Path,
    *,
    pairs: int = 4,
) -> dict:
    if pairs <= 0 or pairs % 2:
        raise ValueError("Il numero di coppie deve essere pari e positivo per bilanciare l'ordine.")

    document = workflow.read_bytes()
    output_dir.mkdir(parents=True)
    snapshot = output_dir / "workflow.json"
    snapshot.write_bytes(document)
    workflow_id, tasks = load_workflow(snapshot)
    prepare_graph(tasks)
    sentiment_ids = tuple(task_id for task_id, task in tasks.items() if task.request is not None)
    aggregate_ids = tuple(task_id for task_id, task in tasks.items() if task.request is None)
    policy_classes = {limits: label for label, limits in TASK_CLASSES.items()}
    expected_classes = {}
    for task_id in sentiment_ids:
        reference = tasks[task_id].request.limits
        if reference in policy_classes:
            expected_classes[task_id] = policy_classes[reference]

    orders = [
        list(REQUIREMENTS_SOURCES if index % 2 == 0 else REQUIREMENTS_SOURCES[::-1])
        for index in range(pairs)
    ]
    config = {
        "workflow": workflow_id,
        "sha256_workflow": hashlib.sha256(document).hexdigest(),
        "endpoint": endpoint,
        "modello": model,
        "nodo": node,
        "avvio_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "ordine_riscaldamento": list(REQUIREMENTS_SOURCES),
        "ordine_coppie": orders,
        "classi_attese": expected_classes,
    }
    write_json(output_dir / "configurazione.json", config)

    warmup = []
    for position, source in enumerate(REQUIREMENTS_SOURCES, start=1):
        trace = run_workflow(snapshot, endpoint, model, node, requirements_source=source)
        warmup.append(trace)
        write_json(output_dir / f"riscaldamento-{position:02d}-{source}.json", trace)
    if any(run["stato"] != "completato" for run in warmup):
        raise ValueError(f"Riscaldamento incompleto. Consulta le tracce in {output_dir}.")

    measured = []
    for index, order in enumerate(orders, start=1):
        pair = {}
        for position, source in enumerate(order, start=1):
            trace = run_workflow(snapshot, endpoint, model, node, requirements_source=source)
            write_json(output_dir / f"coppia-{index:02d}-{position:02d}-{source}.json", trace)
            pair[source] = trace
        measured.append(pair)

    comparable = [
        pair for pair in measured if all(run["stato"] == "completato" for run in pair.values())
    ]
    coincident = sum(
        all(
            pair["json"]["tasks"][task_id]["risultato"] == pair["llm"]["tasks"][task_id]["risultato"]
            for task_id in aggregate_ids
        )
        for pair in comparable
    ) if aggregate_ids else None
    deltas = [pair["llm"]["totale_ms"] - pair["json"]["totale_ms"] for pair in comparable]
    summary = {
        **config,
        "coppie_comparabili": len(comparable),
        "coppie_aggregati_coincidenti": coincident,
        "classi_coincidenti": sum(
            pair["llm"]["tasks"][task_id].get("classe") == expected
            for pair in measured
            for task_id, expected in expected_classes.items()
        ),
        "classi_attese_totali": len(measured) * len(expected_classes),
        "delta_totale_ms_mediana": round(median(deltas), 2) if deltas else None,
        "modalita": {
            source: summarize_mode([pair[source] for pair in measured], sentiment_ids, aggregate_ids)
            for source in REQUIREMENTS_SOURCES
        },
    }
    write_json(output_dir / "riepilogo.json", summary)
    return summary


def format_ms(value: float | None) -> str:
    return f"{value:.2f}" if value is not None else "n.d."


def print_summary(summary: dict, output_dir: Path) -> None:
    print(f"Workflow {summary['workflow']} su {summary['nodo']} · lanci misurati")
    print("Fonte  Completati  Deduzione (ms)  Totale (ms)  Sentiment in tempo  Aggregati")
    for source, stats in summary["modalita"].items():
        runs = f"{stats['completati']}/{stats['lanci']}"
        deadline = f"{stats['sentiment_in_tempo']}/{stats['sentiment_previsti']}"
        aggregate = f"{stats['aggregazioni_completate']}/{stats['aggregazioni_previste']}"
        deduction = format_ms(stats["deduzione_ms_mediana"])
        total = format_ms(stats["totale_ms_mediana"])
        print(f"{source.upper():<7}{runs:>10}{deduction:>16}{total:>13}{deadline:>20}{aggregate:>11}")

    print("I tempi in tabella sono mediane sui lanci completati.")
    if summary["coppie_aggregati_coincidenti"] is not None:
        print(
            f"Aggregati coincidenti: {summary['coppie_aggregati_coincidenti']}/"
            f"{summary['coppie_comparabili']} coppie complete"
        )
    print(f"Classi dedotte attese: {summary['classi_coincidenti']}/{summary['classi_attese_totali']}")
    if summary["delta_totale_ms_mediana"] is not None:
        print(f"Differenza mediana fra i tempi totali della stessa coppia: {summary['delta_totale_ms_mediana']:.2f} ms")
    print(f"Tracce e riepilogo: {output_dir.resolve()}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Confronta requisiti JSON e LLM sullo stesso workflow reale")
    parser.add_argument("--workflow", required=True, type=Path, help="File JSON del workflow")
    parser.add_argument("--output", required=True, type=Path, help="Nuova cartella per tracce e riepilogo")
    parser.add_argument("--pairs", type=int, default=4, help="Numero pari di coppie misurate")
    parser.add_argument("--url", default="http://127.0.0.1:8080", help="Indirizzo del server")
    parser.add_argument("--model", default="qwen2.5-local", help="Modello esposto dal server")
    args = parser.parse_args()
    try:
        endpoint, node = chat_target(args.url)
        print(f"Riscaldamento e {args.pairs} coppie misurate su {node}.", flush=True)
        summary = run_benchmark(args.workflow, endpoint, args.model, node, args.output, pairs=args.pairs)
    except (OSError, ValueError) as error:
        parser.exit(2, f"Errore nel confronto: {error}\n")
    print_summary(summary, args.output)
    return int(summary["coppie_comparabili"] != args.pairs)


if __name__ == "__main__":
    raise SystemExit(main())
