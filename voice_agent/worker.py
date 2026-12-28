"""Named LiveKit worker with opt-in speech recognition; API owns rooms and leases."""
import asyncio
from collections.abc import Callable, Iterable
import json
import logging
import os
import re
import time
from uuid import UUID

import jwt
from livekit import agents, rtc
from livekit.agents import stt as stt_events
from livekit.plugins import gnani

from turn_detection import TurnAssembler, TurnConfig

log = logging.getLogger("voxraft.worker")

DIAGRAM_STT_TOPIC = (
    "Interactive technical diagram editing by voice. The speaker gives short commands to "
    "create, connect, arrange, style, rename, group, undo, or revise software system blocks, "
    "flowcharts, hierarchies, mind maps, and containers."
)

STT_ADAPTATION_MODES = ("baseline", "keyterms", "keyterms_topic")
ENDPOINT_STRATEGIES = ("fixed", "short", "adaptive", "vad_adaptive")


def stt_adaptation_mode() -> str:
    mode = os.getenv("VOXRAFT_STT_ADAPTATION", "keyterms_topic").strip().lower()
    if mode not in STT_ADAPTATION_MODES:
        raise ValueError(
            f"VOXRAFT_STT_ADAPTATION must be one of {', '.join(STT_ADAPTATION_MODES)}"
        )
    return mode


def endpoint_strategy() -> str:
    strategy = os.getenv("VOXRAFT_ENDPOINT_STRATEGY", "adaptive").strip().lower()
    if strategy not in ENDPOINT_STRATEGIES:
        raise ValueError(
            f"VOXRAFT_ENDPOINT_STRATEGY must be one of {', '.join(ENDPOINT_STRATEGIES)}"
        )
    return strategy


def worker_idle_processes() -> int:
    raw = os.getenv("VOXRAFT_WORKER_IDLE_PROCESSES", "0").strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError("VOXRAFT_WORKER_IDLE_PROCESSES must be an integer between 0 and 2") from exc
    if not (0 <= value <= 2):
        raise ValueError("VOXRAFT_WORKER_IDLE_PROCESSES must be between 0 and 2")
    return value


def worker_single_peer_connection() -> bool | None:
    raw = os.getenv("VOXRAFT_WORKER_SINGLE_PEER_CONNECTION", "auto").strip().lower()
    if raw == "auto":
        return None
    if raw == "true":
        return True
    if raw == "false":
        return False
    raise ValueError("VOXRAFT_WORKER_SINGLE_PEER_CONNECTION must be auto, true, or false")

DEFAULT_STT_KEYTERMS = (
    "Redis", "Kafka", "PostgreSQL", "MongoDB", "MySQL", "RabbitMQ", "Nginx", "GraphQL",
    "gRPC", "REST API", "WebSocket", "Kubernetes", "Docker", "FastAPI", "Frontend",
    "Backend", "API Gateway", "Auth Service", "Authentication Service", "Order Service",
    "Payment Service", "Load Balancer", "Database", "Cache", "Queue", "Worker", "CDN",
    "blue", "green", "red", "orange", "purple", "yellow", "rectangle", "diamond",
    "cylinder", "ellipse",
)


def sanitize_keyterms(terms: Iterable[str], limit: int = 120) -> list[str]:
    """Filter and deduplicate STT keyterms within Gnani's documented constraints."""
    cap = max(0, min(limit, 200))
    seen: set[str] = set()
    cleaned: list[str] = []
    for raw in terms:
        if not isinstance(raw, str):
            continue
        term = raw.replace("<|", "").replace("|>", "").strip()
        if not (2 <= len(term) <= 64):
            continue
        folded = term.casefold()
        if folded in seen:
            continue
        seen.add(folded)
        cleaned.append(term)
        if len(cleaned) >= cap:
            break
    return cleaned


async def submit_turn_rpc(local, claims: dict, turn: dict, ended: asyncio.Event,
                          verify_replay: bool = False,
                          on_keyterms: Callable[[list[str]], None] | None = None) -> None:
    """Use one immutable payload for all retries; the browser owns idempotency."""
    if ended.is_set() or not claims.get("mutationEnabled"):
        return
    sid, project_id, identity = claims["sessionId"], claims["projectId"], claims["identity"]
    turn_id, transcript, sequence = turn.get("turnId"), turn.get("text"), turn.get("sequence")
    if (not isinstance(turn_id, str) or not isinstance(transcript, str)
            or not transcript.strip() or len(transcript) > 500
            or type(sequence) is not int or sequence < 0):
        return
    base = {"version": 1, "commandId": f"voice:{turn_id}", "source": "livekit",
            "turnId": turn_id, "sessionId": sid, "projectId": project_id,
            "sequence": sequence, "transcript": transcript}
    try:
        snapshot = json.loads(await local.perform_rpc(destination_identity=identity,
            method="vx.scene.snapshot.v1", payload=json.dumps(base, separators=(",", ":")),
            response_timeout=8.0))
        if (ended.is_set() or not isinstance(snapshot, dict)
                or snapshot.get("version") != 1 or snapshot.get("commandId") != base["commandId"]
                or snapshot.get("turnId") != turn_id or snapshot.get("sequence") != sequence
                or snapshot.get("sessionId") != sid or snapshot.get("projectId") != project_id
                or type(snapshot.get("sceneRevision")) is not int or snapshot["sceneRevision"] < 0
                or type(snapshot.get("contextEpoch")) is not int or snapshot["contextEpoch"] < 0
                or not isinstance(snapshot.get("selection"), dict)):
            return
        if on_keyterms is not None and isinstance(snapshot.get("keyterms"), list):
            try:
                on_keyterms(snapshot["keyterms"])
            except Exception as exc:
                log.warning("worker.keyterms_update_failed", extra={"session_id": sid,
                    "failure_type": type(exc).__name__})
        command = {**base, "expectedRevision": snapshot["sceneRevision"],
                   "contextEpoch": snapshot["contextEpoch"], "selection": snapshot["selection"]}
        payload = json.dumps(command, separators=(",", ":"))
        for attempt in range(2):
            if ended.is_set():
                return
            try:
                result = json.loads(await local.perform_rpc(destination_identity=identity,
                    method="vx.command.submit.v1", payload=payload, response_timeout=15.0))
                break
            except asyncio.CancelledError:
                raise
            except Exception:
                if attempt:
                    raise
        if (not isinstance(result, dict) or result.get("commandId") != base["commandId"]
                or result.get("turnId") != turn_id or result.get("sequence") != sequence):
            raise ValueError("invalid command receipt")
        log.info("worker.command_receipt", extra={"session_id": sid,
            "outcome": str(result.get("outcome", "invalid"))})
        if verify_replay and not ended.is_set():
            duplicate = json.loads(await local.perform_rpc(destination_identity=identity,
                method="vx.command.submit.v1", payload=payload, response_timeout=15.0))
            changed = json.dumps({**command, "transcript": transcript + " conflict"}, separators=(",", ":"))
            conflict = json.loads(await local.perform_rpc(destination_identity=identity,
                method="vx.command.submit.v1", payload=changed, response_timeout=15.0))
            if (duplicate.get("commandId") != base["commandId"]
                    or duplicate.get("committedRevision") != result.get("committedRevision")
                    or duplicate.get("outcome") != result.get("outcome")
                    or duplicate.get("replayed") is not True
                    or conflict.get("outcome") != "rejected"
                    or conflict.get("reason") != "command_id_conflict"):
                raise ValueError("RPC replay check failed")
            log.info("worker.command_replay_checked", extra={"session_id": sid})
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.warning("worker.command_rpc_failed", extra={"session_id": sid,
            "failure_type": type(exc).__name__})


async def run_speech(ctx: agents.JobContext, claims: dict, ended: asyncio.Event,
                     job_started_at: float | None = None) -> None:
    """Consume only the bound participant's microphone; publish observation events."""
    sid, project_id, identity = claims["sessionId"], claims["projectId"], claims["identity"]
    local = ctx.room.local_participant
    strategy = endpoint_strategy()
    endpoint_ms = int(os.getenv("VOXRAFT_ENDPOINT_MS", "900"))
    ambiguous_endpoint_ms = int(os.getenv("VOXRAFT_AMBIGUOUS_ENDPOINT_MS", str(endpoint_ms)))
    complete_endpoint_ms = min(int(os.getenv("VOXRAFT_COMPLETE_ENDPOINT_MS", "350")), ambiguous_endpoint_ms)
    assembler = TurnAssembler(sid, project_id, TurnConfig(
        endpoint_ms=endpoint_ms,
        continuation_ms=int(os.getenv("VOXRAFT_CONTINUATION_MS", "4000")),
        max_turn_ms=int(os.getenv("VOXRAFT_MAX_TURN_MS", "30000")),
        strategy=strategy,
        complete_endpoint_ms=complete_endpoint_ms,
        ambiguous_endpoint_ms=ambiguous_endpoint_ms,
    ))
    publish_lock = asyncio.Lock()
    async def publish(event: dict) -> None:
        async with publish_lock:
            await local.publish_data(json.dumps(event, separators=(",", ":")), topic="voxraft.transcript.v1",
                                     destination_identities=[identity], reliable=True)
    stream = None
    recognizer = None
    recognizer_stream = None
    tasks: list[asyncio.Task] = []
    rpc_queue: asyncio.Queue[tuple[dict, bool]] = asyncio.Queue(maxsize=8)
    rpc_consumer_task: asyncio.Task | None = None
    opened_at = time.monotonic()
    audio_frames = 0
    final_segments = 0
    completed_turns = 0
    ready = False
    replay_used = False
    active_keyterms_count = 0
    topic_enabled_flag = False
    stream_instances = 0
    mic_subscribe_ms: float | None = None
    stt_init_ms: float | None = None
    first_provider_event_ms: float | None = None
    adaptation_val = None
    try:
        adaptation_val = stt_adaptation_mode()
    except ValueError:
        adaptation_val = "invalid"
    def on_reconnecting():
        nonlocal ready
        ready = False
        assembler.reset_stream()
    try:
        ctx.room.on("reconnecting", on_reconnecting)
        participant = ctx.room.remote_participants.get(identity)
        if participant is None:
            raise RuntimeError("bound participant absent")
        # Only the authorized microphone is subscribed, even if other tracks appear.
        mic_wait_started = time.monotonic()
        publication = None
        for _ in range(1200):
            if ended.is_set():
                return
            publication = next((p for p in participant.track_publications.values()
                                if p.source == rtc.TrackSource.SOURCE_MICROPHONE), None)
            if publication is not None:
                publication.set_subscribed(True)
                break
            await asyncio.sleep(0.025)
        if publication is None:
            raise TimeoutError("microphone publication timeout")
        stream = rtc.AudioStream.from_participant(participant=participant,
            track_source=rtc.TrackSource.SOURCE_MICROPHONE, capacity=50,
            sample_rate=16000, num_channels=1, frame_size_ms=20)
        mic_subscribe_ms = round((time.monotonic() - mic_wait_started) * 1000, 1)
        adaptation = stt_adaptation_mode()
        adaptation_val = adaptation
        use_keyterms = adaptation in ("keyterms", "keyterms_topic")
        topic = DIAGRAM_STT_TOPIC if adaptation == "keyterms_topic" else None
        topic_enabled_flag = topic is not None
        active_keyterms = sanitize_keyterms(DEFAULT_STT_KEYTERMS) if use_keyterms else []
        active_keyterms_count = len(active_keyterms)
        max_restarts = max(0, min(int(os.getenv("VOXRAFT_MAX_STT_RESTARTS", "1")), 2))

        def update_keyterms(terms: list[str]) -> None:
            nonlocal active_keyterms, active_keyterms_count
            if not use_keyterms or recognizer is None:
                return
            merged = sanitize_keyterms([*terms, *DEFAULT_STT_KEYTERMS])
            if merged == active_keyterms or not hasattr(recognizer, "update_options"):
                return
            try:
                recognizer.update_options(keyterms=merged)
                active_keyterms = merged
                active_keyterms_count = len(active_keyterms)
            except Exception as exc:
                log.warning("worker.keyterms_update_failed", extra={"session_id": sid,
                    "failure_type": type(exc).__name__})

        async def rpc_consumer():
            while not ended.is_set():
                try:
                    turn_item, verify_replay = await rpc_queue.get()
                except asyncio.CancelledError:
                    raise
                try:
                    await submit_turn_rpc(local, claims, turn_item, ended, verify_replay,
                                          on_keyterms=update_keyterms)
                finally:
                    rpc_queue.task_done()

        if claims.get("mutationEnabled"):
            rpc_consumer_task = asyncio.create_task(rpc_consumer())

        clock = lambda: time.monotonic() * 1000
        async def endpoint():
            nonlocal completed_turns, replay_used
            while not ended.is_set():
                await asyncio.sleep(0.05)
                for item in assembler.tick(clock()):
                    if item['kind'] == 'turn':
                        completed_turns += 1
                    await publish(item)
                    if item['kind'] == 'turn' and claims.get("mutationEnabled"):
                        verify_replay = os.getenv("VOXRAFT_M3_SMOKE_REPLAY_ONCE") == "1" and not replay_used
                        if verify_replay:
                            replay_used = True
                        try:
                            rpc_queue.put_nowait((item, verify_replay))
                        except asyncio.QueueFull:
                            log.warning("worker.rpc_queue_full", extra={"session_id": sid})
                            await publish(assembler._event("turn_dropped", reason="rpc_queue_full"))

        endpoint_task = asyncio.create_task(endpoint())
        frame_iter = stream.__aiter__()
        audio_closed = False

        for attempt in range(max_restarts + 1):
            if ended.is_set():
                break
            stt_started = time.monotonic()
            recognizer = gnani.STT(model="prisma-v3.0", language=os.getenv("GNANI_STT_LANGUAGE", "en-IN"),
                                   format="transcribe", sample_rate=16000, use_streaming=True,
                                   keyterms=active_keyterms if use_keyterms else None, topic=topic)
            recognizer_stream = recognizer.stream()
            stream_instances += 1
            stt_init_ms = round((time.monotonic() - stt_started) * 1000, 1)
            log.info("worker.speech_initialized", extra={
                "session_id": sid, "mic_subscribe_ms": mic_subscribe_ms,
                "stt_init_ms": stt_init_ms, "attempt": attempt,
            })
            current_stream = recognizer_stream
            ready = False

            async def feed():
                nonlocal audio_frames, audio_closed
                while not ended.is_set():
                    try:
                        frame_event = await frame_iter.__anext__()
                    except StopAsyncIteration:
                        audio_closed = True
                        break
                    current_stream.push_frame(frame_event.frame)
                    audio_frames += 1
                current_stream.end_input()

            async def receive():
                nonlocal ready, final_segments, first_provider_event_ms
                async for event in current_stream:
                    now = clock()
                    # Gnani plugin 1.9.5 has no public connection-ready callback. Its first
                    # provider event confirms the stream is live; do not claim readiness sooner.
                    if not ready:
                        ready = True
                        first_ms = round((time.monotonic() - stt_started) * 1000, 1)
                        if first_provider_event_ms is None:
                            first_provider_event_ms = first_ms
                        since_job_ms = round((time.monotonic() - job_started_at) * 1000, 1) if job_started_at else None
                        log.info("worker.first_provider_event", extra={
                            "session_id": sid, "first_provider_event_ms": first_ms,
                            "since_job_start_ms": since_job_ms, "attempt": attempt,
                        })
                        await publish(assembler._event(
                            "pipeline_ready",
                            micSubscribeMs=mic_subscribe_ms,
                            sttInitMs=stt_init_ms,
                            firstProviderEventMs=first_ms,
                        ))
                    if event.type == stt_events.SpeechEventType.START_OF_SPEECH:
                        generated = assembler.speech_started(now)
                    elif event.type == stt_events.SpeechEventType.END_OF_SPEECH:
                        # Gnani 1.9.5 synthesizes this at final receipt. It is not
                        # an observed acoustic boundary and cannot time recognition.
                        generated = []
                    elif event.type == stt_events.SpeechEventType.INTERIM_TRANSCRIPT:
                        generated = assembler.accept_interim(event.alternatives[0].text, now) if event.alternatives else []
                    elif event.type == stt_events.SpeechEventType.FINAL_TRANSCRIPT:
                        final_segments += 1
                        generated = assembler.accept_final(event.request_id or None,
                            event.alternatives[0].text, now, recognition_ms=now) if event.alternatives else []
                    else:
                        generated = []
                    for item in generated:
                        await publish(item)

            feed_task = asyncio.create_task(feed())
            recv_task = asyncio.create_task(receive())
            tasks = [feed_task, recv_task, endpoint_task]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in (feed_task, recv_task):
                if task not in done:
                    task.cancel()
            await asyncio.gather(feed_task, recv_task, return_exceptions=True)

            stream_error = None
            for task in done:
                if task is endpoint_task:
                    task.result()
                else:
                    try:
                        task.result()
                    except asyncio.CancelledError:
                        pass
                    except Exception as exc:
                        stream_error = exc

            # A microphone track can end just before the participant-disconnected
            # callback fires. Give that normal shutdown callback a brief chance to
            # arrive before classifying the stream end as an unexpected failure.
            if not ended.is_set() and audio_closed:
                try:
                    await asyncio.wait_for(ended.wait(), timeout=0.25)
                except TimeoutError:
                    pass
                break

            if ended.is_set():
                break

            if attempt < max_restarts:
                log.warning("worker.speech_reconnecting", extra={
                    "session_id": sid, "attempt": attempt + 1,
                    "failure_type": type(stream_error).__name__ if stream_error else "StreamClosed",
                })
                for resource in (recognizer_stream, recognizer):
                    if resource is not None:
                        try:
                            await resource.aclose()
                        except Exception:
                            pass
                recognizer_stream = None
                recognizer = None
                assembler.reset_stream()
                await publish(assembler._event("pipeline_reconnecting", attempt=attempt + 1))
                await asyncio.sleep(0.5)
                continue

            raise RuntimeError("speech stream closed")

        if not ended.is_set():
            raise RuntimeError("speech stream closed")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.error("worker.speech_failed", extra={"session_id": sid, "failure_type": type(exc).__name__})
        try:
            await publish(assembler._event("pipeline_failed", errorType=type(exc).__name__))
        except Exception:
            pass
        ended.set()
    finally:
        ctx.room.off("reconnecting", on_reconnecting)
        assembler.close()
        for task in tasks:
            if not task.done():
                task.cancel()
        if rpc_consumer_task is not None and not rpc_consumer_task.done():
            rpc_consumer_task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if rpc_consumer_task is not None:
            await asyncio.gather(rpc_consumer_task, return_exceptions=True)
        for resource in (recognizer_stream, stream, recognizer):
            if resource is not None:
                try:
                    await resource.aclose()
                except Exception as exc:
                    log.error("worker.speech_close_failed", extra={"session_id": sid,
                        "failure_type": type(exc).__name__})
        log.info("worker.speech_summary", extra={"session_id": sid,
            "elapsed_ms": round((time.monotonic() - opened_at) * 1000),
            "stream_instances": stream_instances,
            "audio_frames": audio_frames, "final_segments": final_segments,
            "completed_turns": completed_turns,
            "stt_adaptation": adaptation_val,
            "keyterms_count": active_keyterms_count,
            "topic_enabled": topic_enabled_flag,
            "endpoint_strategy": strategy,
            "endpoint_ms": endpoint_ms})


def speech_mode() -> str:
    mode = os.getenv("VOXRAFT_SPEECH_MODE", "connection").strip().lower()
    if mode not in ("connection", "gnani"):
        raise ValueError("VOXRAFT_SPEECH_MODE must be connection or gnani")
    if mode == "gnani" and not os.getenv("GNANI_API_KEY", "").strip():
        raise ValueError("GNANI_API_KEY is required in gnani speech mode")
    return mode


def agent_name() -> str:
    return os.getenv("LIVEKIT_AGENT_NAME", "voxraft-voice").strip()


def dispatch_secret() -> str:
    return os.getenv("VOXRAFT_DISPATCH_SECRET", "").strip() or os.getenv("LIVEKIT_API_SECRET", "").strip()


def validate_config() -> None:
    mode = speech_mode()
    stt_adaptation_mode()
    endpoint_strategy()
    worker_idle_processes()
    worker_single_peer_connection()
    mutation_flag = os.getenv("VOXRAFT_LIVEKIT_MUTATIONS", "0").strip()
    if mutation_flag not in ("0", "1") or mutation_flag == "1" and mode != "gnani":
        raise ValueError("LiveKit mutations require Gnani speech mode and a 0/1 flag")
    if (not re.fullmatch(r"(?:wss|https)://[a-zA-Z0-9._:-]+/?", os.getenv("LIVEKIT_URL", "").strip())
            or not os.getenv("LIVEKIT_API_KEY", "").strip()
            or len(dispatch_secret()) < 32
            or not 1 <= len(agent_name().encode()) <= 256):
        raise ValueError("Set the LiveKit Cloud URL, key, signing secret and named worker.")


def verify(job) -> dict:
    claims = jwt.decode(
        job.metadata, dispatch_secret(), algorithms=["HS256"],
        audience="voxraft-worker", issuer="voxraft",
        options={"require": ["iat", "exp", "sessionId", "projectId", "room", "identity", "agentIdentity"]},
    )
    sid = str(UUID(str(claims["sessionId"])))
    if (sid != claims["sessionId"] or not isinstance(claims["projectId"], str)
            or not 1 <= len(claims["projectId"]) <= 128 or job.agent_name != agent_name()
            or job.room.name != claims["room"] or claims["room"] != f"vx-{sid}"
            or claims["identity"] != f"u-{sid}" or claims["agentIdentity"] != f"a-{sid}"
            or type(claims["exp"]) is not int or type(claims["iat"]) is not int
            or type(claims.get("mutationEnabled")) is not bool
            or claims["mutationEnabled"] != (os.getenv("VOXRAFT_LIVEKIT_MUTATIONS", "0").strip() == "1")
            or not 0 < claims["exp"] - claims["iat"] <= 180):
        raise ValueError("Invalid dispatch binding")
    return claims


async def on_request(request: agents.JobRequest) -> None:
    try:
        claims = verify(request.job)
    except (jwt.InvalidTokenError, ValueError, TypeError, OverflowError):
        log.warning("worker.dispatch_rejected")
        await request.reject()
        return
    await request.accept(identity=claims["agentIdentity"])


async def run_job(ctx: agents.JobContext) -> None:
    try:
        claims = verify(ctx.job)
    except (jwt.InvalidTokenError, ValueError, TypeError, OverflowError):
        log.warning("worker.invalid_job")
        ctx.shutdown("invalid job")
        return

    fields = {"session_id": claims["sessionId"]}
    ended = asyncio.Event()
    speech_task = None

    def on_leave(participant):
        if participant.identity == claims["identity"]:
            log.info("worker.browser_left", extra=fields)
            ended.set()

    def on_disconnect(*_):
        ended.set()

    async def cleaned():
        # LiveKit invokes shutdown callbacks after disconnecting the room.
        ended.set()
        log.info("worker.cleanup_complete", extra=fields)

    ctx.add_shutdown_callback(cleaned)
    ctx.room.on("participant_disconnected", on_leave)
    ctx.room.on("disconnected", on_disconnect)
    started = time.monotonic()
    reason = "disconnected"
    try:
        async with asyncio.timeout(claims["exp"] - time.time()):
            async with asyncio.timeout(30):
                t_connect = time.monotonic()
                spc = worker_single_peer_connection()
                if spc is None:
                    await ctx.connect(auto_subscribe=agents.AutoSubscribe.SUBSCRIBE_NONE)
                else:
                    await ctx.connect(
                        auto_subscribe=agents.AutoSubscribe.SUBSCRIBE_NONE,
                        single_peer_connection=spc,
                    )
                connect_ms = round((time.monotonic() - t_connect) * 1000, 1)
                local = ctx.room.local_participant
                if ctx.room.name != claims["room"] or local.identity != claims["agentIdentity"]:
                    reason = "wrong binding"
                    log.warning("worker.binding_failed", extra=fields)
                    return
                log.info("worker.connected", extra={**fields, "connect_ms": connect_ms})
                t_wait = time.monotonic()
                await ctx.wait_for_participant(identity=claims["identity"])
                wait_participant_ms = round((time.monotonic() - t_wait) * 1000, 1)
                if ended.is_set():
                    return
                t_attr = time.monotonic()
                await local.set_attributes({"voxraft.ready": claims["sessionId"]})
                set_attributes_ms = round((time.monotonic() - t_attr) * 1000, 1)
                log.info("worker.ready", extra={
                    **fields,
                    "elapsed_ms": round((time.monotonic() - started) * 1000),
                    "connect_ms": connect_ms,
                    "wait_participant_ms": wait_participant_ms,
                    "set_attributes_ms": set_attributes_ms,
                })
                if speech_mode() == "gnani":
                    speech_task = asyncio.create_task(run_speech(ctx, claims, ended, job_started_at=started))
            await ended.wait()
    except TimeoutError:
        reason = "expired" if time.time() >= claims["exp"] else "join timeout"
    except asyncio.CancelledError:
        reason = "cancelled"
        raise
    except Exception as exc:
        # Service errors may embed credentials. Only report the exception type.
        reason = "connection failure"
        log.error("worker.connection_failed", extra={**fields, "failure_type": type(exc).__name__})
    finally:
        if speech_task:
            speech_task.cancel()
            try:
                await speech_task
            except asyncio.CancelledError:
                pass
        ctx.room.off("participant_disconnected", on_leave)
        ctx.room.off("disconnected", on_disconnect)
        log.info("worker.ending", extra={**fields, "termination": reason})
        ctx.shutdown(reason)


def build_server() -> agents.AgentServer:
    validate_config()
    server = agents.AgentServer(
        num_idle_processes=worker_idle_processes(),
        permissions=agents.WorkerPermissions(
            can_publish=False, can_subscribe=speech_mode() == "gnani",
            can_publish_data=speech_mode() == "gnani", can_update_metadata=True,
        ),
    )
    server.rtc_session(agent_name=agent_name(), on_request=on_request)(run_job)
    return server


if __name__ == "__main__":
    agents.cli.run_app(build_server())
