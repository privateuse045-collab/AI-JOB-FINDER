import os
import sys
import unittest
from unittest.mock import MagicMock, patch

# Ensure backend root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.ai_provider_manager import ask_ai, is_transient_error, _is_permanent_error
from app.main import generate_training, TrainingRequest


class MockGenAIResponse:
    def __init__(self, text):
        self.text = text


class TestTrainingAndProviderManager(unittest.TestCase):

    def setUp(self):
        # Ensure OPENAI_API_KEY is not set by default during testing unless specifically tested
        self.original_openai_key = os.environ.get("OPENAI_API_KEY")
        if "OPENAI_API_KEY" in os.environ:
            del os.environ["OPENAI_API_KEY"]

    def tearDown(self):
        if self.original_openai_key is not None:
            os.environ["OPENAI_API_KEY"] = self.original_openai_key
        elif "OPENAI_API_KEY" in os.environ:
            del os.environ["OPENAI_API_KEY"]

    # -------------------------------------------------------------
    # 1. Gemini succeeds on the first attempt
    # -------------------------------------------------------------
    @patch("time.sleep", return_value=None)
    @patch("app.ai_provider_manager.os.getenv")
    def test_gemini_succeeds_first_attempt(self, mock_getenv, mock_sleep):
        mock_getenv.side_effect = lambda k, default=None: "dummy-gemini-key" if k == "GEMINI_API_KEY" else default

        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = MockGenAIResponse("Success from Gemini")

        with patch("google.genai.Client", return_value=mock_client):
            response = ask_ai("test prompt")
            self.assertEqual(response, "Success from Gemini")
            self.assertEqual(mock_client.models.generate_content.call_count, 1)
            mock_sleep.assert_not_called()

    # -------------------------------------------------------------
    # 2. Transient failure followed by success
    # -------------------------------------------------------------
    @patch("time.sleep", return_value=None)
    @patch("app.ai_provider_manager.os.getenv")
    def test_gemini_transient_failure_then_success(self, mock_getenv, mock_sleep):
        mock_getenv.side_effect = lambda k, default=None: "dummy-gemini-key" if k == "GEMINI_API_KEY" else default

        mock_client = MagicMock()
        transient_503 = Exception("503 Service Unavailable: server overloaded")
        mock_client.models.generate_content.side_effect = [
            transient_503,
            MockGenAIResponse("Recovered after retry")
        ]

        with patch("google.genai.Client", return_value=mock_client):
            response = ask_ai("test prompt")
            self.assertEqual(response, "Recovered after retry")
            self.assertEqual(mock_client.models.generate_content.call_count, 2)
            self.assertEqual(mock_sleep.call_count, 1)

    # -------------------------------------------------------------
    # 3. Repeated transient failures stop after configured limit (3 attempts: initial + 2 retries)
    # -------------------------------------------------------------
    @patch("time.sleep", return_value=None)
    @patch("app.ai_provider_manager.os.getenv")
    def test_gemini_repeated_transient_failures_stop_after_limit(self, mock_getenv, mock_sleep):
        mock_getenv.side_effect = lambda k, default=None: "dummy-gemini-key" if k == "GEMINI_API_KEY" else default

        mock_client = MagicMock()
        transient_503 = Exception("503 Service Unavailable")
        mock_client.models.generate_content.side_effect = transient_503

        with patch("google.genai.Client", return_value=mock_client):
            with self.assertRaises(Exception) as context:
                ask_ai("test prompt")

            self.assertIn("503 Service Unavailable", str(context.exception))
            # 1 initial attempt + 2 retries = 3 calls total
            self.assertEqual(mock_client.models.generate_content.call_count, 3)
            self.assertEqual(mock_sleep.call_count, 2)

    # -------------------------------------------------------------
    # 4. Permanent errors do NOT retry
    # -------------------------------------------------------------
    @patch("time.sleep", return_value=None)
    @patch("app.ai_provider_manager.os.getenv")
    def test_gemini_permanent_error_no_retry(self, mock_getenv, mock_sleep):
        mock_getenv.side_effect = lambda k, default=None: "dummy-gemini-key" if k == "GEMINI_API_KEY" else default

        mock_client = MagicMock()
        perm_err = Exception("API key not valid. Please pass a valid API key. (401)")
        mock_client.models.generate_content.side_effect = perm_err

        with patch("google.genai.Client", return_value=mock_client):
            with self.assertRaises(Exception):
                ask_ai("test prompt")

            self.assertEqual(mock_client.models.generate_content.call_count, 1)
            mock_sleep.assert_not_called()

    # -------------------------------------------------------------
    # 5. OpenAI fallback is NOT called when OPENAI_API_KEY is absent
    # -------------------------------------------------------------
    @patch("time.sleep", return_value=None)
    @patch("app.ai_provider_manager._call_openai")
    @patch("app.ai_provider_manager.os.getenv")
    def test_openai_fallback_not_called_when_key_absent(self, mock_getenv, mock_call_openai, mock_sleep):
        mock_getenv.side_effect = lambda k, default=None: "dummy-gemini-key" if k == "GEMINI_API_KEY" else default

        mock_client = MagicMock()
        mock_client.models.generate_content.side_effect = Exception("503 Service Unavailable")

        with patch("google.genai.Client", return_value=mock_client):
            with self.assertRaises(Exception):
                ask_ai("test prompt")

            mock_call_openai.assert_not_called()

    # -------------------------------------------------------------
    # 6. Training endpoint: Valid JSON structure
    # -------------------------------------------------------------
    @patch("app.main.ask_gemini")
    def test_training_endpoint_valid_json(self, mock_ask_gemini):
        mock_ask_gemini.return_value = """```json
        {
            "topic": "Python Async Basics",
            "what_you_will_learn": ["Event loop", "async/await"],
            "concept_explanation": "Async allows concurrent execution.",
            "why_important": "Crucial for high performance APIs.",
            "practical_example": "Fetching multiple URLs concurrently.",
            "code_example": "async def main(): pass",
            "practice_task": "Write an async function.",
            "interview_questions": ["What is asyncio?"],
            "next_step": "Learn about Tasks."
        }
        ```"""

        req = TrainingRequest(skill="Python Async", level="Beginner")
        res = generate_training(req)

        self.assertTrue(res["success"])
        self.assertEqual(res["skill"], "Python Async")
        self.assertEqual(res["training"]["topic"], "Python Async Basics")
        self.assertIn("what_you_will_learn", res["training"])

    # -------------------------------------------------------------
    # 7. Training endpoint: Malformed / Invalid JSON handling
    # -------------------------------------------------------------
    @patch("app.main.ask_gemini")
    def test_training_endpoint_malformed_json_handled_safely(self, mock_ask_gemini):
        # AI returns broken text / non-JSON
        mock_ask_gemini.return_value = "Sorry, I cannot generate this lesson right now."

        req = TrainingRequest(skill="Python", level="Beginner")
        res = generate_training(req)

        self.assertFalse(res["success"])
        self.assertEqual(res["message"], "Unable to generate training lesson.")
        self.assertIn("temporarily unavailable", res["error"])
        # Ensure sensitive exception details are not exposed
        self.assertNotIn("Traceback", res["error"])

    # -------------------------------------------------------------
    # 8. Training endpoint: JSON missing required fields handled safely
    # -------------------------------------------------------------
    @patch("app.main.ask_gemini")
    def test_training_endpoint_missing_fields_handled_safely(self, mock_ask_gemini):
        # Incomplete JSON schema
        mock_ask_gemini.return_value = '{"topic": "Python"}'

        req = TrainingRequest(skill="Python", level="Beginner")
        res = generate_training(req)

        self.assertFalse(res["success"])
        self.assertEqual(res["message"], "Unable to generate training lesson.")
        self.assertIn("temporarily unavailable", res["error"])

    # -------------------------------------------------------------
    # 9. Training endpoint: AI provider exception (e.g. 503) returns clean sanitized response
    # -------------------------------------------------------------
    @patch("app.main.ask_gemini")
    def test_training_endpoint_ai_exception_handled_safely(self, mock_ask_gemini):
        mock_ask_gemini.side_effect = Exception("503 Service Unavailable: backend overloaded")

        req = TrainingRequest(skill="FastAPI", level="Beginner")
        res = generate_training(req)

        self.assertFalse(res["success"])
        self.assertEqual(res["message"], "Unable to generate training lesson.")
        self.assertEqual(res["error"], "The AI service is temporarily unavailable or returned an invalid lesson format. Please try again.")


if __name__ == "__main__":
    unittest.main()