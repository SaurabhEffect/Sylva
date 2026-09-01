"""Pytest configuration and shared fixtures for Sylva test suite."""

import pytest
import tempfile
from pathlib import Path
from unittest.mock import MagicMock


@pytest.fixture(scope="session")
def test_data_dir():
    """Create temporary directory for test data."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


@pytest.fixture
def temp_db_path(test_data_dir):
    """Create a temporary database file path."""
    db_path = test_data_dir / "test.db"
    yield db_path
    # Cleanup
    if db_path.exists():
        db_path.unlink()


@pytest.fixture
def temp_audio_file(test_data_dir):
    """Create a temporary audio file (dummy WAV)."""
    audio_file = test_data_dir / "test_audio.wav"
    # Create minimal WAV file (RIFF header + dummy data)
    wav_header = b'RIFF' + (1000).to_bytes(4, 'little') + b'WAVE'
    wav_header += b'fmt ' + (16).to_bytes(4, 'little')
    wav_header += b'\x01\x00\x02\x00D\xac\x00\x00\x10\xb1\x02\x00\x04\x00\x10\x00'
    wav_header += b'data' + (900).to_bytes(4, 'little')
    wav_header += b'\x00' * 900  # Dummy audio data
    
    audio_file.write_bytes(wav_header)
    yield audio_file
    if audio_file.exists():
        audio_file.unlink()


@pytest.fixture
def mock_microphone():
    """Mock sounddevice microphone."""
    with MagicMock() as mock:
        mock.default_device = 0
        yield mock


@pytest.fixture
def mock_whisper_model():
    """Mock faster-whisper model."""
    mock = MagicMock()
    mock.transcribe = MagicMock(
        return_value={
            "text": "Test transcription",
            "segments": [
                {"text": "Test", "start": 0.0, "end": 1.0},
                {"text": "transcription", "start": 1.0, "end": 2.5},
            ],
            "language": "en",
        }
    )
    return mock


@pytest.fixture
def mock_config():
    """Mock configuration object."""
    from engine.config import Config
    
    config = Config()
    config.model_size = "base"
    config.device = "cpu"
    config.compute_type = "int8"
    config.language = "en"
    config.filler_detection = True
    config.stammer_detection = True
    config.rephrase_enabled = True
    return config


# Pytest configuration
def pytest_configure(config):
    """Configure pytest with custom markers."""
    config.addinivalue_line(
        "markers", "slow: marks tests as slow (deselect with '-m \"not slow\"')"
    )
    config.addinivalue_line(
        "markers", "integration: marks tests as integration tests"
    )
    config.addinivalue_line(
        "markers", "performance: marks tests as performance benchmarks"
    )


def pytest_collection_modifyitems(config, items):
    """Modify test collection to skip slow tests by default."""
    # Note: This can be enabled with -m slow
    for item in items:
        if "slow" in item.keywords:
            item.add_marker(pytest.mark.skip(reason="Use -m slow to run slow tests"))
