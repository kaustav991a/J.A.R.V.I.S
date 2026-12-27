"""The local speech recogniser, under the name its callers know.

This was faster-whisper on the CPU, a package that was never installed, so every call failed.
Since M1B.3 it is the server in modules/whisper_stt.py.
"""
from modules import whisper_stt


class LocalSTT:
    def transcribe_audio_data(self, audio_data: bytes, sample_rate: int = 16000) -> str:
        """int16 mono samples to text, "" when nobody spoke. Raises when it is not running."""
        text = whisper_stt.server.transcribe(audio_data, sample_rate)
        if text is None:
            raise RuntimeError("the whisper server is not running")
        return text


_instance = LocalSTT()


def get_stt() -> LocalSTT:
    return _instance
