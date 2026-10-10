"""main.py가 팀 계약(integration-examples/)대로 응답하는지 확인한다.

    python -m unittest discover tests

교정 함수는 가짜로 바꿔 끼우므로 올라마 없이 돌아간다.
마지막 테스트만 실제 프로세스를 띄워 stdin/stdout 규칙을 확인한다 (교정 함수는 현재 상태 그대로).
"""
import copy
import json
import subprocess
import sys
import unittest
from pathlib import Path

import openai

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import main  # noqa: E402

EXAMPLES = ROOT.parent / "docs" / "integration" / "integration-examples"


def load(name):
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


REQUEST = load("03-c-correct-request.json")


def fixed(text):
    return lambda *_: text


def boom(*_):
    raise RuntimeError("모델 오류")


def offline(*_):
    # 생성자가 내부 HTTP 라이브러리 객체를 요구해서, 버전에 묶이지 않게 __init__ 없이 만든다
    raise openai.APIConnectionError.__new__(openai.APIConnectionError)


class OutcomeTest(unittest.TestCase):
    def assert_same_shape(self, response, example, skip=("producer",)):
        """producer(모델/프롬프트 버전)와 error.message 외에는 예시와 같아야 한다."""
        response, example = copy.deepcopy(response), copy.deepcopy(example)
        for key in skip:
            response.pop(key, None)
            example.pop(key, None)
        for outcomes in (response.get("payload", {}).get("outcomes", []), example.get("payload", {}).get("outcomes", [])):
            for o in outcomes:
                o.get("error", {}).pop("message", None)
                for c in o.get("candidates", []):
                    c.pop("model_version")
        self.assertEqual(response, example)

    def test_corrected_matches_example_04(self):
        r = main.handle(REQUEST, [], fixed("FeFET 소자의 특성을 설명합니다."))
        self.assert_same_shape(r, load("04-c-correct-response.json"))
        self.assertEqual(set(r["producer"]), {"model_version", "config_version"})

    def test_unchanged_matches_example_09(self):
        r = main.handle(REQUEST, [], fixed("패팻 소자의 특성을 설명합니다."))
        self.assert_same_shape(r, load("09-c-unchanged-response.json"))

    def test_segment_failure_matches_example_10(self):
        r = main.handle(REQUEST, [], boom)
        self.assert_same_shape(r, load("10-c-segment-failure-response.json"))

    def test_empty_output_is_failed(self):
        o = main.handle(REQUEST, [], fixed("  "))["payload"]["outcomes"][0]
        self.assertEqual((o["status"], o["candidates"]), ("failed", []))

    def test_ollama_down_is_operation_error(self):
        r = main.handle(REQUEST, [], offline)
        self.assertEqual(r["status"], "error")
        self.assertEqual(r["error"]["code"], "MODEL_UNAVAILABLE")
        self.assertEqual(r["operation"], "correct")
        self.assertNotIn("payload", r)

    def test_partial_failure_keeps_other_outcomes(self):
        req = copy.deepcopy(REQUEST)
        second = copy.deepcopy(req["payload"]["targets"][0])
        second["segment"]["segment_id"] = "s-3"
        req["payload"]["targets"].append(second)

        def fn(text, *_):
            fn.calls += 1
            if fn.calls == 1:
                raise RuntimeError("첫 구간만 실패")
            return "FeFET 소자의 특성을 설명합니다."
        fn.calls = 0

        r = main.handle(req, [], fn)
        self.assertEqual(r["status"], "success")
        self.assertEqual([(o["segment_id"], o["status"]) for o in r["payload"]["outcomes"]],
                         [("s-2", "failed"), ("s-3", "corrected")])
        self.assertEqual(r["payload"]["outcomes"][0]["error"]["retryable"], True)
        self.assertEqual(r["payload"]["outcomes"][1]["candidates"][0]["candidate_id"], "tr-001/s-3/c-1")

    def test_context_and_terms_are_passed(self):
        """문맥 배열은 이어붙인 문자열로, 요청 terms는 --glossary 용어 뒤에 중복 없이 붙는다."""
        req = copy.deepcopy(REQUEST)
        target = req["payload"]["targets"][0]
        target["context_before"].append({"segment_id": "s-0", "text": "둘째 문맥"})
        target["context_after"] = []
        seen = []
        main.handle(req, ["RAG", "FeFET"], lambda *args: seen.append(args) or args[0])
        self.assertEqual(seen, [("패팻 소자의 특성을 설명합니다.", "오늘은 차세대 메모리 소자에 대해 알아보겠습니다. 둘째 문맥",
                                 None, ["RAG", "FeFET", "RRAM", "FinFET"])])

    def test_previous_segments_format_still_accepted(self):
        req = copy.deepcopy(REQUEST)
        seg = req["payload"].pop("targets")[0]["segment"]
        req["payload"] = {"segments": [{**seg, "context_before": "앞 문장", "context_after": None}]}
        seen = []
        r = main.handle(req, [], lambda *args: seen.append(args) or "FeFET 소자의 특성을 설명합니다.")
        self.assertEqual(r["status"], "success")
        self.assertEqual(seen[0][1:3], ("앞 문장", None))

    def test_operation_errors_have_boolean_retryable(self):
        self.assertIs(main.handle(REQUEST, [], offline)["error"]["retryable"], True)
        bad = copy.deepcopy(REQUEST)
        bad["operation"] = "merge"
        self.assertIs(main.handle(bad, [], fixed("x"))["error"]["retryable"], False)

    def test_invalid_requests(self):
        cases = {
            "operation": lambda r: r.update(operation="merge"),
            "schema": lambda r: r.update(schema_version="2.0"),
            "targets": lambda r: r["payload"].update(targets=None),
            "no_segment": lambda r: r["payload"]["targets"][0].pop("segment"),
            "terms": lambda r: r["payload"].update(terms="FeFET"),
            "duplicate": lambda r: r["payload"]["targets"].append(copy.deepcopy(r["payload"]["targets"][0])),
        }
        for name, mutate in cases.items():
            with self.subTest(name):
                req = copy.deepcopy(REQUEST)
                mutate(req)
                r = main.handle(req, [], fixed("x"))
                self.assertEqual((r["status"], r["error"]["code"]), ("error", "INVALID_REQUEST"))
                self.assertEqual(r["request_id"], REQUEST["request_id"])


class PromptFileTest(unittest.TestCase):
    """지시문은 prompts/default.txt, 앱이 편집한 사본은 --prompt-file."""

    def test_default_prompt_comes_from_file(self):
        import correction
        self.assertTrue(correction.default_prompt().startswith("너는 음성 인식(STT) 결과의 오류를 고치는 교정기다."))
        self.assertEqual(main.prompt_version(None), correction.PROMPT_VERSION)
        self.assertEqual(main.prompt_version(correction.default_prompt() + "\n"), correction.PROMPT_VERSION)

    def test_edited_prompt_is_used_and_versioned_by_content(self):
        import correction
        seen = []
        original = correction.call_llm
        correction.call_llm = lambda messages: seen.append(messages) or "FeFET 소자의 특성을 설명합니다."
        try:
            r = main.handle(REQUEST, ["FeFET"], system_prompt="고유명사만 고친다.")
        finally:
            correction.call_llm = original
        self.assertTrue(seen[0][0]["content"].startswith("고유명사만 고친다.\n\n[용어 목록]\nFeFET"))
        self.assertRegex(r["producer"]["config_version"], r"^prompt-custom-[0-9a-f]{8}$")

    def test_load_prompt_missing_or_blank_means_default(self):
        import tempfile
        self.assertIsNone(main.load_prompt(None))
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(main.load_prompt(str(Path(d) / "없음.txt")))
            blank = Path(d) / "blank.txt"
            blank.write_text("  \n", encoding="utf-8")
            self.assertIsNone(main.load_prompt(str(blank)))
            edited = Path(d) / "edited.txt"
            edited.write_bytes("﻿새 지시문\n".encode("utf-8"))
            self.assertEqual(main.load_prompt(str(edited)), "새 지시문")


class ProcessTest(unittest.TestCase):
    def test_stdin_stdout_contract(self):
        """stdout에는 JSON 하나만, 한글 경로/문장도 UTF-8로, 종료 코드 0."""
        p = subprocess.run([sys.executable, str(ROOT / "main.py")], cwd=ROOT,
                           input=json.dumps(REQUEST, ensure_ascii=False).encode("utf-8"),
                           capture_output=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stderr.decode("utf-8", "replace"))
        r = json.loads(p.stdout.decode("utf-8"))
        self.assertEqual(r["request_id"], REQUEST["request_id"])
        self.assertIn(r["status"], ("success", "error"))

    def test_utf8_bom_input(self):
        """앞에 UTF-8 BOM이 붙은 요청도 읽는다."""
        p = subprocess.run([sys.executable, str(ROOT / "main.py")], cwd=ROOT,
                           input=b"\xef\xbb\xbf" + (EXAMPLES / "03-c-correct-request.json").read_bytes(),
                           capture_output=True, timeout=120)
        r = json.loads(p.stdout.decode("utf-8"))
        self.assertEqual(r["request_id"], REQUEST["request_id"])
        self.assertNotEqual(r.get("error", {}).get("code"), "INVALID_REQUEST")

    def test_broken_json_still_returns_error_envelope(self):
        p = subprocess.run([sys.executable, str(ROOT / "main.py")], cwd=ROOT,
                           input=b"{not json", capture_output=True, timeout=30)
        self.assertEqual(p.returncode, 0)
        self.assertEqual(json.loads(p.stdout.decode("utf-8"))["error"]["code"], "INVALID_REQUEST")


if __name__ == "__main__":
    unittest.main()
