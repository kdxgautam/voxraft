# Voxraft voice worker

M1 uses a standalone local Python 3.12 process with [named dispatch](https://docs.livekit.io/agents/server/agent-dispatch/) and the [LiveKit job lifecycle](https://docs.livekit.io/agents/server/job/). The default `connection` mode never initializes a model or subscribes to media. M2 adds an opt-in `gnani` recognition mode that observes speech and publishes scoped transcript events. Neither mode executes diagram edits.

## Offline setup

From the repository root, with uv available, run

```sh
uv sync --project voice_agent --frozen
voice_agent/.venv/bin/python -m pytest -q voice_agent/tests
```

The lock was verified using Python 3.12.16, livekit-agents 1.9.5, livekit 1.2.1 and livekit-api 2.0.1. Tests exercise the SDK server registration configuration and protobuf job objects. They replace network operations with mocks.

## Live development

Only start after approving Cloud usage. WebRTC participant minutes and transfer may be billed. Use an isolated LiveKit Cloud project and keep its signing credentials server-side. Set these variables in an ignored, owner-readable voice_agent/.env or supply them through the environment. Use the same values on FastAPI.

| Variable | Value |
|---|---|
| LIVEKIT_URL | Project WebSocket URL matching wss://PROJECT.livekit.cloud |
| LIVEKIT_API_KEY | Project API key |
| LIVEKIT_API_SECRET | Project signing secret, at least 32 characters |
| LIVEKIT_AGENT_NAME | Explicit dispatch name, defaults to voxraft-voice |
| VOXRAFT_SPEECH_MODE | `connection` by default, or `gnani` for approved M2 speech testing; set the same value in FastAPI |
| GNANI_API_KEY | Worker only; required when speech mode is `gnani` |
| GNANI_STT_LANGUAGE | Recognition language, default `en-IN` |
| VOXRAFT_ENDPOINT_MS, VOXRAFT_CONTINUATION_MS, VOXRAFT_MAX_TURN_MS | Turn completion settings, defaults 900, 4000 and 30000 ms |

Voxraft's FastAPI process separately requires VOXRAFT_VOICE_TRANSPORT=livekit. Run the following in a separate terminal from the repository root. Omit the env-file option when using environment variables.

```sh
uv run --project voice_agent --frozen --env-file voice_agent/.env python voice_agent/worker.py start
```

This starts a local worker and registers it with Cloud. No deployment is required. Use the [M1 instructions](../docs/livekit/m1-infrastructure.md) to join from an authenticated editor. A successful dispatch must carry the API's HS256 signature, issuer voxraft, audience voxraft-worker and 180-second maximum lifetime. The worker checks the session UUID, project ID, room and both identities before accepting a job, then checks them again at job start. It verifies the actual room and local identity, waits for the bound browser participant and sets its own voxraft.ready attribute to the session UUID. Readiness means signaling succeeded. The browser must separately publish and verify its microphone. In `gnani` mode, Listening requires an additional first provider event; see the [M2 speech pipeline](../docs/livekit/m2-speech-pipeline.md).

The connection deadline is 30 seconds. Expiration, participant departure, room loss, job cancellation and errors end the job. LiveKit handles room disconnect and invokes the cleanup callback. FastAPI owns room deletion and lease release. Verify the worker.ready, worker.ending and worker.cleanup_complete events using the session ID. Stop the browser session before terminating the worker to avoid waiting for active jobs to drain.
