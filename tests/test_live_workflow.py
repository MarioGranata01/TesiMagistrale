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
    def test_default_reads_requirements_without_calling_the_classifier(self):
        with (
            patch("agent.task_classifier.complete_chat") as classifier,
            patch("simulator.live_workflow.complete_chat", side_effect=[reply("positiva"), reply("negativa")]),
        ):
            report = run_workflow(WORKFLOW, ENDPOINT, MODEL, NODE)

        classifier.assert_not_called()
        self.assertEqual(report["fonte_requisiti"], "json")
        self.assertEqual(report["tasks"][URGENT]["fonte_requisiti"], "json")
        self.assertEqual(report["tasks"][URGENT]["classificazione_ms"], 0)

    def test_llm_requirements_use_descriptions_and_keep_json_limits_as_reference(self):
        document = json.loads(WORKFLOW.read_text(encoding="utf-8"))
        source_tasks = document["tasks"][:2]
        inferred = [reply('{"classe": "alta_precisione"}'), reply('{"classe": "tempo_reale"}')]
        sentiments = iter([reply("positiva"), reply("negativa")])
        time_now = 0.0

        def clock():
            return time_now

        def send_sentiment(*args, **kwargs):
            nonlocal time_now
            time_now += 0.2
            return next(sentiments)

        with (
            patch("agent.task_classifier.complete_chat", side_effect=inferred) as classifier,
            patch("simulator.live_workflow.complete_chat", side_effect=send_sentiment) as sentiment,
            patch("simulator.live_workflow.perf_counter", side_effect=clock),
        ):
            report = run_workflow(WORKFLOW, ENDPOINT, MODEL, NODE, requirements_source="llm")

        classifier_calls = classifier.call_args_list
        self.assertEqual([call.args[3] for call in classifier_calls], [task["description"] for task in source_tasks])
        self.assertEqual(classifier_calls[0].args[2], classifier_calls[1].args[2])
        for call in classifier_calls:
            schema = call.kwargs["response_schema"]
            self.assertEqual(
                set(schema["properties"]["classe"]["enum"]),
                {"standard", "tempo_reale", "alta_precisione", "tempo_reale_alta_precisione"},
            )
        self.assertEqual(
            [call.args[3] for call in sentiment.call_args_list],
            [task["input"]["text"] for task in source_tasks],
        )

        self.assertEqual(report["fonte_requisiti"], "llm")
        tasks = report["tasks"]
        urgent = tasks[URGENT]
        self.assertEqual(urgent["fonte_requisiti"], "llm")
        self.assertEqual(urgent["classe"], "alta_precisione")
        self.assertEqual(urgent["deadline_ms"], 500)
        self.assertEqual(urgent["qualita_minima"], 0.88)
        self.assertEqual(urgent["deadline_riferimento_ms"], 150)
        self.assertEqual(urgent["qualita_minima_riferimento"], 0.65)
        self.assertTrue(urgent["in_tempo"])
        self.assertFalse(urgent["in_tempo_riferimento"])
        self.assertGreaterEqual(urgent["classificazione_ms"], 0)
        self.assertEqual(urgent["id_risposta_classificatore"], inferred[0].response_id)
        self.assertEqual(urgent["id_risposta"], "risposta-positiva")
        self.assertEqual(tasks[ACCURATE]["classe"], "tempo_reale")
        self.assertEqual(tasks[AGGREGATE]["risultato"], {URGENT: "positiva", ACCURATE: "negativa"})
        self.assertEqual(report["stato"], "completato")

    def test_invalid_llm_class_skips_sentiment_and_blocks_aggregation(self):
        document = json.loads(WORKFLOW.read_text(encoding="utf-8"))
        second_text = document["tasks"][1]["input"]["text"]
        inferred = [reply('{"classe": "sconosciuta"}'), reply('{"classe": "alta_precisione"}')]
        with (
            patch("agent.task_classifier.complete_chat", side_effect=inferred) as classifier,
            patch("simulator.live_workflow.complete_chat", return_value=reply("negativa")) as sentiment,
        ):
            report = run_workflow(WORKFLOW, ENDPOINT, MODEL, NODE, requirements_source="llm")

        self.assertEqual(classifier.call_count, 2)
        sentiment.assert_called_once()
        self.assertEqual(sentiment.call_args.args[3], second_text)
        self.assertEqual(report["stato"], "incompleto")
        tasks = report["tasks"]
        self.assertEqual(tasks[URGENT]["stato"], "errore")
        self.assertEqual(tasks[ACCURATE]["risultato"], "negativa")
        self.assertEqual(tasks[AGGREGATE]["stato"], "in_attesa")
        self.assertEqual(tasks[AGGREGATE]["dipendenze_mancanti"], [URGENT])
        self.assertIsNone(tasks[AGGREGATE]["risultato"])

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
