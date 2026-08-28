from pathlib import Path


class ASREngine:
    def __init__(
        self,
        model_size: str = "small",
        model_path: str | None = None,
        device: str = "cpu",
        compute_type: str = "int8",
    ):
        self.model_size = model_size
        self.model_path = model_path
        self.device = device
        self.compute_type = compute_type
        self._model = None

    def _load(self):
        if self._model is None:
            try:
                from faster_whisper import WhisperModel
            except ImportError as error:
                raise RuntimeError(
                    "faster-whisper is not installed; install engine[asr]"
                ) from error
            self._model = WhisperModel(
                self.model_path or self.model_size,
                device=self.device,
                compute_type=self.compute_type,
            )
        return self._model

    def transcribe(self, audio_path: Path, language: str | None = None) -> dict:
        model = self._load()
        segments, info = model.transcribe(
            str(audio_path), language=language, word_timestamps=True, vad_filter=True
        )
        result = [
            {
                "start": segment.start,
                "end": segment.end,
                "text": segment.text.strip(),
                "confidence": getattr(segment, "avg_logprob", None),
            }
            for segment in segments
            if segment.text.strip()
        ]
        return {
            "text": " ".join(item["text"] for item in result),
            "segments": result,
            "language": info.language,
            "model": self.model_path or self.model_size,
        }

    def transcribe_chunk(self, audio_path: Path, language: str | None = None) -> dict:
        return self.transcribe(audio_path, language)
