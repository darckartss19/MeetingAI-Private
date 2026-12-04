import unittest
from unittest.mock import patch

from app.backend.minutes import ITEMS, MinuteError, batches, draft, valid_entries


def response():
    return {"resumen": "Una reunión sintética", **{key: [] for key in ITEMS}}


class MinuteTests(unittest.TestCase):
    def test_rejects_fabricated_reference_and_unsupported_fields(self):
        payload = response()
        payload["tareas"] = [
            {"texto": "Enviar informe", "responsable": "Alba", "fecha": "martes",
             "evidencia": [{"segmento": 1, "cita": "Alba enviará el informe"}]},
            {"texto": "Actualizar menú", "responsable": "Bruno", "fecha": "lunes",
             "evidencia": [{"segmento": 1, "cita": "Bruno actualizará el menú"}]},
        ]
        checked, rejected = valid_entries(payload, [{"segmento": 1, "texto": "Alba enviará el informe."}])
        self.assertEqual(rejected, 1)
        self.assertEqual(checked["tareas"][0]["responsable"], "Alba")
        self.assertIsNone(checked["tareas"][0]["fecha"])

    def test_model_draft_demotes_proposed_action_to_review(self):
        payload = response()
        payload["tareas"] = [
            {"texto": "Enviar el informe", "responsable": "Alba", "fecha": "viernes",
             "evidencia": [{"segmento": 1, "cita": "Alba enviará el informe el viernes"}]},
            {"texto": "Actualizar el menú", "responsable": None, "fecha": None,
             "evidencia": [{"segmento": 1, "cita": "actualizar el menú"}]},
        ]
        batch = [{"segmento": 1, "texto": "Alba enviará el informe el viernes. Bruno propuso actualizar el menú."}]
        checked, rejected = valid_entries(payload, batch, model_draft=True)
        self.assertEqual(rejected, 0)
        self.assertEqual([entry["responsable"] for entry in checked["tareas"]], ["Alba"])
        self.assertEqual([entry["texto"] for entry in checked["propuestas"]], ["Actualizar el menú"])

    def test_long_segment_keeps_all_words_and_reference(self):
        tail = "última marca"
        transcript = [{"id": 27, "text": "áudio " * 2000 + tail}]
        expected = transcript[0]["text"].split()
        split = [piece for batch in batches(transcript) for piece in batch]
        self.assertGreater(len(split), 1)
        self.assertTrue(all(piece["segmento"] == 27 for piece in split))
        self.assertEqual([word for piece in split for word in piece["texto"].split()], expected)

    def test_incomplete_model_output_fails(self):
        with patch("app.backend.minutes.ask_ollama", return_value={"resumen": "Sin esquema"}):
            with self.assertRaises(MinuteError):
                draft([{"id": 1, "text": "Datos de prueba"}])
