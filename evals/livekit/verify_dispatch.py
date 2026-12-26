"""Offline contract test. Run backend/.venv/bin/python evals/livekit/verify_dispatch.py."""
import asyncio
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from unittest.mock import AsyncMock, patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]


def verify_in_worker():
    sys.path.insert(0, str(ROOT / "voice_agent"))
    from livekit import api
    from livekit.protocol import agent, models
    import worker

    dispatch = api.CreateAgentDispatchRequest.FromString(sys.stdin.buffer.read())
    job = agent.Job(room=models.Room(name=dispatch.room), agent_name=dispatch.agent_name,
                    metadata=dispatch.metadata)
    claims = worker.verify(job)
    job.room.name += "-wrong"
    try:
        worker.verify(job)
    except ValueError:
        print(claims["sessionId"])
    else:
        raise RuntimeError("Worker accepted a different room")


def check():
    sys.path.insert(0, str(ROOT / "backend"))
    import livekit_sessions as sessions

    now = int(time.time())
    sid = str(uuid4())
    cloud = AsyncMock()
    cloud.__aenter__.return_value = cloud
    env = {"LIVEKIT_API_SECRET": secrets.token_hex(32), "LIVEKIT_AGENT_NAME": "offline-contract"}
    with patch.dict(os.environ, env, clear=True), patch.object(sessions.api, "LiveKitAPI", return_value=cloud):
        asyncio.run(sessions._provision({"id": sid, "project_id": "offline-project", "created": now, "expires": now + 180}))
    cloud.agent_dispatch.create_dispatch.assert_awaited_once()
    dispatch = cloud.agent_dispatch.create_dispatch.await_args.args[0]
    if dispatch.room != cloud.room.create_room.await_args.args[0].name:
        raise RuntimeError("Dispatch did not target the provisioned room")
    # Keep the signed metadata off the command line and out of logs.
    result = subprocess.run(
        [ROOT / "voice_agent/.venv/bin/python", __file__, "--worker"],
        env=env, input=dispatch.SerializeToString(), capture_output=True, timeout=30,
    )
    if result.returncode or result.stdout.strip() != sid.encode():
        raise RuntimeError("Worker dispatch verification failed")
    print("Offline dispatch passed: signed session accepted, mismatched room rejected.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        verify_in_worker()
    else:
        check()
