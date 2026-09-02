import json
import os
import sys
from pathlib import Path

from engine.asr.engine import ASREngine
from engine.config import Config
from engine.pipeline.orchestrator import Orchestrator
from engine.storage.db import Database
from engine.storage.files import backup_database, backup_full, list_backups, storage_stats
from engine.storage.search import rebuild_fts_index, search_transcripts
from engine.ipc_server_hardened import IPCServer


def start_server() -> None:
    serve()


def serve() -> None:
    root = Path(os.environ.get("SYLVA_DATA_ROOT", Path.cwd() / "data"))
    config = Config(root)
    config.ensure_directories()
    database = Database(config.database_path)

    config.load_from_db(database)
    database.recover_interrupted()

    try:
        rebuild_fts_index(database.connection)
    except Exception:
        pass

    from engine.audio.capture import AudioCapture

    capture = AudioCapture(config.raw_audio_dir)
    try:
        for line in sys.stdin:
            request = json.loads(line)
            command = request.get("command")
            try:
                response = _handle(command, request, config, database, capture)
            except Exception as exc:
                response = {"ok": False, "error": str(exc)}
            print(json.dumps(response), flush=True)
    finally:
        database.close()


def start_server() -> None:
    serve()


def _handle(command, request, config, database, capture):
    if command == "ping":
        return {"ok": True, "result": "pong"}

    elif command == "list_recordings":
        tag = request.get("tag")
        return {"ok": True, "result": database.list_recordings(tag=tag)}

    elif command == "get_transcripts":
        return {
            "ok": True,
            "result": database.get_transcripts(request["recording_id"]),
        }

    elif command == "list_input_devices":
        return {"ok": True, "result": AudioCapture.list_input_devices()}

    elif command == "start_recording":
        return {"ok": True, "result": capture.start(request.get("device"))}

    elif command == "stop_recording":
        result = capture.stop()
        database.add_recording(
            {**result, "raw_audio_path": result["path"], "status": "recorded"}
        )
        return {"ok": True, "result": result}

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
        return {"ok": True, "result": result}

    elif command == "search":
        results = search_transcripts(
            database.connection,
            request.get("query", ""),
            tier=request.get("tier"),
            date_from=request.get("date_from"),
            date_to=request.get("date_to"),
            tag=request.get("tag"),
            limit=request.get("limit", 50),
            offset=request.get("offset", 0),
        )
        return {"ok": True, "result": results}

    elif command == "statistics":
        stats = database.statistics()
        disk = storage_stats(config.data_root)
        stats["storage"] = disk
        return {"ok": True, "result": stats}

    elif command == "list_tags":
        return {"ok": True, "result": database.list_tags()}

    elif command == "tag_recording":
        database.tag_recording(request["recording_id"], request["tag"])
        return {"ok": True, "result": True}

    elif command == "untag_recording":
        database.untag_recording(request["recording_id"], request["tag"])
        return {"ok": True, "result": True}

    elif command == "get_settings":
        return {"ok": True, "result": config.to_dict()}

    elif command == "update_settings":
        settings = request.get("settings", {})
        config.apply(settings)
        config.save_to_db(database)
        return {"ok": True, "result": config.to_dict()}

    elif command == "backup":
        mode = request.get("mode", "db")
        label = request.get("label")
        if mode == "full":
            result = backup_full(
                database.connection,
                config.data_root,
                config.backups_dir,
                include_raw=config.keep_raw_audio,
                include_processed=config.keep_processed_audio,
                label=label,
            )
        else:
            path = backup_database(
                database.connection, config.backups_dir, label=label
            )
            result = {"db_path": str(path)}
        return {"ok": True, "result": result}

    elif command == "list_backups":
        return {"ok": True, "result": list_backups(config.backups_dir)}

    elif command == "storage_stats":
        return {"ok": True, "result": storage_stats(config.data_root)}

    else:
        return {"ok": False, "error": f"unknown command: {command}"}


if __name__ == "__main__":
    serve()
