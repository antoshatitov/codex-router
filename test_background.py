import io
import os
import plistlib
import sys
import unittest
from unittest.mock import patch

import background
import router


class BackgroundTests(unittest.TestCase):
    def test_plist(self):
        with patch.dict(os.environ, {"OPENCODE_API_KEY": "test-key-never-save"}), \
             patch("background.shutil.which", return_value="/opt/homebrew/bin/codex"):
            raw = plistlib.dumps(background.settings())
        self.assertNotIn(b"test-key-never-save", raw)
        self.assertNotIn(b"OPENCODE_API_KEY", raw)
        job = plistlib.loads(raw)
        self.assertEqual(job["ProgramArguments"], [str(background.AGENT), "serve"])
        self.assertTrue(job["KeepAlive"] and job["RunAtLoad"])
        self.assertNotIn("StandardOutPath", job)

    def test_key_from_pipe(self):
        with patch.dict(os.environ), patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"test-key"))):
            router.read_agent_key()
            self.assertEqual(os.environ["OPENCODE_API_KEY"], "test-key")
            self.assertNotIn("OPENCODE_API_KEY", router.child_env())

    def test_bad_key(self):
        for value in (b"", b"x" * 1025, b"wrong\nkey", b"key\x00"):
            with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(value))):
                with self.assertRaises(router.Stop):
                    router.read_agent_key()
