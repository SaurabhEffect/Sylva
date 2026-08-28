import wave
from pathlib import Path


def preprocess_wav(source: Path, destination: Path, target_rate: int = 16000) -> dict:
    with wave.open(str(source), "rb") as input_wav:
        channels, width, rate, frames = (
            input_wav.getnchannels(),
            input_wav.getsampwidth(),
            input_wav.getframerate(),
            input_wav.readframes(input_wav.getnframes()),
        )
    if width != 2:
        raise ValueError("only 16-bit PCM WAV input is supported")
    if channels != 1 or rate != target_rate:
        try:
            import numpy as np
            from scipy.signal import resample_poly
        except ImportError as error:
            raise RuntimeError(
                "numpy and scipy are required to convert non-16kHz mono audio"
            ) from error
        samples = np.frombuffer(frames, dtype=np.int16).astype(np.float32)
        if channels > 1:
            samples = samples.reshape(-1, channels).mean(axis=1)
        if rate != target_rate:
            samples = resample_poly(samples, target_rate, rate)
        frames = np.clip(samples, -32768, 32767).astype(np.int16).tobytes()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(destination), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(target_rate)
        output.writeframes(frames)
    return {
        "path": str(destination),
        "sample_rate": target_rate,
        "channels": 1,
        "duration_seconds": len(frames) / 2 / target_rate,
    }
