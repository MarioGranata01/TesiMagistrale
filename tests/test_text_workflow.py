import json
import unittest
from dataclasses import replace
from graphlib import TopologicalSorter
from pathlib import Path

from agent.adage_engine import Requirements, Task, choose_placement
from simulator.demo import NODES, PROFILES


WORKFLOW_PATH = Path(__file__).resolve().parents[1] / "workflows" / "text-classification.json"


class TextWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))
        cls.tasks = {task["id"]: task for task in cls.workflow["tasks"]}

    def test_aggregation_waits_for_both_classifications(self):
        """L'aggregazione si sblocca dopo entrambe le classificazioni."""
        self.assertEqual(self.workflow["schema_version"], 1)
        self.assertEqual(len(self.tasks), len(self.workflow["tasks"]))
        self.assertEqual(len(self.tasks), 3)

        dependencies = {name: task["depends_on"] for name, task in self.tasks.items()}
        for name, parents in dependencies.items():
            self.assertLessEqual(set(parents), self.tasks.keys(), f"Dipendenza sconosciuta per {name}")

        graph = TopologicalSorter(dependencies)
        graph.prepare()
        self.assertCountEqual(graph.get_ready(), ("classifica-urgente", "classifica-accurato"))
        graph.done("classifica-urgente")
        self.assertEqual(graph.get_ready(), ())
        graph.done("classifica-accurato")
        self.assertEqual(graph.get_ready(), ("aggrega-risultati",))
        graph.done("aggrega-risultati")
        self.assertFalse(graph.is_active())

    def text_task(self, task_id):
        record = self.tasks[task_id]
        self.assertEqual(record["operation"], "text_classification")
        return Task(
            name=record["id"],
            description=record["description"],
            input_mb=len(record["input"]["text"].encode("utf-8")) / 1_000_000,
            source_node=record["input"]["source_node"],
            limits=Requirements(**record["limits"]),
        )

    def test_urgent_task_uses_light_model_on_cloud(self):
        """La richiesta urgente va al modello leggero sul cloud."""
        task = self.text_task("classifica-urgente")
        placement = choose_placement(task, Requirements(), PROFILES, NODES)
        self.assertIsNotNone(placement)
        self.assertEqual((placement.profile.model, placement.profile.node), ("leggero", "cloud"))

    def test_high_quality_task_uses_accurate_model_on_cloud(self):
        """La richiesta ad alta precisione va al modello accurato sul cloud."""
        task = self.text_task("classifica-accurato")
        placement = choose_placement(task, Requirements(), PROFILES, NODES)
        self.assertIsNotNone(placement)
        self.assertEqual((placement.profile.model, placement.profile.node), ("accurato", "cloud"))

    def test_incompatible_deadline_and_quality_leave_task_unassigned(self):
        """Con 100 ms e qualità minima 0,90 il task resta senza assegnazione."""
        task = self.text_task("classifica-accurato")
        strict_task = replace(task, limits=Requirements(deadline_ms=100, minimum_quality=0.90))
        self.assertIsNone(choose_placement(strict_task, Requirements(), PROFILES, NODES))


class ReadableWorkflowResult(unittest.TestResult):
    def addSuccess(self, test):
        super().addSuccess(test)
        print(f"[OK] {test.shortDescription() or str(test)}")


def main():
    print(f"Verifica di {WORKFLOW_PATH.name} con profili simulati\n")
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TextWorkflowTests)
    result = suite.run(ReadableWorkflowResult())
    for test, details in result.failures + result.errors:
        print(f"\n[ERRORE] {test.shortDescription() or str(test)}")
        print(details.rstrip())
    if not result.wasSuccessful():
        print("\nEsito della verifica: almeno un controllo è fallito.")
        return 1
    print(f"\nVerifica completata. Tutti i {result.testsRun} controlli sono passati.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
