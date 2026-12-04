"""Bounded Vertex audio requests. Only the owning worker reserves attempts and writes receipts."""

import base64
import hashlib
import heapq
import itertools
import json
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass

import httpx
from google.auth.exceptions import GoogleAuthError
from requests.exceptions import RequestException

from stt_service.domain.checkpoints import CheckpointStorageError, checkpoint
from stt_service.domain.llm import ExternalLlmUsage, ExternalRequestUsage
from stt_service.domain.long90_core import EngineOptions, _resolve_response, slice_wav_bytes
from stt_service.domain.long90_guards import normalize_alnum
from stt_service.domain.models import ServiceError
from stt_service.domain.timing import pending_progress_deadline, report_progress

from .long90_replay import Chunk, assemble, plan, request_digest


class AudioPlan:
    def __init__(self, wav, transcript, profile, gaps, wav_sha):
        self.opts = EngineOptions()
        self.profile = profile
        self.chunks = plan(wav, transcript, self.opts, gaps)
        self.parts = {}
        self.halves = {}
        self.units = {}
        for chunk in self.chunks:
            halves = chunk.halves(self.opts) if len(chunk.slots) > 1 else []
            self.halves[chunk.unit] = halves
            for part in [chunk, *halves]:
                self.parts[part.unit] = part
                metadata = part.metadata(profile, self.opts)
                self.units[part.unit] = {
                    "key": request_digest(
                        {
                            "wav_sha256": wav_sha,
                            "request": metadata,
                            "profile": profile.model_dump(),
                            "gap_slots": gaps,
                        }
                    ),
                    "start_frame": metadata["start_frame"],
                    "end_frame": metadata["end_frame"],
                }

    @property
    def manifest(self):
        primary_frames = sum(
            self.units[c.unit]["end_frame"] - self.units[c.unit]["start_frame"] for c in self.chunks
        )
        return {
            "units": self.units,
            "primary_count": len(self.chunks),
            "primary_frames": primary_frames,
        }

    def frontier(self, cached):
        return [
            part
            for chunk in self.chunks
            for part in (
                self.halves[chunk.unit] if ("audio_split", chunk.unit) in cached else [chunk]
            )
        ]

    def verify(self, stage, unit, value):
        part = self.parts.get(unit)
        if (
            not isinstance(value, dict)
            or part is None
            or value.get("key") != self.units[unit]["key"]
        ):
            raise ValueError("Saved audio unit does not match its request")
        if type(value.get("attempt")) is not int or not isinstance(
            value.get("request_sha256"), str
        ):
            raise ValueError("Saved audio unit does not match its request")
        if stage == "audio_split":
            if not self.halves.get(unit):
                raise ValueError("Invalid saved half split")
            return
        if (
            not isinstance(value.get("response"), dict)
            or _resolve_response(part.slots, value["response"])[1] is None
        ):
            raise ValueError("Saved audio response failed its guards")

    def max_attempts(self, pending):
        # Per primary: two transient attempts. Each half may retry SAFETY once,
        # and each of those model calls allows two transient HTTP attempts.
        return sum(2 + 4 * len(self.halves[p.unit]) if p.half is None else 4 for p in pending)


def decode(envelope):
    invalid = {"parse_error": "invalid_response"}
    if not isinstance(envelope, dict):
        return invalid
    feedback = envelope.get("promptFeedback", {})
    if not isinstance(feedback, dict):
        return invalid
    if isinstance(feedback.get("blockReason"), str) and feedback["blockReason"]:
        return {"block_reason": feedback["blockReason"][:80]}
    try:
        candidate = envelope["candidates"][0]
        finish = candidate["finishReason"]
        if not isinstance(finish, str):
            return invalid
        if finish == "SAFETY":
            return {"block_reason": "SAFETY"}
        if finish != "STOP":
            return {"finish_reason": finish[:80]}
        parts = candidate["content"]["parts"]
        content = "".join(p["text"] for p in parts if not p.get("thought") and "text" in p)
        segments = json.loads(content)["segments"]
        return {"finish_reason": "STOP", "segments": segments}
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, RecursionError):
        return invalid


def response_usage(envelope):
    if not isinstance(envelope, dict):
        return {}
    raw = envelope.get("usageMetadata")
    result = {}
    if isinstance(raw, dict):
        for key, field in (
            ("promptTokenCount", "prompt_tokens"),
            ("candidatesTokenCount", "output_tokens"),
            ("thoughtsTokenCount", "thoughts_tokens"),
            ("totalTokenCount", "total_tokens"),
        ):
            value = raw.get(key)
            if type(value) is int and value >= 0:
                result[field] = value
        details = raw.get("promptTokensDetails")
        if isinstance(details, list):
            audio = [
                d.get("tokenCount")
                for d in details
                if isinstance(d, dict) and d.get("modality") == "AUDIO"
            ]
            if audio and all(type(n) is int and n >= 0 for n in audio):
                result["audio_tokens"] = sum(audio)
    identifier = envelope.get("responseId")
    if isinstance(identifier, str) and len(identifier) <= 256:
        result["response_id"] = identifier
    return result


@dataclass
class Reply:
    status: int | None
    record: dict
    usage: dict
    transient: bool = False
    read_timeout: bool = False
    stop: bool = False


def post(client, config, headers, metadata, clip, timeout):
    body = {
        "systemInstruction": {"parts": [{"text": metadata["system"]}]},
        "contents": [
            {
                "role": "user",
                "parts": [
                    {
                        "inlineData": {
                            "mimeType": "audio/wav",
                            "data": base64.b64encode(clip).decode("ascii"),
                        }
                    },
                    {"text": json.dumps(metadata["payload"], ensure_ascii=False)},
                ],
            }
        ],
        "generationConfig": metadata["generation"],
    }
    status = None
    try:
        deadline = time.monotonic() + timeout
        with client.stream(
            "POST",
            config.endpoint,
            headers=headers,
            json=body,
            timeout=httpx.Timeout(timeout, connect=min(15, timeout)),
        ) as response:
            status = response.status_code
            output = bytearray()
            for block in response.iter_bytes():
                if time.monotonic() >= deadline:
                    raise httpx.ReadTimeout("Audio response deadline")
                if len(output) + len(block) > config.max_response_bytes:
                    break
                output.extend(block)
            else:
                try:
                    envelope = json.loads(output)
                except (ValueError, RecursionError):
                    envelope = None
                if 200 <= status < 300:
                    return Reply(status, decode(envelope), response_usage(envelope))
                fatal = status in {401, 403, 404} or (
                    status == 400 and invalid_shared_setting(envelope)
                )
                return Reply(
                    status,
                    {"parse_error": f"http_{status}"},
                    response_usage(envelope),
                    transient=status in {408, 429, 500, 502, 503, 504},
                    stop=fatal,
                )
            return Reply(
                status, {"parse_error": "response_limit"}, {}, stop=status in {401, 403, 404}
            )
    except RuntimeError:
        if not client.is_closed:
            raise
        return Reply(status, {"parse_error": "hedge_cancelled"}, {})
    except httpx.TransportError as exc:
        return Reply(
            status,
            {"parse_error": "transport_error"},
            {},
            transient=True,
            read_timeout=isinstance(exc, httpx.ReadTimeout),
            stop=status in {401, 403, 404},
        )


def invalid_shared_setting(envelope):
    error = envelope.get("error") if isinstance(envelope, dict) else None
    details = error.get("details") if isinstance(error, dict) else None
    if not isinstance(details, list):
        return False
    for detail in details:
        fields = detail.get("fieldViolations") if isinstance(detail, dict) else None
        if isinstance(fields, list) and any(
            isinstance(f, dict)
            and str(f.get("field", "")).split(".", 1)[0]
            in {"model", "generationConfig", "generation_config"}
            for f in fields
        ):
            return True
    return False


HEDGE_DELAY = 25.0
RETRY_DELAY = 2.0


@dataclass(eq=False)
class Call:
    part: Chunk
    attempt: int = 1
    safety_retry: bool = False
    started: float = 0
    hedged: bool = False
    resolved: bool = False


@dataclass
class Flight:
    call: Call
    entry: ExternalRequestUsage
    client: httpx.Client
    dedicated: bool


def _lpt_order_key(part: Chunk) -> tuple[float, int, int, int, int]:
    """Longest-Processing-Time-First priority matching long90_engine.py at ad48368."""
    draft_chars = sum(len(normalize_alnum(s.local_text)) for s in part.slots)
    speech_ms = (
        max(0, max(s.end_ms for s in part.slots) - part.slots[0].start_ms)
        if part.slots
        else 0
    )
    return (
        -(draft_chars + speech_ms / 100.0),
        -speech_ms,
        -draft_chars,
        part.index,
        -1 if part.half is None else part.half,
    )


class AudioDispatch:
    """One owner manages six I/O slots, including retries and speculative duplicates."""

    def __init__(self, wav, layout, connections, sink, usage, limit, hedges):
        self.wav, self.layout, self.connections = wav, layout, connections
        self.sink, self.usage = sink, usage
        self.limit = max(0, limit)
        self.hedges = max(0, hedges)
        self.queue = []
        self.sequence = itertools.count()
        self.flights = {}
        self.answers = {}
        self.completed = 0
        self.splits = set()
        self.stop_reason = None
        self.config = None
        self.auth = None

    def enqueue(self, part, attempt=1, safety_retry=False, delay=0, *, ready_at=None):
        call = Call(part, attempt, safety_retry)
        due = (time.monotonic() if ready_at is None else ready_at) + delay
        heapq.heappush(self.queue, (due, next(self.sequence), call))

    def decide(self, part, texts, reasons):
        self.answers[part.unit] = (part, texts, reasons)
        if part.half is not None:
            primary = self.layout.chunks[part.index]
            if not all(half.unit in self.answers for half in self.layout.halves[primary.unit]):
                return
        self.completed += 1
        report_progress("audio_review", self.completed, len(self.layout.chunks))

    def reject(self, part, reason):
        self.decide(part, None, [reason] * len(part.slots))

    def restore(self, runtime):
        report_progress("audio_review", 0, len(self.layout.chunks))
        cached = runtime.payloads if runtime else {}
        manifest = self.layout.manifest
        if ("audio_plan", "chunks") in cached:
            if cached["audio_plan", "chunks"] != manifest:
                raise CheckpointStorageError("저장한 음성 검수 계획이 현재 입력과 다릅니다.")
        else:
            checkpoint("audio_plan", "chunks", manifest)
        self.splits = {unit for stage, unit in cached if stage == "audio_split"}
        pending = []
        for part in self.layout.frontier(cached):
            old = cached.get(("audio_piece", part.unit))
            if old is None:
                pending.append(part)
            else:
                self.layout.verify("audio_piece", part.unit, old)
                _, texts, reasons = _resolve_response(part.slots, old["response"])
                self.decide(part, texts, reasons)
                runtime.notice("audio_piece", part.unit, "audio_review")
        if self.layout.profile.workers > 1:
            pending.sort(key=_lpt_order_key)
        now = time.monotonic()
        for part in pending:
            self.enqueue(part, ready_at=now)

    def headers(self):
        profile = self.layout.profile
        if self.config is None:
            self.config, self.auth = self.connections.resolve_vertex(profile.connection_revision)
            if not self.config.allow_job_audio_export or (
                self.config.model,
                self.config.location,
                self.config.audio_max_requests_per_job,
                self.config.audio_max_hedge_calls,
            ) != (
                profile.model,
                profile.location,
                profile.max_external_requests,
                profile.max_hedge_calls,
            ):
                raise ServiceError("CREDENTIAL_UNAVAILABLE", "음성 검수 연결이 변경되었습니다.")
        return self.auth(self.config.endpoint, self.config.project_id)

    def new_client(self):
        return httpx.Client(
            transport=self.connections.transport, follow_redirects=False, trust_env=False
        )

    def submit(self, pool, shared_client, call, *, hedge=False):
        part = call.part
        try:
            headers = self.headers()
        except (ServiceError, GoogleAuthError, RequestException, OSError, ValueError) as exc:
            if isinstance(exc, ServiceError) and exc.info.code == "STORAGE_ERROR":
                raise
            self.stop_reason = "credential_unavailable"
            if not hedge:
                self.reject(part, self.stop_reason)
            return
        clip = slice_wav_bytes(self.wav, part.start_ms, part.end_ms)
        metadata = part.metadata(self.layout.profile, self.layout.opts)
        digest = request_digest(metadata | {"audio_sha256": hashlib.sha256(clip).hexdigest()})
        entry = ExternalRequestUsage(
            attempt=len(self.usage.requests) + 1,
            state="prepared",
            unit_id=part.unit,
            request_sha256=digest,
            hedge=hedge,
        )
        self.usage.requests.append(entry)
        self.sink(self.usage)
        timeout = self.layout.profile.timeout_seconds
        if hedge:
            call.hedged = True
            self.hedges -= 1
            timeout = max(0.1, timeout - (time.monotonic() - call.started))
        else:
            call.started = time.monotonic()
        # A duplicate may close its losing sibling. Never close another chunk's client.
        dedicated = hedge or self.hedges > 0 and part.half is None and call.attempt == 1
        client = self.new_client() if dedicated else shared_client
        future = pool.submit(post, client, self.config, headers, metadata, clip, timeout)
        self.flights[future] = Flight(call, entry, client, dedicated)

    def finish(self, future):
        flight = self.flights.pop(future)
        call, entry = flight.call, flight.entry
        try:
            reply = future.result()
        finally:
            if flight.dedicated:
                flight.client.close()
        entry.state = "response_received" if reply.status is not None else "failed"
        entry.http_status = reply.status
        for name, value in reply.usage.items():
            setattr(entry, name, value)
        self.sink(self.usage)
        if reply.stop:
            self.stop_reason = (
                "credential_unavailable" if reply.status in {401, 403} else "vertex_configuration"
            )
        if call.resolved:
            return
        part = call.part
        reason, texts, reasons = _resolve_response(part.slots, reply.record)
        siblings = [f for f in self.flights.values() if f.call is call]
        if texts is None and siblings:
            return
        call.resolved = True
        for sibling in siblings:
            sibling.client.close()
        if texts is not None:
            receipt = {
                "key": self.layout.units[part.unit]["key"],
                "request_sha256": entry.request_sha256,
                "attempt": entry.attempt,
                "response": reply.record,
            }
            checkpoint("audio_piece", part.unit, receipt)
            self.decide(part, texts, reasons)
            return
        halves = self.layout.halves.get(part.unit, [])
        if self.stop_reason:
            self.reject(part, self.stop_reason)
        elif reply.transient and call.attempt < 2 and not (reply.read_timeout and halves):
            self.enqueue(part, call.attempt + 1, call.safety_retry, delay=RETRY_DELAY)
        elif halves:
            checkpoint(
                "audio_split",
                part.unit,
                {
                    "key": self.layout.units[part.unit]["key"],
                    "request_sha256": entry.request_sha256,
                    "attempt": entry.attempt,
                },
            )
            self.splits.add(part.unit)
            for half in halves:
                self.enqueue(half)
        elif part.half is not None and reason == "prompt_blocked:SAFETY" and not call.safety_retry:
            self.enqueue(part, safety_retry=True)
        else:
            self.reject(part, reason)

    def next_hedge(self):
        if (
            self.hedges <= 0
            or self.stop_reason
            or self.queue
            or len(self.usage.requests) >= self.limit
            or len(self.flights) > 2
        ):
            return None
        now = time.monotonic()
        timeout = self.layout.profile.timeout_seconds
        latest = timeout - min(10, (timeout - HEDGE_DELAY) / 2)
        candidates = [
            flight.call
            for future, flight in self.flights.items()
            if not future.done()
            and flight.dedicated
            and not flight.call.hedged
            and not flight.call.resolved
            and flight.call.attempt == 1
            and now - flight.call.started < latest
        ]
        return min(candidates, key=lambda call: call.started, default=None)

    def run(self):
        workers = self.layout.profile.workers
        with self.new_client() as shared, ThreadPoolExecutor(max_workers=workers) as pool:
            try:
                while self.queue or self.flights:
                    while self.queue and len(self.flights) < workers:
                        if any(future.done() for future in self.flights):
                            break  # Observe a completed reply or storage failure before another reservation.
                        ready, _, call = self.queue[0]
                        reason = self.stop_reason or (
                            "request_limit" if len(self.usage.requests) >= self.limit else None
                        )
                        if not reason and ready > time.monotonic():
                            break
                        heapq.heappop(self.queue)
                        if reason:
                            self.reject(call.part, reason)
                        else:
                            self.submit(pool, shared, call)
                    deadlines = (
                        [self.queue[0][0]] if self.queue and len(self.flights) < workers else []
                    )
                    progress_due = pending_progress_deadline()
                    if progress_due is not None and self.flights:
                        deadlines.append(progress_due)
                    hedge = self.next_hedge()
                    if hedge:
                        due = hedge.started + HEDGE_DELAY
                        if due <= time.monotonic():
                            self.submit(pool, shared, hedge, hedge=True)
                            continue
                        deadlines.append(due)
                    delay = max(0, min(deadlines) - time.monotonic()) if deadlines else None
                    if not self.flights:
                        if delay:
                            time.sleep(delay)
                        continue
                    done, _ = wait(self.flights, timeout=delay, return_when=FIRST_COMPLETED)
                    for future in done:
                        self.finish(future)
            finally:
                for flight in self.flights.values():
                    if flight.dedicated:
                        flight.client.close()
        groups = [
            [self.answers[p.unit] for p in self.layout.halves[c.unit]]
            if c.unit in self.splits
            else [self.answers[c.unit]]
            for c in self.layout.chunks
        ]
        return assemble(groups, self.layout.opts.min_gap_ms)


def review_live(wav, layout, connections, sink, runtime, usage: ExternalLlmUsage):
    limit = layout.profile.max_external_requests
    hedges = layout.profile.max_hedge_calls
    if runtime:
        limit = (
            max(
                0,
                min(limit - runtime.plan.external_history_count, runtime.plan.max_external_requests),
            )
            if runtime.plan.external_confirmed
            else 0
        )
        hedges = max(0, hedges - runtime.plan.previous_audio_hedges)
    dispatch = AudioDispatch(wav, layout, connections, sink, usage, limit, hedges)
    dispatch.restore(runtime)
    return dispatch.run()
