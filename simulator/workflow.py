import json
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from math import inf
from pathlib import Path

from agent.adage_engine import ModelProfile, NodeState, Requirements, Task, choose_placement


@dataclass(frozen=True)
class WorkflowTask:
    dependencies: tuple[str, ...]
    deadline_ms: float
    request: Task | None
    input_text: str | None = None


def require_text(fields: dict, key: str, context: str) -> str:
    value = fields.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{context} deve indicare un valore testuale per {key}.")
    return value


def load_workflow(path: Path) -> tuple[str, dict[str, WorkflowTask]]:
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or type(document.get("schema_version")) is not int:
        raise ValueError("Il workflow deve dichiarare schema_version 1.")
    if document["schema_version"] != 1:
        raise ValueError("La versione del workflow supportata è 1.")
    workflow_id = require_text(document, "workflow_id", "Il workflow")
    records = document.get("tasks")
    if not isinstance(records, list) or not records:
        raise ValueError("Il workflow deve contenere almeno un task.")

    tasks = {}
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("Ogni task deve essere un oggetto JSON.")
        task_id = require_text(record, "id", "Ogni task")
        if task_id in tasks:
            raise ValueError(f"ID duplicato: {task_id}.")
        tasks[task_id] = parse_task(task_id, record)

    for task_id, task in tasks.items():
        for dependency in task.dependencies:
            if dependency not in tasks:
                raise ValueError(f"Il task {task_id} dipende da un ID inesistente: {dependency}.")
    return workflow_id, tasks


def parse_task(task_id: str, record: dict) -> WorkflowTask:
    description = require_text(record, "description", f"Il task {task_id}")
    dependencies = record.get("depends_on")
    if not isinstance(dependencies, list) or not all(
        isinstance(dependency, str) and dependency.strip() for dependency in dependencies
    ):
        raise ValueError(f"Il task {task_id} deve avere una lista depends_on di ID.")

    limits = record.get("limits")
    if not isinstance(limits, dict):
        raise ValueError(f"Il task {task_id} deve dichiarare limits.")
    deadline = limits.get("deadline_ms")
    if type(deadline) not in (int, float) or not 0 < deadline < inf:
        raise ValueError(f"Il task {task_id} deve avere una deadline in ms positiva e finita.")

    operation = record.get("operation")
    if operation == "aggregate":
        return WorkflowTask(tuple(dependencies), deadline, None)
    if operation != "text_classification":
        raise ValueError(f"Operazione non supportata per il task {task_id}.")

    quality = limits.get("minimum_quality")
    if type(quality) not in (int, float) or not 0 <= quality <= 1:
        raise ValueError(f"Il task {task_id} deve avere una qualità minima tra 0 e 1.")
    input_data = record.get("input")
    if not isinstance(input_data, dict):
        raise ValueError(f"Il task {task_id} deve dichiarare input.")
    text = require_text(input_data, "text", f"L'input del task {task_id}")
    source_node = require_text(input_data, "source_node", f"L'input del task {task_id}")

    request = Task(
        name=task_id,
        description=description,
        input_mb=len(text.encode("utf-8")) / 1_000_000,
        source_node=source_node,
        limits=Requirements(deadline_ms=deadline, minimum_quality=quality),
    )
    return WorkflowTask(tuple(dependencies), deadline, request, input_text=text)


def prepare_graph(tasks: dict[str, WorkflowTask]) -> TopologicalSorter[str]:
    graph = TopologicalSorter({task_id: task.dependencies for task_id, task in tasks.items()})
    try:
        graph.prepare()
    except CycleError as error:
        raise ValueError("Le dipendenze del workflow formano un ciclo.") from error
    return graph


def replay_workflow(
    path: Path,
    profiles: tuple[ModelProfile, ...],
    nodes: dict[str, NodeState],
) -> None:
    workflow_id, tasks = load_workflow(path)
    graph = prepare_graph(tasks)

    print(f"Workflow {workflow_id} con profili simulati")
    print("Il replay considera completati i task di classificazione assegnati.\n")
    processed = set()
    completed = set()

    while ready := graph.get_ready():
        for task_id in ready:
            task = tasks[task_id]
            processed.add(task_id)
            if task.request is None:
                print(f"[PRONTO] {task_id} ha tutte le dipendenze soddisfatte. Durata da misurare.")
                continue

            placement = choose_placement(task.request, Requirements(), profiles, nodes)
            if placement is None:
                print(f"[RINVIATO] {task_id} non ha una coppia modello-macchina fattibile.")
                continue

            print(
                f"[ASSEGNATO] {task_id} al modello {placement.profile.model} "
                f"su {placement.profile.node}. Stima {placement.completion_ms:.2f} ms "
                f"su {task.deadline_ms} ms disponibili."
            )
            graph.done(task_id)
            completed.add(task_id)

    for task_id, task in tasks.items():
        if task_id not in processed:
            pending = ", ".join(dependency for dependency in task.dependencies if dependency not in completed)
            print(f"[IN ATTESA] {task_id} attende il completamento di {pending}.")
