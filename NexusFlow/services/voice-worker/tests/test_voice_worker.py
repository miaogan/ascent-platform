from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import voice_worker


class MultipartTests(unittest.TestCase):
    def test_voxcpm_verification_budget_is_environment_controlled(self) -> None:
        with patch.dict(
            os.environ,
            {
                "VOICE_VOXCPM_INFERENCE_TIMESTEPS": "10",
                "VOICE_VOXCPM_MAX_AUDIO_TOKENS": "128",
            },
            clear=False,
        ):
            cfg = voice_worker.Config.from_env()
        self.assertEqual(cfg.voxcpm_inference_timesteps, 10)
        self.assertEqual(cfg.voxcpm_max_audio_tokens, 128)

    def test_parses_text_and_binary_parts(self) -> None:
        boundary = "ascent-boundary"
        body = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="metadata"\r\n'
            "Content-Type: text/plain\r\n\r\n"
            '{"engine":"voxcpm2"}\r\n'
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="reference"; filename="ref.wav"\r\n'
            "Content-Type: audio/wav\r\n\r\n"
        ).encode("ascii") + b"RIFF\x00\x01WAVE-data\r\n" + (
            f"--{boundary}--\r\n"
        ).encode("ascii")
        fields, files = voice_worker._parse_multipart(
            body, f"multipart/form-data; boundary={boundary}"
        )
        self.assertEqual(fields["metadata"], '{"engine":"voxcpm2"}')
        self.assertEqual(files["reference"][0], "ref.wav")
        self.assertTrue(files["reference"][1].startswith(b"RIFF"))

    def test_rejects_non_multipart(self) -> None:
        with self.assertRaises(voice_worker.WorkerError):
            voice_worker._parse_multipart(b"{}", "application/json")


if __name__ == "__main__":
    unittest.main()
