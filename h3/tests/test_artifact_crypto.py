import base64
import json
import tempfile
import unittest
from pathlib import Path

from h3 import artifact_crypto


class ArtifactCryptoTests(unittest.TestCase):
    def setUp(self):
        self.key = base64.b64encode(b"x" * 32).decode("ascii")
        self.previous = __import__("os").environ.get("ARTIFACT_ENCRYPTION_KEY")
        __import__("os").environ["ARTIFACT_ENCRYPTION_KEY"] = self.key

    def tearDown(self):
        import os

        if self.previous is None:
            os.environ.pop("ARTIFACT_ENCRYPTION_KEY", None)
        else:
            os.environ["ARTIFACT_ENCRYPTION_KEY"] = self.previous

    def test_round_trip_and_plaintext_is_not_returned_as_ciphertext(self):
        payload = {"account": "fixture", "result": {"ok": True}}
        raw = json.dumps(payload).encode()
        encrypted = artifact_crypto.encrypt_bytes(raw)
        envelope = json.loads(encrypted)
        self.assertEqual(envelope["alg"], "AES-256-GCM")
        self.assertNotIn(b"fixture", encrypted)
        self.assertEqual(artifact_crypto.decrypt_bytes(encrypted), raw)

    def test_file_encrypt_decrypt_and_legacy_plaintext(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "result.json"
            path.write_text('{"ok":true}', encoding="utf-8")
            self.assertTrue(artifact_crypto.encrypt_file(path))
            self.assertTrue(path.read_text(encoding="utf-8").startswith("{\"__artifact_encrypted__\""))
            self.assertFalse(artifact_crypto.encrypt_file(path))
            self.assertTrue(artifact_crypto.decrypt_file(path))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"ok": True})
            path.write_text('{"legacy":true}', encoding="utf-8")
            self.assertFalse(artifact_crypto.decrypt_file(path))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"legacy": True})

    def test_tree_only_touches_result_json(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "a").mkdir()
            (root / "a" / "result.json").write_text('{"ok":true}', encoding="utf-8")
            (root / "manifest.json").write_text('{"manifest":true}', encoding="utf-8")
            self.assertEqual(artifact_crypto.encrypt_tree(root), 1)
            self.assertTrue((root / "manifest.json").read_text(encoding="utf-8").startswith("{\"manifest\""))
            self.assertTrue((root / "a" / "result.json").read_text(encoding="utf-8").startswith("{\"__artifact_encrypted__\""))
            self.assertEqual(artifact_crypto.decrypt_tree(root), 1)
            self.assertEqual(json.loads((root / "a" / "result.json").read_text(encoding="utf-8")), {"ok": True})

    def test_missing_key_is_an_error(self):
        import os

        os.environ.pop("ARTIFACT_ENCRYPTION_KEY", None)
        with self.assertRaises(RuntimeError):
            artifact_crypto.encrypt_bytes(b"{}")


if __name__ == "__main__":
    unittest.main()
