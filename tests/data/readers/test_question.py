import unittest
from data.readers.question import Question


class TestQuestion(unittest.TestCase):
    def test_question_creation_valid(self):
        """Tests successful creation of a Question object with valid inputs."""
        q = Question(
            question="This is a question.",
            answer="This is an answer.",
            category="TESTING",
            clue_value=100,
            hint="This is a hint.",
            data_source="test_suite",
            metadata={"key": "value"},
        )
        self.assertEqual(q.question, "This is a question.")
        self.assertEqual(q.answer, "This is an answer.")
        self.assertEqual(q.category, "TESTING")
        self.assertEqual(q.clue_value, 100)
        self.assertEqual(q.hint, "This is a hint.")
        self.assertEqual(q.data_source, "test_suite")
        self.assertEqual(q.metadata, {"key": "value"})
        self.assertIsNotNone(q.id)

    def test_question_creation_defaults(self):
        """Tests that default values are used when optional arguments are not provided."""
        q = Question(
            question="Another question.",
            answer="Another answer.",
            category="DEFAULTS",
            clue_value=200,
        )
        self.assertIsNone(q.hint)
        self.assertEqual(q.data_source, "unknown")
        self.assertEqual(q.metadata, {})

    def test_question_creation_invalid_input(self):
        """Tests that Question creation raises ValueError for invalid inputs."""
        with self.assertRaises(ValueError):
            Question(question="", answer="A", category="B", clue_value=100)
        with self.assertRaises(ValueError):
            Question(question="A", answer="", category="B", clue_value=100)
        with self.assertRaises(ValueError):
            Question(question="A", answer="B", category="", clue_value=100)
        with self.assertRaises(ValueError):
            Question(question="A", answer="B", category="C", clue_value=-100)

    def test_str_representation(self):
        """Tests the string representation of the Question object."""
        q = Question(question="Q", answer="A", category="C", clue_value=100)
        # We don't test the ID as it's a hash, but we check that it's in the string
        self.assertIn(f"ID: {q.id}", str(q))
        self.assertIn("Category: C", str(q))
        self.assertIn("Value: $100", str(q))
        self.assertIn("Question: Q", str(q))
        self.assertIn("Answer: A", str(q))
        self.assertIn("Source: unknown", str(q))
        self.assertNotIn("Hint:", str(q))

        q_with_hint = Question(
            question="Q", answer="A", category="C", clue_value=100, hint="H"
        )
        self.assertIn("Hint: H", str(q_with_hint))

    def test_question_alternative_answers_and_external_id(self):
        q = Question(
            question="Q",
            answer="A",
            category="C",
            clue_value=100,
            alternative_answers=[" Alt 1 ", "", "   ", "Alt 2"],
            external_id="  uuid-123  ",
        )
        self.assertEqual(q.alternative_answers, ["Alt 1", "Alt 2"])
        self.assertEqual(q.external_id, "uuid-123")

        q_blank = Question(question="Q", answer="A", category="C", external_id="   ")
        self.assertEqual(q_blank.alternative_answers, [])
        self.assertIsNone(q_blank.external_id)


if __name__ == "__main__":
    unittest.main()
