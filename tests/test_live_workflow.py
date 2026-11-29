import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from agent.chat_endpoint import ChatReply
from simulator.live_workflow import run_workflow


WORKFLOW = Path(__file__).resolve().parents[1] / "workflows" / "text-classification.json"
ENDPOINT = "http://127.0.0.1:8080/v1/chat/completions"
MODEL = "qwen2.5-local"
NODE = "MSI"
URGENT = "classifica-urgente"
ACCURATE = "classifica-accurato"
AGGREGATE = "aggrega-risultati"


def reply(label: str) -> ChatReply:
    return ChatReply(label, 10.0, ENDPOINT, MODEL, f"risposta-{label}")


class LiveWorkflowTests(unittest.TestCase):
    def test_aggregation_collects_results_by_dependency_id(self):
        with patch("simulator.live_workflow.complete_chat", side_effect=[reply("positiva"), reply("negativa")]) as chat:
            report = run_workflow(WORKFLOW, ENDPOINT, MODEL, NODE)

        self.assertEqual(chat.call_count, 2)
        self.assertEqual(report["stato"], "completato")
        tasks = report["tasks"]
        self.assertEqual(tasks[URGENT]["nodo_usato"], NODE)
        self.assertEqual(tasks[ACCURATE]["nodo_usato"], NODE)
        self.assertEqual(tasks[AGGREGATE]["stato"], "completato")
        self.assertEqual(tasks[AGGREGATE]["risultato"], {URGENT: "positiva", ACCURATE: "negativa"})

    def test_http_error_blocks_aggregation_but_independent_task_runs(self):
        error = HTTPError(ENDPOINT, 503, "Service unavailable", hdrs=None, fp=None)
        with patch("simulator.live_workflow.complete_chat", side_effect=[error, reply("negativa")]) as chat:
            report = run_workflow(WORKFLOW, ENDPOINT, MODEL, NODE)

        self.assertEqual(chat.call_count, 2)
        self.assertEqual(report["stato"], "incompleto")
        tasks = report["tasks"]
        self.assertEqual(tasks[URGENT]["stato"], "errore")
        self.assertIsNone(tasks[URGENT].get("nodo_usato"))
        self.assertEqual(tasks[ACCURATE]["stato"], "completato")
        self.assertEqual(tasks[ACCURATE]["risultato"], "negativa")
        self.assertEqual(tasks[AGGREGATE]["stato"], "in_attesa")
        self.assertEqual(tasks[AGGREGATE]["dipendenze_mancanti"], [URGENT])
        self.assertIsNone(tasks[AGGREGATE].get("risultato"))

    def test_invalid_sentiment_blocks_aggregation(self):
        with patch("simulator.live_workflow.complete_chat", side_effect=[reply("forse"), reply("negativa")]):
            report = run_workflow(WORKFLOW, ENDPOINT, MODEL, NODE)

        self.assertEqual(report["stato"], "incompleto")
        tasks = report["tasks"]
        self.assertEqual(tasks[URGENT]["stato"], "errore")
        self.assertEqual(tasks[AGGREGATE]["stato"], "in_attesa")
        self.assertEqual(tasks[AGGREGATE]["dipendenze_mancanti"], [URGENT])
        self.assertIsNone(tasks[AGGREGATE].get("risultato"))

    def test_cycle_is_rejected_before_any_inference(self):
        document = json.loads(WORKFLOW.read_text(encoding="utf-8"))
        urgent_task = next(task for task in document["tasks"] if task["id"] == URGENT)
        urgent_task["depends_on"] = [AGGREGATE]

        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "cyclic-workflow.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            with patch("simulator.live_workflow.complete_chat") as chat:
                with self.assertRaisesRegex(ValueError, "ciclo"):
                    run_workflow(path, ENDPOINT, MODEL, NODE)
                chat.assert_not_called()


if __name__ == "__main__":
    unittest.main()
