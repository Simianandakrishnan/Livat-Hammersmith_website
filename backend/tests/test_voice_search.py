"""Tests for multilingual / natural-language voice search (voice_lexicon.py + voice_nlu.js)."""
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import voice_lexicon as vl  # noqa: E402

EXTRACT_CASES = {
    # natural English requests
    "where can i buy coffee": "coffee",
    "Where can I bye coffee?": "coffee",
    "where can i find shoe": "shoe",
    "Where can I find shoe shop": "shoe",
    "I'm hungry": "food restaurant",
    "is there a place to eat pizza": "pizza",
    "do you sell H and M clothes": "h&m clothes",
    "take me to IKEA restaurant": "ikea restaurant",
    "where is the nearest pharmacy": "pharmacy",
    "show me shoe shops near me please": "shoe",
    "any good place to eat burgers around here": "burgers",
    "coffee and shoes": "coffee shoes",
    "where can i find a toilet": "toilet",
    "new balance": "new balance",
    "by ikea": "ikea",
    # other languages / scripts
    "காபி எங்கே கிடைக்கும்": "coffee",
    "जूते कहाँ मिलेंगे": "shoes",
    "dónde puedo comprar zapatos": "shoes",
    "wo kann ich kaffee kaufen": "coffee",
    "kahan milega coffee": "coffee",
    "أين أجد مطعم": "food restaurant",
    "どこでコーヒーが買えますか": "coffee",
    "我想买咖啡": "coffee",
    "கோஸ்டா": "costa",
    "ಕಾಫಿ ಎಲ್ಲಿ ಸಿಗುತ್ತದೆ": "coffee",
    "ನನಗೆ ಶೂ ಬೇಕು": "shoes",
    "ಔಷಧಿ ಅಂಗಡಿ ಎಲ್ಲಿದೆ": "pharmacy",
    "elli coffee sigutte": "coffee",
    "ಕಾಸ್ಟಾ": "costa",
    "ஜேடி ஸ்போர்ட்ஸ் எங்கே": "jd sports",
}

DETECT_CASES = {
    "காபி எங்கே கிடைக்கும்": "ta-IN",
    "जूते कहाँ मिलेंगे": "hi-IN",
    "أين أجد مطعم": "ar-SA",
    "我想买咖啡": "zh-CN",
    "dónde puedo comprar zapatos": "es-ES",
    "wo kann ich kaffee kaufen": "de-DE",
    "where can i buy coffee": "en-GB",
    "ಕಾಫಿ ಎಲ್ಲಿ ಸಿಗುತ್ತದೆ": "kn-IN",
    "elli coffee sigutte": "kn-IN",
}


class PythonExtractionTests(unittest.TestCase):
    def test_extraction(self):
        for phrase, expected in EXTRACT_CASES.items():
            with self.subTest(phrase=phrase):
                self.assertEqual(vl.extract_query(phrase), expected)

    def test_language_detection(self):
        for phrase, expected in DETECT_CASES.items():
            with self.subTest(phrase=phrase):
                self.assertEqual(vl.detect_language(phrase), expected)

    def test_unknown_text_is_kept_not_erased(self):
        self.assertEqual(vl.extract_query("hello how are you"), "hello how are you")
        self.assertEqual(vl.extract_query(""), "")
        self.assertEqual(vl.extract_query(None), "")

    def test_hostile_input_is_safe(self):
        for text in ("<script>alert(1)</script>", "a" * 20000, "\u0000\u202e coffee", "'; DROP TABLE x;--"):
            with self.subTest(text=text[:20]):
                out = vl.extract_query(text)
                self.assertIsInstance(out, str)

    def test_every_language_has_ui_strings(self):
        base = set(vl.UI_STRINGS["en"])
        for lang, table in vl.UI_STRINGS.items():
            with self.subTest(lang=lang):
                self.assertEqual(set(table), base)

    def test_browser_config_is_json_serialisable(self):
        json.dumps(vl.browser_config(), ensure_ascii=False)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class JavaScriptParityTests(unittest.TestCase):
    """The browser module must give exactly the same answers as the Python one."""

    def test_js_matches_python(self):
        phrases = list(EXTRACT_CASES) + list(DETECT_CASES)
        script = (
            "const {createVoiceNLU}=require(process.argv[1]+'/voice_nlu.js');"
            "const d=JSON.parse(require('fs').readFileSync(0,'utf8'));"
            "const n=createVoiceNLU(d.cfg);"
            "console.log(JSON.stringify(d.phrases.map(p=>[n.extract(p),n.detectLanguage(p)])));"
        )
        payload = json.dumps({"cfg": vl.browser_config(), "phrases": phrases})
        proc = subprocess.run(
            ["node", "-e", script, str(ROOT)], input=payload, capture_output=True, text=True, timeout=60
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        js = json.loads(proc.stdout)
        for phrase, (js_query, js_lang) in zip(phrases, js):
            with self.subTest(phrase=phrase):
                self.assertEqual(js_query, vl.extract_query(phrase))
                self.assertEqual(js_lang, vl.detect_language(phrase))

    def test_fuzzy_repair_of_faint_speech(self):
        script = (
            "const {createVoiceNLU}=require(process.argv[1]+'/voice_nlu.js');"
            "const d=JSON.parse(require('fs').readFileSync(0,'utf8'));"
            "const n=createVoiceNLU(d.cfg);"
            "const c=n.makeCorrector(['coffee','costa','shoes','pharmacy','restaurant']);"
            "console.log(JSON.stringify(['cuffy','kofi','cofee','farmacy','xqzv'].map(w=>c.correctToken(w))));"
        )
        proc = subprocess.run(
            ["node", "-e", script, str(ROOT)], input=json.dumps({"cfg": vl.browser_config()}),
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), ["coffee", "coffee", "coffee", "pharmacy", "xqzv"])


class AppWiringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = (ROOT / "app.py").read_text(encoding="utf-8")

    def test_voice_assets_ship_next_to_app(self):
        for name in ("voice_lexicon.py", "voice_nlu.js", "voice_controller.js"):
            self.assertTrue((ROOT / name).is_file(), name)

    def test_app_injects_voice_scripts(self):
        for token in ("__VOICE_CONTROLLER__", "__VOICE_NLU__", "__VOICE_CFG__"):
            self.assertIn(token, self.src)
        self.assertIn("import voice_lexicon", self.src)
        self.assertIn("voice_lexicon.extract_query", self.src)

    def test_old_hardcoded_voice_tables_are_gone(self):
        self.assertNotIn("VOICE_MULTILINGUAL_MAP", self.src)
        self.assertNotIn("_VOICE_FILLER_WORDS", self.src)

    def test_controller_has_language_and_far_field_features(self):
        js = (ROOT / "voice_controller.js").read_text(encoding="utf-8")
        for needle in ("tryNextAutoLanguage", "maxAlternatives = 8", "startVoiceMeter",
                       "VOICE_NO_SPEECH_WINDOW_MS", "interpretAlternatives", "getTracks().forEach"):
            self.assertIn(needle, js)

    def test_no_secrets_or_unsafe_html_sinks_in_voice_js(self):
        for name in ("voice_controller.js", "voice_nlu.js"):
            js = (ROOT / name).read_text(encoding="utf-8")
            self.assertNotIn("innerHTML", js, name)
            self.assertNotIn("eval(", js, name)
            self.assertNotIn("document.write", js, name)


if __name__ == "__main__":
    unittest.main()
