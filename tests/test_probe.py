from __future__ import annotations

import unittest

from media_transcode_gui.probe import parse_ffprobe_payload


class ProbeParsingTest(unittest.TestCase):
    def test_parses_video_stream_and_format_size(self) -> None:
        payload = {
            "streams": [
                {"codec_type": "audio", "codec_name": "aac"},
                {
                    "codec_type": "video",
                    "codec_name": "h264",
                    "width": 1920,
                    "height": 1080,
                    "duration": "12.5",
                },
            ],
            "format": {"size": "123456", "bit_rate": "9000000"},
        }

        result = parse_ffprobe_payload(payload, "/tmp/movie.mp4")

        self.assertEqual(result.codec_name, "h264")
        self.assertEqual(result.codec_label, "H.264")
        self.assertEqual(result.width, 1920)
        self.assertEqual(result.height, 1080)
        self.assertEqual(result.size_bytes, 123456)
        self.assertEqual(result.bit_rate, 9000000)
        self.assertEqual(result.audio_codecs, ("aac",))


if __name__ == "__main__":
    unittest.main()
