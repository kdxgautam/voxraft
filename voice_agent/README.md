# Voxraft voice worker

Standalone Python 3.12 LiveKit worker with [named dispatch](https://docs.livekit.io/agents/server/agent-dispatch/) and the [LiveKit job lifecycle](https://docs.livekit.io/agents/server/job/). The worker owns audio streaming, Gnani Prisma v3.0 transcription, adaptive turn endpointing, and scoped RPC dispatch. The browser frontend remains the canonical owner of the Excalidraw scene.

## Offline setup

From the repository root, with `uv` available:

```sh
uv sync --project voice_agent --frozen
voice_agent/.venv/bin/python -m pytest -q voice_agent/tests
```

Pinned runtime versions: Python 3.12, `livekit-agents==1.9.5`, `livekit-plugins-gnani==1.9.5`, `pyjwt==2.15.1`.

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `LIVEKIT_URL` | *(required)* | Project WebSocket URL (`wss://PROJECT.livekit.cloud`) |
| `LIVEKIT_API_KEY` | *(required)* | LiveKit project API key |
| `LIVEKIT_API_SECRET` | *(required)* | Signing secret (≥ 32 characters; shared with FastAPI) |
| `LIVEKIT_AGENT_NAME` | `voxraft-voice` | Explicit dispatch target name |
| `VOXRAFT_SPEECH_MODE` | `connection` | `connection` (no STT) or `gnani` (must match FastAPI) |
| `VOXRAFT_LIVEKIT_MUTATIONS` | `0` | `1` enables RPC scene mutations (requires `gnani` mode) |
| `GNANI_API_KEY` | *(required in `gnani`)* | Worker-only Gnani Prisma v3.0 credential |
| `GNANI_STT_LANGUAGE` | `en-IN` | Recognition language |
| `VOXRAFT_STT_ADAPTATION` | `keyterms_topic` | Preferred M3.2 Config C (`baseline` \| `keyterms` \| `keyterms_topic`) |
| `VOXRAFT_ENDPOINT_STRATEGY` | `adaptive` | Preferred M4/M5.4 strategy (`fixed` \| `short` \| `adaptive` \| `vad_adaptive`) |
| `VOXRAFT_ENDPOINT_MS` | `900` | Fixed / fallback silence wait (ms) |
| `VOXRAFT_COMPLETE_ENDPOINT_MS` | `350` | Adaptive silence wait for complete commands (ms) |
| `VOXRAFT_AMBIGUOUS_ENDPOINT_MS` | `900` | Adaptive silence wait for ambiguous/correction turns (ms) |
| `VOXRAFT_CONTINUATION_MS` | `4000` | Continuation guard window (ms) |
| `VOXRAFT_MAX_TURN_MS` | `30000` | Hard maximum turn duration (ms) |
| `VOXRAFT_MAX_STT_RESTARTS` | `1` | Bounded transient Gnani stream restarts per session |
| `VOXRAFT_WORKER_IDLE_PROCESSES` | `0` | Pre-warmed idle job processes (`0..2`) |
| `VOXRAFT_WORKER_SINGLE_PEER_CONNECTION` | `auto` | Signaling mode override (`auto` \| `true` \| `false`) |

## Local run

```sh
uv run --project voice_agent --frozen --env-file voice_agent/.env python voice_agent/worker.py start
```

## Container & production deployment

Build from `voice_agent/Dockerfile` (runs as non-root `appuser`, UID `10001`):

```sh
docker build -t voxraft-worker voice_agent
```

For production, **LiveKit Cloud Agents** is recommended so the worker runs co-located with the LiveKit SFU (eliminating local-network v1/v0 signaling timeout retries observed in M4/M5 Cloud verification). See [docs/deployment.md](../docs/deployment.md) and [docs/livekit/runbook.md](../docs/livekit/runbook.md) for cutover and rollback steps.
