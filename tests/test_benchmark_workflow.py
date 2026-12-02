import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from simulator.benchmark_workflow import run_benchmark


WORKFLOW = Path(__file__).resolve().parents[1] / "workflows" / "text-classification.json"
ENDPOINT = "http://127.0.0.1:8081/v1/chat/completions"
MODEL = "qwen2.5-local"
NODE = "MSI"
URGENT = "classifica-urgente"
ACCURATE = "classifica-accurato"
AGGREGATE = "aggrega-risultati"


def workflow_trace(source, total_ms, deduction_ms=0, *, incomplete=False):
    urgent = {
        "stato": "completato",
        "risultato": "positiva",
        "classificazione_ms": deduction_ms / 2,
        "deadline_ms": 150,
        "deadline_riferimento_ms": 150,
        "qualita_minima": 0.65,
        "qualita_minima_riferimento": 0.65,
        "in_tempo": True,
        "in_tempo_riferimento": True,
    }
    accurate = {
        "stato": "completato",
        "risultato": "negativa",
        "classificazione_ms": deduction_ms / 2,
        "deadline_ms": 500,
        "deadline_riferimento_ms": 500,
        "qualita_minima": 0.88,
        "qualita_minima_riferimento": 0.88,
        "in_tempo": False,
        "in_tempo_riferimento": False,
    }
    aggregate = {
        "stato": "completato",
        "risultato": {URGENT: "positiva", ACCURATE: "negativa"},
        "in_tempo": True,
    }
    if source == "llm":
        urgent["classe"] = "tempo_reale"
        accurate["classe"] = "alta_precisione"
    if incomplete:
        urgent = {"stato": "errore", "risultato": None, "motivo": "Timeout di prova"}
        aggregate = {
            "stato": "in_attesa",
            "risultato": None,
            "dipendenze_mancanti": [URGENT],
        }
    return {
        "workflow": "sentiment-testuale",
        "stato": "incompleto" if incomplete else "completato",
        "fonte_requisiti": source,
        "nodo_configurato": NODE,
        "endpoint_configurato": ENDPOINT,
        "totale_ms": total_ms,
        "tasks": {URGENT: urgent, ACCURATE: accurate, AGGREGATE: aggregate},
    }


class WorkflowBenchmarkTests(unittest.TestCase):
    def setUp(self):
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.output = Path(temporary_directory.name) / "benchmark"

    def test_orders_pairs_and_excludes_warmup_from_timings(self):
        traces = [
            workflow_trace("json", 9000),
            workflow_trace("llm", 9500, 4000),
            workflow_trace("json", 100),
            workflow_trace("llm", 180, 40),
            workflow_trace("llm", 195, 60),
            workflow_trace("json", 120),
            workflow_trace("json", 110),
            workflow_trace("llm", 165, 35),
            workflow_trace("llm", 210, 50),
            workflow_trace("json", 130),
        ]
        expected_order = [["json", "llm"], ["llm", "json"], ["json", "llm"], ["llm", "json"]]
        with patch("simulator.benchmark_workflow.run_workflow", side_effect=traces) as workflow:
            summary = run_benchmark(WORKFLOW, ENDPOINT, MODEL, NODE, self.output)

        self.assertEqual(
            [call.kwargs["requirements_source"] for call in workflow.call_args_list],
            ["json", "llm"] + [source for pair in expected_order for source in pair],
        )
        self.assertEqual([list(pair) for pair in summary["ordine_coppie"]], expected_order)
        snapshot = self.output / "workflow.json"
        self.assertEqual(snapshot.read_bytes(), WORKFLOW.read_bytes())
        self.assertTrue(all(call.args[0] == snapshot for call in workflow.call_args_list))
        self.assertEqual(len(list(self.output.glob("riscaldamento-*.json"))), 2)
        self.assertEqual(len(list(self.output.glob("coppia-*.json"))), 8)
        self.assertEqual(
            json.loads((self.output / "riepilogo.json").read_text(encoding="utf-8")),
            json.loads(json.dumps(summary)),
        )

        self.assertEqual(summary["modalita"]["json"]["totale_ms_mediana"], 115)
        self.assertEqual(summary["modalita"]["llm"]["totale_ms_mediana"], 187.5)
        self.assertEqual(summary["modalita"]["llm"]["deduzione_ms_mediana"], 45)
        for source in ("json", "llm"):
            metrics = summary["modalita"][source]
            self.assertEqual(metrics["lanci"], 4)
            self.assertEqual(metrics["completati"], 4)
            self.assertEqual(metrics["sentiment_in_tempo"], 4)
            self.assertEqual(metrics["sentiment_previsti"], 8)
            self.assertEqual(metrics["aggregazioni_completate"], 4)
        self.assertEqual(summary["coppie_comparabili"], 4)
        self.assertEqual(summary["coppie_aggregati_coincidenti"], 4)
        self.assertEqual(summary["classi_coincidenti"], 8)
        self.assertEqual(summary["classi_attese_totali"], 8)
        self.assertEqual(summary["delta_totale_ms_mediana"], 77.5)

    def test_preserves_incomplete_measurement_without_using_its_timing(self):
        traces = [
            workflow_trace("json", 9000),
            workflow_trace("llm", 9500, 4000),
            workflow_trace("json", 100),
            workflow_trace("llm", 180, 40),
            workflow_trace("llm", 50_000, 20_000, incomplete=True),
            workflow_trace("json", 120),
        ]
        with patch("simulator.benchmark_workflow.run_workflow", side_effect=traces):
            summary = run_benchmark(WORKFLOW, ENDPOINT, MODEL, NODE, self.output, pairs=2)

        logs = list(self.output.glob("coppia-*.json"))
        self.assertEqual(len(logs), 4)
        incomplete_logs = [path for path in logs if '"incompleto"' in path.read_text(encoding="utf-8")]
        self.assertEqual(len(incomplete_logs), 1)
        self.assertIn("Timeout di prova", incomplete_logs[0].read_text(encoding="utf-8"))
        self.assertEqual(summary["modalita"]["llm"]["lanci"], 2)
        self.assertEqual(summary["modalita"]["llm"]["completati"], 1)
        self.assertEqual(summary["modalita"]["llm"]["totale_ms_mediana"], 180)
        self.assertEqual(summary["modalita"]["llm"]["deduzione_ms_mediana"], 40)
        self.assertEqual(summary["coppie_comparabili"], 1)
        self.assertEqual(summary["coppie_aggregati_coincidenti"], 1)
        self.assertEqual(summary["delta_totale_ms_mediana"], 80)

    def test_warmup_failure_archives_both_traces_before_stopping(self):
        traces = [
            workflow_trace("json", 25_000, incomplete=True),
            workflow_trace("llm", 180, 40),
        ]
        with patch("simulator.benchmark_workflow.run_workflow", side_effect=traces) as workflow:
            with self.assertRaisesRegex(ValueError, "Riscaldamento incompleto"):
                run_benchmark(WORKFLOW, ENDPOINT, MODEL, NODE, self.output)

        self.assertEqual(workflow.call_count, 2)
        warmup_files = sorted(self.output.glob("riscaldamento-*.json"))
        self.assertEqual(len(warmup_files), 2)
        self.assertEqual(
            [json.loads(path.read_text(encoding="utf-8"))["stato"] for path in warmup_files],
            ["incompleto", "completato"],
        )
        self.assertEqual(list(self.output.glob("coppia-*.json")), [])
        self.assertFalse((self.output / "riepilogo.json").exists())

    def test_existing_output_directory_preserves_previous_trace(self):
        self.output.mkdir()
        existing_trace = self.output / "riepilogo.json"
        existing_trace.write_text("existing", encoding="utf-8")

        with patch("simulator.benchmark_workflow.run_workflow") as workflow:
            with self.assertRaises((FileExistsError, ValueError)):
                run_benchmark(WORKFLOW, ENDPOINT, MODEL, NODE, self.output)

        workflow.assert_not_called()
        self.assertEqual(existing_trace.read_text(encoding="utf-8"), "existing")


if __name__ == "__main__":
    unittest.main()
