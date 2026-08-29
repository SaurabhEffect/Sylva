import json
import os
import sys
from pathlib import Path

from engine.asr.engine import ASREngine
from engine.config import Config
from engine.pipeline.orchestrator import Orchestrator
from engine.storage.db import Database


def serve() -> None:
    root = Path(os.environ.get("SYLVA_DATA_ROOT", Path.cwd() / "data"))
    config = Config(root)
    config.ensure_directories()
    database = Database(config.database_path)
    database.recover_interrupted()
    from engine.audio.capture import AudioCapture

    capture = AudioCapture(config.raw_audio_dir)
    try:
        for line in sys.stdin:
            request = json.loads(line)
            command = request.get("command")
            if command == "ping":
                response = {"ok": True, "result": "pong"}
            elif command == "list_recordings":
                response = {"ok": True, "result": database.list_recordings()}
            elif command == "get_transcripts":
                response = {
                    "ok": True,
                    "result": database.get_transcripts(request["recording_id"]),
                }
            elif command == "list_input_devices":
                response = {"ok": True, "result": AudioCapture.list_input_devices()}
            elif command == "start_recording":
                response = {"ok": True, "result": capture.start(request.get("device"))}
            elif command == "stop_recording":
                result = capture.stop()
                database.add_recording(
                    {**result, "raw_audio_path": result["path"], "status": "recorded"}
                )
                response = {"ok": True, "result": result}
            elif command == "process":
                result = Orchestrator(
                    config,
                    database,
                    ASREngine(
                        config.model_size,
                        config.model_path,
                        config.device,
                        config.compute_type,
                    ),
                ).process(request["recording_id"])
                response = {"ok": True, "result": result}
            else:
                response = {"ok": False, "error": f"unknown command: {command}"}
            print(json.dumps(response), flush=True)
    finally:
        database.close()


if __name__ == "__main__":
    serve()
