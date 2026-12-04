# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
camera-agent — a voice agent that grounds its answers in live OpenNVR
camera feeds via tool calling.

Pipeline:
    WebSocket transport (browser ⇄ server raw PCM 16k mono)
        ↓
    Silero VAD (turn start) + Smart Turn v3 (semantic end of turn)
        ↓
    OpenNvrWhisperSTT (Whisper adapter → text)
        ↓
    LLM context aggregator (Pipecat)
        ↓
    OpenNvrOllamaLLM (Ollama adapter + 4 registered tools)
        ↓
    OpenNvrPiperTTS (Piper adapter → PCM audio)
        ↓
    WebSocket transport (audio back to browser)

Run:
    python camera_agent.py --config config.yml

Then visit http://localhost:9100/demo in your browser, click "Start",
and speak.
"""
from __future__ import annotations

import os

# Math-library thread caps — set BEFORE anything imports numpy (Pipecat
# pulls it in lazily). Smart Turn v3's feature step (an 8 s Whisper
# log-mel computed in numpy) otherwise fans out across every core through
# OpenBLAS/OpenMP; on a 4-core box that made one end-of-turn verdict
# SLOWER (90–130 ms) than single-threaded (~60 ms) while stealing cores
# from Whisper and Piper next door. onnxruntime keeps its own pool, sized
# by ``turn_cpu_threads``. An operator's explicit value in the
# environment always wins (setdefault).
for _var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_var, "1")
del _var

import argparse
import asyncio
import base64
import binascii
import contextlib
import difflib
import json
import logging
import math
import re
import signal
import subprocess
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import yaml
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import HTMLResponse, JSONResponse, Response

from adapter_clients import (
    CameraDescriptionClient,
    AppRegistryClient,
    AuthUnavailable,
    KaicAdapterClient,
    KaicCapabilitiesClient,
    OllamaClient,
    OpenAILLMClient,
    OpennvrAuthClient,
    OpennvrRecordingsClient,
    PiperClient,
    SkillsRegistryClient,
    SyntheticDetectionClient,
    SystemStatusClient,
    WhisperClient,
)
from context import (
    CameraContext,
    CameraSpec,
    camera_in_scope,
    camera_scope,
    reset_camera_scope,
    run_app_alert_subscriber,
    run_core_tracks_subscriber,
    run_event_subscriber,
    scoped_cameras,
    set_camera_scope,
    spawn_unscoped,
    TURN_TRACE as _TURN_TRACE,
)
from frame_sources import build_frame_source, discover_local_cameras
from monitor_host import MonitorHost
from tools import CameraTools, build_tool_definitions
# The question-shape helpers (what a camera question looks like, which
# camera it names, which tool answers it) live in router.py and are
# imported HERE — never the other way round: this file is __main__ in
# the container, and a module that imports camera_agent executes it a
# second time. They keep their names in this namespace for the tests
# and the forced-grounding path.
import prompt_budget as _prompt_budget
from router import clock_window_from_text
from router import is_closing as _router_is_closing
from router import is_dispute as _router_is_dispute
from router import (  # noqa: F401 — re-exported
    _CAMERA_WORDS,
    _CAMERA_RE,
    _looks_like_camera_question,
    _DETECTION_WORDS,
    _DETECTION_RE,
    _DESCRIBE_WORDS,
    _DESCRIBE_RE,
    _COUNT_RE,
    _pick_forced_tool,
    _PAST_RE,
    _WINDOW_RE,
    _HISTORY_LABELS,
    _ATTR_WORDS,
    _ATTR_ALIASES,
    _attr_words,
    _is_past_question,
    _CLOCK_RANGE_RE,
    _window_from_text,
    _pick_forced_call,
    _CONFIG_RE,
    _is_config_question,
    _pick_camera,
    _is_small_talk,
    _should_force_grounding,
    _count_thresholds_from_text,
)

logger = logging.getLogger("camera-agent")


# ── Config ──────────────────────────────────────────────────────────


@dataclass
class AppConfig:
    """Operator-tunable settings. Validated in ``load_config``."""

    # KAI-C (for the vision tool calls — auditable).
    kaic_url: str
    kaic_api_key: str

    # Optional single BASE URL for the OpenNVR deployment. When set, any UNSET
    # sibling URL that points at the SAME deployment is derived from it, so a
    # typical single-deployment install only has to configure one address:
    #   opennvr_api_url ← opennvr_base_url   (the server API origin)
    #   opennvr_ui_url  ← opennvr_base_url   (the main OpenNVR web UI)
    # kaic_url and nats_inference_url are DELIBERATELY not derived — the KAI-C
    # inference gateway and the NATS event bus are separate services on their
    # own ports, so they stay explicit even when they live in the same
    # deployment. Any per-field value set explicitly always wins over the base
    # (the base only fills in the blanks). Unset → each sibling keeps its own
    # value / stays None, i.e. fully backward-compatible.
    opennvr_base_url: str | None = None
    detection_adapter: str = "yolov8"
    recognition_adapter: str = "insightface"
    caption_adapter: str = "blip"
    # detect-pipeline metrics origin (e.g. http://tier0:9109). When set,
    # describe_camera runs the VLM on Tier-0's best frame (/best_frame) instead of
    # an arbitrary live grab. Unset = live grab, fully backward-compatible.
    bestframe_base_url: str | None = None

    # Direct adapter URLs (streaming voice path — bypasses KAI-C in v0.1).
    whisper_url: str = "http://127.0.0.1:9003"
    whisper_token: str = ""
    # Drop Whisper transcripts that are almost certainly background noise /
    # silence hallucinations ("Thank you.", "you", "Thanks for watching") so
    # ambient noise doesn't start a spurious conversation turn.
    stt_noise_filter: bool = True
    # Wake-word gate (voice only). When True, the agent only answers an
    # utterance that's addressed to it by name ("Hey <name>, …") — so it
    # doesn't respond to the TV, a side conversation, or its own echoed reply.
    # The UI exposes a per-session toggle that overrides this default.
    wake_word_required: bool = True
    # Extra wake words/phrases on top of the persona name + built-in aliases —
    # e.g. ["computer", "hey camera"] for words STT transcribes more reliably.
    wake_words: list[str] | None = None
    # Wake-word matching: the name's known spellings match EXACTLY, plus a TIGHT
    # fuzzy safety net (0.85) that catches close STT drift (e.g. a name → its common misspelling)
    # but still rejects real words (current/clearing/camera all score ≤0.67). Set to
    # 1.0 for exact-only, or lower (e.g. 0.72) to be more forgiving.
    wake_fuzzy: float = 0.85
    # Require an address word ("hey/ok/hi") before the name (the "Hey Siri"
    # model). On = far fewer false wakes (a bare word that sounds like the name
    # won't trigger). Off = the bare name also wakes her.
    wake_require_prefix: bool = True
    ollama_url: str = "http://127.0.0.1:9004"
    ollama_token: str = ""

    # LLM brain provider. "ollama" (default) → local Ollama at ollama_url.
    # "openai" → any OpenAI-compatible chat API at llm_base_url (cloud or a
    # local OpenAI-API server) with llm_api_key. The cloud/hybrid path gives
    # stronger, lower-latency tool-calling without a local LLM (issue #82).
    llm_provider: str = "ollama"
    llm_base_url: str | None = None
    llm_api_key: str | None = None
    piper_url: str = "http://127.0.0.1:9001"
    piper_token: str = ""
    # Which Piper voice to ask for, per request (the adapter honours a
    # ``voice`` key). Empty = the adapter's own default. The compose
    # stack passes PIPER_VOICE, whose default is a MEDIUM-tier voice: on
    # CPU the tier is the cost — libritts-high took ~4 cores and 25 s
    # for two sentences on the field box; a medium voice is 2-3x cheaper
    # and as intelligible.
    piper_voice: str = ""

    # LLM tuning.
    llm_model: str = "granite4:micro"
    llm_temperature: float = 0.4
    llm_max_tokens: int = 256

    # Turn-taking (Pipecat's user aggregator). Silero VAD opens a turn; Smart Turn v3
    # (semantic end-of-turn, bundled, CPU) closes it. The VAD stop window
    # is short on purpose — the model judges the pause, the VAD only
    # notices it. turn_stop_secs: silence after which Smart Turn is
    # consulted for an "incomplete" verdict again / a fallback stop;
    # turn_max_secs: the longest single utterance; turn_stop_timeout_secs:
    # the aggregator's last resort so a turn can never hang.
    vad_confidence: float = 0.55
    vad_start_secs: float = 0.15
    vad_stop_secs: float = 0.2
    vad_min_volume: float = 0.08
    # Silence appended to each utterance before Whisper hears it, so the
    # model hears the end of speech and finishes the last word (pipecat's
    # segmented STT, since 1.10). Half a second on a three-second clip is
    # a few percent of the transcription; 0 disables it.
    stt_trailing_silence_secs: float = 0.5
    turn_stop_secs: float = 1.0
    # Smart Turn v3 only ever looks at the LAST 8 s of a turn (it pads or
    # truncates to the model window), so buffering more is pure cost.
    turn_max_secs: float = 8.0
    turn_stop_timeout_secs: float = 6.0
    # Hardware fit. turn_detector: "smart" (Smart Turn v3), "timer" (a
    # plain silence timer, no model — for single-core boxes), or "auto"
    # (smart when ≥2 cores are available to this process, else timer).
    # turn_cpu_threads: onnxruntime threads for one Smart Turn verdict;
    # None = auto (1 thread up to 7 cores — measured fastest — 2 from 8).
    # turn_timer_secs: the silence that ends a turn in timer mode.
    turn_detector: str = "auto"
    turn_cpu_threads: int | None = None
    turn_timer_secs: float = 0.8
    # Interruptions on the streaming (/ws) pipeline — turns.py. "gated"
    # (default): while the agent speaks, only a phrase that is real speech
    # of at least interrupt_min_ms, holds interrupt_min_words words once
    # backchannels ("mm-hm", "okay") are stripped, and — when
    # interrupt_addressee is on — reads as said TO the agent, cuts it off;
    # everything else is ignored and the agent keeps talking. "off": the
    # agent always finishes (the pre-1.8 behaviour). "eager": any speech
    # interrupts (plain VAD).
    interruptions: str = "gated"
    interrupt_min_ms: float = 300.0
    interrupt_min_words: int = 2
    interrupt_addressee: bool = True
    # Thinking aloud (fillers.py): when a voice question needs a slow tool,
    # the agent says what it is about to do ("let me check the gate camera
    # between 2 and 3") while it does it. One sentence shape per tool with
    # the tool call's own arguments slotted in — no LLM; Piper synthesis
    # cached by text and run in parallel with the tool; at most one per
    # turn; only when the expected wait (this site's own recent stage
    # timings) is at least filler_min_ms. filler_source "model" asks the
    # LLM to write the line in the SAME first pass (a few extra output
    # tokens), template as fallback.
    #
    # OFF by default since 2026-11-09. It was built for the CPU-only box,
    # where a tool turn took 5–10 s and the silence needed filling. On the
    # NPU the answer lands in one or two seconds, so "Let me check the
    # office camera" arrives as an unexpected extra reply right before the
    # real one (Varun, morning test 2026-11-09). Turn it on for a slow box.
    thinking_aloud: bool = False
    # The router (router.py): decide simple camera questions before the
    # LLM sees them. router_tier0 — when every slot resolves (camera,
    # tool, label, window), call the tool now and ask the model only to
    # SAY the answer; router_hints — otherwise append the likely tool to
    # the user message and run the full turn unchanged.
    router_tier0: bool = True
    router_hints: bool = True
    filler_min_ms: float = 1500.0
    filler_source: str = "template"
    # Reasoning toggle for "thinking" models (Qwen3 etc.). Leave None for
    # non-thinking models (no effect). Set False to force snappy, non-thinking
    # tool-calling (appends Qwen3's ``/no_think`` switch); True to allow it.
    llm_think: bool | None = None
    # Limited-hardware knobs (local Ollama only). llm_num_threads caps CPU cores
    # (None = all). llm_num_ctx sizes the context window (lower = less RAM /
    # faster prefill, but must hold the prompt).
    llm_num_threads: int | None = None
    llm_num_ctx: int = 4096
    # A window the runtime cannot grow (a model compiled for an NPU: the
    # Gemma bundle on a Ventuno Q holds 4,096 tokens and refuses a longer
    # prompt). When set, each turn sends only the tool schemas the question
    # is likely to need and the newest history, so the prompt and the
    # answer fit (prompt_budget.py). 0 = the runtime manages the window.
    llm_window_tokens: int = 0
    # When the LLM is an OpenAI-compatible endpoint that can go away (the
    # NPU adapter restarting, its model reloading), an Ollama to answer
    # from meanwhile: slower, but an answer. None = no fallback, the turn
    # fails as before. The qualcomm fill points this at the host Ollama
    # when .env names one (OLLAMA_EXTERNAL_URL).
    llm_fallback_url: str | None = None
    llm_fallback_model: str = "granite4:micro"
    # How long Ollama keeps the model resident (sent on every request so a
    # host-run Ollama stays warm even without OLLAMA_KEEP_ALIVE in its env).
    # -1 = forever (default). A duration string like "5m" frees RAM when idle.
    llm_keep_alive: str | float = -1
    # Send the system prompt and tool schemas to the LLM once at start so
    # the first real question skips the cold prefill. Worth it on a GPU;
    # on an 8-core ARM box it is about four minutes of six cores at every
    # restart (Ventuno Q, 2026-11-06: one 3 m 50 s chat call), paying up
    # front a cost that would otherwise land on the first question. The
    # installer sets LLM_PREWARM=false where the LLM runs on the CPU.
    llm_prewarm: bool = True

    # Text/chat mode: the UI defaults to a text box (no mic) and the voice
    # adapters (Whisper/Piper) aren't required. The lighter on-ramp — used by
    # the camera-agent-chat compose profile (config.docker.chat.yml).
    text_mode: bool = False

    # Which tools to advertise to the LLM. None = all. Restricting this
    # shortens the prompt (faster CPU prefill) and stops small models
    # picking tools whose adapters aren't deployed. See build_tool_definitions.
    enabled_tools: list[str] | None = None

    # Caching / event ring.
    frame_cache_ttl_seconds: float = 2.0
    event_ring_size: int = 256

    # Optional NATS for the recent_events tool.
    nats_inference_url: str | None = None
    nats_inference_token: str | None = None

    # Labels the deployment's detection adapter can see BEYOND the standard
    # YOLOv8/COCO-80 set. Alarm presets (GET /alarm-presets) are greyed out
    # when their target isn't detectable — a "Fire" preset that could never
    # fire is worse than none. An operator who registers a fire/smoke-capable
    # detector lists its extra labels here (e.g. ["fire", "smoke"]) and the
    # matching presets light up.
    detector_extra_labels: list[str] = field(default_factory=list)

    # Optional OpenNVR camera discovery. Docker uses this so camera-agent can
    # reuse cameras configured in OpenNVR instead of duplicating RTSP URLs.
    opennvr_cameras_url: str | None = None
    # Where the boot-time camera list came from: "config" (operator-listed in
    # the YAML, or local auto-discovery) or "opennvr" (fetched from
    # opennvr_cameras_url). Provenance matters for reconcile: only cameras the
    # NVR manages may be REMOVED when the NVR stops listing them — a
    # config-file camera is the operator's explicit word and is never touched.
    cameras_source: str = "config"
    opennvr_api_key: str | None = None

    # Optional OpenNVR server BASE URL (e.g. "http://127.0.0.1:8000") for the
    # APP DOOR: when set, the agent discovers installed catalog apps via
    # GET {opennvr_api_url}/api/v1/apps and can relay one app's live state via
    # GET {opennvr_api_url}/api/v1/apps/{id}/status — surfacing every installed
    # app as a READ-ONLY conversational skill. Auth is X-Internal-Api-Key: the
    # key is opennvr_api_key, falling back to kaic_api_key (the same deployment
    # INTERNAL_API_KEY) or the INTERNAL_API_KEY env var. The agent only READS
    # here — it never enables / disables / configures an app (that stays an
    # operator action; the agent guides). Unset → no app skills, cleanly.
    opennvr_api_url: str | None = None

    # Authentication for the agent's own HTTP surface. "none" (default) =
    # today's open loopback demo. "opennvr" = every non-page endpoint
    # requires an OpenNVR-issued bearer token, validated against
    # {opennvr_api_url}/api/v1/auth/me and mapped to tiers by role NAME:
    # superuser/admin -> admin, operator -> operator, else viewer. The
    # agent never mints tokens of its own — the login endpoints are thin
    # proxies, so revocation/MFA stay the server's job and a mobile app
    # speaks the identical bearer contract. See AGENT_DESIGN.md.
    auth_mode: str = "none"

    # TLS for the agent's own listener (LAN exposure). Both set → uvicorn
    # serves https directly (the compose overlay mounts a self-signed pair
    # from agent-certs/, generated by the certs-init one-shot — same pattern
    # as mediamtx-certs). Empty/None → plain http (loopback dev). getUserMedia
    # (the demo mic) requires a secure origin, so LAN voice needs this on.
    tls_certfile: str | None = None
    tls_keyfile: str | None = None

    # Per-site target→annunciation defaults, merged over the built-ins
    # (fire/smoke/flame/gas → siren). A farm adds  snake: siren ; a bank
    # arms its after-hours person alarm as  person: siren . An explicit
    # ring on the alarm always wins; this only decides the DEFAULT.
    alarm_ring_defaults: dict[str, str] | None = None
    # SITE FALLBACK for which relayed APP alerts the voice UI speaks aloud
    # (they always land in the feed with a chime): "all", "important"
    # (high/critical only) or "none".
    #
    # "none" is the default, and the default changed: "important" used to
    # be, but app alerts are mostly high/critical — so ANPR narrated every
    # plate and occupancy called every count, mid-conversation. Speaking is
    # opt-in now.
    #
    # This is only the fallback. A per-app decision from the Skills panel
    # (persisted as `app_announce`) beats it in both directions.
    # Operator-editable in the UI (Automations → ⚙); the UI choice persists
    # in the state file and wins over this.
    announce_app_alerts: str = "none"

    # Public base URL of THIS agent (e.g. "https://agent.nvr.example"), used
    # only to put a tap-to-open deep link (/demo/camera/{id}) into outgoing
    # notifications — a phone push lands on the right camera's screen.
    # Unset = notifications carry no link.
    agent_public_url: str | None = None
    # The base URL CORE reaches this agent at on the compose network —
    # what the agent registers with the App Catalog as its contract URL
    # (core probes {url}/health and {url}/state from there). Must be the
    # compose service name, which is also in the TLS certificate's SAN
    # (``https://camera-agent:9100``). Unset = this container's hostname,
    # which under compose is the bare container id: not resolvable by
    # other containers, and not in any certificate.
    agent_contract_url: str | None = None

    # Optional base URL of the main OpenNVR UI (e.g. "https://nvr.example"),
    # used only to build a deep link into the AI Adapters view when a skill is
    # greyed out for want of a backing adapter. The agent GUIDES the operator
    # there — it never enables or approves an adapter itself (that stays an
    # operator action behind OpenNVR's permission gate). Unset → no link, the
    # skills panel just names the suggested adapter(s) in text.
    opennvr_ui_url: str | None = None

    # Optional emergency contacts for alarms, keyed by alarm target/name
    # (e.g. {"fire": "+1-555-0100"}). The actual call-out is a documented
    # future integration (see ALARMS.md); for now an armed alarm with a
    # matching contact records "would alert <number>" when it fires.
    emergency_contacts: dict[str, str] | None = None

    # Identity used for the optional wake word ("Hey <agent_name>") and event
    # metadata. The demo presents the agent as "the OpenNVR Agent" (chat
    # label: "agent") and never uses this as a persona name. The default value
    # stays "Camera Agent" for infra/wake-word compat. If you turn on a
    # named wake word, pick a name STT transcribes reliably and register its
    # spellings in wake_words (an unusual name is often mis-heard).
    agent_name: str = "Camera Agent"
    # Spoken voice (the Piper voice configured in the ai-adapter). Independent of
    # the name — switch to "male" for a male voice without changing the name.
    voice_gender: str = "neutral"
    # Talking-avatar VIDEO in the demo. When true the UI plays the bundled clips
    # (demo/avatar/{idle,speaking,thinking}.{webm,mp4}) — swap in your own (e.g. a
    # HeyGen export). When false the UI uses the built-in animated SVG face only.
    avatar_video: bool = True

    # External notifications: webhook URLs alarms/watches fan out to so alerts
    # reach you when the browser tab is closed (Slack/Discord/n8n/Home
    # Assistant/custom all accept a JSON POST). ``notify_events`` selects which
    # categories are sent (default alarms + watch notifications). See
    # NOTIFICATIONS.md.
    notify_webhooks: list[str] | None = None
    notify_events: list[str] | None = None
    # Apprise URLs (https://github.com/caronc/apprise) — one line per service:
    # mailto://, tgram://, ntfy://, pover://, twilio://, … 100+ services
    # through one optional dependency (`pip install apprise`). Same event
    # filter as the webhooks; URLs no-op with a warning if the package is
    # missing. See NOTIFICATIONS.md.
    notify_apprise: list[str] | None = None

    # Optional path to a JSON file that persists alarms, watches, and report
    # schedules so they survive a restart. Unset → in-memory only.
    state_path: str | None = None

    # Optional face-management API (enroll/list/forget known people) for the
    # watchlist. Points at the recognition adapter's faces REST API. Unset →
    # the enroll/list/forget tools report face management isn't configured.
    # See FACES.md for the expected contract.
    faces_url: str | None = None
    faces_token: str | None = None

    # HTTP listen address.
    host: str = "127.0.0.1"
    port: int = 9100

    # System prompt + cameras.
    system_prompt: str = ""
    cameras: list[CameraSpec] = None  # type: ignore[assignment]

    # Run on whatever hardware you're already on: if no cameras are configured
    # and this is set, the agent discovers a local capture device (laptop
    # webcam, USB/Pi camera, drone /dev/video node) and uses it. Zero camera
    # provisioning — great for devs and edge devices. ``auto_discover_all``
    # exposes every enumerated device instead of just the first.
    auto_discover_cameras: bool = False
    auto_discover_all: bool = False

    # Demo mode: serve scripted ``synth:`` cameras and read detections from
    # their embedded ground truth instead of calling KAI-C/YOLO. Lets the whole
    # agent run with no cameras/adapters — for recording the demo or a quick try.
    synthetic_detection: bool = False


_DEFAULT_SYSTEM_PROMPT = (
    "You are a concise voice assistant for a camera system. You have NO "
    "knowledge of what any camera currently shows — the ONLY way to know is "
    "to call a tool; if you have not called one this turn, you do not know, "
    "and you never describe a camera from imagination.\n\n"
    "RULES:\n"
    "- For ANY question about what a camera sees, what is happening, who or "
    "what is present, or how many of something, you MUST call a tool BEFORE "
    "answering.\n"
    "- For 'what do you see', 'what's happening', or describing the CURRENT "
    "scene, call describe_camera — it takes a FRESH LIVE look. For pure "
    "COUNTING ('how many'), camera_snapshot answers instantly from the "
    "always-on MOTION detector — but it can MISS someone sitting still, so if "
    "it reports nothing there, confirm with describe_camera (a live look) "
    "before telling the user no one is present.\n"
    "- For questions about the PAST ('did anyone come between 3 and 4?', "
    "'which cars entered today?', 'was a dog here yesterday?') call "
    "search_history — the NVR remembers every visit with a photo and can "
    "name recognised people.\n"
    "- If a tool says a camera cannot be reached, tell the user that camera "
    "appears to be offline."
)

# The agent's persona name follows the configured voice gender. The actual
# spoken voice is whichever Piper voice the ai-adapter serves; ``voice_gender``
# here selects the matching pronouns the agent uses.
# The agent has no persona name: it presents as "the OpenNVR Agent" (chat
# label "agent"). ``agent_name`` below is a technical default used only for event
# metadata and the OPTIONAL wake word — it keeps the legacy "Camera Agent"
# value for infra/wake-word compat. The voice is a separate choice.
DEFAULT_AGENT_NAME = "Camera Agent"

# Targets an alarm/watch may match beyond COCO: the fire-grade ring
# defaults are armable intents even though the stock detector can't see
# them (a fire-capable detector may be registered; presets grey them out
# in the UI, but a spoken arm is allowed).
_EXTRA_ALARM_TARGETS: frozenset[str] = frozenset({"fire", "smoke", "flame", "gas"})

_TARGET_PLURALS: dict[str, str] = {"people": "person", "persons": "person"}


def _normalize_watch_target(raw: str, extra_labels: "set[str] | None" = None
                            ) -> "str | None":
    """Reduce what the LLM sent as ``target`` to a single detectable label.

    Field bug: a small LLM armed an alarm with target='alert when you see
    a person on this camera' — the WHOLE SENTENCE. Matching is exact
    label equality, so that alarm could never fire, silently. The server
    is the last line of defence: accept an exact label; otherwise scan
    the phrase for known labels (simple plural folding) and accept a
    UNIQUE hit; ambiguous or label-free phrases return None — the caller
    asks instead of arming a dud."""
    known = set(_COCO80_LABELS) | _EXTRA_ALARM_TARGETS | set(extra_labels or ())
    t = (raw or "").strip().lower()
    if not t:
        return None
    t = _TARGET_PLURALS.get(t, t)
    if t in known:
        return t
    words = [w.strip(".,!?'\"") for w in t.replace("/", " ").split()]
    hits: list[str] = []
    for w in words:
        w = _TARGET_PLURALS.get(w, w)
        if w not in known and w.endswith("s") and w[:-1] in known:
            w = w[:-1]
        if w in known and w not in hits:
            hits.append(w)
    # Two-word labels ("traffic light", "cell phone", …) — check bigrams.
    for a, b in zip(words, words[1:]):
        bigram = f"{a} {b}"
        if bigram in known and bigram not in hits:
            hits.append(bigram)
    return hits[0] if len(hits) == 1 else None

# The COCO-80 vocabulary of the standard ``default`` YOLOv8 detection
# adapter — the labels alarm polling can actually match. Alarm-preset
# availability is checked against this set (plus the config's
# ``detector_extra_labels``) so the UI never offers an alarm that could
# never ring: note there is NO fire, smoke, or gas in here.
_COCO80_LABELS: frozenset[str] = frozenset({
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train",
    "truck", "boat", "traffic light", "fire hydrant", "stop sign",
    "parking meter", "bench", "bird", "cat", "dog", "horse", "sheep",
    "cow", "elephant", "bear", "zebra", "giraffe", "backpack", "umbrella",
    "handbag", "tie", "suitcase", "frisbee", "skis", "snowboard",
    "sports ball", "kite", "baseball bat", "baseball glove", "skateboard",
    "surfboard", "tennis racket", "bottle", "wine glass", "cup", "fork",
    "knife", "spoon", "bowl", "banana", "apple", "sandwich", "orange",
    "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair",
    "couch", "potted plant", "bed", "dining table", "toilet", "tv",
    "laptop", "mouse", "remote", "keyboard", "cell phone", "microwave",
    "oven", "toaster", "sink", "refrigerator", "book", "clock", "vase",
    "scissors", "teddy bear", "hair drier", "toothbrush",
})
DEFAULT_VOICE_GENDER = "neutral"

# ── Skills ──────────────────────────────────────────────────────────
# A "skill" is a user-facing capability the agent carries. Each maps to the
# tool(s) it exposes to the LLM; switching a skill off drops those tools from
# the advertised set (the agent "reconfigures" — see _configure_tools), so the
# model can no longer call them. Some skills need a backend (a recognition
# adapter, the event bus, or a footage index) and can't be enabled until it's
# configured. First tool in each list is the "primary" (used for gating).
SKILL_TOOLS: dict[str, list[str]] = {
    "see": ["describe_camera"],
    "count": ["detect_objects", "camera_snapshot"],
    "faces": ["recognize_faces", "enroll_face", "list_people", "forget_face"],
    "events": ["recent_events", "recent_plates", "search_history",
               "describe_event", "describe_window"],
    "footage": ["search_footage"],
    "alarm": ["create_alarm", "stop_alarm"],
    "watch": ["create_monitor", "stop_monitor"],
    "report": ["create_report", "stop_report"],
    "task": ["create_background_task"],
    "apps": ["list_apps", "app_status", "recent_app_alerts"],
    "status": ["system_status"],
}
#: Tools that belong to no skill: always advertised (subject to
#: ``enabled_tools``), read-only, and safe for every tier. list_standing
#: reads the agent's own alarm / watch / report lists; show_camera only
#: switches the page's view.
ALWAYS_ON_TOOLS: tuple[str, ...] = ("list_standing", "show_camera")
# id, icon, name, example question, requirement key ("" = always available)
_SKILL_META: list[tuple[str, str, str, str, str]] = [
    ("see", "🎥", "See what's happening now",
     "What's happening at the front door?", ""),
    ("count", "🔢", "Detect & count people and objects",
     "How many people are in the back yard?", ""),
    ("faces", "🧑", "Recognise & enroll faces",
     "Who's at the front door?", "faces"),
    ("events", "⏱", "Look back at recent events",
     "Did anyone come to the door in the last 30 minutes?", "events"),
    ("footage", "🔎", "Search recorded footage",
     "Did a red truck come by earlier today?", "footage"),
    ("alarm", "🔔", "Set alarms",
     "Alarm me if someone is at the door after 10pm.", ""),
    ("watch", "👁", "Watch & count over time",
     "Watch the driveway and tell me if more than 3 cars show up.", ""),
    ("report", "📋", "Schedule reports",
     "Every morning at 7, summarise overnight activity.", ""),
    ("task", "⚙", "Run longer searches in the background",
     "Check every camera for anyone in a red shirt.", ""),
    ("apps", "🧩", "Query installed catalog apps",
     "What apps are running, and is the loitering detector healthy?", "apps"),
    ("status", "🩺", "Check system health",
     "Is every camera online and recording? How much disk is left?", "status"),
]
# Which KAI-C task strings (``tasks_advertised``, aggregated live from
# GET /api/v1/ai/capabilities) back each skill. Advisory display data
# only: ``skill_requirement_met`` stays the enable gate, so a briefly
# unreachable KAI-C never disables a working tool — the UI just loses
# the live "is an adapter for this actually registered?" signal.
# ``see`` is satisfied by EITHER a captioning or a VQA adapter; the
# converged watch monitors (count/crossing → occupancy/line_crossing
# SDK rules) ride on object detection. Skills not listed here (events,
# footage, alarm, report, task) don't consume KAI-C inference.
#
# This map is now DERIVED from the bundled canonical task registry
# (``tasks.yml``, a copy of ``server/config/tasks.yml``): each task's
# ``agent_skill`` says which skill it backs, and its ``aliases`` are
# folded in so an adapter advertising EITHER spelling (e.g. a
# ``scene_caption`` or an ``image_captioning`` adapter) satisfies the
# ``see`` skill. The upshot: adding a task to tasks.yml with an
# ``agent_skill`` makes it an agent skill backing with NO code change
# here. ``_SKILL_BACKING_FALLBACK`` is the last-known-good hardcoded map,
# used verbatim if the bundled file is missing/unreadable (never crash).

# ``watch`` has no ``agent_skill`` of its own in tasks.yml (its converged
# count/crossing monitors ride on the same detection ``count`` uses), so
# it inherits whatever tasks back the named skill.
_SKILL_TASK_INHERITS: dict[str, str] = {"watch": "count"}

_SKILL_BACKING_FALLBACK: dict[str, list[str]] = {
    "see": ["image_captioning", "vqa"],
    "count": ["object_detection"],
    "faces": ["face_recognition"],
    "watch": ["object_detection"],
}

TASKS_REGISTRY_PATH = Path(__file__).resolve().parent / "tasks.yml"


def _derive_skill_backing_tasks() -> dict[str, list[str]]:
    """Invert the bundled task registry's ``agent_skill`` field into
    ``skill id -> [canonical task + its aliases]``.

    Both the canonical name and every alias are included so live-adapter
    matching succeeds regardless of which spelling an adapter advertises
    (contract §4: the canonical-alias case, e.g. scene_caption ≡
    image_captioning). Skills that inherit another skill's backing
    (``_SKILL_TASK_INHERITS``) get its derived tasks. On any error —
    missing file, bad YAML — falls back to the hardcoded map so the agent
    never fails to start over a taxonomy file."""
    try:
        raw = yaml.safe_load(TASKS_REGISTRY_PATH.read_text(encoding="utf-8")) or []
        derived: dict[str, list[str]] = {}
        for entry in raw:
            skill = entry.get("agent_skill")
            if not skill:
                continue
            names = [entry["task"], *(entry.get("aliases") or [])]
            for name in names:
                if name not in derived.setdefault(skill, []):
                    derived[skill].append(name)
        for skill, source in _SKILL_TASK_INHERITS.items():
            if source in derived:
                derived[skill] = list(derived[source])
        if not derived:                       # empty/degenerate file → fallback
            return dict(_SKILL_BACKING_FALLBACK)
        return derived
    except Exception:                          # pragma: no cover - defensive
        logger.warning(
            "could not load bundled tasks.yml (%s); using the hardcoded "
            "skill-backing map", TASKS_REGISTRY_PATH, exc_info=True,
        )
        return dict(_SKILL_BACKING_FALLBACK)


_SKILL_BACKING_TASKS: dict[str, list[str]] = _derive_skill_backing_tasks()


def _derive_skill_suggested_adapters() -> dict[str, list[str]]:
    """Union the ``suggested_adapters`` of every task backing each skill,
    from the bundled task registry — ``skill id -> [adapter names]``, order
    preserved and deduped.

    This is the editorial "which adapter provides this skill" answer the
    agent surfaces when a skill is greyed out (no live adapter advertises a
    backing task). It's GUIDANCE ONLY: it names adapters for the operator to
    enable in the AI Adapters view; the agent never enables one. Inherited
    skills (``_SKILL_TASK_INHERITS``) pick up their source's adapters. On any
    error the map is simply empty — a missing suggestion never breaks the UI."""
    try:
        raw = yaml.safe_load(TASKS_REGISTRY_PATH.read_text(encoding="utf-8")) or []
        by_task: dict[str, list[str]] = {}
        for entry in raw:
            names = [entry["task"], *(entry.get("aliases") or [])]
            adapters = entry.get("suggested_adapters") or []
            for name in names:
                by_task[name] = list(adapters)
        derived: dict[str, list[str]] = {}
        for skill, tasks in _SKILL_BACKING_TASKS.items():
            seen: list[str] = []
            for task in tasks:
                for adapter in by_task.get(task, []):
                    if adapter not in seen:
                        seen.append(adapter)
            derived[skill] = seen
        return derived
    except Exception:                          # pragma: no cover - defensive
        logger.warning(
            "could not derive skill suggested adapters from %s",
            TASKS_REGISTRY_PATH, exc_info=True,
        )
        return {}


_SKILL_SUGGESTED_ADAPTERS: dict[str, list[str]] = _derive_skill_suggested_adapters()


def _derive_skill_suggested_apps() -> dict[str, list[str]]:
    """Union the ``suggested_apps`` of every task backing each skill, from
    the bundled task registry — ``skill id -> [app ids]``, order preserved
    and deduped.

    The app-install twin of ``_derive_skill_suggested_adapters``: when a
    skill is greyed out for want of a backing adapter, the agent can point
    the operator either at a raw adapter to enable OR at a packaged catalog
    app that delivers the same capability (e.g. object_detection →
    intrusion-detection / occupancy-counting). GUIDANCE ONLY: the agent
    never installs an app — the link opens the App Catalog. Inherited
    skills (``_SKILL_TASK_INHERITS``) pick up their source's apps. On any
    error the map is empty — a missing suggestion never breaks the UI."""
    try:
        raw = yaml.safe_load(TASKS_REGISTRY_PATH.read_text(encoding="utf-8")) or []
        by_task: dict[str, list[str]] = {}
        for entry in raw:
            names = [entry["task"], *(entry.get("aliases") or [])]
            apps = entry.get("suggested_apps") or []
            for name in names:
                by_task[name] = list(apps)
        derived: dict[str, list[str]] = {}
        for skill, tasks in _SKILL_BACKING_TASKS.items():
            seen: list[str] = []
            for task in tasks:
                for app in by_task.get(task, []):
                    if app not in seen:
                        seen.append(app)
            derived[skill] = seen
        return derived
    except Exception:                          # pragma: no cover - defensive
        logger.warning(
            "could not derive skill suggested apps from %s",
            TASKS_REGISTRY_PATH, exc_info=True,
        )
        return {}


_SKILL_SUGGESTED_APPS: dict[str, list[str]] = _derive_skill_suggested_apps()


#: ONNX Runtime provider (as the detector's backend gauge spells it) → device.
_TIER0_PROVIDER_DEVICE = {
    "QNNExecutionProvider": "Qualcomm Hexagon NPU",
    "OpenVINOExecutionProvider:NPU": "Intel NPU",
    "OpenVINOExecutionProvider:GPU": "Intel GPU",
    "CUDAExecutionProvider": "NVIDIA GPU",
    "TensorrtExecutionProvider": "NVIDIA GPU",
    "CoreMLExecutionProvider": "Apple Neural Engine",
}


def accelerator_from_tier0(metrics_text: str) -> str | None:
    """The device named by ``tier0_detector_backend{effective="…"} 1`` in
    the pipeline's metrics, or None (CPU, or no gauge). The effective list
    reads like ``QNNExecutionProvider, CPUExecutionProvider``: the first
    entry is the device, the rest the fallback for unsupported nodes."""
    for line in (metrics_text or "").splitlines():
        if not line.startswith("tier0_detector_backend{") or not line.rstrip().endswith(" 1"):
            continue
        m = re.search(r'effective="([^"]*)"', line)
        if not m:
            continue
        first = m.group(1).split(",")[0].strip()
        if first.startswith("OpenVINOExecutionProvider"):
            dev = first[len("OpenVINOExecutionProvider"):].strip(":() ").split(",")[0].upper() or "CPU"
            return _TIER0_PROVIDER_DEVICE.get(f"OpenVINOExecutionProvider:{dev}")
        for sep in (":", "("):
            first = first.split(sep, 1)[0]
        return _TIER0_PROVIDER_DEVICE.get(first.strip())
    return None


def _derive_skill_hardware() -> dict[str, list[dict[str, Any]]]:
    """The ``hardware`` blocks of every task backing each skill, from the
    bundled task registry — ``skill id -> [{task, label, adapters, min,
    recommended, note}]``, canonical tasks only (aliases share the
    canonical's block, so listing both would double-count).

    Drives the demo UI's "Hardware" panel: editorial guidance about what
    the enabled skills run on vs. what makes them fast. ADVISORY ONLY —
    fallbacks always work; nothing gates on this. Inherited skills
    (``_SKILL_TASK_INHERITS``) pick up their source's rows. On any error
    the map is empty — a missing hint never breaks the UI."""
    try:
        raw = yaml.safe_load(TASKS_REGISTRY_PATH.read_text(encoding="utf-8")) or []
        derived: dict[str, list[dict[str, Any]]] = {}
        for entry in raw:
            skill = entry.get("agent_skill")
            hw = entry.get("hardware")
            if not skill or not isinstance(hw, dict):
                continue
            derived.setdefault(skill, []).append({
                "task": entry["task"],
                "label": entry.get("label") or entry["task"],
                "adapters": list(entry.get("suggested_adapters") or []),
                "min": str(hw.get("min") or ""),
                "recommended": str(hw.get("recommended") or ""),
                "note": str(hw.get("note") or ""),
            })
        for skill, source in _SKILL_TASK_INHERITS.items():
            if source in derived:
                derived[skill] = [dict(r) for r in derived[source]]
        return derived
    except Exception:                          # pragma: no cover - defensive
        logger.warning(
            "could not derive skill hardware hints from %s",
            TASKS_REGISTRY_PATH, exc_info=True,
        )
        return {}


_SKILL_HARDWARE: dict[str, list[dict[str, Any]]] = _derive_skill_hardware()


# Phrases Whisper commonly hallucinates from silence / background noise / the
# end of an utterance. Matched case-insensitively after stripping punctuation,
# so noise doesn't trigger a turn. (English-only; extend per deployment.)
_STT_NOISE_PHRASES = frozenset({
    "", "you", "thank you", "thanks", "thank you very much", "thanks for watching",
    "thank you for watching", "please subscribe", "subscribe", "like and subscribe",
    "bye", "bye bye", "goodbye", "okay", "ok", "uh", "um", "hmm", "mm", "mhm",
    "yeah", "yep", "so", "the", "a", "i", "and", "music", "applause", "silence",
    "subtitles by the amara.org community", "transcription by", "amara.org",
})


_ENGLISH_HINTS = frozenset("""
the a an and or but if so is are was were be been am do does did have has had
i you he she it we they me him her us them my your his its our their this that
these those there here what which who whom whose when where why how can could
will would shall should may might must not no yes please ok okay thanks thank
to of in on at by for with from about into over under up down out off any some
all many much more most few less now then today tonight yesterday tomorrow
morning afternoon evening night last next again still just only also very
see look show tell me check count find watch want know think say said
one two three four five six seven eight nine ten
""".split())


def _english_hint(word: str) -> bool:
    w = word.strip(".,!?;:\"'()[]").lower().replace("'", "")
    if not w:
        return False
    if w in _ENGLISH_HINTS or w.rstrip("s") in _ENGLISH_HINTS:
        return True
    return bool(_CAMERA_RE.search(w) or _DETECTION_RE.search(w) or _DESCRIBE_RE.search(w))


def looks_like_noise(transcript: str) -> bool:
    """True if a transcript is almost certainly a noise/silence hallucination
    rather than a real spoken question — so the voice loop can ignore it and
    keep listening instead of answering phantom turns."""
    t = (transcript or "").strip().lower()
    if not t:
        return True
    norm = t.strip(" .,!?-—…\"'()[]*").strip()
    if norm in _STT_NOISE_PHRASES:
        return True
    letters = [c for c in t if c.isalpha()]
    if len(letters) < 2:                       # punctuation / single letter
        return True
    # Garbled: a multilingual STT model hallucinating another language from
    # ambient or accented speech ("Que ela é mamadura? Oh!" in the office
    # session of 2026-11-08, answered with a look at the camera). Letters
    # outside ASCII in a fifth of the text, or three-plus words none of
    # which is an English function word or a word the agent knows.
    if sum(1 for c in letters if ord(c) > 127) > 0.2 * len(letters):
        return True
    words = norm.split()
    if len(words) >= 3 and not any(_english_hint(w) for w in words):
        return True
    if len(words) <= 2 and all(w in _STT_NOISE_PHRASES for w in words):
        return True
    # Repetition hallucination: Whisper on sustained background noise loops a
    # phrase ("I will go to sleep. I will go to sleep. I will go to sleep.").
    # Real questions almost never repeat the same 3-word run three times or
    # collapse to a handful of unique words — such a transcript is noise, and
    # answering it costs a full LLM+VLM turn (the observed failure: phantom
    # turns keeping the vision model busy while nobody was speaking).
    if len(words) >= 6:
        if len(set(words)) / len(words) < 0.4:
            return True
        trigrams = [" ".join(words[i:i + 3]) for i in range(len(words) - 2)]
        if trigrams and max(trigrams.count(t) for t in set(trigrams)) >= 3:
            return True
    return False


def _humanize_for_speech(text: str, cameras=None) -> str:
    """Make a raw tool-result string sound natural when spoken: refer to each
    camera by its location ("the front door") instead of its raw id
    ("front_door"), drop underscores, and turn the "name: detail" colon into a
    comma. Used for the fallback reply so the user never hears
    "On front_door colon 2 people"."""
    s = text or ""
    if cameras:
        # Replace longer ids first so "front_door_2" isn't half-matched.
        for cam in sorted(cameras, key=lambda c: len(c.camera_id), reverse=True):
            role = (getattr(cam, "role", "") or "").strip()
            if role and role != "(no role configured)":
                s = s.replace(cam.camera_id, role)
    return s.replace("_", " ").replace(": ", ", ")


_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_THINK_OPEN_RE = re.compile(r"<think>.*$", re.DOTALL | re.IGNORECASE)


def _strip_think(text: str) -> str:
    """Remove Qwen3-style ``<think>…</think>`` reasoning so it never reaches the
    user/TTS. Handles a *truncated* block too (the model ran out of tokens
    mid-thought, leaving an unclosed ``<think>`` with no answer after it).
    Returns whatever real answer remains (often empty when all the budget went
    to thinking — the caller then falls back to the tool result)."""
    s = _THINK_BLOCK_RE.sub("", text or "")
    s = _THINK_OPEN_RE.sub("", s)
    return re.sub(r"</?think>", "", s, flags=re.IGNORECASE)


def _clean_for_speech(text: str, cameras=None) -> str:
    """Make an LLM reply speakable: strip ``<think>`` reasoning + markdown, and
    map any raw camera id the model echoed ("cam1") to its location."""
    s = _strip_think(text or "")
    s = re.sub(r"[*`#]+", "", s)
    if cameras:
        for cam in sorted(cameras, key=lambda c: len(c.camera_id), reverse=True):
            role = (getattr(cam, "role", "") or "").strip()
            if role and role != "(no role configured)":
                s = s.replace(cam.camera_id, role)
    return s.strip()


def agent_name_for(name: str | None) -> str:
    """Normalise the configured agent name, falling back to the default."""
    return (name or "").strip() or DEFAULT_AGENT_NAME


# ── Wake-word gating (voice) ────────────────────────────────────────
# Only treat a spoken utterance as a question when it's addressed to the
# agent by name ("Hey <name>, what's at the door?"). Without this, ANY
# speech in the room — the TV, a side conversation, or the agent re-hearing
# its own reply through the speakers — becomes a turn, which is the single
# biggest cause of spurious/looping/"hallucinated" answers in a live room.
# Transcript-side: reuses Whisper, adds no model, stays fully local.

# EXACT spelling variants Whisper produces for each persona name — all count as
# the wake word, matched exactly (no fuzzy). Pick a name made of clear sounds and
# add the 2-3 spellings STT actually emits (watch the "wake score" log when you
# test). Avoid real-word spellings (e.g. "mirror") that would false-wake.
_WAKE_ALIASES = {
    # "Kiran" — STT usually writes it as the familiar "Kieran"; register both
    # (plus "keeran") so the transcript gate matches regardless of spelling.
    "kiran": ["kiran", "kieran", "keeran"],
}
# Words the user might say to address the agent before the name.
_ADDRESS_WORDS = {"hey", "hi", "hello", "ok", "okay", "yo", "hai"}
_WAKE_LEAD = r"(?:hey|hi|hello|ok|okay|yo|hai)?[\s,]*"      # prefix optional
_WAKE_LEAD_REQ = r"(?:hey|hi|hello|ok|okay|yo|hai)[\s,]+"   # prefix REQUIRED


def wake_phrases(agent_name: str, extra: list[str] | None = None) -> list[str]:
    """Lowercase names that invoke the agent (persona name + known aliases +
    any operator-configured ``wake_words``)."""
    base = (agent_name or "").strip().lower()
    names = list(_WAKE_ALIASES.get(base, []))
    if base and base not in names:
        names.insert(0, base)
    for w in (extra or []):
        w = str(w).strip().lower()
        if w and w not in names:
            names.insert(0, w)
    return names


def match_wake(
    transcript: str, agent_name: str,
    extra_words: list[str] | None = None, fuzzy: float = 0.85,
    require_prefix: bool = True,
) -> tuple[bool, str]:
    """Return ``(invoked, question)``.

    ``invoked`` is True when the transcript opens by addressing the agent by
    name. ``question`` is the remainder with the wake phrase + leading
    "hey"/punctuation stripped — '' when only the name was said.

    Two passes: an exact word match on the name/aliases (also catches "hey
    <name>, <question>" in one breath), then an optional FUZZY pass (when
    wake_fuzzy < 1.0) — a tight safety net for close STT drift the registered
    spellings miss. The fuzzy pass compares the leading 1-2 words to the wake
    phrases and accepts a close-enough match.
    """
    t = (transcript or "").strip()
    if not t:
        return False, ""
    low = t.lower()
    # Exact pass matches the name + aliases + operator wake_words; the fuzzy
    # pass uses ONLY the persona name + built-in aliases. Operator-chosen
    # wake_words (e.g. "camera") are reliable English words that DON'T need
    # fuzzy tolerance — fuzzying them would false-wake on look-alikes
    # ("cam" vs "calm"). So they match exactly only.
    names_exact = wake_phrases(agent_name, extra_words)
    names_fuzzy = wake_phrases(agent_name)
    # When require_prefix is on, the utterance MUST open with an address word
    # ("hey/ok/hi …") before the name — so a bare word that merely sounds like
    # the name ("sit" → "Sita") can't false-wake. This is the "Hey Siri" model.
    lead_re = _WAKE_LEAD_REQ if require_prefix else _WAKE_LEAD

    # Pass 1 — exact name/alias/wake-word at the start. Longest phrases first so
    # a multi-word alias ("shaila ja") wins over its prefix ("shaila").
    for name in sorted(names_exact, key=len, reverse=True):
        m = re.search(r"^[\s,]*" + lead_re + r"\b" + re.escape(name) + r"\b", low)
        if m:
            rest = re.sub(r"^[\s,.:;!?-]+", "", t[m.end():])
            return True, rest.strip()

    # Exact-only by default (fuzzy disabled) — accurate, no look-alike wakes.
    if fuzzy >= 1.0:
        return False, ""

    # Pass 2 — fuzzy on the leading word(s) (opt-in; handles STT mis-transcription
    # of the persona NAME only, when wake_fuzzy < 1.0 is configured).
    words = re.findall(r"[a-z']+", low)
    if not words:
        return False, ""
    has_addr = words[0] in _ADDRESS_WORDS
    if require_prefix and not has_addr:
        return False, ""              # no "hey/ok/…" → not addressed
    lead = 1 if (has_addr and len(words) > 1) else 0
    cands: list[tuple[int, str]] = []
    if len(words) > lead:
        cands.append((lead + 1, words[lead]))                       # one word
    if len(words) > lead + 1:                                       # two words,
        cands.append((lead + 2, words[lead] + words[lead + 1]))     # joined ("shylaja")
        cands.append((lead + 2, words[lead] + " " + words[lead + 1]))
    best, drop = 0.0, 0
    for ncount, cand in cands:
        if len(cand) < 3:
            continue
        for name in names_fuzzy:
            r = difflib.SequenceMatcher(None, cand, name).ratio()
            if r > best:
                best, drop = r, ncount
    if best >= fuzzy:
        rest = " ".join(t.split()[drop:])
        rest = re.sub(r"^[\s,.:;!?-]+", "", rest)
        return True, rest.strip()
    return False, ""


def wake_best_score(transcript: str, agent_name: str,
                    extra_words: list[str] | None = None) -> float:
    """Best fuzzy similarity of the leading word(s) to any wake phrase — for
    logging near-misses so an operator can see what STT actually heard."""
    low = (transcript or "").strip().lower()
    words = re.findall(r"[a-z']+", low)
    if not words:
        return 0.0
    names = wake_phrases(agent_name, extra_words)
    lead = 1 if (words[0] in _ADDRESS_WORDS and len(words) > 1) else 0
    cands = [words[lead]] if len(words) > lead else []
    if len(words) > lead + 1:
        cands.append(words[lead] + words[lead + 1])
    best = 0.0
    for cand in cands:
        for name in names:
            best = max(best, difflib.SequenceMatcher(None, cand, name).ratio())
    return round(best, 2)


def _frames_for(runtime, max_frames: int = 3) -> list[dict]:
    """The JPEG frame(s) the tools actually looked at this turn, base64-encoded,
    so the UI can SHOW what the agent saw in the chat. Reads the per-turn frame
    cache (populated by the vision tools) for the cameras in last_cameras_used —
    no extra fetch. Capped in count and size to keep the response small."""
    roles = {c.camera_id: c.role for c in runtime.visible_cameras()}
    out: list[dict] = []
    seen: set[str] = set()
    for cid in getattr(runtime.tools, "last_cameras_used", []) or []:
        if cid in seen:
            continue
        seen.add(cid)
        try:
            frame = runtime.context.get_cached_frame(cid)
        except Exception:
            frame = None
        if not frame or len(frame) > 2_000_000:   # skip missing / oversized
            continue
        out.append({
            "camera_id": cid,
            "role": roles.get(cid, cid),
            "jpeg_b64": base64.b64encode(frame).decode("ascii"),
        })
        if len(out) >= max_frames:
            break
    # Remembered best-frames from the events store, for answers about the
    # PAST. Appended after the live ones and never deduped against them: they
    # are different moments, and several visits on one camera are several
    # photos, not one. Each carries its own timestamp caption.
    for ev in (getattr(runtime.tools, "last_evidence_frames", None) or []):
        if len(out) >= max_frames:
            break
        out.append(dict(ev))
    return out


def time_of_day_salutation(hour: int | None = None) -> str:
    """"Good morning" / "Good afternoon" / "Good evening" for ``hour``
    (0–23; the OPERATOR's local hour when the browser sent one, else this
    process's local clock — the site's TZ under compose). Late night
    (00:00–04:59) says "Hello" rather than a "Good morning" nobody means."""
    from datetime import datetime as _dt

    if hour is None:
        hour = _dt.now().hour
    try:
        hour = int(hour) % 24
    except (TypeError, ValueError):
        hour = _dt.now().hour
    if 5 <= hour < 12:
        return "Good morning"
    if 12 <= hour < 17:
        return "Good afternoon"
    if 17 <= hour < 22:
        return "Good evening"
    return "Hello"


def greeting_for(name: str | None = None, hour: int | None = None) -> str:
    # No persona name by design — the agent introduces itself by the product
    # name, "the OpenNVR Agent" (formerly "Camera Agent"), described as your
    # camera agent. (``name`` is accepted for call-site compat.)
    # Short by design: this is SPOKEN (Piper) when the page opens — every
    # extra word delays the user's first question. Opens with the time of
    # day like a person would.
    return (
        f"{time_of_day_salutation(hour)}, I'm the OpenNVR Agent — your camera agent. "
        "Ask me anything about your cameras; I can also set alarms, "
        "watches, and reports."
    )


# ── Background task system (in-memory) ─────────────────────────────────


@dataclass
class AgentTask:
    """A long-running request the agent is working on in the background."""

    id: int
    query: str
    status: str = "queued"  # queued | running | done | error
    result: str | None = None
    created_at: float = 0.0
    finished_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "query": self.query,
            "status": self.status,
            "result": self.result,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
        }


class TaskManager:
    """Runs the agent's longer jobs as background asyncio tasks so the
    conversation never blocks. In-memory only — tasks reset on restart.

    Each task runs a full tool-calling turn for its query (with the
    create_background_task tool removed, so a task can't spawn more
    tasks), and stores the final answer. The UI polls ``list()`` and
    surfaces completions back into the chat."""

    def __init__(self, runtime: "CameraAgentRuntime", *, max_tasks: int = 50) -> None:
        self._runtime = runtime
        self._tasks: dict[int, AgentTask] = {}
        self._order: list[int] = []
        self._next_id = 1
        self._max = max_tasks

    def create(self, query: str) -> AgentTask:
        import time

        task = AgentTask(id=self._next_id, query=query.strip(), created_at=time.time())
        self._next_id += 1
        self._tasks[task.id] = task
        self._order.append(task.id)
        # Trim oldest beyond the cap.
        while len(self._order) > self._max:
            old = self._order.pop(0)
            self._tasks.pop(old, None)
        spawn_unscoped(self._run(task), name=f"agent-task-{task.id}")
        logger.info("task #%d queued: %r", task.id, task.query)
        return task

    async def _run(self, task: AgentTask) -> None:
        import time

        task.status = "running"
        try:
            task.result = await _run_conversation_turn(
                self._runtime, [], task.query,
                tool_definitions=self._runtime.background_tool_definitions,
            )
            task.status = "done"
        except Exception as exc:  # pragma: no cover - defensive
            logger.exception("task #%d failed", task.id)
            task.result = f"I hit an error working on that: {exc}"
            task.status = "error"
        finally:
            task.finished_at = time.time()
            logger.info("task #%d %s", task.id, task.status)
            self._runtime.notifier.fire({
                "type": "task", "title": f"Task #{task.id} {task.status}",
                "text": task.result or "", "severity": "info", "ts": task.finished_at,
            })

    def get(self, task_id: int) -> AgentTask | None:
        return self._tasks.get(task_id)

    def list(self) -> list[dict[str, Any]]:
        return [self._tasks[i].to_dict() for i in self._order if i in self._tasks]


# ── Standing monitors (watch / count) ─────────────────────────────────


@dataclass
class Monitor:
    """A standing watch the agent keeps on one or more cameras.

    kind="notify": alert when ``target`` appears.
    kind="count":  keep a live + peak count of ``target`` per camera
                   (periodic snapshot counts — not turnstile/line-crossing).
    """

    id: int
    kind: str            # "notify" | "count" | "crossing"
    camera_ids: list[str]
    target: str
    description: str
    interval_s: float
    active: bool = True
    created_at: float = 0.0
    line: list[float] | None = None   # crossing: [x1,y1,x2,y2] normalized
    # count: alert when MORE than max_count / FEWER than min_count are seen
    # at once ("more than 3 people gather" → max_count=3). None = a silent
    # tally, as before.
    max_count: int | None = None
    min_count: int | None = None
    current: dict[str, int] = field(default_factory=dict)
    peak: dict[str, int] = field(default_factory=dict)
    # Per-camera LineCounter — LEGACY-loop crossing monitors only. Converged
    # crossing monitors (kind in _CONVERGED) tally in MonitorHost's
    # HostedMonitor.tallies instead; this stays {} for them. Never serialized.
    counters: dict = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = {
            "id": self.id, "kind": self.kind, "camera_ids": self.camera_ids,
            "target": self.target, "description": self.description,
            "interval_s": self.interval_s, "active": self.active,
            "created_at": self.created_at,
            "current": self.current, "peak": self.peak,
        }
        if self.line:
            d["line"] = self.line
        if self.max_count is not None:
            d["max_count"] = self.max_count
        if self.min_count is not None:
            d["min_count"] = self.min_count
        return d


def _line_side(line: tuple, x: float, y: float) -> float:
    """Signed side of point (x,y) relative to the directed line
    (x1,y1)->(x2,y2). >0 one side, <0 the other, 0 on the line."""
    (x1, y1), (x2, y2) = line
    return (x2 - x1) * (y - y1) - (y2 - y1) * (x - x1)


class LineCounter:
    """Counts unique tracks crossing a virtual line, with direction.

    Fed per-poll lists of tracked detections ({id, x, y} with x,y as
    normalized [0,1] frame coordinates of the box center). When a track
    moves from one side of the line to the other, it's counted as ``in``
    (crossing to the positive side) or ``out``. Requires a tracker that
    yields stable per-object ids across frames (e.g. the ByteTrack
    adapter) and a poll rate high enough to see objects on both sides —
    see COUNTING.md.
    """

    def __init__(self, line: tuple) -> None:
        self._line = line
        self._last_side: dict[Any, float] = {}
        self.in_count = 0
        self.out_count = 0

    def update(self, tracks: list[dict[str, Any]]) -> None:
        for t in tracks:
            tid = t.get("id")
            if tid is None:
                continue
            s = _line_side(self._line, float(t.get("x", 0.0)), float(t.get("y", 0.0)))
            prev = self._last_side.get(tid)
            if prev is not None and prev != 0 and s != 0 and (prev > 0) != (s > 0):
                if s > 0:
                    self.in_count += 1
                else:
                    self.out_count += 1
            self._last_side[tid] = s

    def totals(self) -> dict[str, int]:
        return {"in": self.in_count, "out": self.out_count, "net": self.in_count - self.out_count}


class MonitorManager:
    """Runs the agent's standing watches. The registry (ids, list,
    persistence, notifications) is unchanged, but the RULES are converged
    onto the App SDK (app-sdk-spec §07 "one rule library, two front doors"):

    * kind="count" / kind="crossing" → SDK detectors hosted in-process by
      :class:`monitor_host.MonitorHost` (the occupancy-counting and
      line-crossing example rule classes, driven by the agent's frame
      source + detection client).
    * kind="notify" → the legacy poll loop below (cooldown-refire presence
      has no SDK archetype yet; see monitor_host.py's module docstring).
    """

    # kind → MonitorHost rule for the SDK-converged monitor kinds.
    _CONVERGED = {"count": "occupancy", "crossing": "line_crossing"}

    def __init__(self, runtime: "CameraAgentRuntime", *, default_interval: float = 8.0,
                 notify_cooldown: float = 30.0, max_monitors: int = 20) -> None:
        self._runtime = runtime
        self._monitors: dict[int, Monitor] = {}
        self._order: list[int] = []
        self._tasks: dict[int, asyncio.Task] = {}
        self._next_id = 1
        self._default_interval = default_interval
        self._cooldown = notify_cooldown
        self._max = max_monitors
        self._last_notified: dict[tuple[int, str], float] = {}
        # Bounded: the feed only ever serves the newest 50 (notifications()),
        # but appends arrive from monitor notify paths AND the app-alert
        # relay — an unbounded list in a long-running agent is a slow leak.
        self._notifications: deque[dict[str, Any]] = deque(maxlen=200)
        self._next_note_id = 1
        # SDK front door. Everything is late-bound through ``runtime`` so
        # tests that monkeypatch ``context.get_frame`` / ``detection_client
        # .infer`` after construction are honored, exactly like the legacy
        # loop's attribute lookups per poll.
        self.host = MonitorHost(
            get_frame=lambda cam: runtime.context.get_frame(cam, allow_pinned=False),
            infer=lambda **kw: runtime.detection_client.infer(**kw),
            notify=self._hosted_notify,
            dedup=lambda dets: runtime.tools._dedup_detections(dets),
            stop_check=lambda: runtime._stop_event.is_set(),
            busy_check=lambda: runtime.interactive_busy(),
            default_interval_s=default_interval,
        )

    def find_duplicate(self, *, kind: str, camera_ids: list[str],
                       target: str, line: list[float] | None = None,
                       max_count: int | None = None, min_count: int | None = None,
                       ) -> "Monitor | None":
        """An ACTIVE watch with the same kind, target, camera set (and
        line, for crossings). Same rationale as AlarmManager: slow
        feedback invites a second click, and a duplicated watch is not
        just a list entry — for converged kinds it is a SECOND hosted
        rule instance doing double inference and double notifications."""
        want = (kind, target.strip().lower(), frozenset(camera_ids),
                tuple(line) if line else None, max_count, min_count)
        for m in self._monitors.values():
            if m.active and (m.kind, m.target, frozenset(m.camera_ids),
                             tuple(m.line) if m.line else None,
                             m.max_count, m.min_count) == want:
                return m
        return None

    def remove(self, monitor_id: int) -> bool:
        """Stop AND forget — the UI's ✕ and a spoken 'stop the watch'
        both mean gone, not parked inactive until restart."""
        ok = self.stop(monitor_id)
        self._monitors.pop(monitor_id, None)
        if monitor_id in self._order:
            self._order.remove(monitor_id)
        return ok

    def create(self, *, kind: str, camera_ids: list[str], target: str,
               description: str = "", interval_s: float | None = None,
               line: list[float] | None = None, max_count: int | None = None,
               min_count: int | None = None) -> Monitor:
        import time

        mon = Monitor(
            id=self._next_id, kind=kind, camera_ids=list(camera_ids),
            target=target.strip().lower(), description=description.strip(),
            interval_s=float(interval_s or self._default_interval),
            created_at=time.time(), line=line,
            max_count=max_count, min_count=min_count,
        )
        if kind in self._CONVERGED:
            # SDK front door (§07): instantiate the example app's rule
            # class via MonitorHost instead of the bespoke loop. May raise
            # ValueError on bad params — BEFORE the monitor is registered,
            # so a rejected request leaves no orphan row or task.
            params: dict[str, Any] = {
                "target": mon.target, "interval_s": mon.interval_s,
            }
            if kind == "crossing":
                params["line"] = list(line or [])
            # A threshold turns the occupancy rule's over/under alerts on
            # (MonitorHost._wants_alerts); without one it stays a tally.
            if max_count is not None:
                params["max_count"] = max_count
            if min_count is not None:
                params["min_count"] = min_count

            def _sink(cam: str, current: int, peak_candidate: int,
                      _mon: Monitor = mon) -> None:
                _mon.current[cam] = current
                _mon.peak[cam] = max(_mon.peak.get(cam, 0), peak_candidate)

            self.host.create(
                self._CONVERGED[kind], list(camera_ids), params,
                monitor_id=mon.id, counts_sink=_sink,
            )
        self._next_id += 1
        self._monitors[mon.id] = mon
        self._order.append(mon.id)
        while len(self._order) > self._max:
            old = self._order.pop(0)
            self.stop(old)
            self._monitors.pop(old, None)
        if kind not in self._CONVERGED:
            # Legacy poll loop — only kind="notify" lands here now.
            self._tasks[mon.id] = spawn_unscoped(self._loop(mon), name=f"monitor-{mon.id}")
        logger.info("monitor #%d (%s %r on %s) started", mon.id, kind, target, camera_ids)
        return mon

    def stop(self, monitor_id: int) -> bool:
        mon = self._monitors.get(monitor_id)
        if not mon:
            return False
        mon.active = False
        self.host.stop(monitor_id)  # no-op for legacy (notify) monitors
        t = self._tasks.pop(monitor_id, None)
        if t:
            t.cancel()
        return True

    def _hosted_notify(self, monitor_id: int, alert: Any) -> None:
        """Alert bridge target: a hosted (SDK) monitor fired. Routes into
        the same notify machinery the legacy loop used — the in-memory
        notification feed the UI polls plus the webhook fan-out. Called
        synchronously from the detector's dispatch; never blocks (list
        append + fire-and-forget task)."""
        import time

        now = time.time()
        self._notifications.append({
            "id": self._next_note_id,
            "monitor_id": monitor_id,
            "text": f"{alert.title} — {alert.description}",
            "camera": getattr(alert, "camera_id", "") or "",
            "ts": now,
        })
        self._next_note_id += 1
        logger.info("monitor #%d alerted: %s", monitor_id, alert.title)
        self._runtime.notifier.fire({
            "type": "notify", "title": alert.title, "text": alert.description,
            "camera": alert.camera_id, "severity": alert.severity, "ts": now,
        })

    def stop_all(self) -> None:
        for mid in list(self._monitors):
            self.stop(mid)

    def export(self) -> list[dict[str, Any]]:
        return [{"kind": m.kind, "camera_ids": m.camera_ids, "target": m.target,
                 "interval_s": m.interval_s, "line": m.line,
                 "max_count": m.max_count, "min_count": m.min_count}
                for m in self._monitors.values() if m.active]

    def restore(self, specs: list[dict[str, Any]]) -> None:
        # Collapse semantically-identical watches from the persisted state:
        # each one is a live detection loop, and testing tends to pile up
        # duplicates (same kind+target+cameras). Re-arm one per distinct rule.
        seen: set[tuple] = set()
        skipped = 0
        for s in specs or []:
            key = (str(s.get("kind")), str(s.get("target")),
                   frozenset(s.get("camera_ids") or []),
                   tuple(s.get("line") or ()),
                   s.get("max_count"), s.get("min_count"))
            if key in seen:
                skipped += 1
                continue
            seen.add(key)
            try:
                self.create(kind=s["kind"], camera_ids=s["camera_ids"],
                            target=s["target"], interval_s=s.get("interval_s"),
                            line=s.get("line"), max_count=s.get("max_count"),
                            min_count=s.get("min_count"))
            except Exception:  # pragma: no cover
                logger.exception("monitor restore failed for %r", s)
        if skipped:
            logger.info("monitor restore: dropped %d duplicate watch(es)", skipped)

    def list(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for i in self._order:
            mon = self._monitors.get(i)
            if mon is None:
                continue
            d = mon.to_dict()
            hosted = self.host.get(i)
            if hosted is not None and hosted.error is not None:
                # The hosted poll task died (see MonitorHost._loop) —
                # surface that in /monitors instead of listing a zombie
                # as active.
                d["active"] = False
                d["status"] = f"error: {hosted.error}"
            out.append(d)
        return out

    def notifications(self) -> list[dict[str, Any]]:
        return list(self._notifications)[-50:]

    def _count_target(self, detections: list[dict[str, Any]], target: str) -> int:
        deduped = self._runtime.tools._dedup_detections(detections[:64])
        return sum(
            1 for d in deduped
            if str(d.get("label") or d.get("class") or "").strip().lower() == target
        )

    @staticmethod
    def _extract_tracks(result: dict[str, Any], target: str) -> list[dict[str, Any]]:
        """Pull tracked detections ({id, x, y} centers) out of an adapter
        result, filtered to ``target``. Coordinates are passed through in
        whatever space the tracker emits (assumed same as the line)."""
        raw = result.get("tracks") or result.get("detections") or []
        out: list[dict[str, Any]] = []
        for tr in raw:
            if not isinstance(tr, dict):
                continue
            label = str(tr.get("label") or tr.get("class") or "").strip().lower()
            if target and label and label != target:
                continue
            tid = tr.get("track_id", tr.get("id"))
            if tid is None:
                continue
            center = tr.get("center")
            if isinstance(center, (list, tuple)) and len(center) >= 2:
                x, y = float(center[0]), float(center[1])
            else:
                bb = tr.get("bbox") or {}
                if isinstance(bb, dict):
                    x = float(bb.get("x", 0)) + float(bb.get("w", 0)) / 2
                    y = float(bb.get("y", 0)) + float(bb.get("h", 0)) / 2
                elif isinstance(bb, (list, tuple)) and len(bb) >= 4:
                    x = float(bb[0]) + float(bb[2]) / 2
                    y = float(bb[1]) + float(bb[3]) / 2
                else:
                    continue
            out.append({"id": tid, "x": x, "y": y})
        return out

    # Legacy poll loop. Only kind="notify" monitors run it — "count" and
    # "crossing" are hosted SDK detectors now (see ``self.host``), so the
    # count/crossing branches in ``_poll`` below are kept only as the
    # reference semantics the convergence was tested against.
    async def _loop(self, mon: Monitor) -> None:
        try:
            while mon.active and not self._runtime._stop_event.is_set():
                # Yield to an in-flight interactive turn; catch up next cycle.
                if not self._runtime.interactive_busy():
                    for cam in mon.camera_ids:
                        if not mon.active:
                            break
                        await self._poll(mon, cam)
                await asyncio.sleep(mon.interval_s)
        except asyncio.CancelledError:  # pragma: no cover
            pass
        except Exception:  # pragma: no cover - defensive
            logger.exception("monitor #%d loop crashed", mon.id)

    async def _poll(self, mon: Monitor, cam: str) -> None:
        import time

        try:
            frame = await self._runtime.context.get_frame(cam, allow_pinned=False)
            extra = {"task": "track"} if mon.kind == "crossing" else None
            resp = await self._runtime.detection_client.infer(frame_jpeg=frame, extra=extra)
        except Exception as exc:
            logger.info("monitor #%d: poll of %s failed (%s)", mon.id, cam, exc)
            return
        result = resp.get("result") or {}

        if mon.kind == "crossing":
            counter = mon.counters.get(cam)
            if counter is not None:
                tracks = self._extract_tracks(result, mon.target)
                counter.update(tracks)
                t = counter.totals()
                mon.current[cam] = t["net"]
                mon.peak[cam] = max(mon.peak.get(cam, 0), t["in"])
            return

        detections = result.get("detections") or []
        count = self._count_target(detections, mon.target)
        mon.current[cam] = count
        mon.peak[cam] = max(mon.peak.get(cam, 0), count)
        if mon.kind == "notify" and count > 0:
            key = (mon.id, cam)
            now = time.time()
            if now - self._last_notified.get(key, 0.0) >= self._cooldown:
                self._last_notified[key] = now
                noun = mon.target if count == 1 else f"{count} {mon.target}s"
                self._notifications.append({
                    "id": self._next_note_id,
                    "monitor_id": mon.id,
                    "text": f"Heads up — I see {noun} on {cam}.",
                    "camera": cam,
                    "ts": now,
                })
                self._next_note_id += 1
                logger.info("monitor #%d notified: %s on %s", mon.id, mon.target, cam)
                self._runtime.notifier.fire({
                    "type": "notify", "title": "Camera watch",
                    "text": f"{noun} on {cam}", "camera": cam,
                    "severity": "info", "ts": now,
                })


def _create_monitor_tool(camera_enum_all: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": "create_monitor",
            "description": (
                "Set up a STANDING watch on one or more cameras (or 'all'). "
                "kind='notify' alerts when the target appears; kind='count' "
                "keeps a live snapshot count, and with max_count/min_count "
                "alerts when there are more/fewer than that many at once; "
                "kind='crossing' counts people/objects crossing a line (needs "
                "a 'line'). Use for ongoing requests like 'notify me when you "
                "see a person on cam1', 'count people on gate 2', 'tell me "
                "when more than 3 people gather on cam1' (kind='count', "
                "target='person', max_count=3), 'count people entering at the "
                "door'. NOT for one-off 'what do you see right now' questions."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["notify", "count", "crossing"]},
                    "target": {"type": "string",
                               "description": "The KIND of object to watch for, as one "
                                              "word: 'person', 'car', 'dog'. Never a "
                                              "camera or a place — that goes in camera_id."},
                    "camera_id": {"type": "string", "enum": camera_enum_all,
                                  "description": "A camera id, or 'all'."},
                    "max_count": {"type": "integer",
                                  "description": "kind='count' only: alert when MORE than "
                                                 "this many are seen at once ('more than 3 "
                                                 "people' → 3)."},
                    "min_count": {"type": "integer",
                                  "description": "kind='count' only: alert when FEWER than "
                                                 "this many are seen at once."},
                    "camera_ids": {"type": "array", "items": {"type": "string", "enum": camera_enum_all},
                                   "description": "Optional: several cameras at once."},
                    "line": {"type": "array", "items": {"type": "number"},
                             "description": "For kind='crossing': [x1,y1,x2,y2] of the counting line in normalized 0-1 frame coords."},
                },
                "required": ["kind", "target", "camera_id"],
            },
        },
    }


def _stop_monitor_tool() -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": "stop_monitor",
            "description": ("Stop (remove) a standing watch. Give monitor_id when the user named a "
                            "number; otherwise leave it out — the watch just set up, the only one, "
                            "or all of them is understood."),
            "parameters": {
                "type": "object",
                "properties": {"monitor_id": {"type": "integer", "description": "Only when the user said a number."}},
                "required": [],
            },
        },
    }


# ── Alarms (condition → ring) ──────────────────────────────────────────


def _parse_hhmm(value: Any) -> int | None:
    """Parse a time of day to minutes-since-midnight, else None.

    Accepts 24h 'HH:MM' plus the forms people actually SPEAK — '12:10 pm',
    '7pm', '07:00 PM'. am/pm follows clock convention: 12am -> 00:xx,
    12pm -> 12:xx. Silent tolerance was a real bug: an unparseable
    'after 12:10 pm' quietly became NO window (all day) — the opposite of
    what was asked."""
    if not value:
        return None
    raw = str(value).strip().lower()
    # A full timestamp ("2026-11-08T22:00:00+0000", what Gemma wrote for
    # "after 10pm" once it knew the date) is its time of day.
    m = re.match(r"^\d{4}-\d{2}-\d{2}[t ](\d{1,2}):(\d{2})(?::\d{2})?", raw)
    if m:
        raw = f"{m.group(1)}:{m.group(2)}"
    elif re.match(r"^\d{1,2}:\d{2}:\d{2}$", raw):
        raw = raw[:5]
    if raw in ("midnight",):
        return 0
    if raw in ("noon", "midday"):
        return 720
    meridian = None
    if raw.endswith(("am", "pm")):
        meridian = raw[-2:]
        raw = raw[:-2].strip().rstrip(".")
    try:
        if ":" in raw:
            h_s, m_s = raw.split(":")
            h, m = int(h_s), int(m_s)
        else:
            h, m = int(raw), 0          # '7pm' -> 7, 0
    except (ValueError, AttributeError):
        return None
    if meridian == "am" and h == 12:
        h = 0
    elif meridian == "pm" and 1 <= h <= 11:
        h += 12
    if 0 <= h < 24 and 0 <= m < 60:
        return h * 60 + m
    return None


@dataclass
class Alarm:
    """A high-severity rule: when ``target`` appears on a watched camera
    (optionally only within a time window), the alarm RINGS until a human
    acknowledges it. Optionally tied to an emergency contact (the actual
    call-out is a documented future integration — see ALARMS.md)."""

    id: int
    name: str
    target: str
    camera_ids: list[str]
    after_min: int | None = None
    before_min: int | None = None
    emergency_contact: str | None = None
    # Annunciation level (a real CCTV concept — not every alarm deserves
    # the siren). Four levels, alarm-panel style:
    #   "siren"  — CRITICAL: latches + rings until a human silences it
    #              (fire, a snake on the farm, a person in the bank
    #              after hours).
    #   "pulse"  — URGENT: latches + pulses loud, then STANDS DOWN on
    #              its own after pulse_seconds (default 60) — demands
    #              attention without demanding an acknowledgement.
    #   "chime"  — NOTICE: one ding per re-arm window, no latch.
    #   "silent" — LOG: records + pushes only.
    ring: str = "siren"
    active: bool = True
    triggered: bool = False
    created_at: float = 0.0
    last_triggered: float | None = None
    trigger_count: int = 0
    last_ack: float = 0.0
    # Watermark into the always-on Tier-0 stream, PER CAMERA. A detection at
    # or before this has already been judged, so one published frame rings the
    # alarm at most once — Tier-0 republishes the same scene several times a
    # second. Per camera because one alarm can watch several: a single shared
    # watermark lets the busiest camera hold it permanently ahead of a quiet
    # one's timestamps, and the quiet camera — the driveway nobody walks up —
    # would silently never use Tier-0 at all.
    last_tier0_at: dict[str, float] = field(default_factory=dict)
    # When this alarm last ran its own fallback inference, per camera — the
    # throttle clock for the backstop while Tier-0 is verifiably alive.
    last_fallback_at: dict[str, float] = field(default_factory=dict)

    def window_label(self) -> str:
        def fmt(m):
            return f"{m // 60:02d}:{m % 60:02d}"
        if self.after_min is not None and self.before_min is not None:
            return f"between {fmt(self.after_min)} and {fmt(self.before_min)}"
        if self.after_min is not None:
            return f"after {fmt(self.after_min)}"
        if self.before_min is not None:
            return f"before {fmt(self.before_min)}"
        return "any time"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "name": self.name, "target": self.target,
            "camera_ids": self.camera_ids, "window": self.window_label(),
            "ring": self.ring,
            "active": self.active, "triggered": self.triggered,
            "trigger_count": self.trigger_count,
            "emergency_contact_configured": bool(self.emergency_contact),
            "created_at": self.created_at, "last_triggered": self.last_triggered,
        }


def _letterbox_jpeg(jpeg: bytes, max_side: int = 960) -> bytes:
    """Pad a frame to a square, preserving aspect. Returns the input unchanged
    if anything at all goes wrong.

    Detectors resize whatever they are handed to a square input, so a 16:9
    frame arrives crushed 1.78x horizontally — people come out too narrow for
    a model trained on people. Padding to square first costs a few pixels of
    scale and keeps the shapes honest.

    Measured on this deployment, same detector, same person, moved across the
    frame (best person-confidence, 0.00 = not found at all) — the last column
    is this function end to end:

        position     squashed   centre-crop   letterboxed
        left edge      0.28        0.00           0.84
        centre         0.00        0.54           0.76
        right edge     0.48        0.00           0.82

    Note the middle column: cropping to a centre square is BLIND at both
    edges, which is exactly the part of the frame a driveway or gate camera
    cares about. Padding is the only one of the three that works everywhere.

    ``max_side`` shrinks before padding, because the detector resizes to its
    own input regardless — sending 1920x1920 buys nothing and costs real work.
    Downscaling here is also BETTER than letting the adapter do it, because a
    proper resampling filter beats whatever the far side does. Same person,
    same three positions:

        letterbox side   1920   1280    960    640
        left edge        0.77   0.83   0.85   0.85
        centre           0.63   0.74   0.78   0.75
        right edge       0.80   0.83   0.81   0.75
        payload            83KB   36KB   25KB   13KB

    960 keeps headroom above a 640 model input at a third of the bytes.

    Pillow, deliberately, not OpenCV: cv2 is an OPTIONAL extra here (the
    ``device`` group, for local capture cameras) while Pillow is a core
    dependency. Written against cv2 this degraded to "return the frame
    unchanged" on any install without that extra — silently handing the
    detector the squashed 16:9 frame again, which is the exact blindness this
    function exists to remove. A safety path must not depend on an optional
    package to work.
    """
    try:
        import io

        from PIL import Image

        img = Image.open(io.BytesIO(jpeg))
        img.load()
        if img.mode != "RGB":
            img = img.convert("RGB")
        w, h = img.size
        if w == 0 or h == 0:
            return jpeg
        if max_side and max(w, h) > max_side:
            scale = max_side / max(w, h)
            img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))),
                             Image.Resampling.LANCZOS)
            w, h = img.size
        elif w == h:
            return jpeg          # already square and already small enough
        side = max(w, h)
        canvas = Image.new("RGB", (side, side), (0, 0, 0))
        canvas.paste(img, ((side - w) // 2, (side - h) // 2))
        buf = io.BytesIO()
        canvas.save(buf, format="JPEG", quality=90)
        return buf.getvalue()
    except Exception:
        return jpeg


class AlarmManager:
    """Polls watched cameras and rings when an alarm's condition is met.
    Mirrors MonitorManager but raises sticky, acknowledgeable alarm events
    (the UI plays a siren while any alarm is ``triggered``). In-memory only."""

    def __init__(self, runtime: "CameraAgentRuntime", *, interval: float = 5.0,
                 rearm_cooldown: float = 20.0, max_alarms: int = 20,
                 pulse_seconds: float = 60.0,
                 tier0_max_age: float = 30.0,
                 tier0_fallback_every: float = 15.0) -> None:
        self._pulse = pulse_seconds
        # Absolute cap on how old a Tier-0 detection may be and still count as
        # "present now" — a backstop for the per-cycle watermark below, so a
        # loop that stalls for minutes cannot wake up and ring on ancient news.
        self._tier0_max_age = tier0_max_age
        # While Tier-0 is verifiably alive for a camera, run the backstop
        # inference at most this often instead of every cycle. The backstop's
        # own full-frame inference burns seconds of the SAME CPU detect-pipeline
        # needs — measured live: the moment a person appeared, Tier-0's frame
        # latency blew its budget (1.32s vs 0.50s), the load shedder cut its
        # detector regions 8 -> 2, and the pipeline went half-blind exactly when
        # it mattered, publishing nothing. Part of that load was us, polling.
        self._fallback_every = tier0_fallback_every
        self._runtime = runtime
        self._alarms: dict[int, Alarm] = {}
        self._order: list[int] = []
        self._tasks: dict[int, asyncio.Task] = {}
        self._events: list[dict[str, Any]] = []
        self._next_id = 1
        self._next_event_id = 1
        self._interval = interval
        self._rearm = rearm_cooldown
        self._max = max_alarms

    def find_duplicate(self, *, target: str, camera_ids: list[str],
                       after_min: int | None, before_min: int | None,
                       ring: str) -> "Alarm | None":
        """An ACTIVE alarm with the same target, camera set, window and
        level. Create-time dedup: the arm button gives slow feedback on a
        busy box, the natural reaction is clicking again, and without this
        every extra click armed an identical alarm — each its own polling
        loop, and a list where ✕ visibly 'didn't work' because killing one
        left its twins."""
        want = (target.strip().lower(), frozenset(camera_ids),
                after_min, before_min, ring)
        for a in self._alarms.values():
            if a.active and (a.target, frozenset(a.camera_ids),
                             a.after_min, a.before_min, a.ring) == want:
                return a
        return None

    def create(self, *, name: str, target: str, camera_ids: list[str],
               after_min: int | None = None, before_min: int | None = None,
               emergency_contact: str | None = None,
               ring: str = "siren") -> Alarm:
        import time

        if ring not in ("siren", "pulse", "chime", "silent"):
            ring = "siren"
        alarm = Alarm(
            id=self._next_id, name=name.strip() or "Alarm",
            target=target.strip().lower(), camera_ids=list(camera_ids),
            after_min=after_min, before_min=before_min, ring=ring,
            emergency_contact=emergency_contact, created_at=time.time(),
        )
        self._next_id += 1
        self._alarms[alarm.id] = alarm
        self._order.append(alarm.id)
        while len(self._order) > self._max:
            old = self._order.pop(0)
            self.stop(old)
            self._alarms.pop(old, None)
        self._tasks[alarm.id] = spawn_unscoped(self._loop(alarm), name=f"alarm-{alarm.id}")
        logger.info("alarm #%d %r (%s on %s, %s) armed", alarm.id, alarm.name,
                    alarm.target, camera_ids, alarm.window_label())
        return alarm

    def stop(self, alarm_id: int) -> bool:
        alarm = self._alarms.get(alarm_id)
        if not alarm:
            return False
        alarm.active = False
        alarm.triggered = False
        t = self._tasks.pop(alarm_id, None)
        if t:
            t.cancel()
        return True

    def remove(self, alarm_id: int) -> bool:
        """Stop AND forget the alarm. What the UI's ✕ and a spoken
        'stop alarm N' mean: the alarm is gone from the list, not parked
        as an inactive row that lingers until restart."""
        ok = self.stop(alarm_id)
        self._alarms.pop(alarm_id, None)
        if alarm_id in self._order:
            self._order.remove(alarm_id)
        return ok

    def acknowledge(self, alarm_id: int | None = None) -> int:
        """Silence one alarm (or all when id is None). Returns how many."""
        import time

        n = 0
        for aid, alarm in self._alarms.items():
            if alarm_id in (None, aid) and alarm.triggered:
                alarm.triggered = False
                alarm.last_ack = time.time()
                n += 1
        return n

    def stop_all(self) -> None:
        for aid in list(self._alarms):
            self.stop(aid)

    def export(self) -> list[dict[str, Any]]:
        return [{"name": a.name, "target": a.target, "camera_ids": a.camera_ids,
                 "after_min": a.after_min, "before_min": a.before_min,
                 "ring": a.ring}
                for a in self._alarms.values() if a.active]

    def restore(self, specs: list[dict[str, Any]], *, contact_for=None) -> None:
        # Collapse duplicate alarms (same name+target+cameras+window): each is
        # a 5-second detection loop, and a testing session accumulates them.
        seen: set[tuple] = set()
        skipped = 0
        for s in specs or []:
            key = (str(s.get("name") or "").strip().lower(), str(s.get("target")),
                   frozenset(s.get("camera_ids") or []),
                   s.get("after_min"), s.get("before_min"))
            if key in seen:
                skipped += 1
                continue
            seen.add(key)
            try:
                self.create(name=s["name"], target=s["target"], camera_ids=s["camera_ids"],
                            after_min=s.get("after_min"), before_min=s.get("before_min"),
                            ring=str(s.get("ring") or "siren"),
                            emergency_contact=(contact_for(s["name"], s["target"]) if contact_for else None))
            except Exception:  # pragma: no cover
                logger.exception("alarm restore failed for %r", s)
        if skipped:
            logger.info("alarm restore: dropped %d duplicate alarm(s)", skipped)

    def list(self) -> list[dict[str, Any]]:
        return [self._alarms[i].to_dict() for i in self._order if i in self._alarms]

    def events(self) -> list[dict[str, Any]]:
        return list(self._events[-50:])

    def _in_window(self, alarm: Alarm) -> bool:
        if alarm.after_min is None and alarm.before_min is None:
            return True
        import datetime

        now = datetime.datetime.now().time()
        mins = now.hour * 60 + now.minute
        a, b = alarm.after_min, alarm.before_min
        if a is not None and b is not None:
            return (a <= mins < b) if a <= b else (mins >= a or mins < b)
        if a is not None:
            return mins >= a
        return mins < b

    # How many consecutive poll cycles an alarm may yield its own INFERENCE
    # to interactive turns before running it anyway. The yield keeps
    # voice-turn latency snappy on CPU, but UNBOUNDED it silently pauses a
    # safety feature: on a busy box each turn runs tens of seconds, so
    # chained conversation kept alarms unpolled for minutes — the field
    # report was 'armed a siren, walked in, nothing... it fired much later'.
    # 4 skips at the 5s interval bounds worst-case added delay to ~20s.
    #
    # Only the inference yields. The Tier-0 check is a ring-buffer read —
    # microseconds, no model touched — so deferring it bought the user's
    # turn nothing and cost the alarm up to those same 20s. Second field
    # report, verified in the logs: the operator armed an alarm, tested it
    # by TALKING TO THE AGENT, and the ring came >30s after the person did
    # ('yielded 4 cycles' immediately followed by the trigger).
    _MAX_BUSY_SKIPS = 4

    async def _loop(self, alarm: Alarm) -> None:
        busy_skips = 0
        try:
            while alarm.active and not self._runtime._stop_event.is_set():
                if self._in_window(alarm):
                    busy = (self._runtime.interactive_busy()
                            and busy_skips < self._MAX_BUSY_SKIPS)
                    if busy:
                        busy_skips += 1
                    else:
                        if busy_skips >= self._MAX_BUSY_SKIPS:
                            logger.info(
                                "alarm #%d: polling despite an active turn "
                                "(yielded %d cycles — a safety check must "
                                "not wait out a conversation)",
                                alarm.id, busy_skips)
                        busy_skips = 0
                    for cam in alarm.camera_ids:
                        if not alarm.active:
                            break
                        await self._poll(alarm, cam, allow_infer=not busy)
                self._maybe_stand_down(alarm)
                await asyncio.sleep(self._interval)
        except asyncio.CancelledError:  # pragma: no cover
            pass
        except Exception:  # pragma: no cover
            logger.exception("alarm #%d loop crashed", alarm.id)

    def _maybe_stand_down(self, alarm: Alarm, now: float | None = None) -> None:
        """URGENT stands down on its own: a pulse alarm that has rung for
        pulse_seconds auto-acknowledges — loud enough to turn heads, no
        human click required. (CRITICAL sirens never do this.)"""
        if alarm.ring != "pulse" or not alarm.triggered:
            return
        if alarm.last_triggered is None:
            return
        import time as _t
        now = _t.time() if now is None else now
        if now - alarm.last_triggered >= self._pulse:
            alarm.triggered = False
            alarm.last_ack = now
            logger.info("alarm #%d (pulse) stood down", alarm.id)

    def _tier0_says_present(self, alarm: Alarm, cam: str, now: float) -> bool:
        """Is the target on camera per the always-on Tier-0 stream?

        The agent is already subscribed to detect-pipeline's detections, and
        they are strictly better evidence than anything this loop can gather
        for itself: Tier-0 watches every frame at the stream's rate and runs
        the detector on a SQUARE crop around motion, so the object fills the
        model's input. This loop grabs one whole 1920x1080 frame every several
        seconds and lets the adapter squash it to 640x640 — 16:9 crushed 1.78x
        and everything in it shrunk. Measured on this deployment, that is the
        difference between finding a person and returning nothing at all: of
        four people Tier-0 recorded at 0.53-0.66 confidence, the full-frame
        path found two at ~0.28 and missed the other two entirely. Add a
        sampling gap of one look per 8-12s against visits lasting 5-19s and
        people walked through unannounced.

        Only evidence gathered since the last look counts, so a single
        published frame can ring the alarm exactly once, and never later.
        """
        ctx = getattr(self._runtime, "context", None)
        recent = getattr(ctx, "recent_events", None)
        if recent is None:
            return False
        try:
            events = recent(camera_id=cam, window_seconds=self._tier0_max_age)
        except Exception:            # a read of a ring buffer must never
            return False             # take the alarm loop down with it
        # Judged-already, or too old to mean "now". Checked here and not left
        # to the ring's own windowing: whether evidence is current is the
        # safety property of this function, not a collaborator's to guarantee.
        floor_ = max(alarm.last_tier0_at.get(cam, 0.0), now - self._tier0_max_age)
        for ev in events or ():                      # newest first
            if getattr(ev, "adapter", None) != "tier0":
                continue
            seen = float(getattr(ev, "received_at", 0.0) or 0.0)
            if seen <= floor_:
                break        # this and everything older is stale or judged
            tracks = (getattr(ev, "raw", None) or {}).get("tracks") or []
            if not tracks:
                # Tier-0 publishes its GATE decisions — the audit of
                # non-events — on the same adapter and into the same ring as
                # detections, and they carry no tracks. They are also more
                # frequent, so reading only the newest Tier-0 record meant
                # almost always reading an empty one and concluding nobody was
                # there. An empty record is not evidence of absence; skip past
                # it to the last record that actually looked.
                continue
            if any(str(t.get("label") or "").strip().lower() == alarm.target
                   for t in tracks if isinstance(t, dict)):
                alarm.last_tier0_at[cam] = seen
                return True
        return False

    def _tier0_alive(self, cam: str, now: float) -> bool:
        """Has Tier-0 published ANYTHING for this camera recently?

        Liveness, not presence: gate audit records with no tracks count — an
        audit of a non-event is still proof the pipeline is up and watching
        this camera. (A genuinely quiet scene publishes nothing at all, so
        silence stays ambiguous and the backstop stays un-throttled there.)
        """
        ctx = getattr(self._runtime, "context", None)
        recent = getattr(ctx, "recent_events", None)
        if recent is None:
            return False
        try:
            events = recent(camera_id=cam, window_seconds=self._tier0_max_age)
        except Exception:
            return False
        return any(getattr(e, "adapter", None) == "tier0" for e in events or ())

    def _fallback_due(self, alarm: Alarm, cam: str, now: float) -> bool:
        return (now - alarm.last_fallback_at.get(cam, 0.0)) >= self._fallback_every

    async def _poll(self, alarm: Alarm, cam: str, *,
                    allow_infer: bool = True) -> None:
        import time

        now = time.time()
        source = "tier0"
        present = self._tier0_says_present(alarm, cam, now)
        if not present:
            # Tier-0 has nothing to say — no coverage for this camera, the
            # pipeline is down, or it genuinely sees nothing. Fall back to
            # looking ourselves. Kept deliberately as a backstop rather than
            # replaced: a safety feature must not go quiet just because one
            # source did, and Tier-0 publishes nothing at all on a quiet
            # scene, which is indistinguishable from Tier-0 having stopped.
            #
            # But the backstop is not free: its full-frame inference costs
            # seconds of the same CPU detect-pipeline needs. So it yields to
            # an interactive turn (the Tier-0 read above already ran — that
            # part must never wait out a conversation), and while Tier-0 is
            # demonstrably alive for this camera it runs on a throttle
            # instead of every cycle. Measured live: our own polling was part
            # of the load that blew Tier-0's frame budget the moment a person
            # appeared, shedding its detector to near-blindness exactly when
            # it mattered.
            if not allow_infer:
                return
            if self._tier0_alive(cam, now) and not self._fallback_due(alarm, cam, now):
                return
            alarm.last_fallback_at[cam] = now
            try:
                frame = await self._runtime.context.get_frame(cam, allow_pinned=False)
                resp = await self._runtime.detection_client.infer(
                    frame_jpeg=_letterbox_jpeg(frame))
            except Exception as exc:
                logger.info("alarm #%d: poll of %s failed (%s)", alarm.id, cam, exc)
                return
            detections = (resp.get("result") or {}).get("detections") or []
            present = self._runtime.monitors._count_target(
                detections, alarm.target) > 0
            source = "poll"
            now = time.time()        # the inference above is not instant
        if not present:
            return
        if alarm.ring in ("siren", "pulse"):
            # Latching: siren rings until a human acknowledges; pulse
            # stands down on its own (the loop auto-acks it after
            # pulse_seconds). Re-arm cooldown runs from the ack.
            if alarm.triggered or (now - alarm.last_ack) < self._rearm:
                return
            alarm.triggered = True
        else:
            # chime / silent: one EVENT per re-arm window, never a latch —
            # the cooldown anchors on the last firing (nothing to ack).
            anchor = max(alarm.last_ack, alarm.last_triggered or 0.0)
            if (now - anchor) < self._rearm:
                return
        alarm.last_triggered = now
        alarm.trigger_count += 1
        # The event carries WHEN THE PERSON WAS SEEN, not when the loop got
        # around to ringing. A Tier-0 ring can lag its evidence by a few
        # seconds (track confirmation + the poll interval), and the activity
        # click seeks the recording to this timestamp — anchored at ring time
        # it landed on a frame the person had already left, which read as
        # "the alarm fired on nothing". Cooldown/re-arm mechanics above stay
        # on ``now``: those govern the RINGING, not the sighting.
        seen_ts = alarm.last_tier0_at.get(cam, now) if source == "tier0" else now
        text = f"{alarm.name}: {alarm.target} detected on {cam}"
        if alarm.emergency_contact:
            text += f" (would alert {alarm.emergency_contact})"
        self._events.append({
            "id": self._next_event_id, "alarm_id": alarm.id, "name": alarm.name,
            "text": text, "camera": cam, "ts": seen_ts, "ring": alarm.ring,
            "emergency_contact": alarm.emergency_contact,
        })
        self._next_event_id += 1
        logger.warning("ALARM #%d TRIGGERED (%s, via %s): %s",
                       alarm.id, alarm.ring, source, text)
        self._runtime.notifier.fire({
            "type": "alarm", "title": alarm.name, "text": text,
            "camera": cam, "ts": seen_ts,
            "severity": "critical" if alarm.ring == "siren" else "medium",
        })


def _create_alarm_tool(camera_enum_all: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": "create_alarm",
            "description": (
                "Arm a high-severity ALARM that RINGS when something appears, "
                "optionally only within a time window. Use for 'sound a fire "
                "alarm if you see fire', 'alarm if a person is seen after 6pm', "
                "'alert me loudly if a car enters at night'. Different from a "
                "monitor: a 'siren' alarm rings until acknowledged."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Short alarm name, e.g. 'Fire', 'After-hours intrusion'."},
                    "target": {"type": "string", "description": "What triggers it, e.g. 'fire', 'person', 'smoke'."},
                    "camera_id": {"type": "string", "enum": camera_enum_all, "description": "A camera id, or 'all'."},
                    "camera_ids": {"type": "array", "items": {"type": "string", "enum": camera_enum_all}},
                    "after": {"type": "string", "description": "Only active after this time of day, in the SITE's local time. 24h 'HH:MM' preferred (e.g. '18:00' for after 6pm; '12:10' for after 12:10 pm); '12:10 pm' style also accepted. The window repeats daily."},
                    "before": {"type": "string", "description": "Only active BEFORE this time of day (site-local; 24h 'HH:MM' preferred): 'before 6am' is before='06:00', never after. With 'after' later than 'before' the window wraps midnight."},
                    "ring": {"type": "string",
                             "enum": ["siren", "pulse", "chime", "silent"],
                             "description": "How it announces. 'siren' rings until "
                                            "silenced — fire/smoke/gas, dangerous animals, "
                                            "break-in-grade threats. 'pulse' is loud for a "
                                            "minute then stands down — urgent, not "
                                            "evacuation. 'chime' dings once — visitors, "
                                            "deliveries, vehicles. 'silent' = notifications "
                                            "only. If the user explicitly asks it to RING, "
                                            "sound loudly, or wake them, choose 'siren' (or "
                                            "'pulse') — do not let a quiet default swallow "
                                            "an explicit request to be alerted out loud. "
                                            "Omit only when the user expressed no loudness."},
                },
                "required": ["name", "target", "camera_id"],
            },
        },
    }


def _stop_alarm_tool() -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": "stop_alarm",
            "description": ("Disarm (remove) an alarm, or silence a ringing one. Give alarm_id when "
                            "the user named a number; otherwise leave it out — the alarm just set "
                            "up, the only one, or all of them ('remove the alarms') is understood."),
            "parameters": {
                "type": "object",
                "properties": {
                    "alarm_id": {"type": "integer", "description": "Only when the user said a number."},
                    "action": {"type": "string", "enum": ["disarm", "silence"],
                               "description": "'silence' stops the current ring but keeps the alarm armed; 'disarm' removes it."},
                },
                "required": [],
            },
        },
    }


# ── External notifications (webhook fan-out) ──────────────────────────


class Notifier:
    """Fans alarm/watch events out to configured webhook URLs so alerts
    reach the operator when the browser tab is closed. Best-effort and
    non-blocking — failures are logged, never raised into the poll loops.

    The payload includes both ``text`` (Slack) and ``content`` (Discord)
    plus structured fields, so it works with Slack/Discord/Teams incoming
    webhooks, n8n/Home Assistant, and custom JSON consumers unchanged."""

    def __init__(self, runtime: "CameraAgentRuntime", *, webhooks=None, events=None,
                 apprise_urls=None) -> None:
        self._runtime = runtime
        self._webhooks = list(webhooks or [])
        self._events = set(events or ("alarm", "notify"))
        self._client = None
        self._deliveries: list[dict[str, Any]] = []
        # Apprise: 100+ services (mailto:// tgram:// ntfy:// pover:// …)
        # through one OPTIONAL dependency. URLs are held either way; the
        # library import is lazy so an unconfigured or undeployed apprise
        # never costs anything.
        self._apprise_urls = list(apprise_urls or [])
        self._apprise = None
        self._apprise_active = 0   # URLs the client actually accepted
        self._apprise_warned = False

    @property
    def enabled(self) -> bool:
        return bool(self._webhooks or self._apprise_urls)

    def _apprise_client(self):
        """Lazy optional import. None (with ONE warning) when the package
        isn't installed — configured Apprise URLs then no-op instead of
        taking the agent down. Invalid URLs are dropped at add() time;
        only the scheme is logged (Apprise URLs embed tokens)."""
        if not self._apprise_urls:
            return None
        if self._apprise is None:
            try:
                import apprise
            except ImportError:
                if not self._apprise_warned:
                    self._apprise_warned = True
                    logger.warning(
                        "notify: %d Apprise URL(s) configured but the "
                        "'apprise' package is not installed — "
                        "pip install apprise to activate them",
                        len(self._apprise_urls))
                return None
            client = apprise.Apprise()
            added = 0
            for url in self._apprise_urls:
                if client.add(url):
                    added += 1
                else:
                    scheme = str(url).split("://", 1)[0]
                    logger.warning("notify: invalid Apprise URL ignored "
                                   "(scheme %r)", scheme)
            self._apprise_active = added
            self._apprise = client
        return self._apprise

    def _http(self):
        import httpx

        if self._client is None:
            self._client = httpx.AsyncClient(timeout=8.0, trust_env=False)
        return self._client

    def _format(self, event: dict[str, Any]) -> dict[str, Any]:
        title = str(event.get("title") or "OpenNVR alert")
        detail = str(event.get("text") or "")
        body = f"{title}: {detail}" if detail else title
        payload = {
            "text": body, "content": body,  # Slack / Discord
            "type": event.get("type"), "title": title, "detail": detail,
            "camera": event.get("camera"), "severity": event.get("severity"),
            "ts": event.get("ts"), "agent": self._runtime.agent_name,
        }
        # App-alert relay labels its source (``app:<id>``) so a webhook
        # consumer can tell "the PPE app flagged a violation" apart from the
        # agent's own watches. Only present for relayed app alerts.
        source = event.get("source")
        if source:
            payload["source"] = source
        # Tap-to-open: a phone push should land ON the camera's screen.
        base = getattr(self._runtime.cfg, "agent_public_url", None)
        cam = event.get("camera")
        if base and cam:
            payload["link"] = f"{str(base).rstrip('/')}/demo/camera/{cam}"
        return payload

    async def send(self, event: dict[str, Any]) -> int:
        kind = event.get("type")
        if kind != "test" and kind not in self._events:
            return 0
        payload = self._format(event)
        ok = 0
        for url in self._webhooks:
            try:
                resp = await self._http().post(url, json=payload)
                if resp.status_code < 400:
                    ok += 1
                else:
                    logger.warning("notify: %s returned HTTP %s", url, resp.status_code)
            except Exception as exc:
                logger.warning("notify: delivery to %s failed: %s", url, exc)
        # Apprise fan-out (email/Telegram/ntfy/…). The library is sync
        # blocking I/O, so it runs on a worker thread — the poll loops and
        # the chat never wait on an SMTP handshake. Group-level result:
        # apprise reports one bool for the batch.
        client = self._apprise_client()
        if client is not None:
            try:
                sent = await asyncio.to_thread(
                    client.notify,
                    title=payload["title"],
                    body=payload["detail"] or payload["title"],
                )
                if sent:
                    # Only URLs the client ACCEPTED count as delivered —
                    # invalid ones were dropped at add() time and reporting
                    # them ok would fake the operator's delivery-health view.
                    ok += self._apprise_active
                else:
                    logger.warning("notify: apprise delivery failed "
                                   "(%d URL(s))", self._apprise_active)
            except Exception as exc:
                logger.warning("notify: apprise delivery errored: %s", exc)
        import time as _t

        self._deliveries.append({"type": kind, "title": payload["title"],
                                 "ok": ok,
                                 "channels": len(self._webhooks) + len(self._apprise_urls),
                                 "ts": _t.time()})
        del self._deliveries[:-50]
        return ok

    def fire(self, event: dict[str, Any]) -> None:
        """Fire-and-forget from sync/poll contexts (never blocks)."""
        if not self.enabled:
            return
        try:
            asyncio.create_task(self.send(event))
        except RuntimeError:  # pragma: no cover - no running loop
            pass

    def status(self) -> dict[str, Any]:
        return {"enabled": self.enabled,
                "channels": len(self._webhooks) + len(self._apprise_urls),
                "webhooks": len(self._webhooks),
                "apprise": len(self._apprise_urls),
                "events": sorted(self._events), "recent": self._deliveries[-20:]}


# ── Scheduled recurring reports ────────────────────────────────────────


@dataclass
class ReportSchedule:
    """A recurring summary: at a daily time or every N minutes, the agent
    runs ``query`` (a normal tool-grounded turn) and delivers the result."""

    id: int
    name: str
    query: str
    at_min: int | None = None       # daily, minutes since midnight
    every_minutes: int | None = None
    active: bool = True
    created_at: float = 0.0
    last_run: float | None = None
    last_result: str | None = None
    run_count: int = 0

    def schedule_label(self) -> str:
        if self.every_minutes:
            return f"every {self.every_minutes} min"
        if self.at_min is not None:
            return f"daily at {self.at_min // 60:02d}:{self.at_min % 60:02d}"
        return "manual"

    def due(self, now=None) -> bool:
        import datetime

        now = now or datetime.datetime.now()
        nowts = now.timestamp()
        if self.every_minutes:
            return self.last_run is None or (nowts - self.last_run) >= self.every_minutes * 60
        if self.at_min is not None:
            sched = now.replace(hour=self.at_min // 60, minute=self.at_min % 60,
                                second=0, microsecond=0)
            if now < sched:
                return False
            return self.last_run is None or self.last_run < sched.timestamp()
        return False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "name": self.name, "query": self.query,
            "schedule": self.schedule_label(), "active": self.active,
            "last_run": self.last_run, "last_result": self.last_result,
            "run_count": self.run_count, "created_at": self.created_at,
        }


def scene_report_query(query: str, runtime: Any) -> str:
    """The question a scheduled report actually asks the agent.

    "Every hour tell me what you see" means a look at every camera, not
    the people count the history tools default to (Ventuno Q, 2026-11-09:
    an hourly "what you see" report came back as person visits only). A
    query that asks to see or describe and names no detectable thing is
    turned into an explicit scene round: describe each camera now, then
    the visits since the last run. Anything else runs as written.
    """
    import router as _router

    q = (query or "").strip()
    if not q:
        return q
    names_object = bool(_router._DETECTION_RE.search(q))
    # Only an explicit ask to SEE the cameras ("what you see", "what's
    # happening", "describe the view") — not any descriptive word:
    # "summarize overnight activity" is a history summary and runs as is.
    scene_words = bool(_router._GENERIC_SEE_RE.search(q)
                       or re.search(r"\b(what (?:you|the cameras?) (?:can )?sees?|what you can see"
                                    r"|what(?: is|'?s) (?:happening|going on)|what the cameras? shows?"
                                    r"|describe (?:the |each |every )?(?:cameras?|scene|view|room|picture)"
                                    r"|look at (?:the |each |every |all )?cameras?|the (?:scene|view) (?:on|from|of))\b", q, re.I))
    if names_object or not scene_words:
        return q
    cams = [c.camera_id for c in runtime.visible_cameras()] if hasattr(runtime, "visible_cameras") else []
    where = ", ".join(cams) if cams else "every camera"
    return (f"Scene report. Look at each camera now ({where}) with describe_camera and say in one "
            f"sentence per camera what it shows. Then, if any visits were recorded in the last hour, "
            f"say how many and of what. Nothing else. The request was: {q}")


class ReportScheduler:
    """Runs recurring reports. One background loop ticks every
    ``check_interval`` and runs any schedule that's due. Each report is a
    tool-grounded turn over ``query`` (with the agent-control tools removed),
    delivered to chat, the notifier, and the recent-reports list."""

    def __init__(self, runtime: "CameraAgentRuntime", *, check_interval: float = 30.0,
                 max_schedules: int = 20) -> None:
        self._runtime = runtime
        self._schedules: dict[int, ReportSchedule] = {}
        self._order: list[int] = []
        self._reports: list[dict[str, Any]] = []
        self._next_id = 1
        self._next_report_id = 1
        self._check_interval = check_interval
        self._max = max_schedules
        self._task: asyncio.Task | None = None

    def create(self, *, name: str, query: str, at_min: int | None = None,
               every_minutes: int | None = None) -> ReportSchedule:
        import time

        if at_min is None and not every_minutes:
            at_min = 8 * 60  # sensible default: 08:00 daily
        sched = ReportSchedule(id=self._next_id, name=name.strip() or "Report",
                               query=query.strip(), at_min=at_min,
                               every_minutes=every_minutes, created_at=time.time())
        self._next_id += 1
        self._schedules[sched.id] = sched
        self._order.append(sched.id)
        while len(self._order) > self._max:
            old = self._order.pop(0)
            self._schedules.pop(old, None)
        logger.info("report #%d %r scheduled (%s)", sched.id, sched.name, sched.schedule_label())
        return sched

    def find_duplicate(self, *, query: str, at_min: int | None,
                       every_minutes: int | None) -> "ReportSchedule | None":
        """An ACTIVE schedule with the same query and cadence — a
        duplicated report fires twice per slot into the feed and every
        alert channel."""
        want = (query.strip().lower(), at_min, every_minutes)
        for r in self._schedules.values():
            if r.active and (r.query.strip().lower(), r.at_min,
                             r.every_minutes) == want:
                return r
        return None

    def remove(self, report_id: int) -> bool:
        """Stop AND forget (the UI's ✕ / a spoken cancel)."""
        ok = self.stop(report_id)
        self._schedules.pop(report_id, None)
        if report_id in self._order:
            self._order.remove(report_id)
        return ok

    def stop(self, report_id: int) -> bool:
        sched = self._schedules.get(report_id)
        if not sched:
            return False
        sched.active = False
        return True

    def list(self) -> list[dict[str, Any]]:
        return [self._schedules[i].to_dict() for i in self._order if i in self._schedules]

    def export(self) -> list[dict[str, Any]]:
        return [{"name": s.name, "query": s.query, "at_min": s.at_min,
                 "every_minutes": s.every_minutes}
                for s in self._schedules.values() if s.active]

    def restore(self, specs: list[dict[str, Any]]) -> None:
        # Collapse duplicate schedules so a pile-up doesn't fan out repeated
        # (and identically-timed) report runs.
        seen: set[tuple] = set()
        skipped = 0
        for s in specs or []:
            key = (str(s.get("name") or "").strip().lower(), str(s.get("query")),
                   s.get("at_min"), s.get("every_minutes"))
            if key in seen:
                skipped += 1
                continue
            seen.add(key)
            try:
                self.create(name=s["name"], query=s["query"],
                            at_min=s.get("at_min"), every_minutes=s.get("every_minutes"))
            except Exception:  # pragma: no cover
                logger.exception("report restore failed for %r", s)
        if skipped:
            logger.info("report restore: dropped %d duplicate schedule(s)", skipped)

    def reports(self) -> list[dict[str, Any]]:
        return list(self._reports[-20:])

    def get(self, report_id: int) -> ReportSchedule | None:
        return self._schedules.get(report_id)

    async def run_now(self, report_id: int) -> str | None:
        sched = self._schedules.get(report_id)
        if not sched:
            return None
        return await self._run(sched)

    async def _run(self, sched: ReportSchedule) -> str:
        import time

        sched.last_run = time.time()
        sched.run_count += 1
        try:
            result = await _run_conversation_turn(
                self._runtime, [], scene_report_query(sched.query, self._runtime),
                tool_definitions=self._runtime.background_tool_definitions,
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.exception("report #%d failed", sched.id)
            result = f"(report failed: {exc})"
        sched.last_result = result
        self._reports.append({"id": self._next_report_id, "schedule_id": sched.id,
                              "name": sched.name, "text": result, "ts": sched.last_run})
        self._next_report_id += 1
        del self._reports[:-50]
        self._runtime.notifier.fire({"type": "report", "title": sched.name,
                                     "text": result, "severity": "info", "ts": sched.last_run})
        logger.info("report #%d ran: %.80s", sched.id, result)
        return result

    def start(self) -> None:
        if self._task is None:
            self._task = spawn_unscoped(self._loop(), name="report-scheduler")

    def stop_all(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        try:
            while not self._runtime._stop_event.is_set():
                for sid in list(self._schedules):
                    s = self._schedules.get(sid)
                    if s and s.active and s.due():
                        await self._run(s)
                await asyncio.sleep(self._check_interval)
        except asyncio.CancelledError:  # pragma: no cover
            pass
        except Exception:  # pragma: no cover
            logger.exception("report scheduler loop crashed")


#: Example phrasings in the create_report schema. A small model copies
#: one as the query ("what the cameras saw overnight" for "every hour tell
#: me what you see"); the handler then uses the question instead.
_SCHEMA_EXAMPLE_QUERIES = frozenset({"what the cameras saw overnight", "overnight activity"})


def _create_report_tool() -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": "create_report",
            "description": (
                "Schedule a RECURRING summary report. Use for 'every morning "
                "summarize overnight activity', 'give me a daily 7am rundown', "
                "'every hour tell me how many people came by', 'every hour tell me "
                "what you see' (a look at every camera). Provide a short "
                "name and the query to summarize; set 'at' (HH:MM, daily) or "
                "'every_minutes'."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Short report name, e.g. 'Morning rundown'."},
                    "query": {"type": "string", "description": "What to summarize, e.g. 'what the cameras saw overnight'."},
                    "at": {"type": "string", "description": "Daily run time, 24h 'HH:MM' (e.g. '07:00')."},
                    "every_minutes": {"type": "integer", "description": "Or run every N minutes instead of a daily time."},
                },
                "required": ["name", "query"],
            },
        },
    }


def _stop_report_tool() -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": "stop_report",
            "description": ("Cancel a scheduled report. Give report_id when the user named a number; "
                            "otherwise leave it out — the report just set up, the only one, or all of "
                            "them is understood."),
            "parameters": {
                "type": "object",
                "properties": {"report_id": {"type": "integer", "description": "Only when the user said a number."}},
                "required": [],
            },
        },
    }


# ── Watchlist / face management ────────────────────────────────────────


class FaceClient:
    """Thin client for the recognition adapter's faces REST API
    (enroll / list / forget known people). The exact wire shape is
    documented in FACES.md; adjust if your adapter version differs."""

    def __init__(self, *, url: str, token: str | None = None, timeout_seconds: float = 30.0) -> None:
        self._base = url.rstrip("/")
        self._token = token
        self._timeout = timeout_seconds
        self._http = None

    def _client(self):
        import httpx

        if self._http is None:
            self._http = httpx.AsyncClient(timeout=self._timeout, trust_env=False)
        return self._http

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self._token:
            h["X-Internal-Api-Key"] = self._token
        return h

    async def enroll(self, *, name: str, frame_jpeg: bytes, category: str = "known") -> dict[str, Any]:
        body = {"name": name, "category": category,
                "frame_b64": base64.b64encode(frame_jpeg).decode("ascii")}
        resp = await self._client().post(f"{self._base}/faces", json=body, headers=self._headers())
        resp.raise_for_status()
        return resp.json()

    async def list_people(self) -> list[dict[str, Any]]:
        resp = await self._client().get(f"{self._base}/faces", headers=self._headers())
        resp.raise_for_status()
        data = resp.json()
        return data.get("people") or data.get("faces") or (data if isinstance(data, list) else [])

    async def forget(self, name: str) -> dict[str, Any]:
        from urllib.parse import quote

        resp = await self._client().delete(f"{self._base}/faces/{quote(name)}", headers=self._headers())
        resp.raise_for_status()
        return resp.json() if resp.content else {"ok": True}

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None


def _enroll_face_tool(camera_enum_all: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": "enroll_face",
            "description": (
                "Add a person to the watchlist by capturing their face from a "
                "camera right now. Use for 'remember this person as Mom', "
                "'enroll the person at the door as Alex'."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "The person's name."},
                    "camera_id": {"type": "string", "enum": camera_enum_all,
                                  "description": "Camera to capture the face from."},
                    "category": {"type": "string",
                                 "description": "Optional group, e.g. 'family', 'staff', 'blocked'."},
                },
                "required": ["name", "camera_id"],
            },
        },
    }


def _list_people_tool() -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": "list_people",
            "description": "List the people currently enrolled in the watchlist.",
            "parameters": {"type": "object", "properties": {}},
        },
    }


def _forget_face_tool() -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": "forget_face",
            "description": "Remove a person from the watchlist by name.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
        },
    }


def _create_background_task_tool() -> dict[str, Any]:
    """OpenAI/Ollama function schema for the agent's background-task tool."""
    return {
        "type": "function",
        "function": {
            "name": "create_background_task",
            "description": (
                "Queue a long-running investigation that may take a while, "
                "such as searching recorded footage for a past event. Use this "
                "for questions about the RECORDED PAST (earlier, yesterday, a "
                "specific past time). Returns immediately; the answer is "
                "delivered to the user when the task finishes."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": (
                            "Short natural-language description of what to look "
                            "for, e.g. 'a person in a red shirt on the porch "
                            "around 3am two days ago'."
                        ),
                    }
                },
                "required": ["query"],
            },
        },
    }


# ── App door tools (read-only orchestration of installed catalog apps) ──
# The agent discovers container apps it can't import and RELAYS their state.
# These tools READ ONLY — there is deliberately no enable/disable/configure
# tool (those stay operator actions; the agent guides). Gated behind the
# "apps" skill, which requires opennvr_api_url to be configured.


def _list_apps_tool() -> dict[str, Any]:
    """Function schema for listing the installed + enabled catalog apps."""
    return {
        "type": "function",
        "function": {
            "name": "list_apps",
            "description": (
                "List the OpenNVR catalog apps installed and ENABLED on this "
                "system (loitering detection, occupancy counting, PPE, etc.). "
                "Use to answer 'what apps are running?', 'do I have a loitering "
                "detector?', 'what can this system watch for automatically?'. "
                "Returns each app's id, name, summary, category, and what it "
                "emits (alert types). Read-only: you can report what's "
                "installed, but you CANNOT enable, disable, or configure an "
                "app — that's an operator action in the app catalog."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    }


def _app_status_tool() -> dict[str, Any]:
    """Function schema for reading one installed app's live state/health."""
    return {
        "type": "function",
        "function": {
            "name": "app_status",
            "description": (
                "Get the live state and health of one installed OpenNVR app by "
                "its id (from list_apps). Use for 'is the loitering detector "
                "healthy?', 'what is the occupancy app seeing right now?'. "
                "Returns the app's reported health + state. Read-only — you "
                "report status, you do not change the app's configuration."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "app_id": {
                        "type": "string",
                        "description": (
                            "The app's id as returned by list_apps, e.g. "
                            "'loitering-detection'."
                        ),
                    }
                },
                "required": ["app_id"],
            },
        },
    }


def _recent_app_alerts_tool() -> dict[str, Any]:
    """Function schema for the app-door ALERT RELAY read side: recent
    alerts fired by installed catalog apps, off the bus."""
    return {
        "type": "function",
        "function": {
            "name": "recent_app_alerts",
            "description": (
                "Look back at recent ALERTS fired by installed OpenNVR catalog "
                "apps (loitering, PPE violations, occupancy limits, etc.). Use "
                "for 'any alerts from my apps?', 'did the PPE app flag anything?', "
                "'has the loitering detector gone off?'. Returns alerts "
                "newest-first with the app, camera, severity, and what fired. "
                "Read-only: you RELAY what an app reported — you cannot arm, "
                "silence, or reconfigure the app."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "app_id": {
                        "type": "string",
                        "description": (
                            "Optional: filter to one app's alerts by its id "
                            "(from list_apps), e.g. 'ppe-detection'. Omit for "
                            "alerts from all apps."
                        ),
                    },
                    "window_seconds": {
                        "type": "number",
                        "description": (
                            "How far back, in SECONDS (60=1min, 3600=1hr). "
                            "Defaults to 3600 (the last hour)."
                        ),
                    },
                },
            },
        },
    }


def _list_standing_tool() -> dict[str, Any]:
    """Function schema for listing what the agent has standing: alarms,
    watches (monitors) and scheduled reports — read-only."""
    return {
        "type": "function",
        "function": {
            "name": "list_standing",
            "description": (
                "List what is currently set up in this agent: the armed "
                "ALARMS, the standing WATCHES (monitors) and the scheduled "
                "REPORTS, each with its number, what it watches for, which "
                "cameras, and its schedule or time window. Use for 'what "
                "alarms do I have?', 'what are you watching for?', 'which "
                "reports are scheduled?', 'what have I set up?'. Read-only: "
                "to change one, use the stop_* or create_* tools."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": ["all", "alarm", "monitor", "report"],
                        "description": "Which list; 'all' (default) for everything.",
                    },
                },
            },
        },
    }


def _system_status_tool() -> dict[str, Any]:
    """Function schema for the system health read: core's view of each
    camera's connectivity and recording, and the recording disk."""
    return {
        "type": "function",
        "function": {
            "name": "system_status",
            "description": (
                "Check the SYSTEM, not the scene: which cameras are online "
                "or offline, whether each is actually recording (recording, "
                "stalled, never recorded, turned off), and how much space the "
                "recording disk has left against its purge floor. Use for "
                "'is everything okay?', 'is any camera offline?', 'is the "
                "gate recording?', 'how much disk space is left?', 'are you "
                "working?'. Read-only. For what a camera SEES use "
                "describe_camera or detect_objects instead."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "camera_id": {
                        "type": "string",
                        "description": (
                            "Optional: report on one camera only. Omit for "
                            "the whole system."
                        ),
                    },
                },
            },
        },
    }


def _show_camera_tool(camera_ids: list[str]) -> dict[str, Any]:
    """Function schema for switching the page's live view to a camera."""
    return {
        "type": "function",
        "function": {
            "name": "show_camera",
            "description": (
                "Put ONE camera's live view on the user's screen. Use when "
                "the user asks to SEE a camera — 'show me the gate', 'open "
                "the front door camera', 'switch to the yard' — and does NOT "
                "ask what is in it. It only changes the view; it does not "
                "look at the picture. For 'what do you see at the gate' use "
                "describe_camera instead."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "camera_id": {
                        "type": "string",
                        "enum": [c for c in camera_ids if c != "all"],
                        "description": "The camera to show.",
                    },
                },
                "required": ["camera_id"],
            },
        },
    }


def load_config(path: str | Path) -> AppConfig:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise SystemExit(f"config file {path} did not parse to a dict")

    for required in ("kaic_url", "kaic_api_key"):
        if not raw.get(required):
            raise SystemExit(f"config: {required} is required")
    _auth_mode = str(raw.get("auth_mode") or "none").strip().lower()
    if _auth_mode not in ("none", "opennvr"):
        raise SystemExit("config: auth_mode must be 'none' or 'opennvr'")
    if _auth_mode == "opennvr" and not (raw.get("opennvr_api_url") or raw.get("opennvr_base_url")):
        raise SystemExit("config: auth_mode 'opennvr' requires opennvr_api_url "
                         "(the server that validates tokens)")

    if raw.get("footage_index_path"):
        # Retired with footage-search 2.0.0, which deleted the SQLite
        # index this pointed at. Nothing writes that file any more, so
        # the agent would be reading whatever happened to be true on the
        # day of the upgrade — and reading it during an outage, when
        # nobody is positioned to notice the dates are months old. A
        # stale answer presented as a current one is worse than no
        # answer, so the key is ignored rather than honoured, and said
        # out loud rather than ignored silently.
        logger.warning(
            "config: footage_index_path (%s) is no longer used. "
            "footage-search 2.0.0 deleted the index it read; footage "
            "search is answered from the OpenNVR event store "
            "(opennvr_api_url). Remove the key.",
            raw["footage_index_path"])

    _tls_cert = str(raw.get("tls_certfile") or "").strip() or None
    _tls_key = str(raw.get("tls_keyfile") or "").strip() or None
    if bool(_tls_cert) != bool(_tls_key):
        raise SystemExit("config: tls_certfile and tls_keyfile must be set together")
    if _tls_cert and not (Path(_tls_cert).is_file() and Path(_tls_key).is_file()):
        raise SystemExit(f"config: TLS cert/key not found: {_tls_cert} / {_tls_key}")
    _listen_host = str(raw.get("listen_host") or raw.get("host") or "127.0.0.1")
    if _auth_mode == "none" and _listen_host not in ("127.0.0.1", "localhost", "::1"):
        logger.warning(
            "config: auth_mode is 'none' but the agent listens on %s — every "
            "device that can reach this port can query your cameras. Set "
            "auth_mode: opennvr for any non-loopback deployment.", _listen_host)

    cameras_raw = raw.get("cameras") or []
    cameras: list[CameraSpec] = []
    for entry in cameras_raw:
        if not isinstance(entry, dict):
            raise SystemExit("config: each camera must be a mapping")
        cam_id = entry.get("camera_id")
        url = entry.get("frame_url")
        if not cam_id or not url:
            raise SystemExit("config: camera entries need camera_id + frame_url")
        _oid = entry.get("opennvr_camera_id")
        cameras.append(CameraSpec(
            camera_id=str(cam_id),
            frame_url=str(url),
            role=str(entry.get("role") or "(no role configured)"),
            opennvr_camera_id=int(_oid) if _oid is not None else None,
        ))
    if not cameras and raw.get("auto_discover_cameras"):
        # Run on whatever hardware we're already on — laptop webcam, USB/Pi
        # camera, drone /dev/video node. No camera provisioning required.
        discovered = discover_local_cameras(
            all_devices=bool(raw.get("auto_discover_all"))
        )
        cameras = [
            CameraSpec(camera_id=cid, frame_url=url, role="local onboard camera")
            for cid, url in discovered
        ]
        logger.info(
            "auto-discovered %d local camera(s): %s",
            len(cameras), ", ".join(f"{c.camera_id}({c.frame_url})" for c in cameras),
        )
    cameras_source = "config"
    if not cameras and raw.get("opennvr_cameras_url"):
        cameras = _load_opennvr_cameras(
            url=str(raw["opennvr_cameras_url"]),
            api_key=str(raw.get("opennvr_api_key") or raw.get("kaic_api_key") or ""),
        )
        cameras_source = "opennvr"
    # An empty camera list is allowed. The agent still serves the /demo
    # page and runs the full voice loop; vision tools simply report that
    # no cameras are configured until the operator adds some (the Docker
    # install ships ``cameras: []`` so the stack comes up cleanly before
    # any RTSP source is wired). Each entry that IS supplied is still
    # validated above.
    if not cameras:
        logger.warning(
            "config: no cameras configured — the agent will serve the demo "
            "and voice loop, but vision tools will report no cameras until "
            "you add some under 'cameras:' in the config."
        )

    def _str(key: str, default: str) -> str:
        val = raw.get(key, default)
        return str(val) if val is not None else default

    def _float(key: str, default: float) -> float:
        try:
            return float(raw.get(key, default))
        except (TypeError, ValueError):
            raise SystemExit(f"config: {key} must be a number; got {raw.get(key)!r}")

    def _truthy(value: Any, default: bool) -> bool:
        if value is None or value == "":
            return default
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() not in ("0", "false", "no", "off")

    def _int(key: str, default: int) -> int:
        try:
            return int(raw.get(key, default))
        except (TypeError, ValueError):
            raise SystemExit(f"config: {key} must be an integer; got {raw.get(key)!r}")

    # Note if the operator set a custom name — only relevant if they also turn on
    # the optional wake word, whose reliability depends on STT transcribing the
    # name consistently (an unusual name is often mis-heard).
    _name = str(raw.get("agent_name") or DEFAULT_AGENT_NAME).strip() or DEFAULT_AGENT_NAME
    if _name.lower() != DEFAULT_AGENT_NAME.lower():
        logger.info(
            "agent_name set to %r. If you enable the wake word, pick a name STT "
            "transcribes reliably and add the spellings it emits to wake_words "
            "(watch the 'wake score' log line while testing).", _name)

    # Single-base-URL ergonomics: when opennvr_base_url is set, DERIVE any unset
    # sibling that points at the same deployment (opennvr_api_url, opennvr_ui_url)
    # from it. Explicit per-field values always win — the base only fills blanks.
    # kaic_url and nats_inference_url are intentionally NOT derived (separate
    # services / ports); the relationship is documented on AppConfig.
    _base = raw.get("opennvr_base_url")
    _base = str(_base).rstrip("/") if _base else None
    _opennvr_api_url = raw.get("opennvr_api_url") or _base
    _opennvr_ui_url = raw.get("opennvr_ui_url") or _base

    return AppConfig(
        kaic_url=str(raw["kaic_url"]),
        kaic_api_key=str(raw["kaic_api_key"]),
        opennvr_base_url=_base,
        bestframe_base_url=(_str("bestframe_base_url", "") or None),
        detection_adapter=_str("detection_adapter", "yolov8"),
        recognition_adapter=_str("recognition_adapter", "insightface"),
        caption_adapter=_str("caption_adapter", "blip"),
        whisper_url=_str("whisper_url", "http://127.0.0.1:9003"),
        whisper_token=_str("whisper_token", ""),
        stt_noise_filter=bool(raw.get("stt_noise_filter", True)),
        wake_word_required=bool(raw.get("wake_word_required", True)),
        wake_words=(list(raw["wake_words"])
                    if isinstance(raw.get("wake_words"), list) else None),
        wake_fuzzy=float(raw.get("wake_fuzzy", 0.85)),
        wake_require_prefix=bool(raw.get("wake_require_prefix", True)),
        ollama_url=_str("ollama_url", "http://127.0.0.1:9004"),
        ollama_token=_str("ollama_token", ""),
        llm_provider=_str("llm_provider", "ollama"),
        llm_base_url=raw.get("llm_base_url"),
        llm_api_key=raw.get("llm_api_key"),
        llm_think=(None if raw.get("llm_think") is None else bool(raw.get("llm_think"))),
        llm_num_threads=(int(raw["llm_num_threads"]) if raw.get("llm_num_threads") else None),
        llm_num_ctx=int(raw.get("llm_num_ctx") or 4096),
        llm_window_tokens=int(raw.get("llm_window_tokens") or 0),
        llm_fallback_url=(str(raw.get("llm_fallback_url")).strip() or None) if raw.get("llm_fallback_url") else None,
        llm_fallback_model=_str("llm_fallback_model", "granite4:micro"),
        llm_keep_alive=(raw["llm_keep_alive"] if raw.get("llm_keep_alive") is not None else -1),
        llm_prewarm=_truthy(raw.get("llm_prewarm"), True),
        piper_url=_str("piper_url", "http://127.0.0.1:9001"),
        piper_token=_str("piper_token", ""),
        piper_voice=_str("piper_voice", os.environ.get("PIPER_VOICE", "")),
        llm_model=_str("llm_model", "granite4:micro"),
        llm_temperature=_float("llm_temperature", 0.4),
        llm_max_tokens=_int("llm_max_tokens", 256),
        vad_confidence=_float("vad_confidence", 0.55),
        vad_start_secs=_float("vad_start_secs", 0.15),
        vad_stop_secs=_float("vad_stop_secs", 0.2),
        vad_min_volume=_float("vad_min_volume", 0.08),
        stt_trailing_silence_secs=_float("stt_trailing_silence_secs", 0.5),
        turn_stop_secs=_float("turn_stop_secs", 1.0),
        turn_max_secs=_float("turn_max_secs", 8.0),
        turn_stop_timeout_secs=_float("turn_stop_timeout_secs", 6.0),
        turn_detector=_str("turn_detector", "auto"),
        turn_cpu_threads=(int(raw["turn_cpu_threads"]) if raw.get("turn_cpu_threads") else None),
        turn_timer_secs=_float("turn_timer_secs", 0.8),
        interruptions=_str("interruptions", "gated"),
        interrupt_min_ms=_float("interrupt_min_ms", 300.0),
        interrupt_min_words=_int("interrupt_min_words", 2),
        interrupt_addressee=(True if raw.get("interrupt_addressee") is None
                             else bool(raw.get("interrupt_addressee"))),
        thinking_aloud=(False if raw.get("thinking_aloud") is None else bool(raw.get("thinking_aloud"))),
        router_tier0=(True if raw.get("router_tier0") is None else bool(raw.get("router_tier0"))),
        router_hints=(True if raw.get("router_hints") is None else bool(raw.get("router_hints"))),
        filler_min_ms=_float("filler_min_ms", 1500.0),
        filler_source=_str("filler_source", "template"),
        enabled_tools=(
            list(raw["enabled_tools"])
            if isinstance(raw.get("enabled_tools"), list)
            else None
        ),
        text_mode=bool(raw.get("text_mode", False)),
        frame_cache_ttl_seconds=_float("frame_cache_ttl_seconds", 2.0),
        event_ring_size=_int("event_ring_size", 256),
        nats_inference_url=raw.get("nats_inference_url"),
        nats_inference_token=raw.get("nats_inference_token"),
        detector_extra_labels=[
            str(s).strip().lower()
            for s in (raw.get("detector_extra_labels") or [])
            if str(s).strip()
        ],
        opennvr_cameras_url=raw.get("opennvr_cameras_url"),
        cameras_source=cameras_source,
        opennvr_api_key=raw.get("opennvr_api_key"),
        opennvr_api_url=_opennvr_api_url,
        opennvr_ui_url=_opennvr_ui_url,
        auth_mode=str(raw.get("auth_mode") or "none").strip().lower(),
        agent_public_url=raw.get("agent_public_url"),
        agent_contract_url=raw.get("agent_contract_url"),
        announce_app_alerts=_str("announce_app_alerts", "none"),
        alarm_ring_defaults=(
            {str(k).strip().lower(): str(v).strip().lower()
             for k, v in raw["alarm_ring_defaults"].items()}
            if isinstance(raw.get("alarm_ring_defaults"), dict) else None
        ),
        emergency_contacts=(
            dict(raw["emergency_contacts"])
            if isinstance(raw.get("emergency_contacts"), dict) else None
        ),
        agent_name=_name,
        voice_gender=str(raw.get("voice_gender") or "neutral"),
        avatar_video=bool(raw.get("avatar_video", True)),
        state_path=raw.get("state_path"),
        faces_url=raw.get("faces_url"),
        faces_token=raw.get("faces_token"),
        notify_webhooks=(
            list(raw["notify_webhooks"])
            if isinstance(raw.get("notify_webhooks"), list) else None
        ),
        notify_events=(
            list(raw["notify_events"])
            if isinstance(raw.get("notify_events"), list) else None
        ),
        notify_apprise=(
            list(raw["notify_apprise"])
            if isinstance(raw.get("notify_apprise"), list) else None
        ),
        host=_str("host", "127.0.0.1"),
        port=_int("port", 9100),
        tls_certfile=_tls_cert,
        tls_keyfile=_tls_key,
        system_prompt=str(raw.get("system_prompt") or _DEFAULT_SYSTEM_PROMPT),
        cameras=cameras,
        auto_discover_cameras=bool(raw.get("auto_discover_cameras", False)),
        auto_discover_all=bool(raw.get("auto_discover_all", False)),
        synthetic_detection=bool(raw.get("synthetic_detection", False)),
    )


# How often the background reconcile re-checks OpenNVR for cameras. Fast while
# the agent has none yet (boot-order race: agent up before the core has cameras
# ready), then slow steady-state to pick up cameras added later.
_OPENNVR_CAMERA_RECONCILE_FAST = 5.0
_OPENNVR_CAMERA_RECONCILE_SLOW = 30.0


def _load_opennvr_cameras(*, url: str, api_key: str) -> list[CameraSpec]:
    """Load frame sources from OpenNVR through the SDK's camera discovery.

    ``url`` is the configured ``opennvr_cameras_url`` (historically the
    full internal-endpoint URL); the SDK takes the server base, so the
    endpoint path is stripped when present. Never raises — an
    unreachable core at boot is an empty roster and a warning, and the
    reconcile loop keeps trying."""
    from opennvr_app_sdk import discover_cameras
    from opennvr_app_sdk.cameras import CAMERAS_PATH

    base = url.rstrip("/")
    if base.endswith(CAMERAS_PATH):
        base = base[: -len(CAMERAS_PATH)]
    raw_cameras = discover_cameras(base, api_key=api_key or None, timeout=15.0)
    if not raw_cameras:
        logger.warning("config: no cameras loaded from OpenNVR (%s)", url)
        return []

    cameras: list[CameraSpec] = []
    for entry in raw_cameras:
        cam_id = entry.get("camera_id")
        frame_url = entry.get("frame_url")
        if not cam_id or not frame_url:
            continue
        role = entry.get("role") or entry.get("name") or "(OpenNVR camera)"
        # The internal endpoint returns the server-side Camera.id as
        # ``open_nvr_camera_id``; carry it so recordings/live playback can
        # resolve the OpenNVR camera (older configs used opennvr_camera_id).
        _oid = entry.get("open_nvr_camera_id", entry.get("opennvr_camera_id"))
        cameras.append(
            CameraSpec(
                camera_id=str(cam_id),
                frame_url=str(frame_url),
                role=str(role),
                opennvr_camera_id=int(_oid) if _oid not in (None, "") else None,
            )
        )
    logger.info("config: loaded %d camera(s) from OpenNVR", len(cameras))
    return cameras


# ── Runtime assembly ───────────────────────────────────────────────


class CameraAgentRuntime:
    """Owns the long-lived objects (context, clients, tool registry,
    NATS subscriber). One instance per process; each WebSocket
    conversation builds its own Pipecat pipeline on top of these
    shared pieces so per-call state stays per-call.
    """

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg

        # The last LLM failure, for /health and the demo's header dot — None
        # while the brain answers. Issue #344: Ollama crash-looped for three
        # days while the dot glowed green and every question said only
        # "assistant failed"; this is the field that would have said why.
        # Set/cleared ONLY by the turn loop (real questions), never by
        # boot-time prewarm, whose transient failures are not a verdict.
        self.last_llm_error: str | None = None
        # The fallback LLM (an Ollama) and whether we are on it: set when the
        # primary refused a connection or had no model loaded, cleared when
        # a probe of the primary answers again. The notice is spoken once
        # per episode, at the start of the first reply the fallback gave.
        self.llm_fallback = None
        self.llm_degraded: bool = False
        self.llm_degraded_since: float | None = None
        self._llm_probe_at: float = 0.0
        self._llm_notice_pending: bool = False
        # The last detect/describe call a turn made (tool, args, at): a
        # dispute of its answer repeats it instead of asking the model.
        self.last_look: dict[str, Any] | None = None
        # The last turn was a goodbye: the voice endpoints say so ("end")
        # and the page leaves talk mode after the reply.
        self.last_turn_closed: bool = False

        self.context = CameraContext(
            cameras=cfg.cameras,
            frame_cache_ttl_seconds=cfg.frame_cache_ttl_seconds,
            event_ring_size=cfg.event_ring_size,
        )
        for cam in cfg.cameras:
            self.context.register_frame_source(
                cam.camera_id,
                build_frame_source(camera_id=cam.camera_id, url=cam.frame_url),
            )

        self.whisper = WhisperClient(url=cfg.whisper_url, token=cfg.whisper_token)
        if cfg.llm_provider.strip().lower() == "openai":
            self.ollama = OpenAILLMClient(
                base_url=cfg.llm_base_url or cfg.ollama_url,
                api_key=cfg.llm_api_key or cfg.ollama_token or None,
                model=cfg.llm_model,
            )
            logger.info("LLM brain: OpenAI-compatible at %s (model=%s)",
                        cfg.llm_base_url or cfg.ollama_url, cfg.llm_model)
            if cfg.llm_fallback_url:
                _fb_think = False if "qwen3" in (cfg.llm_fallback_model or "").lower() else None
                self.llm_fallback = OllamaClient(
                    url=cfg.llm_fallback_url, token=cfg.ollama_token, model=cfg.llm_fallback_model,
                    num_thread=cfg.llm_num_threads, num_ctx=cfg.llm_num_ctx,
                    think=_fb_think, keep_alive=cfg.llm_keep_alive,
                )
                logger.info("LLM fallback: Ollama at %s (model=%s) when the brain is unreachable",
                            cfg.llm_fallback_url, cfg.llm_fallback_model)
        else:
            # Auto-disable thinking for Qwen3 (a thinking model) unless the
            # operator set llm_think explicitly — on CPU, thinking burns the
            # token budget and leaves no answer. Non-thinking models: send nothing.
            _think = cfg.llm_think
            if _think is None and "qwen3" in (cfg.llm_model or "").lower():
                _think = False
            self.ollama = OllamaClient(
                url=cfg.ollama_url, token=cfg.ollama_token, model=cfg.llm_model,
                num_thread=cfg.llm_num_threads, num_ctx=cfg.llm_num_ctx,
                think=_think, keep_alive=cfg.llm_keep_alive,
            )
        self.piper = PiperClient(url=cfg.piper_url, token=cfg.piper_token,
                                 voice=cfg.piper_voice)

        self.caption_client = KaicAdapterClient(
            kaic_url=cfg.kaic_url,
            api_key=cfg.kaic_api_key,
            adapter_name=cfg.caption_adapter,
        )
        if cfg.synthetic_detection:
            # Demo mode: no KAI-C/YOLO — detections come from the synthetic
            # frames' embedded ground truth so the demo is deterministic.
            self.detection_client = SyntheticDetectionClient()
        else:
            self.detection_client = KaicAdapterClient(
                kaic_url=cfg.kaic_url,
                api_key=cfg.kaic_api_key,
                adapter_name=cfg.detection_adapter,
            )
        self.recognition_client = KaicAdapterClient(
            kaic_url=cfg.kaic_url,
            api_key=cfg.kaic_api_key,
            adapter_name=cfg.recognition_adapter,
        )
        # Live "skills as capabilities" signal: which tasks KAI-C's registered
        # adapters currently advertise (60s TTL, advisory — see skills_payload).
        self.kaic_capabilities = KaicCapabilitiesClient(
            kaic_url=cfg.kaic_url,
            api_key=cfg.kaic_api_key,
        )

        # App door (read-only): discover installed catalog apps and relay
        # their live state as conversational skills. Only constructed when
        # opennvr_api_url is configured — otherwise the app tools/skills
        # simply don't exist (clean fall-back). The key reuses the same
        # deployment INTERNAL_API_KEY the infer path uses: opennvr_api_key,
        # else kaic_api_key, else the INTERNAL_API_KEY env var.
        self.app_registry: AppRegistryClient | None = None
        self.skills_registry: SkillsRegistryClient | None = None
        self.status_client: SystemStatusClient | None = None
        self.description_client: CameraDescriptionClient | None = None
        self._registry_key: str = ""
        if cfg.opennvr_api_url:
            import os

            app_key = (
                cfg.opennvr_api_key
                or cfg.kaic_api_key
                or os.environ.get("INTERNAL_API_KEY", "")
            )
            self.app_registry = AppRegistryClient(
                base_url=cfg.opennvr_api_url, api_key=app_key,
            )
            # RFC-0002 Phase 1: the platform skills registry replaces the
            # agent's private derivations for platform-owned panel facts
            # (backing availability, the suggested_adapters/apps on-ramp).
            # Advisory like every registry client here: unreachable →
            # None → skills_payload falls back to the private derivation.
            self.skills_registry = SkillsRegistryClient(
                base_url=cfg.opennvr_api_url, api_key=app_key,
            )
            # "Is everything okay?": core's own view of each camera's
            # connectivity and recording state, and the recording disk.
            self.status_client = SystemStatusClient(
                base_url=cfg.opennvr_api_url, api_key=app_key,
            )
            # Core's one shared "what is on this camera now" (RFC-0004):
            # the live look and the Mirror's scene line ask here, not
            # the caption model.
            self.description_client = CameraDescriptionClient(
                base_url=cfg.opennvr_api_url, api_key=app_key,
            )
            # Kept for contract-parity self-registration (RFC-0002 gap 8).
            self._registry_key = app_key
            logger.info(
                "app door enabled: reading installed apps from %s "
                "(read-only — the agent never enables/disables/configures)",
                cfg.opennvr_api_url,
            )

        # Agent camera id → OpenNVR camera id (used on the Tier-0 bus subject,
        # the best-frame endpoint, and the events store). Resolved AT CALL TIME
        # against the live roster.
        #
        # This used to be a dict comprehension captured in a closure, which
        # froze the roster as it looked during startup assembly. The background
        # reconcile exists precisely because the agent usually boots before the
        # core has its cameras ready — so on a normal cold start the snapshot
        # was EMPTY, and it stayed empty for the life of the process even as
        # reconcile logged "loaded 1 camera(s)" every 30s. Every history query
        # then failed with "camera 'camN' has no server-side id", which the LLM
        # relayed to users as "The camera appears to be offline" — a camera
        # that was online the whole time. camera_snapshot and describe_camera's
        # best-frame path resolve through here too, so they broke the same way.
        def _resolve_camera(cid: str) -> str:
            # self.context is the LIVE roster — both _register_opennvr_cameras
            # and _remove_opennvr_cameras act on it, while cfg.cameras is only
            # the boot-time config list.
            for cam in self.context.cameras:
                if cam.camera_id == cid and cam.opennvr_camera_id is not None:
                    return str(cam.opennvr_camera_id)
            return cid

        def _pipeline_camera(cid: str) -> str:
            """The id Tier-0 (detect-pipeline) knows the camera by: ``cam<server
            id>`` — its bus subjects, metrics, /best_frame and /latest_frame.
            Not the bare server id: resolving to "23" made every pipeline
            fetch a 404 and every live look a 6 s RTSP grab (Ventuno Q,
            2026-11-08). A camera with no server id keeps its own handle."""
            for cam in self.context.cameras:
                if cam.camera_id == cid and cam.opennvr_camera_id is not None:
                    return f"cam{cam.opennvr_camera_id}"
            return cid

        # Best-frame fetch (optional): describe_camera runs the VLM on Tier-0's best
        # frame when the detect-pipeline origin is configured.
        best_frame_fetch = None
        self.mirror_crops = None
        if cfg.bestframe_base_url:
            from tools import make_best_frame_fetch
            best_frame_fetch = make_best_frame_fetch(
                cfg.bestframe_base_url, resolve_camera=_pipeline_camera,
            )
            # And the newest decoded frame for every live look (detect,
            # describe with no active track, snapshots): the pipeline's
            # /latest_frame instead of a fresh RTSP session of our own.
            from opennvr_app_sdk import make_latest_frame_fetch
            self.context.set_latest_frame_fetch(make_latest_frame_fetch(
                cfg.bestframe_base_url, resolve_camera=_pipeline_camera,
            ))
            # Mirror cards describe a PERSON from Tier-0's best crop of that
            # track — a tight, sharp picture of them, not the whole scene.
            from opennvr_app_sdk.tier0 import BestFrameClient
            self.mirror_crops = BestFrameClient(
                cfg.bestframe_base_url, resolve_camera=_pipeline_camera)

        # Events store (the platform's memory, RFC-0001 C1): built whenever the
        # server API origin is configured — same origin + INTERNAL_API_KEY chain
        # the app door uses. Shared primitive from the SDK (Challenge-3 rule).
        events_client = None
        timeline = None
        if cfg.opennvr_api_url:
            import os as _os

            from opennvr_app_sdk import EventsClient
            events_client = EventsClient(
                cfg.opennvr_api_url,
                cfg.opennvr_api_key
                or cfg.kaic_api_key
                or _os.environ.get("INTERNAL_API_KEY", ""),
            )
            logger.info("history enabled: events store at %s", cfg.opennvr_api_url)
            # The platform's SEARCH over that same store. Constructed
            # beside EventsClient and from the same credential, because
            # search_footage now answers from the canonical store rather
            # than the footage-search app's private SQLite index — the
            # route (/api/v1/internal/app/search) and the SDK wrapper
            # both already existed; the agent was simply pointed at the
            # wrong store.
            try:
                from opennvr_app_sdk import OpenNVR

                timeline = OpenNVR(
                    cfg.opennvr_api_url,
                    token=cfg.opennvr_api_key
                    or cfg.kaic_api_key
                    or _os.environ.get("INTERNAL_API_KEY", ""),
                ).timeline
            except Exception:
                # Never fatal: an agent that cannot build a search client
                # still has every live tool and the events store.
                logger.warning("footage search unavailable", exc_info=True)
        # Kept on the runtime too: the events SKILL is served by two
        # independent backends (NATS ring → recent_events; events store →
        # search_history/describe_event/describe_window), and the skills
        # panel must gate + caption on what is ACTUALLY wired.
        self.events_client = events_client
        # Same reasoning as events_client: the skills panel gates on what
        # is ACTUALLY wired, and footage search is now served by the
        # platform store with the local index only as a fallback.
        self.timeline = timeline

        self.tools = CameraTools(
            context=self.context,
            caption_client=self.caption_client,
            detection_client=self.detection_client,
            recognition_client=self.recognition_client,
            best_frame_fetch=best_frame_fetch,
            resolve_camera=_resolve_camera,
            pipeline_camera=_pipeline_camera,
            events_client=events_client,
            timeline=timeline,
            description_fetch=self._core_description,
        )
        # Advertised tools are (re)built by _configure_tools from enabled_tools
        # minus any skills switched off at runtime. disabled_skills starts empty.
        self._camera_ids = [cam.camera_id for cam in cfg.cameras]
        # Cameras the NVR manages — the only ones reconcile may ever REMOVE
        # when a successful fetch stops listing them (deleted/deactivated in
        # OpenNVR). Seeded with the boot roster when that roster itself came
        # from the NVR; cameras added by later reconcile fetches join as they
        # appear. Config-file / local cameras never enter this set, so they
        # can never be reconciled away.
        self._opennvr_managed: set[str] = (
            set(self._camera_ids) if cfg.cameras_source == "opennvr" else set()
        )
        self.disabled_skills: set[str] = set()
        # UI-edited target→annunciation overrides (admin action) — the
        # LAST layer over config + built-ins in ring_defaults(); durable
        # via persist()/load_state like the skill toggles.
        self._ring_overrides: dict[str, str] = {}
        self._announce_app_alerts: str | None = None   # UI override of cfg
        # Per-app speech, set from the Skills panel: app_id -> bool. An
        # entry here BEATS the global policy for that app, so an operator
        # can let the doorbell speak while ANPR stays quiet. Absent = fall
        # back to the global policy (which itself defaults to "none").
        self._app_announce: dict[str, bool] = {}
        # Interruption decisions on the streaming pipeline (turns.py): what
        # was said over the agent, how long, and whether it yielded — the
        # evidence to tune the gate from. GET /interruptions.
        self.interruption_log: deque = deque(maxlen=200)
        # Thinking aloud (fillers.py) + the push channel the demo page
        # listens on (/updates): a "working" line is published the moment
        # the first tool call is known, so the page can speak it while
        # the tool runs.
        from fillers import ThinkingAloud
        self.thinking = ThinkingAloud(
            min_ms=float(getattr(cfg, "filler_min_ms", 1500.0)),
            source=str(getattr(cfg, "filler_source", "template") or "template"),
            enabled=bool(getattr(cfg, "thinking_aloud", False)),
        )
        self._update_subscribers: set = set()
        # OpenNVR Mirror: at most one live narration at a time (the model
        # is the bottleneck; two pages share one loop by camera).
        self.mirror = None
        self.mirror_user_token: str | None = None
        # The standing thing most recently set up — ("alarm" | "monitor" |
        # "report", id). "Remove it" / "cancel that" name no id: the stop
        # tools fall back to this, and the router's stop hint picks the
        # matching tool (Ventuno Q, 2026-11-09: "can you remove it?" right
        # after an alarm was armed got "I need an alarm number").
        self.last_standing: tuple[str, int] | None = None
        self._configure_tools()
        self.tool_handlers = {
            "describe_camera": self.tools.describe_camera,
            "detect_objects": self.tools.detect_objects,
            "camera_snapshot": self.tools.camera_snapshot,
            "recognize_faces": self.tools.recognize_faces,
            "search_footage": self.tools.search_footage,
            "recent_events": self.tools.recent_events,
            "recent_plates": self.tools.recent_plates,
            "search_history": self.tools.search_history,
            "describe_event": self.tools.describe_event,
            "describe_window": self.tools.describe_window,
            "create_background_task": self._handle_create_task,
            "create_monitor": self._handle_create_monitor,
            "stop_monitor": self._handle_stop_monitor,
            "create_alarm": self._handle_create_alarm,
            "stop_alarm": self._handle_stop_alarm,
            "create_report": self._handle_create_report,
            "stop_report": self._handle_stop_report,
            "enroll_face": self._handle_enroll_face,
            "list_people": self._handle_list_people,
            "forget_face": self._handle_forget_face,
            "list_apps": self._handle_list_apps,
            "app_status": self._handle_app_status,
            "recent_app_alerts": self._handle_recent_app_alerts,
            "list_standing": self._handle_list_standing,
            "system_status": self._handle_system_status,
            "show_camera": self._handle_show_camera,
        }

        # The trace of whichever conversation turn STARTED last, background
        # turns included — for tests and debugging only. /ask and /converse
        # serve their own turn's trace (see _run_conversation_turn); nothing
        # that answers a person may read this, since a concurrent turn can
        # replace it at any await.
        self.last_turn_trace: list[dict[str, Any]] = []
        # Every turn's cost by tier and tool, for GET /turn-stats.
        from turn_stats import TurnStats
        self.turn_stats = TurnStats()

        self.agent_name = agent_name_for(cfg.agent_name)
        self.faces = FaceClient(url=cfg.faces_url, token=cfg.faces_token) if cfg.faces_url else None
        self.notifier = Notifier(self, webhooks=cfg.notify_webhooks, events=cfg.notify_events,
                                 apprise_urls=cfg.notify_apprise)
        # Auth delegation to the main OpenNVR server (auth_mode="opennvr").
        # Constructed whenever the server URL is known so tests can exercise
        # it; only the middleware consults auth_mode.
        self.auth = (OpennvrAuthClient(base_url=cfg.opennvr_api_url)
                     if cfg.opennvr_api_url else None)
        self.recordings = (OpennvrRecordingsClient(base_url=cfg.opennvr_api_url)
                           if cfg.opennvr_api_url else None)
        self.tasks = TaskManager(self)
        self.monitors = MonitorManager(self)
        self.alarms = AlarmManager(self)
        self.reports = ReportScheduler(self)
        self._stop_event = asyncio.Event()
        # >0 while an interactive voice/chat turn is being served. STT, the
        # LLM, TTS, and the vision adapter all share one machine on a typical
        # single-box install, so background detection loops (alarms/monitors)
        # yield their per-cycle inference while the user is mid-turn — the
        # thing they're waiting on stays snappy. See interactive_turn().
        self._interactive_turns = 0
        self._subscriber_task: asyncio.Task | None = None
        self._app_alert_subscriber_task: asyncio.Task | None = None
        self._camera_reconcile_task: asyncio.Task | None = None
        # Push-side throttle for the app-alert relay: last relay time per
        # (app_id, camera_id). Reuses MonitorManager's notify cooldown.
        self._app_relay_last: dict[tuple[str, str], float] = {}

    def _configure_tools(self) -> None:
        """(Re)build the advertised tool lists from ``enabled_tools`` minus the
        tools of any switched-off skill. Called at startup and whenever a skill
        is toggled, so the LLM's callable tools change live (the "reconfigure").
        ``background_tool_definitions`` excludes the agent-control tools (a task
        must not spawn tasks / arm alarms)."""
        excluded: set[str] = set()
        for sid in self.disabled_skills:
            excluded.update(SKILL_TOOLS.get(sid, ()))
        # App door: never advertise the read-only app tools when the registry
        # isn't wired (opennvr_api_url unset) — there's nothing to read, so the
        # LLM shouldn't see them. When it IS wired, they're advertised and the
        # handlers degrade gracefully if the registry is momentarily down.
        if not self.skill_requirement_met("apps"):
            excluded.update(SKILL_TOOLS["apps"])
        # Same principle for footage: with no connection to the event
        # store there is nothing the tool could ever read, so the LLM
        # shouldn't see it. When core IS configured the tool stays
        # advertised and degrades cleanly while core is unreachable.
        if not self.skill_requirement_met("footage"):
            excluded.update(SKILL_TOOLS["footage"])
        if not self.skill_requirement_met("status"):
            excluded.update(SKILL_TOOLS["status"])
        allow = None if self.cfg.enabled_tools is None else set(self.cfg.enabled_tools)

        def keep(defn: dict[str, Any]) -> bool:
            name = defn["function"]["name"]
            return (allow is None or name in allow) and name not in excluded

        cam_all = self._camera_ids + ["all"]
        base = [t for t in build_tool_definitions(self._camera_ids, enabled=None)
                if keep(t)]
        control = [t for t in (
            _create_background_task_tool(),
            _create_monitor_tool(cam_all), _stop_monitor_tool(),
            _create_alarm_tool(cam_all), _stop_alarm_tool(),
            _create_report_tool(), _stop_report_tool(),
            _enroll_face_tool(cam_all), _list_people_tool(), _forget_face_tool(),
            _list_apps_tool(), _app_status_tool(), _recent_app_alerts_tool(),
            _list_standing_tool(), _system_status_tool(), _show_camera_tool(cam_all),
        ) if keep(t)]
        self.background_tool_definitions = base
        self.tool_definitions = base + control
        # Viewer tier: look but not touch — read tools plus the READ-ONLY
        # control verbs (app door + face listing); every mutating verb
        # (arm alarms, create watches/tasks/reports, enroll/forget faces)
        # is operator+. Enforced at the TOOLSET so a viewer's chat can't
        # talk the agent into arming anything.
        _viewer_safe = {"list_apps", "app_status", "recent_app_alerts", "list_people",
                        "list_standing", "system_status", "show_camera"}
        self.viewer_tool_definitions = base + [
            t for t in control if t["function"]["name"] in _viewer_safe]
        self._rewarm_if_prefix_changed()

    def _rewarm_if_prefix_changed(self) -> None:
        """The cached prompt prefix embeds the tool schemas. When they are
        rebuilt into something different after the LLM was warmed — a
        skill toggled, a camera added — warm the new prefix now, in the
        background, rather than on the next caller's turn."""
        warm = getattr(self, "_warm_prefix", None)
        if not warm:
            return
        try:
            now = _prefix_fingerprint(self.build_system_prompt(clock=False), self.tool_definitions)
        except Exception:  # noqa: BLE001 — a fingerprint is not worth a crash
            return
        if now == warm:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        logger.info("camera-agent: the tool schemas or the system prompt changed since the "
                    "LLM pre-warm (%s/%s → %s/%s); re-warming the prefix.", *warm, *now)
        self._warmup_task = loop.create_task(
            self._prewarm_llm(), name="camera-agent-llm-rewarm")

    _RING_BUILTIN_DEFAULTS = {"fire": "siren", "smoke": "siren",
                              "flame": "siren", "gas": "siren"}

    # ── Alarm presets ─────────────────────────────────────────────
    # Curated one-click alarms for the demo's Alarms card. Availability is
    # HONEST: a preset is offered only when the detection path that alarm
    # polling actually uses (the ``default`` adapter, COCO-80 labels unless
    # ``detector_extra_labels`` widens it) can see the target. The safety
    # presets (fire/smoke/gas) are therefore GREYED OUT on a stock stack —
    # a Fire alarm that could never ring is worse than none — and the
    # payload says exactly what to run to light them up.
    _ALARM_PRESETS: list[dict[str, Any]] = [
        {"id": "fire", "name": "Fire", "target": "fire",
         "ring": "siren", "safety": True},
        {"id": "smoke", "name": "Smoke", "target": "smoke",
         "ring": "siren", "safety": True},
        {"id": "gas", "name": "Gas leak", "target": "gas",
         "ring": "siren", "safety": True},
        {"id": "after-hours", "name": "After-hours person", "target": "person",
         "ring": "siren", "after": "18:00", "safety": False},
        {"id": "person", "name": "Person", "target": "person",
         "ring": "chime", "safety": False},
        {"id": "vehicle", "name": "Car", "target": "car",
         "ring": "chime", "safety": False},
        {"id": "truck", "name": "Truck", "target": "truck",
         "ring": "chime", "safety": False},
        {"id": "dog", "name": "Dog", "target": "dog",
         "ring": "chime", "safety": False},
    ]

    def _detectable_labels(self) -> set[str]:
        """What the alarm-polling detector can actually see: the standard
        YOLOv8/COCO-80 vocabulary plus any ``detector_extra_labels`` the
        operator declared for a custom detector."""
        return set(_COCO80_LABELS) | set(
            getattr(self.cfg, "detector_extra_labels", []) or [])

    def alarm_presets(self) -> list[dict[str, Any]]:
        """The Alarms card's preset list, with honest availability.

        A preset is ``available`` when an object-detection adapter is live
        (per the KAI-C capabilities view; unknown = assume live, the same
        advisory fallback the skills panel uses) AND its target is in the
        detectable label set. Unavailable presets carry a ``requires``
        sentence naming exactly what to run/register."""
        labels = self._detectable_labels()
        live_tasks = self.kaic_capabilities.tasks_advertised
        det_live = live_tasks is None or bool(
            {"object_detection", "detect_objects", "object-detection"} & live_tasks)
        out: list[dict[str, Any]] = []
        for p in self._ALARM_PRESETS:
            entry = dict(p)
            if not det_live:
                entry["available"] = False
                entry["requires"] = (
                    "Needs an object-detection adapter registered in KAI-C — "
                    "the standard stack's YOLOv8 adapter provides it."
                )
            elif p["target"] not in labels:
                entry["available"] = False
                entry["requires"] = (
                    f"The standard YOLOv8 detector can't see {p['target']!r}. "
                    "Register a detection adapter trained for it (AI Adapters "
                    "page), then list its label under 'detector_extra_labels' "
                    "in the agent config to enable this preset."
                )
            else:
                entry["available"] = True
                entry["requires"] = None
            out.append(entry)
        return out

    def ring_defaults(self) -> dict[str, str]:
        """Target→annunciation defaults: built-ins overlaid with the
        site's config (a farm's snake, a bank's person). Values are
        sanitized to the four known levels."""
        merged = dict(self._RING_BUILTIN_DEFAULTS)
        for layer in (self.cfg.alarm_ring_defaults or {}), self._ring_overrides:
            for k, v in layer.items():
                if v in ("siren", "pulse", "chime", "silent"):
                    merged[k] = v
        return merged

    # ── push channel for the page (/updates) ─────────────────────────
    def subscribe_updates(self) -> "asyncio.Queue":
        q: asyncio.Queue = asyncio.Queue(maxsize=32)
        self._update_subscribers.add(q)
        return q

    def unsubscribe_updates(self, q: "asyncio.Queue") -> None:
        self._update_subscribers.discard(q)

    def _relay_tracks(self, core_camera_id: int, frame: dict[str, Any]) -> None:
        """Tier-0 tracks for core camera N → the agent camera that maps to
        it, pushed to the demo as {"tracks": {camera, ...}}. Dropped when
        no configured camera claims that core id — boxes for a camera this
        agent does not know are not this agent's to show."""
        cam = next((c.camera_id for c in self.cfg.cameras
                    if getattr(c, "opennvr_camera_id", None) == core_camera_id), None)
        if cam is None:
            return
        mirror = self.mirror
        if mirror is not None and mirror.camera_id == cam:
            mirror.observe_tracks(frame)
        self.publish_update({"tracks": {"camera": cam, **frame}})

    async def mirror_start(self, camera_id: str, *, voice: bool = True,
                           scene_every_s: float | None = None,
                           user_token: str | None = None):
        """Start (or re-point) the Mirror narration for ``camera_id``. One
        loop at a time: starting on another camera stops the first.
        ``user_token`` is the page's OpenNVR login: with it the loop reads
        the camera's full-resolution frame from core's capture pool (the
        same snapshot the Live view's camera menu offers), which is what a
        person's card is cut from."""
        from mirror import MirrorSession, SCENE_EVERY_S

        if self.mirror is not None and self.mirror.running \
                and self.mirror.camera_id == camera_id:
            self.mirror.voice = voice
            self.mirror.heartbeat()
            if user_token:
                self.mirror_user_token = user_token
            return self.mirror
        if self.mirror is not None:
            await self.mirror.stop()
        self.mirror_user_token = user_token

        async def _frame(cam: str) -> bytes | None:
            try:
                return await self.context.get_frame(cam, allow_pinned=False)
            except Exception:  # noqa: BLE001 — offline camera: the loop idles
                return None

        crops = self.mirror_crops

        async def _crop(cam: str, track_id: Any) -> bytes | None:
            if crops is None:
                return None
            return await crops.fetch(cam, track_id)

        async def _speech(text: str) -> bytes | None:
            return await self.piper.synthesize(text)

        spec = self.context.get_camera(camera_id)
        oid = getattr(spec, "opennvr_camera_id", None) if spec is not None else None
        api = (getattr(self.cfg, "opennvr_api_url", "") or "").rstrip("/")
        hires = None
        if oid is not None and api and user_token:
            async def _hires(cam: str) -> bytes | None:
                tok = self.mirror_user_token
                if not tok:
                    return None
                try:
                    async with httpx.AsyncClient(timeout=8.0, trust_env=False) as client:
                        r = await client.get(f"{api}/api/v1/cameras/{oid}/snapshot",
                                             headers={"Authorization": f"Bearer {tok}"})
                    if r.status_code == 200 and r.content[:2] == b"\xff\xd8":
                        return r.content
                except Exception:  # noqa: BLE001 — the loop falls back to the detector's frame
                    pass
                return None
            hires = _hires

        description = None
        if oid is not None and getattr(self, "description_client", None) is not None:
            async def description(max_age_s: float) -> dict[str, Any] | None:
                return await self.description_client.describe(int(oid), max_age_s)
        self.mirror = MirrorSession(
            camera_id, frame=_frame, crop=_crop if crops is not None else None,
            vision=self.tools._vlm_caption, speech=_speech,
            publish=self.publish_update, voice=voice, hires=hires, description=description,
            scene_every_s=scene_every_s or getattr(self.cfg, "mirror_scene_every_s", None) or SCENE_EVERY_S)
        self.mirror.start()
        return self.mirror

    async def _core_description(self, camera_id: str, max_age_s: float) -> dict[str, Any] | None:
        """Core's shared description for one of this agent's cameras, or
        None when the camera is not an OpenNVR camera or core is not
        configured (the tool then takes its own look)."""
        client = getattr(self, "description_client", None)
        if client is None:
            return None
        spec = self.context.get_camera(camera_id)
        oid = getattr(spec, "opennvr_camera_id", None) if spec is not None else None
        if oid is None:
            return None
        return await client.describe(int(oid), max_age_s)

    def publish_update(self, payload: dict[str, Any]) -> None:
        for q in list(self._update_subscribers):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                pass

    async def say_working(self, text: str, *, voice: bool) -> None:
        """Push a "working" line to the page — with audio for a voice turn
        (Piper, cached by text, run here in parallel with the tool the
        line announces); text only for a typed question. Never raises."""
        audio_b64 = None
        if voice:
            try:
                cache = self.thinking.audio
                audio_b64 = cache.get(text)
                if audio_b64 is None:
                    audio = await self.piper.synthesize(text)
                    if audio:
                        audio_b64 = base64.b64encode(audio).decode("ascii")
                        if len(cache) >= 64:
                            cache.pop(next(iter(cache)))
                        cache[text] = audio_b64
            except Exception as exc:  # noqa: BLE001 — the line is optional
                logger.debug("thinking aloud: TTS unavailable (%s); text only", exc)
        self.publish_update({"working": {"text": text, "audio_b64": audio_b64, "ts": time.time()}})

    ANNOUNCE_LEVELS = ("all", "important", "none")

    def announce_app_alerts(self) -> str:
        """Effective policy for speaking relayed app alerts: the UI
        override when one was saved, else config, else "important"."""
        for v in (self._announce_app_alerts, getattr(self.cfg, "announce_app_alerts", None)):
            v = str(v or "").strip().lower()
            if v in self.ANNOUNCE_LEVELS:
                return v
        return "important"

    def set_announce_app_alerts(self, level: str) -> str:
        level = str(level or "").strip().lower()
        if level not in self.ANNOUNCE_LEVELS:
            raise ValueError("announce_app_alerts must be all|important|none")
        self._announce_app_alerts = level
        self.persist()
        return level

    def app_announce_overrides(self) -> dict[str, bool]:
        """Per-app speech decisions the operator has actually made."""
        return dict(self._app_announce)

    def set_app_announce(self, app_id: str, speak: bool | None) -> dict[str, bool]:
        """Turn speech on/off for one app; ``None`` clears the override so
        the app follows the global policy again."""
        key = str(app_id or "").strip().lower()
        if not key:
            raise ValueError("app_id is required")
        if speak is None:
            self._app_announce.pop(key, None)
        else:
            self._app_announce[key] = bool(speak)
        self.persist()
        return self.app_announce_overrides()

    def should_announce_app_alert(
        self, severity: str | None, app_id: str | None = None
    ) -> bool:
        """Speak this relayed app alert?

        A per-app decision wins outright — that is the point of it: the
        operator silenced THIS app, or asked for it specifically, and a
        global rule must not overrule either. Only when no such decision
        exists does the site policy apply."""
        key = str(app_id or "").strip().lower()
        if key and key in self._app_announce:
            return self._app_announce[key]
        policy = self.announce_app_alerts()
        if policy == "all":
            return True
        if policy == "none":
            return False
        return str(severity or "").strip().lower() in ("high", "critical")

    def set_ring_overrides(self, overrides: dict[str, str]) -> dict[str, str]:
        """Replace the UI-edited overrides (sanitized), persist, return
        the merged map. Junk levels and blank targets are dropped."""
        clean = {}
        for k, v in (overrides or {}).items():
            k = str(k).strip().lower()
            v = str(v).strip().lower()
            if k and v in ("siren", "pulse", "chime", "silent"):
                clean[k] = v
        self._ring_overrides = clean
        self.persist()
        return self.ring_defaults()

    def visible_cameras(self) -> list[CameraSpec]:
        """The roster as the CURRENT CALLER may see it — the full fleet
        outside a scoped request (background loops, auth_mode none). Every
        request-serving read of ``cfg.cameras`` goes through here."""
        return scoped_cameras(self.cfg.cameras)

    def events_feed(self, limit: int = 50) -> list[dict[str, Any]]:
        """ONE feed of what happened — alarm rings, watch hits, and app
        alerts relayed off the bus — newest first. The demo's Events card
        and its per-camera filter render this; nothing new is collected,
        it's a VIEW over the three streams the agent already records."""
        out: list[dict[str, Any]] = []
        for e in self.alarms.events():
            out.append({"ts": e.get("ts"), "camera_id": e.get("camera") or "",
                        "title": str(e.get("name") or "Alarm"),
                        "detail": str(e.get("text") or ""),
                        "severity": "critical", "kind": "alarm"})
        for n in self.monitors.notifications():
            out.append({"ts": n.get("ts"), "camera_id": n.get("camera") or "",
                        "title": str(n.get("text") or "Watch"),
                        "detail": "", "severity": "info", "kind": "watch"})
        for al in self.context.recent_app_alerts(window_seconds=24 * 3600):
            out.append({"ts": al.received_at, "camera_id": al.camera_id or "",
                        "title": str(al.title or al.app_id),
                        "detail": str(al.summary or ""),
                        "severity": str(al.severity or "info"),
                        "kind": "app", "source": al.app_id})
        # A caller sees the alarms/watches/alerts of THEIR cameras; an
        # entry about no camera in particular reaches everyone.
        out = [e for e in out if e.get("ts")
               and (not e["camera_id"] or camera_in_scope(e["camera_id"]))]
        out.sort(key=lambda e: e["ts"], reverse=True)
        return out[:limit]

    def tools_for_tier(self, tier: str) -> list[dict[str, Any]]:
        """The toolset a caller of this permission tier may drive."""
        return (self.viewer_tool_definitions if tier == "viewer"
                else self.tool_definitions)

    # ── skills: capabilities the agent carries (toggle → reconfigure) ──
    def skill_requirement_met(self, req: str) -> bool:
        """Is the backend a skill needs actually wired up?"""
        if req == "faces":
            return self.faces is not None
        if req == "events":
            # Either backend makes the skill usable: NATS feeds the live
            # recent_events ring; the events store (opennvr_api_url) feeds
            # search_history / describe_event / describe_window. Gating on
            # NATS alone wrongly greyed the whole skill out on deployments
            # that have durable history but no event bus.
            return bool(self.cfg.nats_inference_url) or (
                getattr(self, "events_client", None) is not None
            )
        if req == "footage":
            # Configuration presence is the gate (same principle as the app
            # door): the reader re-tries opening on every call, so an index
            # the footage-search container creates AFTER the agent booted
            # lights the tool up without an agent restart. When the index
            # isn't readable yet the tool itself says so, cleanly.
            #
            # EITHER backend now makes the skill usable, and the platform
            # one is the default: footage search is answered from the
            # canonical event store, so this is available wherever core
            # is configured rather than only where somebody additionally
            # installed the footage-search app and pointed the agent at
            # its SQLite file. That file is the only other thing this
            # ever read, and it no longer exists — so core is now the
            # whole requirement.
            return getattr(self, "timeline", None) is not None
        if req == "apps":
            # The app door is wired iff the OpenNVR server base URL is set —
            # then the AppRegistryClient exists. Configuration presence is the
            # gate; a momentarily-unreachable registry degrades at call time.
            return getattr(self, "app_registry", None) is not None
        if req == "status":
            # Same door as the apps: core's internal status read exists
            # wherever opennvr_api_url is configured.
            return getattr(self, "status_client", None) is not None
        return True   # no external requirement

    def skills_payload(self) -> list[dict[str, Any]]:
        """Catalogue for the UI: what each skill is, what it uses, and whether
        it's enabled / can be enabled.

        Each entry also carries the LIVE KAI-C view: ``backing_tasks`` (the
        task strings that would serve the skill) and ``tasks_available``
        (whether the last capabilities fetch saw an adapter advertising one
        of them) — so the UI can grey a skill out with a reason. Advisory
        only: ``skill_requirement_met`` remains the enable gate, and when
        KAI-C is unreachable (last fetch failed / not yet fetched) every
        skill reports ``tasks_available: true`` — i.e. exactly the previous
        config-based behavior, never a spuriously greyed-out tool."""
        live_tasks = self.kaic_capabilities.tasks_advertised   # None = unknown
        # RFC-0002 Phase 1: platform-owned facts come from the skills
        # registry when it answered (availability includes provider
        # HEALTH, which the raw tasks_advertised union never saw), with
        # the private derivations kept as the fallback chain:
        # registry → KAI-C capabilities → config-based (never grey out
        # on "unknown"). None/{} = registry unknown.
        reg = self.skills_registry
        reg_available = reg.availability_by_agent_skill() if reg else None
        reg_suggestions = reg.suggestions_by_agent_skill() if reg else {}
        advertised = {t["function"]["name"] for t in self.tool_definitions}
        allow = None if self.cfg.enabled_tools is None else set(self.cfg.enabled_tools)
        # The events skill's caption names what is ACTUALLY wired — it has
        # two independent backends, and "uses inference event bus (NATS)" was
        # half-true on a stock install where search_history reads the durable
        # events store, not the bus.
        events_backends = []
        if self.cfg.nats_inference_url:
            events_backends.append("inference event bus (NATS)")
        if getattr(self, "events_client", None) is not None:
            events_backends.append("events store (visit history)")
        uses = {
            "see": f"{self.cfg.caption_adapter} caption + {self.cfg.llm_model}",
            "count": f"{self.cfg.detection_adapter} detection",
            "faces": f"{self.cfg.recognition_adapter} recognition",
            "events": " + ".join(events_backends) or "inference event bus (NATS)",
            "footage": "footage-search index",
            "apps": "OpenNVR app registry + alert relay (read-only)",
        }
        hints = {
            "faces": "Set faces_url to the recognition adapter to enable.",
            "events": ("Set nats_inference_url (live events) or "
                       "opennvr_api_url (visit history) to enable."),
            "footage": "Set opennvr_api_url so the agent can search the event store.",
            "apps": "Set opennvr_api_url to read installed catalog apps.",
            "status": "Set opennvr_api_url to read camera and storage health.",
        }
        out: list[dict[str, Any]] = []
        for sid, icon, name, example, req in _SKILL_META:
            primary = SKILL_TOOLS[sid][0]
            req_met = self.skill_requirement_met(req)
            allowed = allow is None or primary in allow
            available = req_met and allowed   # can it be turned on at all?
            # "enabled" = usable now: advertised to the LLM AND its backend wired.
            # (Vision tools are always advertised and degrade at call time, so a
            # missing backend must still read as not-enabled in the panel.)
            enabled = (primary in advertised) and req_met
            backing = _SKILL_BACKING_TASKS.get(sid, [])
            # Live availability: the platform registry's verdict when it
            # has one for this skill (it factors provider health), else
            # the tasks_advertised intersection. Unknown (both sources
            # unreachable) or nothing to back → don't grey anything out.
            if reg_available is not None and sid in reg_available:
                tasks_available = reg_available[sid]
            else:
                tasks_available = (
                    live_tasks is None or not backing
                    or bool(set(backing) & live_tasks)
                )
            # Tool-level honesty: a skill card bundles several tools, and the
            # old panel only reflected the PRIMARY one — "Look back at recent
            # events" showed on while search_history (the tool the user's
            # question needed) was hidden by enabled_tools. Every entry now
            # lists each of its tools with whether the LLM can actually call
            # it, and ``partial`` flags an on-skill with hidden tools so the
            # UI can grey them out instead of implying they all work.
            tool_states = [
                {"name": n, "advertised": n in advertised}
                for n in SKILL_TOOLS[sid]
            ]
            entry = {
                "id": sid, "icon": icon, "name": name, "example": example,
                "uses": uses.get(sid, f"agent app + {self.cfg.llm_model}"),
                "enabled": enabled, "available": available,
                "hint": "" if available else (hints.get(req, "Not enabled in config.")),
                "backing_tasks": backing, "tasks_available": tasks_available,
                "tools": tool_states,
                "partial": enabled and any(
                    not t["advertised"] for t in tool_states
                ),
            }
            # When a skill is greyed out for want of a backing adapter, GUIDE
            # the operator: name the suggested adapter(s) and, if we know the
            # main UI's base URL, deep-link them to the AI Adapters view to
            # enable one. Guidance only — no auto-enable path exists here; the
            # link is a plain navigation target and enabling stays an operator
            # action behind OpenNVR's permission gate. Additive: not-greyed
            # skills omit both fields.
            if not tasks_available:
                # On-ramp guidance: the registry's fields when it answered
                # (RFC-0002: suggested_apps is a registry field so every
                # consumer renders the same guidance), else the private
                # editorial maps.
                reg_sugg = reg_suggestions.get(sid)
                entry["suggested_adapters"] = (
                    reg_sugg["adapters"] if reg_sugg
                    else _SKILL_SUGGESTED_ADAPTERS.get(sid, []))
                entry["enable_url"] = (
                    f"{self.cfg.opennvr_ui_url.rstrip('/')}/ai-adapters"
                    if self.cfg.opennvr_ui_url else None
                )
                # App-install on-ramp, symmetric to the adapter one above:
                # name the catalog app(s) that package this capability and,
                # when we know the main UI's base URL, deep-link the App
                # Catalog. Guide-only — no install POST; the operator
                # installs from the catalog behind OpenNVR's permission gate.
                entry["suggested_apps"] = (
                    reg_sugg["apps"] if reg_sugg
                    else _SKILL_SUGGESTED_APPS.get(sid, []))
                entry["app_enable_url"] = (
                    f"{self.cfg.opennvr_ui_url.rstrip('/')}/app-catalog"
                    if self.cfg.opennvr_ui_url else None
                )
            if sid == "watch":
                # The converged monitors: which SDK rule classes back the
                # count/crossing kinds (spec §07 "one rule library, two doors").
                entry["rules"] = sorted(MonitorManager._CONVERGED.values())
            out.append(entry)

        # ── App door: each installed+enabled catalog app as a skill entry ──
        # Additive and clearly marked source:"app". These are container apps
        # the agent can't import — it READS them (list/status) and relays. Only
        # surfaced when the registry is wired AND reachable (apps_cached is a
        # list); unset or unreachable → no app entries (clean fall-back). Read
        # only: there is no enable/disable/configure path from these entries.
        out.extend(self._app_skill_entries())
        return out

    def _app_skill_entries(self) -> list[dict[str, Any]]:
        """Skill entries for installed+enabled catalog apps (source:"app").

        Reads the AppRegistryClient's cached list (the ``/skills`` endpoint
        refreshes it first, TTL'd, never raising). Returns [] when the app
        door is unwired or the registry is unreachable — so a down registry
        never removes the *generic* "apps" capability skill, it only omits
        the per-app entries."""
        registry = getattr(self, "app_registry", None)
        if registry is None:
            return []
        apps = registry.apps_cached          # None = unknown / unreachable
        if not apps:
            return []
        entries: list[dict[str, Any]] = []
        for a in apps:
            if not a.get("enabled"):
                continue
            app_id = str(a.get("id") or "")
            if not app_id:
                continue
            manifest = a.get("manifest") or {}
            name = str(a.get("name") or manifest.get("name") or app_id)
            summary = str(manifest.get("summary") or "").strip()
            category = a.get("category") or manifest.get("category") or "app"
            emits = [
                str(e.get("name"))
                for e in (manifest.get("emits") or [])
                if isinstance(e, dict) and e.get("name")
            ]
            muted = self.app_muted(app_id)
            _app_speech_override = self._app_announce.get(
                str(app_id or "").strip().lower())
            entries.append({
                "id": f"app:{app_id}",
                "source": "app",           # clearly marks the app door origin
                "app_id": app_id,
                "icon": "🧩",
                "name": name,
                "category": category,
                "uses": f"installed app — {summary}" if summary
                        else "installed app",
                "summary": summary,
                "emits": emits,
                # Installed + enabled by an operator in the catalog ⇒ the
                # agent may use it; ✕ here MUTES it in the agent only (no
                # relay, not listed, not queried) — the app keeps running
                # for the rest of OpenNVR. Re-add it from "+" any time.
                "enabled": not muted,
                "available": True,
                "read_only": False,
                "hint": ("off in the agent — tap to add it back; the app "
                         "itself keeps running" if muted else
                         "installed app — tapping turns it off in the agent "
                         "only; enable, disable or uninstall the app itself "
                         "in the App Catalog"),
                # Can this app speak AT ALL? Not "would this particular
                # severity be spoken" — the chip has no alert in hand, and
                # asking should_announce_app_alert() with no severity would
                # answer False under the "important" policy, showing a
                # muted speaker for an app whose critical alerts do speak.
                # `speaks_override` is null when the operator has made no
                # per-app decision and the app follows the site policy.
                "speaks": (
                    bool(_app_speech_override) if _app_speech_override is not None
                    else self.announce_app_alerts() != "none"),
                "speaks_override": _app_speech_override,
                # Where the operator manages it (the app's catalog page).
                "manage_url": (
                    f"{self.cfg.opennvr_ui_url.rstrip('/')}/app-catalog/{app_id}"
                    if getattr(self.cfg, "opennvr_ui_url", None) else None),
                "backing_tasks": [],
                "tasks_available": True,
            })
        return entries

    def set_skill_enabled(self, skill_id: str, enabled: bool) -> bool:
        """Turn a skill on/off and reconfigure the toolset. Returns False if the
        skill is unknown or can't be enabled (backend not configured)."""
        if skill_id.startswith("app:"):
            # An installed catalog app, muted or unmuted IN THE AGENT only:
            # the app keeps running for the rest of OpenNVR (its own page,
            # the inbox); the agent just stops relaying its alerts and
            # stops counting it among the apps it queries. Same durable
            # toggle set as the agent's own skills, same Restore defaults.
            app_id = skill_id[4:].strip()
            if not app_id or not self._app_known(app_id):
                return False
            if enabled:
                self.disabled_skills.discard(skill_id)
            else:
                self.disabled_skills.add(skill_id)
            return True
        if skill_id not in SKILL_TOOLS:
            return False
        if enabled:
            _, _, _, _, req = next(m for m in _SKILL_META if m[0] == skill_id)
            if not self.skill_requirement_met(req):
                return False
            self.disabled_skills.discard(skill_id)
        else:
            self.disabled_skills.add(skill_id)
        self._configure_tools()
        return True

    def _app_known(self, app_id: str) -> bool:
        """Is ``app_id`` an installed app as far as the registry cache
        knows? With the registry unreachable (cache None) the answer is
        yes — a stale state file must still be able to restore a mute."""
        registry = getattr(self, "app_registry", None)
        apps = getattr(registry, "apps_cached", None) if registry is not None else None
        if apps is None:
            return True
        return any(str(a.get("id") or "") == app_id for a in apps)

    def app_muted(self, app_id: str | None) -> bool:
        """Muted in the agent: alerts not relayed, not listed, not queried."""
        return bool(app_id) and f"app:{app_id}" in self.disabled_skills

    def hardware_recommendation(self) -> dict[str, Any]:
        """What the ENABLED skills run on vs. what makes them fast — the
        demo UI's "Hardware" panel. Editorial rows from tasks.yml
        (``_SKILL_HARDWARE``) + one row for the LLM every skill rides,
        + the live "running on GPU/CPU" line from KAI-C's declared
        adapter permissions. ADVISORY ONLY: fallbacks always work, so
        the panel says "would be faster", never "won't work"."""
        enabled = {s["id"] for s in self.skills_payload()
                   if s.get("enabled") and not str(s.get("id", "")).startswith("app:")}
        rows: list[dict[str, Any]] = []
        seen_tasks: set[str] = set()
        gpu_labels: list[str] = []
        for sid, _icon, _name, _example, _req in _SKILL_META:  # stable order
            if sid not in enabled:
                continue
            for row in _SKILL_HARDWARE.get(sid, []):
                if row["task"] in seen_tasks:  # inherits (watch↔count) share tasks
                    continue
                seen_tasks.add(row["task"])
                rows.append({**row, "skill": sid})
                if row["recommended"]:
                    gpu_labels.append(row["label"])
        # Every skill funnels through the local LLM — measured guidance
        # from MODELS_AND_LATENCY.md, not task-specific.
        rows.append({
            "skill": "*", "task": "llm",
            "label": f"Language model ({self.cfg.llm_model})",
            "adapters": ["ollama"],
            "min": "~4 GB RAM (small models)",
            "recommended": "GPU / Apple Silicon — ~10-20x faster generation",
            "note": "Memory-bandwidth-bound on CPU: a smaller model is both "
                    "lighter AND faster.",
        })
        # What actually runs on an accelerator here. The detector says so
        # itself (its backend gauge on the pipeline's metrics port: the ONNX
        # Runtime provider in use, the same truth the dashboard shows); the
        # NPU captioner is an NPU-only adapter; the language model is on the
        # NPU when it is the caption adapter's chat endpoint. Before this the
        # panel read "Running on CPU only — a CUDA GPU would speed up…" on a
        # box whose detector, captioner and model all ran on the Hexagon
        # (Ventuno Q, 2026-11-09).
        accel = self.detector_accelerator()
        npu_captioner = str(self.cfg.caption_adapter or "").lower() in ("litertlm", "litertlm-gemma-npu")
        llm_on_npu = (self.cfg.llm_provider.strip().lower() == "openai"
                      and "caption-adapter" in str(self.cfg.llm_base_url or ""))
        accelerated: list[str] = []
        # The NPU captioner has no CPU build, so its rows are accelerated
        # whether or not the detector's gauge answered (the panel read
        # "Visual Question Answering · moondream — faster with an NVIDIA
        # GPU" on the Ventuno Q while Gemma on the Hexagon was answering
        # every visual question, 2026-11-09): the probe only names the chip.
        vision_tasks = ("image_captioning", "scene_caption", "vqa", "visual_question_answering")
        npu_name = accel or "Qualcomm Hexagon NPU"
        for row in rows:
            task = str(row.get("task") or "")
            on = ((accel is not None and task in ("object_detection", "detection"))
                  or (npu_captioner and task in vision_tasks)
                  or (llm_on_npu and task == "llm"))
            row["accelerated"] = bool(on)
            if on:
                row["recommended"] = ""
                if task in vision_tasks:
                    row["adapters"] = [str(self.cfg.caption_adapter)]
                    row["min"] = f"{npu_name} via the caption adapter"
                    row["note"] = "Gemma on the NPU answers captions and visual questions alike."
                elif task == "llm":
                    row["min"] = f"{npu_name} via the caption adapter"
                else:
                    row["min"] = f"{accel}"
                accelerated.append(str(row["label"]))
        if llm_on_npu:
            for row in rows:
                if row.get("task") == "llm":
                    row["adapters"] = ["caption-adapter (OpenAI-compatible)"]
        gpu_map = self.kaic_capabilities.gpu_adapters
        if gpu_map is None:
            running_on = "unknown"
        else:
            running_on = "gpu" if any(gpu_map.values()) else "cpu"
        still_cpu = [lbl for lbl in gpu_labels if lbl not in accelerated]
        if accelerated:
            running_on = "npu" if "NPU" in npu_name or "Neural" in npu_name else "gpu"
            summary = f"Running on the {npu_name if (npu_captioner or llm_on_npu) and accel is None else accel}: {', '.join(accelerated)}."
            if still_cpu:
                summary += f" On the CPU: {', '.join(still_cpu[:3])}."
        elif running_on == "gpu":
            on_gpu = sorted(a for a, g in (gpu_map or {}).items() if g)
            summary = f"Running on GPU ({', '.join(on_gpu)})."
        elif running_on == "cpu":
            summary = "Running on CPU only"
            summary += (f" — an NVIDIA (CUDA) GPU would speed up "
                        f"{', '.join(gpu_labels[:3])}." if gpu_labels else ".")
        else:
            summary = "Adapter hardware not visible (KAI-C unreachable)"
            summary += (f" — a CUDA GPU is recommended for "
                        f"{', '.join(gpu_labels[:3])}." if gpu_labels else ".")
        tips = ["Chat mode instead of voice skips Piper TTS — the measured "
                "CPU hog (~4 cores while speaking)."]
        if not llm_on_npu:
            tips.append("On CPU the LLM is memory-bandwidth-bound: a smaller model "
                        "is both lighter and faster.")
        return {
            "running_on": running_on,
            "accelerator": accel,
            "gpu_adapters": sorted(a for a, g in (gpu_map or {}).items() if g),
            "gpu_recommended": bool(still_cpu) and not accelerated or (bool(gpu_labels) and not accelerated),
            "summary": summary,
            "rows": rows,
            "turn": turn_hardware_profile(self.cfg),
            "tips": tips,
        }

    _ACCEL_PROBE_TTL_S = 60.0

    def detector_accelerator(self) -> str | None:
        """The accelerator the Tier-0 detector runs on, from its own backend
        gauge on the pipeline's metrics port (``bestframe_base_url``), or
        None when it runs on the CPU or cannot be asked. Cached a minute."""
        now = time.monotonic()
        cached = getattr(self, "_accel_probe", None)
        if cached and now - cached[0] < self._ACCEL_PROBE_TTL_S:
            return cached[1]
        result: str | None = None
        base = (self.cfg.bestframe_base_url or "").rstrip("/")
        if base:
            try:
                import httpx
                text = httpx.get(f"{base}/metrics", timeout=1.5, trust_env=False).text
                result = accelerator_from_tier0(text)
            except Exception:  # noqa: BLE001 — the panel is advisory
                result = None
        self._accel_probe = (now, result)
        return result

    def restore_default_skills(self) -> int:
        """Clear every runtime skill toggle — the fresh-boot default is
        "nothing disabled". Returns how many toggles were cleared.

        Availability is a SEPARATE gate from the operator toggle: a skill
        whose backend isn't configured (faces without faces_url, …) stays
        unavailable after this, exactly as on a fresh boot — so restoring
        can never advertise a tool the deployment can't back."""
        n = len(self.disabled_skills)
        if n:
            self.disabled_skills.clear()
            self._configure_tools()
            self.persist()
        return n

    def _emergency_contact_for(self, name: str, target: str) -> str | None:
        contacts = self.cfg.emergency_contacts or {}
        for key in (target.lower(), name.lower()):
            if key in contacts:
                return str(contacts[key])
        return None

    async def _handle_create_alarm(self, args: dict[str, Any]) -> str:
        name = str(args.get("name") or "").strip() or "Alarm"
        raw_target = str(args.get("target") or "").strip()
        # Site ring-default keys (a farm's "snake", a bank's custom class)
        # are armable intents too — site policy extends the vocabulary.
        _extra = set(getattr(self.cfg, "detector_extra_labels", []) or [])
        _extra |= set(self.ring_defaults().keys())
        target = _normalize_watch_target(raw_target, _extra)
        if not target:
            if raw_target:
                return (f"I couldn't pick one detectable thing out of "
                        f"{raw_target!r} — what exactly should set off the "
                        f"alarm (a person, a car, fire)?")
            return "What should set off the alarm (e.g. fire, a person)?"
        if name == "Alarm" or raw_target.lower() not in (target, ""):
            # Keep the stored name honest when we reduced a phrase.
            name = name if name != "Alarm" else f"Alarm: {target}"
        cams = self.tools._resolve_cameras(args)
        if isinstance(cams, str):  # ERROR:
            return cams
        after_min = _parse_hhmm(args.get("after"))
        before_min = _parse_hhmm(args.get("before"))
        # The question's own clock words win over the model's slots. Measured
        # (NPU eval, 2026-11-08): "before 6am" arrived as after='06:00' three
        # times of three, and requests with no time at all arrived with an
        # invented "after midnight". An alarm armed for the wrong hours is
        # worse than none, so when a turn's question is known: a window it
        # names replaces the model's; no clock words means no window.
        question = getattr(getattr(self, "tools", None), "current_question", None) or ""
        if question.strip():
            q_after, q_before, mentioned = clock_window_from_text(question)
            if mentioned:
                if (q_after, q_before) != (after_min, before_min):
                    logger.info("create_alarm: window from the question %s/%s replaces the model's %s/%s",
                                q_after, q_before, after_min, before_min)
                after_min, before_min = q_after, q_before
            elif after_min is not None or before_min is not None:
                logger.info("create_alarm: the question names no time; dropping the model's window %s/%s",
                            after_min, before_min)
                after_min = before_min = None
        contact = self._emergency_contact_for(name, target)
        ring = str(args.get("ring") or "").strip().lower()
        if ring not in ("siren", "pulse", "chime", "silent"):
            # Site-configurable default (built-ins: fire-grade → siren);
            # everything unmapped is a doorbell-style chime.
            ring = self.ring_defaults().get(target, "chime")
        existing = self.alarms.find_duplicate(
            target=target, camera_ids=cams,
            after_min=after_min, before_min=before_min, ring=ring,
        )
        if existing is not None:
            return (f"Alarm #{existing.id} '{existing.name}' already covers "
                    f"that — same target, cameras and window. It stays armed; "
                    f"nothing new was added.")
        alarm = self.alarms.create(
            name=name, target=target, camera_ids=cams,
            after_min=after_min, before_min=before_min, emergency_contact=contact,
            ring=ring,
        )
        self.persist()
        # "all cameras" reads wrong on a single-camera install (the one
        # camera IS the fleet, but the operator armed it on THAT camera
        # and expects to hear its name back).
        _fleet = {c.camera_id for c in self.visible_cameras()}
        where = ("all cameras" if len(_fleet) > 1 and set(cams) == _fleet
                 else ", ".join(cams))
        window = alarm.window_label()
        when = "" if window == "any time" else f" ({window})"
        extra = f" If it fires I'll flag the emergency contact ({contact})." if contact else ""
        style = {"siren": "siren until silenced",
                 "pulse": "loud for a minute, then stands down",
                 "chime": "a single chime",
                 "silent": "silent — notifications only"}[alarm.ring]
        self.last_standing = ("alarm", alarm.id)
        return (f"Armed alarm #{alarm.id} '{name}' ({style}) — I'll fire it "
                f"if I see {target} on {where}{when}.{extra}")

    def _pick_standing(self, kind: str, raw_id: Any, items: list[dict[str, Any]],
                       noun: str) -> tuple[list[int], str | None]:
        """Which standing item(s) a stop request means: ``(ids, question)``.

        An explicit id wins. Without one: "all" / "them" / the plural in
        the question → every item; else the one set up most recently (if
        it still exists); else the only one there is; else a question that
        LISTS them by number, so the user can answer with one. The model
        used to be left to guess an id it was never told (Ventuno Q,
        2026-11-09: "I don't have an alarm ID to reference").
        """
        try:
            if raw_id not in (None, "", "null"):
                return [int(raw_id)], None
        except (TypeError, ValueError):
            pass
        if not items:
            return [], f"There are no {noun}s set up right now."
        q = (getattr(getattr(self, "tools", None), "current_question", None) or "").lower()
        if len(items) > 1 and re.search(rf"\b(all|them|every|both|each|{noun}s)\b", q):
            return [int(i["id"]) for i in items], None
        last = self.last_standing
        if last and last[0] == kind and any(int(i["id"]) == int(last[1]) for i in items):
            return [int(last[1])], None
        if len(items) == 1:
            return [int(items[0]["id"])], None
        listing = "; ".join(
            f"#{i['id']} {i.get('name') or i.get('description') or i.get('target') or ''}".strip()
            for i in items)
        return [], f"Which {noun}? You have: {listing}. Say the number."

    _STANDING_NOUNS = {"alarm": "alarm", "monitor": "watch", "report": "report"}

    def _standing_items(self, kind: str) -> list[dict[str, Any]]:
        store = {"alarm": self.alarms, "monitor": self.monitors, "report": self.reports}[kind]
        return list(store.list())

    async def _stop_other_kind(self, asked: str) -> str | None:
        """The asked kind has nothing standing. People call a watch an
        alarm and an alarm a reminder ("I remove that alarm" for a watch
        on a person at cam 24 — Ventuno Q, 2026-11-10 — left the watch
        running and the operator removing it by hand). If exactly ONE
        thing of any kind is standing, that is what they mean: stop it and
        say so. Several: list them by kind and number. Nothing at all:
        None, and the caller keeps its own sentence."""
        others = [(k, i) for k in ("alarm", "monitor", "report") if k != asked
                  for i in self._standing_items(k)]
        if not others:
            return None
        noun = self._STANDING_NOUNS[asked]
        if len(others) == 1:
            kind, item = others[0]
            handler = {"alarm": self._handle_stop_alarm, "monitor": self._handle_stop_monitor,
                       "report": self._handle_stop_report}[kind]
            key = {"alarm": "alarm_id", "monitor": "monitor_id", "report": "report_id"}[kind]
            done = await handler({key: int(item["id"])})
            return (f"There's no {noun} set up — the one thing standing is "
                    f"{self._STANDING_NOUNS[kind]} #{item['id']} "
                    f"{self._describe_standing(item)}".rstrip() + f". {done}")
        listing = "; ".join(
            f"{self._STANDING_NOUNS[k]} #{i['id']} {self._describe_standing(i)}".rstrip()
            for k, i in others)
        return (f"There's no {noun} set up right now. Standing: {listing}. "
                f"Say which one to stop.")

    @staticmethod
    def _describe_standing(item: dict[str, Any]) -> str:
        name = item.get("name") or item.get("description") or ""
        target = item.get("target") or ""
        bits = [b for b in (f"'{name}'" if name else "", f"({target})" if target and target not in str(name) else "") if b]
        return " ".join(bits)

    async def _handle_stop_alarm(self, args: dict[str, Any]) -> str:
        items = self.alarms.list()
        ids, ask = self._pick_standing("alarm", args.get("alarm_id"), items, "alarm")
        action = str(args.get("action") or "disarm").strip().lower()
        if ask and not items and action != "silence":
            # "silence" means a ringing alarm; stopping a watch for it
            # would be wrong. A disarm/remove with no alarm standing may
            # mean the watch or report that is.
            other = await self._stop_other_kind("alarm")
            if other:
                return other
        if ask:
            return ask
        if action == "silence":
            done = [i for i in ids if self.alarms.acknowledge(i)]
            return ("Silenced." if done else
                    ("Alarm #%d isn't currently ringing." % ids[0] if len(ids) == 1
                     else "No alarm is ringing right now."))
        by_id = {int(i["id"]): i for i in items}
        removed = [i for i in ids if self.alarms.remove(i)]
        self.persist()
        if self.last_standing and self.last_standing[0] == "alarm" and self.last_standing[1] in removed:
            self.last_standing = None
        if not removed:
            return f"I don't have an alarm #{ids[0]}." if len(ids) == 1 else "I don't have those alarms."
        if len(removed) == 1:
            i = removed[0]
            return f"Disarmed and removed alarm #{i} {self._describe_standing(by_id.get(i, {}))}".rstrip() + "."
        return ("Disarmed and removed %d alarms: " % len(removed)
                + ", ".join(f"#{i} {self._describe_standing(by_id.get(i, {}))}".rstrip() for i in removed) + ".")

    async def _handle_create_report(self, args: dict[str, Any]) -> str:
        name = str(args.get("name") or "").strip() or "Report"
        query = str(args.get("query") or "").strip()
        if not query:
            return "What should the report summarize?"
        at_min = _parse_hhmm(args.get("at"))
        every = args.get("every_minutes")
        try:
            every = int(every) if every else None
        except (TypeError, ValueError):
            every = None
        import router as _router
        q = getattr(getattr(self, "tools", None), "current_question", None) or ""
        w_at, w_every = _router.schedule_from_text(q)
        if every is None and w_every is not None:
            # The question names an interval ("every hour"); a clock time
            # the model put in `at` instead is not what was asked —
            # granite wrote at="03:00" for "every hour tell me what you
            # see" (Ventuno Q CPU eval, 2026-11-10), Gemma left both
            # slots empty (NPU, 11-09). The words decide, the same way the
            # alarm takes its window from them.
            every, at_min = w_every, None
        elif at_min is None and every is None:
            at_min, every = w_at, w_every
        if query.strip().lower().rstrip(".") in _SCHEMA_EXAMPLE_QUERIES and q.strip():
            # The schema's example copied as the query: the question itself
            # is what the report should answer.
            query = q.strip()
        # Mirror create's own default so dedup compares what will be stored.
        _at = at_min if (at_min is not None or every) else 8 * 60
        dup = self.reports.find_duplicate(query=query, at_min=_at,
                                          every_minutes=every)
        if dup is not None:
            return (f"Report #{dup.id} '{dup.name}' already runs that exact "
                    f"query on that schedule; nothing new was added.")
        sched = self.reports.create(name=name, query=query, at_min=at_min, every_minutes=every)
        self.last_standing = ("report", sched.id)
        self.persist()
        return (f"Scheduled report #{sched.id} '{name}' — {sched.schedule_label()}. "
                f"I'll deliver it here (and to your alert channels) each time it runs.")

    async def _handle_stop_report(self, args: dict[str, Any]) -> str:
        items = self.reports.list()
        ids, ask = self._pick_standing("report", args.get("report_id"), items, "report")
        if ask and not items:
            other = await self._stop_other_kind("report")
            if other:
                return other
        if ask:
            return ask
        removed = [i for i in ids if self.reports.remove(i)]
        self.persist()
        if self.last_standing and self.last_standing[0] == "report" and self.last_standing[1] in removed:
            self.last_standing = None
        if not removed:
            return f"I don't have a report #{ids[0]}." if len(ids) == 1 else "I don't have those reports."
        if len(removed) == 1:
            return f"Cancelled and removed report #{removed[0]}."
        return "Cancelled and removed %d reports: %s." % (len(removed), ", ".join(f"#{i}" for i in removed))

    async def _handle_enroll_face(self, args: dict[str, Any]) -> str:
        if not self.faces:
            return "Face management isn't configured on this system."
        name = str(args.get("name") or "").strip()
        if not name:
            return "What's the person's name?"
        cam = str(args.get("camera_id") or "").strip()
        if not self.context.known_camera(cam):
            cams = [c.camera_id for c in self.visible_cameras()]
            return f"Which camera should I capture from? Available: {cams}."
        try:
            frame = await self.context.get_frame(cam)
        except Exception:
            return f"I couldn't get a clear image from {cam} to enroll {name}."
        try:
            await self.faces.enroll(name=name, frame_jpeg=frame,
                                    category=str(args.get("category") or "known"))
        except Exception:
            logger.exception("enroll_face failed")
            return f"I couldn't enroll {name} — the recognizer didn't accept the face."
        return f"Got it — I'll recognise {name} from now on."

    async def _handle_list_people(self, args: dict[str, Any]) -> str:
        if not self.faces:
            return "Face management isn't configured on this system."
        try:
            people = await self.faces.list_people()
        except Exception:
            logger.exception("list_people failed")
            return "I couldn't reach the recognizer to list people."
        names = [str(p.get("name") if isinstance(p, dict) else p) for p in people]
        return "I know: " + ", ".join(names) + "." if names else "No one is enrolled yet."

    async def _handle_forget_face(self, args: dict[str, Any]) -> str:
        if not self.faces:
            return "Face management isn't configured on this system."
        name = str(args.get("name") or "").strip()
        if not name:
            return "Whose face should I forget?"
        try:
            await self.faces.forget(name)
        except Exception:
            logger.exception("forget_face failed")
            return f"I couldn't remove {name}."
        return f"Removed {name} from the watchlist."

    # ── Persistence ───────────────────────────────────────────────
    def persist(self) -> None:
        """Write alarms/watches/reports to the state file (best-effort)."""
        if not self.cfg.state_path:
            return
        import json
        import os
        import tempfile

        data = {
            "monitors": self.monitors.export(),
            "alarms": self.alarms.export(),
            "reports": self.reports.export(),
            # Operator skill toggles are part of the durable agent state
            # too — without this a skill switched off at runtime silently
            # comes back on the next restart (its tools re-advertised).
            "disabled_skills": sorted(self.disabled_skills),
            "ring_overrides": dict(self._ring_overrides),
            "announce_app_alerts": self._announce_app_alerts,
            "app_announce": dict(self._app_announce),
        }
        try:
            d = os.path.dirname(self.cfg.state_path) or "."
            os.makedirs(d, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
            with os.fdopen(fd, "w") as fh:
                json.dump(data, fh)
            os.replace(tmp, self.cfg.state_path)  # atomic
        except Exception:  # pragma: no cover - best effort
            logger.exception("persist failed")

    def load_state(self) -> None:
        """Re-arm persisted alarms/watches/reports on startup (needs a loop)."""
        import json
        import os

        if not self.cfg.state_path or not os.path.exists(self.cfg.state_path):
            return

        try:
            data = json.loads(open(self.cfg.state_path).read())
        except Exception:
            logger.exception("could not read state file %s", self.cfg.state_path)
            return
        self.monitors.restore(data.get("monitors") or [])
        self.alarms.restore(data.get("alarms") or [], contact_for=self._emergency_contact_for)
        self.reports.restore(data.get("reports") or [])
        # Re-apply persisted skill toggles through the normal path so the
        # advertised toolset reflects them (a disabled skill's tools stay
        # unadvertised). Ignore unknown ids so a stale state file can't
        # break boot.
        ro = data.get("ring_overrides")
        if isinstance(ro, dict):
            self._ring_overrides = {
                str(k).lower(): str(v).lower() for k, v in ro.items()
                if str(v).lower() in ("siren", "pulse", "chime", "silent")}
        aa = data.get("announce_app_alerts")
        if isinstance(aa, str) and aa.lower() in self.ANNOUNCE_LEVELS:
            self._announce_app_alerts = aa.lower()
        ap = data.get("app_announce")
        if isinstance(ap, dict):
            self._app_announce = {
                str(k).strip().lower(): bool(v) for k, v in ap.items()
                if str(k).strip()}
        restored_disabled: list[str] = []
        for sid in (data.get("disabled_skills") or []):
            if self.set_skill_enabled(sid, False):
                restored_disabled.append(sid)
        # Count what was actually armed (post-dedup), not the raw persisted
        # rows — and rewrite the state file so the collapsed set is durable
        # (the pile-up doesn't come back on the next restart).
        n_mon, n_alarm, n_report = (
            len(data.get("monitors") or []), len(data.get("alarms") or []),
            len(data.get("reports") or []))
        armed_mon, armed_alarm, armed_report = (
            len(self.monitors.export()), len(self.alarms.export()),
            len(self.reports.export()))
        if (armed_mon, armed_alarm, armed_report) != (n_mon, n_alarm, n_report):
            self.persist()
        logger.info(
            "restored %d watches, %d alarms, %d reports (from %d/%d/%d persisted), "
            "%d disabled skills from %s",
            armed_mon, armed_alarm, armed_report, n_mon, n_alarm, n_report,
            len(restored_disabled), self.cfg.state_path)

    async def _handle_create_monitor(self, args: dict[str, Any]) -> str:
        kind = str(args.get("kind") or "").strip().lower()
        if kind not in ("notify", "count", "crossing"):
            return "I can 'notify' you, keep a 'count', or count line 'crossing's — which would you like?"
        thresholds: dict[str, int] = {}
        for key in ("max_count", "min_count"):
            raw = args.get(key)
            if raw is None or raw == "":
                continue
            try:
                value = int(float(raw))
            except (TypeError, ValueError):
                return f"How many should '{key}' be? I need a whole number."
            if value < 0:
                return f"'{key}' can't be negative — how many did you mean?"
            thresholds[key] = value
        if not thresholds and kind in ("count", "notify"):
            # The model dropped the number the operator said ("more than 3
            # people"): take it from the question, so the watch alerts as
            # promised instead of tallying in silence.
            thresholds = _count_thresholds_from_text(self.tools.current_question or "")
        line_given = isinstance(args.get("line"), (list, tuple)) and len(args["line"]) == 4
        if thresholds and kind == "crossing" and not line_given:
            # "More than 3 people" with no line to cross is a count request
            # that picked the wrong kind.
            kind = "count"
        if thresholds and kind == "notify":
            # "Notify me when more than 3 people…": only a count watch can
            # alert on a number, so a threshold makes it one.
            kind = "count"
        if thresholds and kind == "crossing":
            return ("A line-crossing count doesn't take a threshold — did you "
                    "mean to alert when too many are on camera at once?")
        raw_target = str(args.get("target") or "").strip()
        _extra = set(getattr(self.cfg, "detector_extra_labels", []) or [])
        _extra |= set(self.ring_defaults().keys())
        target = _normalize_watch_target(raw_target, _extra)
        if not target:
            if raw_target:
                return (f"I couldn't pick one detectable thing out of "
                        f"{raw_target!r} — what exactly should I watch for "
                        f"(a person, a car, a truck)?")
            return "What should I watch for (e.g. a person, a car)?"
        cams = self.tools._resolve_cameras(args)
        if isinstance(cams, str):  # ERROR:
            return cams
        line = args.get("line")
        if kind == "crossing":
            if not (isinstance(line, (list, tuple)) and len(line) == 4):
                return ("For crossing counts I need a line as [x1,y1,x2,y2] in "
                        "0-1 frame coordinates — where should the line go?")
            line = [float(v) for v in line]
        dup = self.monitors.find_duplicate(
            kind=kind, camera_ids=cams, target=target,
            line=line if kind == "crossing" else None,
            max_count=thresholds.get("max_count"),
            min_count=thresholds.get("min_count"),
        )
        if dup is not None:
            return (f"Watch #{dup.id} already covers that — same kind, "
                    f"target and cameras. It keeps running; nothing new "
                    f"was added.")
        try:
            mon = self.monitors.create(
                kind=kind, camera_ids=cams, target=target,
                description=str(args.get("description") or "").strip(),
                line=line if kind == "crossing" else None,
                max_count=thresholds.get("max_count"),
                min_count=thresholds.get("min_count"),
            )
            self.last_standing = ("monitor", mon.id)
        except ValueError as exc:
            # The SDK rule rejected the params (e.g. a degenerate line
            # whose two points coincide). Relay the reason so the LLM can
            # ask the user to fix it. ERROR: prefix → HTTP 400 on /monitors.
            return f"ERROR: I couldn't set that watch up — {exc}"
        except RuntimeError:
            # The converged rule library module isn't shipped with this
            # build (monitor_host loads occupancy_counting.py /
            # line_crossing.py by file path from the sibling examples/
            # tree). Same relayable ERROR: shape as the ValueError path
            # so the conversation degrades gracefully instead of dying.
            rule = self.monitors._CONVERGED.get(kind, kind)
            logger.exception("create_monitor: rule library for %r unavailable", kind)
            return (f"ERROR: I couldn't set that watch up — this build "
                    f"doesn't include the '{rule}' rule library.")
        self.persist()
        # "all cameras" reads wrong on a single-camera install (the one
        # camera IS the fleet, but the operator armed it on THAT camera
        # and expects to hear its name back).
        _fleet = {c.camera_id for c in self.visible_cameras()}
        where = ("all cameras" if len(_fleet) > 1 and set(cams) == _fleet
                 else ", ".join(cams))
        if kind == "notify":
            return (f"Done — watch #{mon.id} is live. I'll let you know whenever "
                    f"I see a {target} on {where}.")
        if kind == "crossing":
            return (f"Done — watch #{mon.id} is counting {target}s crossing the line "
                    f"on {where} (needs the tracking adapter for accurate counts).")
        limits = []
        if "max_count" in thresholds:
            limits.append(f"more than {thresholds['max_count']}")
        if "min_count" in thresholds:
            limits.append(f"fewer than {thresholds['min_count']}")
        if limits:
            return (f"Done — watch #{mon.id} is counting {target}s on {where}; "
                    f"I'll let you know when there are {' or '.join(limits)} at once.")
        return (f"Done — I'm now counting {target}s on {where} (watch #{mon.id}); "
                f"you'll see a live tally in the panel.")

    async def _handle_stop_monitor(self, args: dict[str, Any]) -> str:
        items = self.monitors.list()
        ids, ask = self._pick_standing("monitor", args.get("monitor_id"), items, "watch")
        if ask and not items:
            other = await self._stop_other_kind("monitor")
            if other:
                return other
        if ask:
            return ask
        by_id = {int(i["id"]): i for i in items}
        removed = [i for i in ids if self.monitors.remove(i)]
        self.persist()
        if self.last_standing and self.last_standing[0] == "monitor" and self.last_standing[1] in removed:
            self.last_standing = None
        if not removed:
            return f"I don't have a watch #{ids[0]} running." if len(ids) == 1 else "I don't have those watches."
        if len(removed) == 1:
            i = removed[0]
            return f"Stopped and removed watch #{i} {self._describe_standing(by_id.get(i, {}))}".rstrip() + "."
        return ("Stopped and removed %d watches: " % len(removed)
                + ", ".join(f"#{i} {self._describe_standing(by_id.get(i, {}))}".rstrip() for i in removed) + ".")

    # ── App door handlers (read-only) ─────────────────────────────
    # Relay installed catalog apps + their state. NO enable/disable/config
    # path exists here — those are operator actions in the app catalog.

    _APP_REGISTRY_UNREACHABLE = (
        "I couldn't reach the app registry right now, so I can't tell you "
        "about the installed apps. Please try again shortly."
    )

    async def _handle_list_apps(self, args: dict[str, Any]) -> str:
        """Tool handler: report the installed + ENABLED catalog apps. Reads
        the registry (cached, never raises); a down/unset registry yields a
        graceful message rather than an error."""
        if self.app_registry is None:
            return self._APP_REGISTRY_UNREACHABLE
        apps = await self.app_registry.list_apps()
        if apps is None:
            return self._APP_REGISTRY_UNREACHABLE
        muted = [a for a in apps if a.get("enabled") and self.app_muted(str(a.get("id") or ""))]
        enabled = [a for a in apps if a.get("enabled") and not self.app_muted(str(a.get("id") or ""))]
        if not enabled:
            if muted:
                return (
                    "Every installed app is muted in this agent "
                    f"({', '.join(str(a.get('name') or a.get('id')) for a in muted)}). "
                    "The operator can add one back from the skills panel."
                )
            if apps:
                return (
                    "There are catalog apps installed, but none are currently "
                    "enabled. An operator can enable one from the app catalog."
                )
            return "No catalog apps are installed on this system yet."
        lines: list[str] = []
        for a in enabled:
            manifest = a.get("manifest") or {}
            summary = manifest.get("summary") or "(no summary)"
            category = a.get("category") or manifest.get("category") or "app"
            emits = [
                str(e.get("name"))
                for e in (manifest.get("emits") or [])
                if isinstance(e, dict) and e.get("name")
            ]
            emits_str = f"; alerts: {', '.join(emits)}" if emits else ""
            lines.append(
                f"- {a.get('name') or a.get('id')} ({category}): {summary}"
                f"{emits_str}"
            )
        return "Installed and enabled apps:\n" + "\n".join(lines)

    async def _handle_app_status(self, args: dict[str, Any]) -> str:
        """Tool handler: report one installed app's live state/health,
        proxied from the registry. Read-only; degrades gracefully."""
        if self.app_registry is None:
            return self._APP_REGISTRY_UNREACHABLE
        app_id = str(args.get("app_id") or "").strip()
        if not app_id:
            return "Tell me which app — I need its id (from list_apps)."
        if self.app_muted(app_id):
            return (f"App '{app_id}' is muted in this agent — I don't relay or "
                    "query it. The operator can add it back from the skills panel.")
        status = await self.app_registry.app_status(app_id)
        if status is None:
            return self._APP_REGISTRY_UNREACHABLE
        health = status.get("health") or {}
        state = status.get("state")
        health_status = (
            health.get("status")
            or ("ready" if health.get("ready") else "not ready")
        )
        parts = [f"App '{app_id}' health: {health_status}."]
        if isinstance(state, dict) and state:
            summary = ", ".join(f"{k}={v}" for k, v in list(state.items())[:6])
            parts.append(f"State: {summary}.")
        elif state is None:
            parts.append("No live state was reported.")
        return " ".join(parts)

    async def _handle_recent_app_alerts(self, args: dict[str, Any]) -> str:
        """Tool handler (app-door ALERT RELAY, read side): report recent
        alerts fired by installed catalog apps, off the bus. Read-only —
        the agent RELAYS what an app reported; it never arms/silences it.
        Degrades to a graceful message when the alert bus isn't wired."""
        raw_window = args.get("window_seconds")
        if raw_window in (None, ""):
            window = 3600.0
        else:
            try:
                window = float(raw_window)
            except (TypeError, ValueError):
                return "ERROR: window_seconds must be a number."
        if not math.isfinite(window) or window <= 0:
            # json.loads accepts NaN/Infinity; Infinity would blow up the
            # int(window / 60) below (OverflowError), NaN would match nothing.
            return "ERROR: window_seconds must be a positive finite number."
        window = min(window, 7 * 86400.0)  # the ring holds hours, not weeks

        app_arg = args.get("app_id")
        app_id: str | None
        if app_arg in (None, "", "__any__"):
            app_id = None
        else:
            app_id = str(app_arg).strip() or None

        if app_id and self.app_muted(app_id):
            return (f"App '{app_id}' is muted in this agent — its alerts aren't "
                    "relayed here. The operator can add it back from the skills panel.")
        alerts = [
            a for a in self.context.recent_app_alerts(app_id=app_id, window_seconds=window)
            if not self.app_muted(str(a.app_id))
        ]
        if not alerts:
            scope = f"'{app_id}'" if app_id else "any app"
            mins = int(window / 60) or 1
            if not self.cfg.nats_inference_url:
                return (
                    "No app alerts — the alert bus isn't configured, so I'm "
                    "not receiving alerts from installed apps."
                )
            return f"No alerts from {scope} in the last {mins} minute(s)."
        import time as _time

        now = _time.time()
        lines = [
            f"{int(now - a.received_at)}s ago — [{a.severity}] app:{a.app_id} "
            f"on {a.camera_id}: {a.summary}"
            for a in alerts[:6]
        ]
        return "Recent app alerts:\n" + "\n".join(lines)

    # ── list_standing / system_status / show_camera ──────────────────

    @staticmethod
    def _state_words(state: str | None) -> str | None:
        """Core's recording_state as a spoken phrase; None when fine."""
        return {
            "recording": None,
            "off": "recording is turned off",
            "never": "has never recorded",
            "stalled": "recording has stalled",
            "not_recording": "is not recording right now",
        }.get(str(state or ""), f"recording state {state}" if state else None)

    def _spoken_name(self, camera_id: str | None, *, core_id: str | None = None,
                     fallback: str | None = None) -> str:
        """A camera as the user says it: the roster role, else the name."""
        specs = self.visible_cameras()
        for spec in specs:
            if camera_id and spec.camera_id == camera_id:
                return spec.role or spec.camera_id
            if core_id and spec.opennvr_camera_id is not None and str(spec.opennvr_camera_id) == str(core_id):
                return spec.role or spec.camera_id
        return fallback or camera_id or "that camera"

    async def _handle_list_standing(self, args: dict[str, Any]) -> str:
        kind = str(args.get("kind") or "all").strip().lower()
        if kind in ("watch", "watches", "monitors", "notification", "notifications"):
            kind = "monitor"
        if kind in ("alarms",):
            kind = "alarm"
        if kind in ("reports",):
            kind = "report"
        want = {"alarm", "monitor", "report"} if kind == "all" else {kind}
        if not want <= {"alarm", "monitor", "report"}:
            want = {"alarm", "monitor", "report"}

        def cams(ids: Any) -> str:
            ids = [str(i) for i in (ids or [])]
            if not ids:
                return "all cameras"
            if set(ids) >= set(self._camera_ids) and len(self._camera_ids) > 1:
                return "all cameras"
            return ", ".join(self._spoken_name(i) for i in ids)

        sections: list[str] = []
        if "alarm" in want:
            items = self.alarms.list()
            if items:
                lines = []
                for a in items:
                    bits = [f"alarm #{a['id']} '{a.get('name') or a.get('target')}'",
                            f"{a.get('target')} on {cams(a.get('camera_ids'))}"]
                    if a.get("window") and a["window"] not in ("", "any time", "always"):
                        bits.append(str(a["window"]))
                    if not a.get("active", True):
                        bits.append("disarmed")
                    if a.get("triggered"):
                        bits.append("ringing now")
                    lines.append(" — ".join(bits))
                sections.append(f"{len(items)} alarm{'s' if len(items) != 1 else ''}: " + "; ".join(lines))
            elif kind != "all":
                sections.append("No alarms are set.")
        if "monitor" in want:
            items = self.monitors.list()
            if items:
                lines = []
                for m in items:
                    what = m.get("description") or m.get("target")
                    bits = [f"watch #{m['id']} '{what}'", f"{m.get('kind')} {m.get('target')} on {cams(m.get('camera_ids'))}"]
                    if m.get("max_count") is not None:
                        bits.append(f"more than {m['max_count']}")
                    if m.get("min_count") is not None:
                        bits.append(f"fewer than {m['min_count']}")
                    if not m.get("active", True):
                        bits.append(str(m.get("status") or "stopped"))
                    lines.append(" — ".join(bits))
                sections.append(f"{len(items)} watch{'es' if len(items) != 1 else ''}: " + "; ".join(lines))
            elif kind != "all":
                sections.append("No watches are running.")
        if "report" in want:
            items = self.reports.list()
            if items:
                lines = [f"report #{r['id']} '{r.get('name')}' — {r.get('schedule')} — {r.get('query')}"
                         for r in items]
                sections.append(f"{len(items)} scheduled report{'s' if len(items) != 1 else ''}: " + "; ".join(lines))
            elif kind != "all":
                sections.append("No reports are scheduled.")
        if not sections:
            return "Nothing is set up: no alarms, no watches, no scheduled reports."
        return "\n".join(sections)

    _STATUS_UNREACHABLE = ("I couldn't reach the OpenNVR server to check the system, "
                           "so I can't tell whether the cameras are recording.")

    async def _handle_system_status(self, args: dict[str, Any]) -> str:
        if self.status_client is None:
            return "System health isn't configured on this agent (no OpenNVR server URL)."
        data = await self.status_client.status()
        if data is None:
            return self._STATUS_UNREACHABLE
        rows = [r for r in (data.get("cameras") or []) if isinstance(r, dict)]
        only = args.get("camera_id")
        if isinstance(only, str) and only.strip() and only.strip().lower() not in ("all", "every", "any", "*", ""):
            cid = only.strip()
            spec = next((c for c in self.visible_cameras() if c.camera_id == cid), None)
            core_id = str(spec.opennvr_camera_id) if spec and spec.opennvr_camera_id is not None else None
            rows = [r for r in rows if r.get("camera_id") == cid or
                    (core_id and str(r.get("open_nvr_camera_id")) == core_id)]
            if not rows:
                return f"I have no system status for {self._spoken_name(cid)}."

        def name(r: dict[str, Any]) -> str:
            return self._spoken_name(str(r.get("camera_id") or ""), core_id=str(r.get("open_nvr_camera_id") or ""),
                                     fallback=str(r.get("name") or r.get("camera_id") or "a camera"))

        offline = [name(r) for r in rows if r.get("online") is False]
        unknown = [name(r) for r in rows if r.get("online") is None]
        problems = []
        for r in rows:
            words = self._state_words(r.get("recording_state"))
            if words and r.get("recording_state") != "off":
                problems.append(f"{name(r)} {words}")
        off = [name(r) for r in rows if r.get("recording_state") == "off"]
        frozen = [name(r) for r in rows if r.get("picture") == "frozen"]
        parts: list[str] = []
        n = len(rows)
        if n == 0:
            parts.append("No active cameras.")
        elif not offline and not unknown:
            parts.append(f"All {n} cameras are online." if n != 1 else f"{name(rows[0])} is online.")
        else:
            parts.append(f"{n - len(offline) - len(unknown)} of {n} cameras online."
                         + (f" Offline: {', '.join(offline)}." if offline else "")
                         + (f" No signal yet from: {', '.join(unknown)}." if unknown else ""))
        if frozen:
            parts.append(("The picture has not changed on " if len(frozen) > 1 else "The picture has not changed on ")
                         + ", ".join(frozen)
                         + ": the same frame keeps coming back — a stuck stream or relay, or a looping file.")
        if problems:
            parts.append("Recording problems: " + "; ".join(problems) + ".")
        elif rows:
            rec = [r for r in rows if r.get("recording_state") == "recording"]
            if rec:
                parts.append(("Recording is fine on all of them." if len(rec) == n
                              else f"{len(rec)} of {n} recording."))
        if off:
            parts.append(f"Recording is turned off for {', '.join(off)}.")
        st = data.get("storage") or {}
        free, total, floor = st.get("free_gb"), st.get("total_gb"), st.get("min_free_gb")
        warning = False
        if free is not None:
            line = f"Disk: {free:g} GB free" + (f" of {total:g} GB" if total else "")
            if floor is not None:
                if free < floor:
                    line += (f" — BELOW the {floor:g} GB floor, so the oldest recordings "
                             "are being deleted to make room")
                    warning = True
                elif free < 2 * floor:
                    line += f" — close to the {floor:g} GB floor; old recordings will be deleted soon"
                    warning = True
                else:
                    line += f" (floor {floor:g} GB)"
            line += "."
        else:
            line = "I couldn't read the recording disk."
        # A disk warning goes FIRST: the compose model keeps the opening
        # and drops the tail ("I see that everything is fine right now"
        # with the disk 0.7 GB from the floor, Ventuno Q eval 2026-11-09).
        if warning:
            parts.insert(0, "WARNING, say this first: " + line)
        else:
            parts.append(line)
        return " ".join(parts)

    async def _handle_show_camera(self, args: dict[str, Any]) -> str:
        cams = self.tools._resolve_cameras(args)
        if isinstance(cams, str):
            return cams
        if len(cams) != 1:
            return "Which camera should I show? " + ", ".join(self._spoken_name(c) for c in self._camera_ids) + "."
        cam = cams[0]
        self.publish_update({"show_camera": cam})
        return f"Switched the screen to {self._spoken_name(cam)}. (The view changed; nothing was analysed.)"

    def _relay_app_alert(self, alert: Any) -> None:
        """Notification bridge (app-door ALERT RELAY): a subscribed app
        fired an alert. Push it into the SAME notification feed the demo
        polls + the Notifier webhook fan-out, so 'the PPE app flagged a
        violation' surfaces proactively — app alerts are just another
        source, labelled ``app:<id>``. Read/relay only: this reports the
        alert; it never acts on the app. Called synchronously from the
        subscriber's handler; never blocks (list append + fire-and-forget
        webhook task).

        Throttled per (app, camera) with the same cooldown the legacy
        monitor notify path uses: this runs once per bus message, so
        without it a misbehaving app alerting in a loop would spam the
        feed and fire one webhook POST per message. The full alert
        stream stays queryable via recent_app_alerts — only the PUSH
        side is rate-limited."""
        import time as _t

        if self.app_muted(str(alert.app_id)):
            logger.debug("app alert dropped (muted in the agent): app:%s", alert.app_id)
            return
        now = _t.time()
        key = (str(alert.app_id), str(alert.camera_id))
        if now - self._app_relay_last.get(key, 0.0) < self.monitors._cooldown:
            logger.debug(
                "app alert throttled (cooldown): app:%s on %s",
                alert.app_id, alert.camera_id,
            )
            return
        self._app_relay_last[key] = now
        self.monitors._notifications.append({
            "id": self.monitors._next_note_id,
            "source": f"app:{alert.app_id}",
            "text": relay_text(alert.title, alert.summary),
            "severity": str(alert.severity or "info"),
            "camera": alert.camera_id,
            # The feed always shows it (with a chime); whether the voice
            # UI also SPEAKS it is this app's own setting when the operator
            # made one, else the site policy.
            "announce": self.should_announce_app_alert(
                alert.severity, alert.app_id),
            "ts": now,
        })
        self.monitors._next_note_id += 1
        logger.info(
            "app alert relayed: app:%s on %s — %s",
            alert.app_id, alert.camera_id, alert.title,
        )
        self.notifier.fire({
            "type": "notify", "title": f"App alert: {alert.title}",
            "text": alert.summary, "camera": alert.camera_id,
            "severity": alert.severity, "source": f"app:{alert.app_id}",
            "ts": now,
        })

    async def _handle_create_task(self, args: dict[str, Any]) -> str:
        """Tool handler: queue a long-running job and acknowledge so the
        conversation continues while it runs in the background."""
        query = str(args.get("query") or args.get("description") or "").strip()
        if not query:
            return "I need a bit more detail about what to look for."
        running = next(
            (t for t in self.tasks._tasks.values()
             if t.status == "running"
             and t.query.strip().lower() == query.lower()),
            None,
        )
        if running is not None:
            return (f"Task #{running.id} is already running that exact "
                    f"search — I'll report when it finishes.")
        task = self.tasks.create(query)
        return (
            f"That one needs a closer look, so I've started it as background "
            f"task #{task.id}. I'll tell you as soon as I have the answer — "
            f"ask me anything else meanwhile."
        )

    # ── Lifecycle ─────────────────────────────────────────────────

    def list_local_devices(self, *, all_devices: bool = False) -> list[dict[str, str]]:
        """Discover camera(s) attached to THIS machine without registering them.
        Powers the demo's 'use this machine's camera' button."""
        return [
            {"camera_id": cid, "frame_url": url}
            for cid, url in discover_local_cameras(all_devices=all_devices)
        ]

    def use_local_cameras(self, *, all_devices: bool = False) -> list[CameraSpec]:
        """Discover local capture device(s) and register them at runtime so the
        agent starts using the machine's own camera with zero provisioning.
        Idempotent: cameras already registered are skipped. Returns the specs
        that were newly added."""
        added: list[CameraSpec] = []
        for cid, url in discover_local_cameras(all_devices=all_devices):
            if self.context.known_camera(cid):
                continue
            spec = CameraSpec(camera_id=cid, frame_url=url, role="local onboard camera")
            self.context.add_camera(spec)
            self.context.register_frame_source(
                cid, build_frame_source(camera_id=cid, url=url)
            )
            self.cfg.cameras.append(spec)
            added.append(spec)
        if added:
            logger.info(
                "registered %d local camera(s) at runtime: %s",
                len(added), ", ".join(f"{c.camera_id}({c.frame_url})" for c in added),
            )
        return added

    def _register_opennvr_cameras(self, specs: list[CameraSpec]) -> list[CameraSpec]:
        """Register OpenNVR-sourced camera specs that aren't known yet, wiring
        each one's frame source. This method itself never removes anything —
        deletions are handled by ``_remove_opennvr_cameras``, and ONLY from a
        successful fetch (a transient failed fetch must never tear down
        cameras that are already working). A known camera's ``frame_url`` IS
        refreshed when OpenNVR serves a new one — the URL embeds a
        short-lived MediaMTX JWT (~60 min), so keeping the boot-time URL
        means every frame fetch starts 401ing within the hour and the camera
        tile shows "no frame" forever (describe still works — KAI-C mints its
        own token — which made this bug look like a UI problem instead of an
        expired URL)."""
        added: list[CameraSpec] = []
        for spec in specs:
            if self.context.known_camera(spec.camera_id):
                self._refresh_frame_url(spec)
                continue
            self.context.add_camera(spec)
            self.context.register_frame_source(
                spec.camera_id,
                build_frame_source(camera_id=spec.camera_id, url=spec.frame_url),
            )
            self.cfg.cameras.append(spec)
            added.append(spec)
        return added

    def _remove_opennvr_cameras(self, camera_ids: set[str]) -> list[str]:
        """Forget cameras that a SUCCESSFUL OpenNVR fetch no longer lists —
        i.e. deleted or deactivated in the NVR (the internal endpoint only
        serves ``is_active`` cameras).

        Two hard safety rails: only ids in ``_opennvr_managed`` (seen in a
        successful fetch, or boot-loaded from the NVR) are ever candidates —
        a config-file or local camera passed here is ignored; and the caller
        only reaches this from a fetch that SUCCEEDED, so a transient network
        failure can never empty the roster."""
        removed: list[str] = []
        for cid in sorted(set(camera_ids) & self._opennvr_managed):
            self._opennvr_managed.discard(cid)
            if not self.context.remove_camera(cid):
                continue
            self.cfg.cameras[:] = [
                c for c in self.cfg.cameras if c.camera_id != cid
            ]
            removed.append(cid)
        return removed

    def _sync_camera_roster(self) -> None:
        """Re-bake everything that embeds the camera list after a roster
        change: the camera-id enums inside the advertised tool schemas (ids
        are baked in so the model can't invent camera names — which also
        means a stale list makes the LLM keep offering deleted cameras and
        never see added ones) and the id list the system-prompt roster and
        viewer toolset are built from."""
        self._camera_ids = [cam.camera_id for cam in self.cfg.cameras]
        self._configure_tools()

    def _refresh_frame_url(self, spec: CameraSpec) -> None:
        """Swap a known camera's frame source when its URL changed.

        OpenNVR re-mints the MediaMTX JWT baked into ``frame_url`` on every
        reconcile fetch, so the URL differs each cycle by design; rebuilding
        the frame source is just replacing a URL-holder object (no worker or
        connection to bounce), so replace-on-change is cheap and keeps the
        agent's tap token perpetually fresh. Cameras with a static URL
        (config-file sources, local devices) compare equal and are left
        untouched."""
        if not spec.frame_url:
            return
        known = next(
            (c for c in self.cfg.cameras if c.camera_id == spec.camera_id), None
        )
        if known is None or known.frame_url == spec.frame_url:
            return
        known.frame_url = spec.frame_url
        # The context may hold a distinct spec object for boot-time cameras;
        # keep it in step so UI listings show the live URL too.
        ctx_spec = self.context.get_camera(spec.camera_id)
        if ctx_spec is not None:
            ctx_spec.frame_url = spec.frame_url
        self.context.register_frame_source(
            spec.camera_id,
            build_frame_source(camera_id=spec.camera_id, url=spec.frame_url),
        )

    async def run_system_check(self):
        """Exercise every REAL capability path with a REAL payload and return
        a SystemReport. Process healthchecks say "up"; this says "works" —
        built after a field incident where the caption adapter was healthy,
        registered, and had never received a single inference (KAI-C 403)."""
        import httpx

        from system_check import DEGRADED, DOWN, OK, run_checks, tier0_flow_status

        cam_ids = [c.camera_id for c in self.cfg.cameras]
        frame_holder: dict[str, bytes] = {}

        async def check_frame():
            if not cam_ids:
                return DEGRADED, "no cameras configured"
            jpeg = await self.context.get_frame(cam_ids[0])
            frame_holder["jpeg"] = jpeg
            return OK, f"live frame from {cam_ids[0]} ({len(jpeg)} bytes)"

        async def check_detection():
            frame = frame_holder.get("jpeg")
            if frame is None:
                return DOWN, "skipped: no live frame to test with"
            resp = await self.tools._detect.infer(frame_jpeg=frame)
            dets = (resp.get("result") or {}).get("detections") or []
            labels = ", ".join(sorted({str(d.get("label")) for d in dets})) or "none"
            return OK, f"object detector answered (labels this frame: {labels})"

        async def check_vision():
            frame = frame_holder.get("jpeg")
            if frame is None:
                return DOWN, "skipped: no live frame to test with"
            try:
                resp = await self.tools._caption.infer(
                    frame_jpeg=frame, extra={"task": "scene_caption"})
            except Exception as exc:
                reason = self.tools._vision_error_reason(exc)
                return DOWN, (f"caption/VQA path failed: {reason} "
                              f"({type(exc).__name__}: {str(exc)[:120]}) — "
                              f"describe answers are detector-only until fixed")
            result = resp.get("result") or {}
            caption = (result.get("answer") or result.get("caption") or "").strip()
            if not caption:
                return DEGRADED, "caption adapter answered but returned no text"
            return OK, f"VLM answered: \"{caption[:80]}\""

        async def check_llm():
            if self.cfg.llm_provider.strip().lower() == "openai":
                if self.llm_degraded and self.llm_fallback is not None:
                    since = self.llm_degraded_since
                    ago = f" for {int(time.time() - since) // 60} min" if since else ""
                    return DEGRADED, (f"the LLM at {self.cfg.llm_base_url or self.cfg.ollama_url} is "
                                      f"unreachable{ago}; answering on the backup model "
                                      f"{self.cfg.llm_fallback_model} at {self.cfg.llm_fallback_url} (slower)")
                murl = getattr(self.ollama, "models_url", None)
                if not murl:
                    return OK, "external OpenAI-compatible endpoint (not probed)"
                headers = {}
                key = self.cfg.llm_api_key or self.cfg.ollama_token
                if key:
                    headers["Authorization"] = f"Bearer {key}"
                async with httpx.AsyncClient(timeout=8.0) as client:
                    resp = await client.get(murl, headers=headers)
                    resp.raise_for_status()
                data = resp.json() if resp.content else {}
                ids = [str(m.get("id")) for m in ((data or {}).get("data") or [])
                       if isinstance(m, dict) and m.get("id")]
                return OK, (f"OpenAI-compatible endpoint reachable"
                            + (f"; models: {', '.join(ids[:5])}" if ids else ""))
            url = f"{self.cfg.ollama_url.rstrip('/')}/api/tags"
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.get(url)
                resp.raise_for_status()
                models = [m.get("name") for m in (resp.json().get("models") or [])]
            want = self.cfg.llm_model
            if any(want == m or str(m).startswith(want) for m in models if m):
                return OK, f"Ollama reachable; model {want} present"
            return DEGRADED, (f"Ollama reachable but model {want!r} not pulled "
                              f"(have: {', '.join(models[:5]) or 'none'})")

        async def _http_ok(name, base_url):
            async with httpx.AsyncClient(timeout=6.0) as client:
                resp = await client.get(f"{base_url.rstrip('/')}/health")
                resp.raise_for_status()
            return OK, f"{name} reachable"

        async def check_stt():
            return await _http_ok("whisper (speech-to-text)", self.cfg.whisper_url)

        async def check_tts():
            return await _http_ok("piper (voice)", self.cfg.piper_url)

        async def check_alarms():
            armed = len(list(getattr(self.alarms, "_alarms", {}) or {}))
            task = getattr(self.alarms, "_task", None)
            running = bool(task is not None and not task.done())
            if armed and not running:
                return DOWN, f"{armed} alarm(s) armed but the poll engine is NOT running"
            state = "engine running" if running else "engine idle (starts with the first alarm)"
            return OK, f"{armed} alarm(s) armed; {state}"

        async def check_events():
            task = self._subscriber_task
            if self.cfg.nats_inference_url and (task is None or task.done()):
                return DOWN, "NATS subscriber is not running — no detection events reach the agent"
            # Two ages: the newest record of any kind (is the pipeline
            # publishing?) and the newest detection frame (can a question
            # be answered?). Gate records alone must not read as healthy.
            now = time.time()
            any_age = frame_age = None
            for cid in cam_ids:
                seen = self.context.last_tier0_seen(cid)
                if seen is not None:
                    any_age = now - seen if any_age is None else min(any_age, now - seen)
                ev = self.context.latest_inference(cid, adapter="tier0")
                if ev is not None:
                    age = now - ev.received_at
                    frame_age = age if frame_age is None else min(frame_age, age)
            return tier0_flow_status(frame_age, any_age)

        return await run_checks({
            "camera frame": check_frame,
            "object detection": check_detection,
            "vision (VLM describe)": check_vision,
            "language model": check_llm,
            "speech-to-text": check_stt,
            "text-to-speech": check_tts,
            "alarms": check_alarms,
            "detection events": check_events,
        })

    async def _startup_system_check(self) -> None:
        """One self-check shortly after boot, logged as a board — every
        silent-degradation bug becomes a named startup line instead of a
        confused user report days later."""
        await asyncio.sleep(25)          # let adapters/models finish warming
        try:
            report = await self.run_system_check()
        except Exception:
            logger.exception("startup system check failed to run")
            return
        logger.info("system check: %s", report.summary)
        for line in report.lines():
            (logger.info if "✅" in line else logger.error)("system check: %s", line)

    def interactive_busy(self) -> bool:
        """True while a voice/chat turn is being served. Background detection
        loops check this and skip their (expensive) frame-fetch + inference for
        that cycle, freeing the shared local models for the user's turn."""
        return self._interactive_turns > 0

    @contextlib.contextmanager
    def interactive_turn(self):
        """Mark an interactive turn in flight for its duration."""
        self._interactive_turns += 1
        try:
            yield
        finally:
            self._interactive_turns = max(0, self._interactive_turns - 1)

    async def _reconcile_opennvr_cameras(self) -> None:
        """Keep the agent's camera list in sync with OpenNVR without a restart.

        The startup fetch is one-shot, so if the agent comes up before the
        OpenNVR core has its cameras ready (the usual boot-order race when the
        stack starts together), it would otherwise stay 'disconnected' until
        someone restarted it. This loop retries through that race, picks up
        cameras registered in OpenNVR later, and — from a SUCCESSFUL fetch
        only — forgets NVR-managed cameras the NVR no longer lists (deleted
        or deactivated there; the endpoint serves is_active cameras only).
        A FAILED fetch says nothing about deletions and changes nothing."""
        url = self.cfg.opennvr_cameras_url
        if not url:
            return
        api_key = self.cfg.opennvr_api_key or self.cfg.kaic_api_key or ""
        announced_waiting = False
        while not self._stop_event.is_set():
            specs: list[CameraSpec] | None
            try:
                # The fetch is a blocking httpx call — off-thread it so we
                # never stall the event loop.
                specs = await asyncio.to_thread(
                    _load_opennvr_cameras, url=url, api_key=api_key
                )
            except Exception as exc:  # a reconcile error must never kill the loop
                logger.warning(
                    "camera-agent: OpenNVR camera reconcile failed: %s", exc
                )
                specs = None    # failure ≠ empty: never reconcile against it
            added: list[CameraSpec] = []
            removed: list[str] = []
            if specs is not None:
                added = self._register_opennvr_cameras(specs)
                fetched_ids = {s.camera_id for s in specs}
                removed = self._remove_opennvr_cameras(
                    self._opennvr_managed - fetched_ids
                )
                # Adopt AFTER computing removals: everything this successful
                # fetch listed is NVR-managed from now on.
                self._opennvr_managed |= fetched_ids
                if added or removed:
                    self._sync_camera_roster()
            have_cameras = bool(self.cfg.cameras)
            if removed:
                logger.info(
                    "camera-agent: forgot %d camera(s) no longer in OpenNVR "
                    "(deleted/deactivated there): %s",
                    len(removed), ", ".join(removed),
                )
            if added:
                logger.info(
                    "camera-agent: picked up %d OpenNVR camera(s) without a "
                    "restart: %s",
                    len(added), ", ".join(c.camera_id for c in added),
                )
                announced_waiting = False
            elif not have_cameras and not announced_waiting:
                logger.info(
                    "camera-agent: no OpenNVR cameras yet (core may still be "
                    "starting); retrying every %.0fs",
                    _OPENNVR_CAMERA_RECONCILE_FAST,
                )
                announced_waiting = True
            delay = (
                _OPENNVR_CAMERA_RECONCILE_SLOW
                if have_cameras
                else _OPENNVR_CAMERA_RECONCILE_FAST
            )
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    def contract_state(self) -> dict[str, Any]:
        """The ``GET /state`` payload (RFC-0002 contract parity): coarse
        live state in the same spirit as SDK apps' StateView payloads —
        identity-level facts, no controls, no media. Everything here is
        already visible on /health or the skills panel; /state is the
        CONTRACT-shaped door to it."""
        try:
            skills = self.skills_payload()
        except Exception:  # noqa: BLE001 — state must never 500 the probe
            skills = []
        return {
            "cameras": [cam.camera_id for cam in self.cfg.cameras],
            "monitors": len(getattr(self.monitors, "_monitors", {}) or {}),
            "skills": {
                "enabled": sum(1 for s in skills if s.get("enabled")),
                "total": len(skills),
            },
            "llm_model": self.cfg.llm_model,
            "llm_error": getattr(self, "last_llm_error", None),
            "llm_degraded": bool(getattr(self, "llm_degraded", False)),
            "vision_error": getattr(self.tools, "last_vision_error", None),
            # Which store has answered footage search since start-up.
            # This is here because a counter nobody can read is not
            # evidence: the fallback logs a warning, but the reading the
            # deletion question actually needs is index_fallback == 0,
            # and zero events produce zero log lines. Without `canonical`
            # beside it there is no way to tell "the index never served a
            # query" from "nobody ever searched" or "this build was never
            # deployed", and those are three different answers.
            "footage_search": dict(
                getattr(self.tools, "footage_search_sources", {}) or {}),
        }

    async def register_with_app_catalog(self) -> bool:
        """RFC-0002 gap 8: self-register with the App Catalog on boot, the
        way every SDK app does (POST /api/v1/apps/register, best-effort).
        Never raises; False = not registered (unwired, unreachable, or
        rejected) and the agent runs exactly as before — registration
        makes the platform SEE the agent, it gates nothing.
        """
        base = self.cfg.opennvr_api_url
        if not base:
            return False
        import socket

        own_url = (
            self.cfg.agent_contract_url
            or f"{agent_scheme(self.cfg)}://{socket.gethostname()}:{self.cfg.port}"
        ).rstrip("/")
        payload = {"url": own_url, "manifest": agent_manifest(self.cfg)}
        headers: dict[str, str] = {}
        if self._registry_key:
            # Both header shapes, same reason as the SDK: one configured
            # key must work whether the operator provisioned the internal
            # service key or a user token.
            headers["X-Internal-Api-Key"] = self._registry_key
            headers["Authorization"] = f"Bearer {self._registry_key}"
        try:
            async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
                resp = await client.post(
                    f"{base.rstrip('/')}/api/v1/apps/register",
                    json=payload, headers=headers,
                )
            if resp.status_code >= 400:
                logger.warning(
                    "app-catalog self-registration rejected: HTTP %d %s",
                    resp.status_code, resp.text[:200])
                return False
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "app-catalog self-registration failed: %s — continuing "
                "without the registry", exc)
            return False
        logger.info("registered with the App Catalog as %s", own_url)
        return True

    async def startup(self) -> None:
        # Contract parity (RFC-0002 gap 8): make the platform see the
        # flagship. Fire-and-forget so a slow core never delays boot.
        if self.cfg.opennvr_api_url:
            asyncio.create_task(
                self.register_with_app_catalog(),
                name="camera-agent-app-catalog-register",
            )
        if self.cfg.nats_inference_url:
            self._subscriber_task = asyncio.create_task(
                run_event_subscriber(
                    context=self.context,
                    nats_url=self.cfg.nats_inference_url,
                    nats_token=self.cfg.nats_inference_token,
                    stop_event=self._stop_event,
                ),
                name="camera-agent-nats-subscriber",
            )
            logger.info(
                "camera-agent: NATS subscriber started on %s",
                self.cfg.nats_inference_url,
            )
            # App-door ALERT RELAY: subscribe opennvr.alerts.app.> on the SAME
            # bus so app-emitted alerts reach the user both conversationally
            # (recent_app_alerts tool) and proactively (the notification feed,
            # via the _relay_app_alert bridge). Read/relay only — the agent
            # reports app alerts, it never acts on the app.
            self._app_alert_subscriber_task = asyncio.create_task(
                run_app_alert_subscriber(
                    context=self.context,
                    nats_url=self.cfg.nats_inference_url,
                    nats_token=self.cfg.nats_inference_token,
                    stop_event=self._stop_event,
                    on_alert=self._relay_app_alert,
                ),
                name="camera-agent-app-alert-subscriber",
            )
            logger.info(
                "camera-agent: app-alert subscriber started on %s "
                "(opennvr.alerts.app.>)",
                self.cfg.nats_inference_url,
            )
        else:
            logger.info(
                "camera-agent: NATS not configured; recent_events and "
                "recent_app_alerts tools will always report 'no events'"
            )

        # Live detection overlay for the demo's own player. Fed from
        # CORE's /events/ws, not from the bus: core's bridge is where the
        # site switch, each app's overlay permission and the box maths are
        # decided, and the agent must not re-derive any of that. Reads as a
        # platform service (INTERNAL_API_KEY → unscoped ticket) and
        # re-scopes every frame per viewer before it reaches a page — see
        # _tracks_push_visible. Read/draw only.
        if self.cfg.opennvr_api_url:
            import os as _os

            _core_key = (
                self.cfg.opennvr_api_key
                or self.cfg.kaic_api_key
                or _os.environ.get("INTERNAL_API_KEY", "")
            )
            self._core_tracks_task = asyncio.create_task(
                run_core_tracks_subscriber(
                    base_url=self.cfg.opennvr_api_url,
                    api_key=_core_key,
                    stop_event=self._stop_event,
                    on_tracks=self._relay_tracks,
                ),
                name="camera-agent-core-tracks-subscriber",
            )
            logger.info("camera-agent: overlay tracks subscriber started on %s",
                        self.cfg.opennvr_api_url)

        # Pre-warm the LLM in the background so the FIRST real question
        # doesn't pay the ~80s cold-load (Ollama loads the model into RAM
        # + prefills on first inference). We fire a throwaway one-token
        # chat; with OLLAMA_KEEP_ALIVE=-1 the model then stays resident.
        # Best-effort: failures here must never block startup.
        if self.cfg.llm_prewarm:
            self._warmup_task = asyncio.create_task(
                self._prewarm_llm(), name="camera-agent-llm-prewarm"
            )
        else:
            self._warmup_task = None
            logger.info("camera-agent: LLM pre-warm off (llm_prewarm: false); "
                        "the first question pays the cold prefill instead.")

        # Pre-warm the vision detector so its model is loaded (and its
        # weights downloaded) BEFORE the first real question. This is the
        # fix for "camera offline at startup": the ai-adapter reports
        # healthy before its model weights finish downloading, so the
        # first detect would otherwise fail. We send a tiny synthetic
        # frame and retry with backoff until the adapter answers.
        # Best-effort: never blocks startup.
        self._vision_warmup_task = asyncio.create_task(
            self._prewarm_vision(), name="camera-agent-vision-prewarm"
        )

        # Re-arm anything persisted from a previous run, then start the
        # recurring report scheduler.
        self.load_state()
        self.reports.start()

        # Keep cameras in sync with OpenNVR in the background so a boot-order
        # race (agent up before the core has cameras) self-heals without a
        # restart, and cameras added later appear on their own.
        if self.cfg.opennvr_cameras_url:
            self._camera_reconcile_task = asyncio.create_task(
                self._reconcile_opennvr_cameras(),
                name="camera-agent-opennvr-camera-reconcile",
            )
        # Boot-time capability board (see run_system_check).
        asyncio.create_task(self._startup_system_check(),
                            name="camera-agent-startup-system-check")

    async def _prewarm_llm(self) -> None:
        try:
            logger.info(
                "camera-agent: pre-warming LLM (loading model + caching the "
                "system+tools prompt prefix)…"
            )
            # Mirror the real turn's prompt shape (system prompt + tool
            # definitions) so Ollama caches that prefix's KV. Subsequent real
            # turns share the identical system+tools prefix, so even the FIRST
            # question skips the expensive cold prefill — not just the model
            # weight load. (KEEP_ALIVE=-1 keeps the cache resident.)
            system = self.build_system_prompt(clock=False)
            tools = self.tool_definitions
            window = int(getattr(self.cfg, "llm_window_tokens", 0) or 0)
            if window:
                # The same cut a turn makes (prompt_budget): a fixed window
                # refuses the whole list, and a refused warm-up warms nothing.
                tools = _prompt_budget.fit(system=system, history=[], user_turn="hello",
                                           tools=tools, window=window, max_tokens=1).tools
            await self.ollama.chat(
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": "hello"},
                ],
                tools=tools,
                max_tokens=1,
            )
            # What was cached, so a turn that arrives with a DIFFERENT prefix
            # says so instead of silently paying the prefill again. Measured
            # on a CPU host: 4,958 tokens cached, a turn reusing 1,267 of
            # them, 288 s of all eight cores — and nothing in the log.
            self._warm_prefix = _prefix_fingerprint(system, tools)
            logger.info("camera-agent: LLM warm — first question will be fast "
                        "(prefix %s/%s).", *self._warm_prefix)
        except Exception as exc:
            logger.warning(
                "camera-agent: LLM pre-warm failed (%s); the first question "
                "will pay the cold-start cost instead.",
                exc,
            )

    # A small valid white JPEG (32x32) — just enough to make the detector
    # load its model; YOLOv8 returns no detections on it.
    _WARMUP_JPEG = base64.b64decode(
        "/9j/4AAQSkZJRgABAgAAAQABAAD//gARTGF2YzU4LjEzNC4xMDAA/9sAQwAIBAQEBAQFBQUF"
        "BQUGBgYGBgYGBgYGBgYGBwcHCAgIBwcHBgYHBwgICAgJCQkICAgICQkKCgoMDAsLDg4OEREU"
        "/8QASwABAQAAAAAAAAAAAAAAAAAAAAcBAQAAAAAAAAAAAAAAAAAAAAAQAQAAAAAAAAAAAAAA"
        "AAAAAAARAQAAAAAAAAAAAAAAAAAAAAD/wAARCAAgACADASIAAhEAAxEA/9oADAMBAAIRAxEA"
        "PwC/gAAAAAAA/9k="
    )

    async def _prewarm_vision(self, *, attempts: int = 10, backoff_s: float = 6.0) -> None:
        """Force the detection adapter to load its model before the first
        real question. Retries over a window so it bridges the background
        weight download (the ai-adapter is 'healthy' before weights land)."""
        for attempt in range(1, attempts + 1):
            try:
                await self.detection_client.infer(frame_jpeg=self._WARMUP_JPEG)
                logger.info("camera-agent: vision detector warm (attempt %d).", attempt)
                return
            except Exception as exc:
                logger.info(
                    "camera-agent: vision pre-warm attempt %d/%d not ready (%s)",
                    attempt, attempts, exc,
                )
                await asyncio.sleep(backoff_s)
        logger.warning(
            "camera-agent: vision detector did not warm up after %d attempts; "
            "the first camera question may report the camera offline until the "
            "adapter finishes loading its model.",
            attempts,
        )

    async def shutdown(self) -> None:
        self._stop_event.set()
        self.monitors.stop_all()
        self.alarms.stop_all()
        self.reports.stop_all()
        for task, label in (
            (self._subscriber_task, "subscriber"),
            (self._app_alert_subscriber_task, "app-alert subscriber"),
            (self._camera_reconcile_task, "camera reconcile"),
        ):
            if task is None:
                continue
            try:
                await asyncio.wait_for(task, timeout=5.0)
            except asyncio.TimeoutError:
                task.cancel()
            except Exception:
                logger.exception("%s shutdown raised", label)
        # Close all reusable HTTP clients so pytest / uvicorn don't
        # log warnings about unclosed AsyncClient instances on exit.
        closers = [
            self.whisper.aclose(), self.ollama.aclose(), self.piper.aclose(),
            self.caption_client.aclose(), self.detection_client.aclose(),
            self.recognition_client.aclose(), self.kaic_capabilities.aclose(),
        ]
        if self.faces:
            closers.append(self.faces.aclose())
        if self.auth:
            closers.append(self.auth.aclose())
        if self.recordings:
            closers.append(self.recordings.aclose())
        if self.app_registry:
            closers.append(self.app_registry.aclose())
        if self.skills_registry:
            closers.append(self.skills_registry.aclose())
        await asyncio.gather(*closers, return_exceptions=True)

    # ── System prompt construction ────────────────────────────────

    def unavailable_capabilities_hint(self) -> str:
        """A compact, dynamic system-prompt note about capabilities that are
        NOT available this turn, so the model can proactively (and honestly)
        tell the user "I can't do X — no adapter/app provides it" and point at
        the install path, WITHOUT ever claiming to perform it.

        Built from ``skills_payload()`` — the single source of truth for
        per-skill availability. A skill is listed here only when it's genuinely
        known-unavailable: either its backend requirement is unmet (``available``
        false) or KAI-C affirmatively reports no adapter advertising its backing
        task (``tasks_available`` false). This degrades cleanly: when KAI-C is
        unreachable ``tasks_available`` is True for every skill (see
        ``skills_payload``), so we never over-claim that a working tool is
        unavailable — an unknown capability just stays off this list.

        Guidance ONLY — this adds no tool and grants no enable/install action.
        Empty string when every capability is available (no tokens spent)."""
        # A prompt hint must never be able to break turn construction — if
        # skills_payload() ever raises, drop the hint rather than the prompt.
        try:
            payload = self.skills_payload()
        except Exception:
            logger.exception("unavailable_capabilities_hint: skills_payload failed")
            return ""
        lines: list[str] = []
        for s in payload:
            # Skip installed catalog-app entries — those are always available
            # (an operator enabled them) and carry no adapter/app suggestion.
            if s.get("source") == "app":
                continue
            unavailable = (not s.get("available")) or (not s.get("tasks_available"))
            if not unavailable:
                continue
            suggestion = ""
            adapters = s.get("suggested_adapters") or []
            apps = s.get("suggested_apps") or []
            if adapters:
                suggestion = (
                    f"suggest installing the {', '.join(adapters)} adapter"
                    f" via AI Adapters"
                )
            elif apps:
                suggestion = (
                    f"suggest installing the {', '.join(apps)} app"
                    f" via the App Catalog"
                )
            name = str(s.get("name") or s.get("id"))
            lines.append(
                f"- {name}: unavailable"
                + (f" — {suggestion}" if suggestion else "")
            )
        if not lines:
            return ""
        return (
            "UNAVAILABLE CAPABILITIES (no adapter/app currently provides these). "
            "If the user asks for one of these, say plainly that it isn't "
            "available right now, briefly "
            + ("suggest installing the named adapter/app in OpenNVR's AI "
               "Adapters / App Catalog")
            + ", and do NOT claim to perform it or make up a result:\n"
            + "\n".join(lines)
        )

    IDENTITY_LINE = (
        "You are the OpenNVR Agent, this system's camera agent. Speak in "
        "the FIRST person, never the third. When you have looked at a "
        "camera, report it as 'I see…' or 'I'm watching…'. When you have "
        "not looked — a greeting, a question you cannot answer, a request to "
        "set or remove something — answer plainly and never begin with "
        "'I see'. If asked your name, say you're the OpenNVR Agent."
    )

    def _roster_lines(self) -> str:
        return "\n".join(
            f"- {cam.camera_id}: {cam.role}" for cam in self.visible_cameras()
        )

    @staticmethod
    def _clock_line() -> str:
        """Per-turn wall clock, in the container's local timezone (TZ is
        passed through by the compose files). Without this the model cannot
        turn "today" or "the last 30 minutes" into the ISO 8601 window that
        search_history / describe_window take — it would have to guess the
        date, and small models guess their training cutoff."""
        from datetime import datetime as _dt
        _now = _dt.now().astimezone()
        return (
            f"The current date and time is "
            f"{_now.strftime('%A %Y-%m-%d %H:%M (UTC%z)')}. 'Yesterday', 'this "
            f"morning', 'last night' and every other relative time are counted "
            f"from THIS clock, never from memory. When a tool takes an ISO 8601 "
            f"time window, compute it from this clock and include the timezone "
            f"offset (e.g. {_now.strftime('%Y-%m-%dT%H:%M:00%z')})."
        )

    def build_compose_prompt(self) -> str:
        """The short system prompt for a routed turn (router.py, Tier 0):
        the tool has already run; the model only says the answer."""
        from router import compose_prompt

        return compose_prompt(self.IDENTITY_LINE, self.cfg.system_prompt,
                              self._roster_lines(), self._clock_line())

    def build_system_prompt(self, *, clock: bool = True) -> str:
        """Compose the system prompt the LLM sees: the agent's identity + the
        operator's base prompt + a per-camera roster + task guidance.

        ``clock=False`` leaves the per-turn clock OUT. Ollama's chat template
        renders the tool schemas inside the system turn, AFTER this text, so
        a clock anywhere in here sits before ~3.5k tokens of schemas and
        changes every minute — the whole prefix re-prefilled per turn. The
        JSON /converse path therefore carries the clock in the user turn
        (see _user_turn); the streaming /ws path keeps it here because that
        context is built once per session and stays byte-identical for the
        session's length."""
        roster = self._roster_lines()
        clock_line = self._clock_line()
        # Which tools the LLM can actually call this turn — guidance below
        # must never route to a tool that isn't advertised (a small model
        # will either stall or 'improvise' with a live-scene tool instead).
        advertised = {
            t["function"]["name"] for t in (self.tool_definitions or ())
        }
        # Nothing per-turn in here: everything below is byte-identical
        # across turns, which is what lets Ollama keep its KV cache for the
        # system text AND the tool schemas rendered after it.
        prompt = (
            f"{self.IDENTITY_LINE}\n\n"
            f"{self.cfg.system_prompt.strip()}\n\n"
            f"Cameras available to you:\n{roster}\n\n"
            f"Always pass one of the camera_id values exactly as listed "
            f"when calling a tool.\n\n"
            f"Your replies are SPOKEN ALOUD and come ONLY from the tool result. "
            f"Refer to each camera by its location (e.g. 'the front door'), "
            f"never its raw id like 'front_door'. Answer in 1-2 short, natural "
            f"sentences a person would say out loud — no ids, colons, lists, or "
            f"markdown.\n"
            f"Give the ANSWER directly. Never reply with filler INSTEAD of an "
            f"answer ('I'll check', 'let me see', 'one moment') — if you need to "
            f"look, call the tool and then state what you found.\n\n"
            f"You can look at ONE camera, SEVERAL, or 'all' of them — pass "
            f"camera_id='all' (or a camera_ids list) when the user asks about "
            f"every camera or more than one. If the user names NO camera and "
            f"none is selected, look at all of them and say which camera each "
            f"finding is on."
        )
        # Tool-specific guidance is emitted ONLY for tools the model can
        # actually call this turn. Teaching a small model a route to a tool
        # that enabled_tools hides makes it stall ("I'll look into it") or
        # substitute a live-scene tool — the field bug behind past-tense
        # questions being answered with the current frame.
        if "create_monitor" in advertised:
            prompt += (
                "\n\nFor STANDING requests — 'notify me when you see…', 'let "
                "me know if…', 'keep counting…', 'count people entering…', "
                "'watch cam X for…' — call create_monitor (kind 'notify', "
                "'count', or 'crossing' for line entry counts) instead of a "
                "one-off detection, and confirm what you'll watch. Use "
                "stop_monitor to cancel one."
            )
        if "create_alarm" in advertised:
            prompt += (
                "\n\nFor URGENT, ringing requests — 'sound an alarm if…', "
                "'fire alarm', 'alert me loudly if…', 'alarm if a person is "
                "seen after 6pm' — call create_alarm (not create_monitor). "
                "Extract any time window into 'after'/'before' as 24h 'HH:MM' "
                "(e.g. 6pm → after '18:00'). An alarm rings until "
                "acknowledged; use stop_alarm to silence or disarm it."
            )
        if "create_report" in advertised:
            prompt += (
                "\n\nFor RECURRING summaries — 'every morning summarize "
                "overnight activity', 'daily 7am rundown', 'every hour tell "
                "me the count' — call create_report (set 'at' HH:MM for a "
                "daily time, or 'every_minutes'). Use stop_report to cancel "
                "one."
            )
        # Long footage reviews as background work — ONLY when the tool is
        # actually callable. Advertising this route unconditionally taught
        # small models to promise "I'll look into it" (or fall back to a live
        # detect_objects look) on every past-tense question in demos where
        # create_background_task isn't exposed — the field bug behind
        # "asked about a person today, got told about a potted plant".
        # search_history stays the FIRST answer for the past; the background
        # task is for spans it can't cover quickly.
        if "create_background_task" in advertised:
            prompt += (
                "\n\nFor a DEEP review of the recorded past that a quick "
                "search_history / search_footage call can't answer (e.g. "
                "'check every camera for anyone in a red shirt last week') — "
                "call create_background_task with a short description, tell "
                "the user you'll look into it and get back to them, and keep "
                "the conversation going. You'll deliver the result when the "
                "task finishes."
            )
        # Proactive honesty about capabilities that aren't wired this turn:
        # a compact, dynamic list so the model can say "I can't do X — install
        # the adapter/app" instead of hallucinating a result. Empty (and thus a
        # no-op) when everything is available, or when KAI-C is unreachable and
        # availability is unknown (we never over-claim unavailability).
        unavailable_hint = self.unavailable_capabilities_hint()
        if unavailable_hint:
            prompt += f"\n\n{unavailable_hint}"
        # Disable Qwen3-style "thinking" for snappy tool-calling when the
        # operator opted out. Only appended when llm_think is explicitly False,
        # so non-thinking models (qwen2.5, llama3.2, …) are unaffected.
        if getattr(self.cfg, "filler_source", "template") == "model" and getattr(self.cfg, "thinking_aloud", False):
            prompt += (
                "\n\nWhen you call a tool, also write ONE short sentence (under twelve "
                "words) telling the user what you are about to check — for example "
                "'Let me look at the gate camera between two and three.' That is the "
                "one place such a sentence belongs: beside the tool call, never "
                "instead of it. Never guess the answer in that sentence."
            )
        # Last of the prose when it is here at all (see the docstring). Only
        # Qwen3's ``/no_think`` switch may follow: a control token the model
        # wants at the very end, constant across turns.
        if clock:
            prompt += "\n\n" + clock_line
        # Qwen3's switch, and Qwen3's only: granite and Gemma read it as a
        # stray line of text at the end of their instructions (the NPU
        # prompt dump, 2026-11-07).
        if self.cfg.llm_think is False and "qwen" in (self.cfg.llm_model or "").lower():
            prompt += "\n\n/no_think"
        return prompt


# ── Pipecat pipeline factory ───────────────────────────────────────


def available_cores() -> int:
    """CPU cores THIS process may actually use: the scheduler affinity
    mask, further capped by a cgroup CPU quota (``docker run --cpus``,
    compose ``cpus:``), which ``os.cpu_count()`` never reflects. Never
    below 1."""
    cores = None
    try:
        cores = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        pass
    cores = cores or os.cpu_count() or 1
    quota: float | None = None
    try:  # cgroup v2
        raw = Path("/sys/fs/cgroup/cpu.max").read_text().split()
        if raw and raw[0] != "max":
            quota = float(raw[0]) / float(raw[1])
    except (OSError, ValueError, IndexError):
        try:  # cgroup v1
            q = float(Path("/sys/fs/cgroup/cpu/cpu.cfs_quota_us").read_text())
            per = float(Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us").read_text())
            if q > 0 and per > 0:
                quota = q / per
        except (OSError, ValueError):
            pass
    if quota:
        cores = min(cores, max(1, int(math.ceil(quota))))
    return max(1, int(cores))


def turn_hardware_profile(cfg: Any, cores: int | None = None) -> dict[str, Any]:
    """Resolve the turn-taking knobs against the hardware the agent is
    running on. ``auto`` picks the semantic detector wherever it has a
    core to run on, and one onnxruntime thread per verdict (measured
    fastest on ≤4 cores: ~60 ms; two threads only pay off from 8 cores).
    Explicit config values are honoured verbatim."""
    cores = int(cores if cores is not None else available_cores())
    wanted = str(getattr(cfg, "turn_detector", "auto") or "auto").strip().lower()
    if wanted not in ("auto", "smart", "timer"):
        logger.warning("turn_detector=%r is not auto|smart|timer; using auto", wanted)
        wanted = "auto"
    if wanted == "auto":
        detector = "smart" if cores >= 2 else "timer"
        why = ("auto: Smart Turn v3 has a core to run on" if detector == "smart"
               else "auto: single core — silence timer, no model")
    else:
        detector, why = wanted, "set in config"
    threads = getattr(cfg, "turn_cpu_threads", None)
    if threads is None:
        threads = 2 if cores >= 8 else 1
    threads = max(1, min(int(threads), cores))
    return {
        "cores": cores,
        "detector": detector,
        "cpu_threads": threads,
        "math_threads": os.environ.get("OMP_NUM_THREADS", "unset"),
        "reason": why,
    }


def describe_turn_profile(cfg: Any) -> str:
    p = turn_hardware_profile(cfg)
    if p["detector"] == "smart":
        return (f"Smart Turn v3 (semantic end-of-turn) on CPU, "
                f"{p['cpu_threads']} onnxruntime thread(s), BLAS/OMP threads="
                f"{p['math_threads']}; {p['cores']} core(s) available ({p['reason']})")
    return (f"silence timer ({float(getattr(cfg, 'turn_timer_secs', 0.8)):.2f}s), "
            f"no turn model; {p['cores']} core(s) available ({p['reason']})")


def build_user_turn_params(cfg: Any, runtime: Any = None) -> Any:
    """The user aggregator's parameters — where turn-taking lives in
    Pipecat's user aggregator. Silero VAD opens a turn; **Smart Turn v3** (the
    bundled semantic end-of-turn model, CPU) closes it; the aggregator's
    ``user_turn_stop_timeout`` is the last resort so a turn never hangs.
    Interruptions stay off (the demo client sends no cancel frames).

    Sized to the hardware by ``turn_hardware_profile``: the model's
    onnxruntime thread count follows the cores available, and a
    single-core box gets a plain silence timer instead of the model."""
    from pipecat.audio.vad.silero import SileroVADAnalyzer
    from pipecat.processors.aggregators.llm_response_universal import LLMUserAggregatorParams
    from pipecat.turns.user_start import VADUserTurnStartStrategy
    from pipecat.turns.user_turn_strategies import UserTurnStrategies

    profile = turn_hardware_profile(cfg)
    start = build_interruption_strategy(cfg, runtime=runtime)
    if profile["detector"] == "smart":
        from pipecat.audio.turn.smart_turn.base_smart_turn import SmartTurnParams
        from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
        from pipecat.turns.user_stop import TurnAnalyzerUserTurnStopStrategy

        stop = TurnAnalyzerUserTurnStopStrategy(
            turn_analyzer=LocalSmartTurnAnalyzerV3(
                cpu_count=int(profile["cpu_threads"]),
                params=SmartTurnParams(
                    stop_secs=float(getattr(cfg, "turn_stop_secs", 2.0)),
                    max_duration_secs=float(getattr(cfg, "turn_max_secs", 8.0)),
                ),
            ),
        )
    else:
        from pipecat.turns.user_stop import SpeechTimeoutUserTurnStopStrategy

        stop = SpeechTimeoutUserTurnStopStrategy(
            user_speech_timeout=float(getattr(cfg, "turn_timer_secs", 0.8)),
        )

    return LLMUserAggregatorParams(
        vad_analyzer=SileroVADAnalyzer(params=turn_vad_params(cfg)),
        user_turn_strategies=UserTurnStrategies(
            start=[start],
            stop=[stop],
        ),
        user_turn_stop_timeout=float(getattr(cfg, "turn_stop_timeout_secs", 6.0)),
    )


def interruption_gate(cfg: Any, runtime: Any = None) -> "Any":
    """The rule set for ``turns.GatedInterruptionStartStrategy`` from
    config: thresholds, the agent's name, and the site's own vocabulary
    (camera ids, names and roles) so "the gate camera" reads as addressed
    to the agent."""
    from turns import InterruptionGate

    site: list[str] = []
    for cam in (getattr(cfg, "cameras", None) or []):
        for attr in ("camera_id", "name", "role"):
            v = getattr(cam, attr, None)
            if v:
                site.append(str(v))
    site += ["camera", "cameras", "gate", "plate", "plates", "alarm", "alarms",
             "recording", "recordings", "footage", "monitor", "watch", "zone"]
    return InterruptionGate(
        min_ms=float(getattr(cfg, "interrupt_min_ms", 300.0)),
        min_words=max(1, int(getattr(cfg, "interrupt_min_words", 2))),
        addressee=bool(getattr(cfg, "interrupt_addressee", True)),
        agent_name=str(getattr(cfg, "agent_name", "") or ""),
        site_words=tuple(site),
    )


def build_interruption_strategy(cfg: Any, runtime: Any = None) -> Any:
    """The user-turn START strategy for the streaming pipeline, by the
    ``interruptions`` setting: gated (turns.py), eager (plain VAD, any
    speech interrupts) or off (the agent always finishes)."""
    from pipecat.turns.user_start import VADUserTurnStartStrategy

    mode = str(getattr(cfg, "interruptions", "gated") or "gated").strip().lower()
    if mode == "off":
        return VADUserTurnStartStrategy(enable_interruptions=False)
    if mode == "eager":
        return VADUserTurnStartStrategy(enable_interruptions=True)
    if mode != "gated":
        logger.warning("interruptions=%r is not gated|eager|off; using gated", mode)
    from turns import make_start_strategy

    gate = interruption_gate(cfg, runtime)
    log = getattr(runtime, "interruption_log", None) if runtime is not None else None

    def _record(event: dict[str, Any]) -> None:
        if log is not None:
            log.append({"ts": time.time(), **event})

    return make_start_strategy(gate, on_decision=_record)


def build_core_processors(runtime: CameraAgentRuntime, *, user_params: Any = None) -> tuple[list, Any]:
    """The processors between the transport's input and output —
    STT → user aggregator → LLM → TTS — plus the assistant aggregator
    that closes the loop, and the shared ``LLMContext``. Split from the
    transport so a test can run the real pipeline without a WebSocket.
    """
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair

    from services import (
        OpenNvrOllamaLLM,
        OpenNvrPiperTTS,
        OpenNvrWhisperSTT,
    )

    stt = OpenNvrWhisperSTT(
        client=runtime.whisper,
        trailing_silence_secs=runtime.cfg.stt_trailing_silence_secs,
    )
    llm = OpenNvrOllamaLLM(
        client=runtime.ollama,
        tools=runtime.tool_definitions,
        tool_handlers=runtime.tool_handlers,
        temperature=runtime.cfg.llm_temperature,
        max_tokens=runtime.cfg.llm_max_tokens,
        clock_line=getattr(runtime, "_clock_line", None),
        # The real runtime answers a streamed turn with the same turn the
        # request path runs (router, forced grounding, the window fit,
        # the backup model, the reply guards); a bare test runtime keeps
        # the service's inline loop.
        turn_runner=_streaming_turn_runner(runtime) if isinstance(runtime, CameraAgentRuntime) else None,
    )
    tts = OpenNvrPiperTTS(client=runtime.piper)

    # No clock in the system prompt (see _user_turn): the voice service
    # puts it in the user turn, after the cached system+tools prefix.
    context = LLMContext(messages=[
        {"role": "system", "content": runtime.build_system_prompt(clock=False)},
    ])
    aggregators = LLMContextAggregatorPair(
        context, user_params=user_params or build_user_turn_params(runtime.cfg, runtime),
    )
    return [stt, aggregators.user(), llm, tts, aggregators.assistant()], context


def _streaming_turn_runner(runtime: CameraAgentRuntime):
    """``async (history, text) -> reply`` for the streaming LLM service:
    the agent's full turn, speaking its thinking-aloud lines as a voice
    turn does (they reach the page over /updates with audio)."""
    async def run(history: list[dict[str, str]], text: str):
        reply = await _run_conversation_turn(runtime, list(history), text, speak_progress="voice")
        # What text mode returns in its HTTP response — the frames the
        # tools looked at and which cameras — goes to the page over
        # /updates here, so a streamed answer shows its evidence too.
        try:
            runtime.publish_update({"turn": {
                "reply": reply,
                "cameras_used": list(getattr(runtime.tools, "last_cameras_used", []) or []),
                "frames": _frames_for(runtime),
            }})
        except Exception:  # noqa: BLE001 — the page's extras never cost the answer
            logger.debug("streaming turn: could not publish the turn's frames", exc_info=True)
        return reply, {"end": bool(getattr(runtime, "last_turn_closed", False))}
    return run


def build_pipeline_task(runtime: CameraAgentRuntime, transport: Any) -> Any:
    """Construct one Pipecat pipeline per WebSocket conversation.
    Imported here (not at module top) so the camera-agent module
    stays importable in test environments without Pipecat.

    Turn-taking: Pipecat's user aggregator owns it. Silero VAD
    opens a turn; **Smart Turn v3** — Pipecat's semantic end-of-turn
    model, bundled with the wheel and run on CPU with onnxruntime —
    closes it, so a pause mid-sentence ("show me the… gate camera") no
    longer ends the turn the way a silence timer did, and background
    noise that Whisper would transcribe as a phantom question is not
    a turn at all. See ``build_user_turn_params``.
    """
    from pipecat.pipeline.pipeline import Pipeline
    from pipecat.pipeline.task import PipelineParams, PipelineTask

    from services import StreamEvents

    core, _context = build_core_processors(runtime)
    stt, user_agg, llm, tts, assistant_agg = core
    pipeline = Pipeline([
        transport.input(),
        stt,
        user_agg,
        llm,
        tts,
        StreamEvents(),          # transcript / sentences / turn state as JSON beside the audio
        transport.output(),
        assistant_agg,
    ])

    return PipelineTask(
        pipeline,
        params=PipelineParams(enable_metrics=True),
        # The bundled demo client speaks raw PCM, not RTVI.
        enable_rtvi=False,
    )


def turn_vad_params(cfg: Any) -> Any:
    """Silero VAD parameters for turn *start* (Smart Turn decides the
    end). The stop window is short on purpose — with a semantic
    end-of-turn model the VAD only has to notice a pause, not judge
    it; Pipecat's guidance is 0.2 s."""
    from pipecat.audio.vad.vad_analyzer import VADParams

    return VADParams(
        confidence=float(getattr(cfg, "vad_confidence", 0.55)),
        start_secs=float(getattr(cfg, "vad_start_secs", 0.15)),
        stop_secs=float(getattr(cfg, "vad_stop_secs", 0.2)),
        min_volume=float(getattr(cfg, "vad_min_volume", 0.08)),
    )


# ── FastAPI app + WebSocket entry point ────────────────────────────


AGENT_VERSION = "1.0.0"


def relay_text(title: str | None, summary: str | None) -> str:
    """One line for the feed / the voice: ``title — summary``, unless the
    summary already restates the title (SDK alerts often do: "Monitored
    plate X seen — Monitored plate X seen: License plate…"), in which
    case the summary alone."""
    t = " ".join(str(title or "").split())
    m = " ".join(str(summary or "").split())
    if not m:
        return t
    if not t:
        return m
    if m.lower().startswith(t.lower().rstrip(".:")):
        return m
    return f"{t} — {m}"


def agent_scheme(cfg: Any) -> str:
    return "https" if getattr(cfg, "tls_certfile", None) else "http"


def agent_ui_url(cfg: Any | None) -> str:
    """Where the catalog's "Open app" button sends the operator's
    browser: the agent's own web UI (``/demo``). ``agent_public_url``
    when the operator set one (a LAN hostname, a reverse proxy);
    otherwise the catalog's ``{host}`` placeholder — the hostname the
    operator is browsing OpenNVR from — on the agent's port, which is
    how the compose overlay publishes it."""
    if cfg is None:
        return "http://{host}:9100/demo"
    public = (getattr(cfg, "agent_public_url", None) or "").rstrip("/")
    if public:
        return f"{public}/demo"
    return f"{agent_scheme(cfg)}://{{host}}:{getattr(cfg, 'port', 9100)}/demo"


def agent_manifest(cfg: Any | None = None) -> dict[str, Any]:
    """RFC-0002 gap 8 (contract parity): the flagship app's identity, in
    the same shape every SDK app serves. AppManifest is an identity
    dataclass, not a base class — the agent still doesn't ride
    Detector/FrameApp/AlertSubscriber (that debt stays on the SDK-rule
    conformance allowlist); what changes is that the App Catalog and the
    skills registry can finally SEE it.

    ``requires_tasks`` is empty on purpose: every capability degrades
    gracefully (that's the agent's whole design), so nothing is a hard
    requirement the catalog should warn about.

    The agent is a full application with its own web UI, so the manifest
    declares ``ui_mode="external"``: the catalog shows an "Open app"
    button to ``ui_url`` instead of trying to embed a sandboxed ``/ui``.
    """
    from opennvr_app_sdk import AppManifest

    return AppManifest(
        id="camera-agent",
        # No camera picker: the agent is a platform component on the site
        # key, and every user already sees only their own cameras through it.
        camera_picker=False,
        # …and it runs on all of them: the platform holds a pick for the
        # agent on every live camera, so the skills below are in every
        # camera's set while the agent is enabled — captions and VQA on
        # every visit, which is what "ask the agent about any camera"
        # costs. Disable the agent and they leave every set.
        all_cameras=True,
        enrich_tasks=["image_captioning", "vqa"],
        name="OpenNVR Agent",
        version=AGENT_VERSION,
        category="assistant",
        summary=(
            "Conversational monitoring agent: looks at cameras, answers "
            "questions, runs watch monitors, and relays app alerts. Every "
            "capability degrades gracefully when its backend is absent."
        ),
        requires_tasks=[],
        has_ui=True,
        ui_mode="external",
        ui_url=agent_ui_url(cfg),
    ).to_dict()


def _tracks_push_visible(pushed: Any) -> bool:
    """May THIS session's socket receive ``pushed``?

    A tracks push names a camera; it is honoured against the session's
    per-camera scope exactly as the HTTP gate would honour a request, so
    a viewer never receives boxes for a camera they may not watch. This
    is the re-scoping the unscoped service ticket to core relies on.
    Everything else on the socket is site-wide status and passes."""
    tr = pushed.get("tracks") if isinstance(pushed, dict) else None
    if not isinstance(tr, dict):
        return True
    scope = camera_scope()
    return scope is None or tr.get("camera") in scope


def build_app(runtime: CameraAgentRuntime) -> FastAPI:
    app = FastAPI(title="OpenNVR camera-agent", version=AGENT_VERSION)

    @app.on_event("startup")
    async def _startup() -> None:
        await runtime.startup()

    @app.on_event("shutdown")
    async def _shutdown() -> None:
        await runtime.shutdown()

    # ── Auth gate (auth_mode="opennvr") ────────────────────────────
    # One HTTP middleware instead of per-route dependencies: a single
    # place to read, and no signature churn across ~40 endpoints. Tier
    # ranks: viewer < operator < admin. The PAGE SHELL stays open (it
    # renders the login overlay); every data/action endpoint is gated.
    _TIER_RANK = {"viewer": 0, "operator": 1, "admin": 2}
    # /manifest and /state are the RFC-0002 contract surface: core's App
    # Catalog probes them without an OpenNVR bearer (same trust story as
    # /health — identity + coarse live state, no controls, no media).
    _OPEN_PATHS = {"/health", "/manifest", "/state",
                   "/auth/login", "/auth/refresh", "/agent"}

    def _user_tier(user: dict[str, Any]) -> str:
        if user.get("is_superuser"):
            return "admin"
        role = str(user.get("role_name") or "").lower()
        if role == "admin":
            return "admin"
        if role == "operator":
            return "operator"
        return "viewer"

    def _required_tier(method: str, path: str) -> str:
        if method == "POST" and (path.startswith("/skills/")
                                 or path == "/notify/test"):
            return "admin"          # governance surface
        if method == "PUT" and path == "/alarm-defaults":
            return "admin"          # site policy, same shelf as skills
        if method in ("POST", "DELETE") and (
            path.startswith(("/monitors", "/alarms", "/tasks", "/reports"))
            or path in ("/devices/use", "/reset")
        ):
            return "operator"       # arm/create/ack/remove verbs
        return "viewer"             # look + chat (/ask, /converse, /say, GETs)

    def _scoped_rules(rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Monitors/alarms the caller may see: every camera the rule
        watches must be in their scope (a rule armed on the yard is not a
        guard-of-the-gate's business, even if it also covers the gate)."""
        return [r for r in rules
                if all(camera_in_scope(str(c)) for c in (r.get("camera_ids") or []))]

    def _rule_visible(rules: list[dict[str, Any]], rule_id: int) -> bool:
        return any(int(r.get("id", -1)) == int(rule_id) for r in _scoped_rules(rules))

    def _scoped_notes(notes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Alarm events / watch notifications for the caller's cameras
        (an entry naming no camera reaches everyone)."""
        return [n for n in notes
                if not n.get("camera") or camera_in_scope(str(n.get("camera")))]

    @app.middleware("http")
    async def _auth_gate(request: Request, call_next):
        if runtime.cfg.auth_mode != "opennvr":
            return await call_next(request)
        path = request.url.path
        if path in _OPEN_PATHS or path == "/demo" or path.startswith("/demo/") \
                or path == "/mirror":
            return await call_next(request)
        # Device firewall first (mirrors the server's device-before-auth
        # order, so a blocked browser can't probe credential validity).
        # Header from the demo page; cookie fallback mirrors the server's
        # token_from_request for browsers sharing the OpenNVR origin.
        dev_tok = (request.headers.get("x-device-token")
                   or request.cookies.get("opennvr_device"))
        if runtime.auth and not await runtime.auth.device_allowed(dev_tok):
            return JSONResponse({"error": "device_not_approved"},
                                status_code=403)
        authz = request.headers.get("authorization", "")
        token = authz[7:].strip() if authz.lower().startswith("bearer ") else ""
        try:
            user = await runtime.auth.me(token) if (token and runtime.auth) else None
        except AuthUnavailable:
            # We could not ASK whether this token is good. 503 says "try
            # again"; a 401 here told the page the session was over and
            # sent the operator back to the login card while their token
            # was still valid (#540).
            return JSONResponse(
                {"error": "core_unreachable",
                 "detail": "OpenNVR is not answering; retrying"},
                status_code=503, headers={"Retry-After": "2"})
        if user is None:
            return JSONResponse({"error": "authentication required"},
                                status_code=401)
        tier = _user_tier(user)
        need = _required_tier(request.method, path)
        if _TIER_RANK[tier] < _TIER_RANK[need]:
            return JSONResponse(
                {"error": f"requires the {need} role (you are {tier})"},
                status_code=403)
        request.state.agent_user = user
        request.state.agent_tier = tier
        # Per-camera RBAC: bind the caller's visible cameras for the rest
        # of this request (tools, rings, roster — see context.CAMERA_SCOPE).
        # Agent cameras not linked to a server camera are superuser-only,
        # like the server's own owner-less cameras.
        scope_token = set_camera_scope(await _scope_for(token, user))
        try:
            return await call_next(request)
        finally:
            reset_camera_scope(scope_token)

    async def _scope_for(token: str, user: dict[str, Any]) -> set[str] | None:
        server_ids = await runtime.auth.visible_cameras(token, user)
        if server_ids is None:
            return None
        return {c.camera_id for c in runtime.cfg.cameras
                if c.opennvr_camera_id is not None
                and int(c.opennvr_camera_id) in server_ids}

    # ── Interactive priority ───────────────────────────────────────
    # Bracket a discrete voice/chat turn so background detection loops
    # (alarms/monitors) yield the shared local models (STT/LLM/TTS/vision
    # all run on one box) for its duration — the user's turn stays snappy.
    # Streaming /ws is intentionally excluded: it's a long-lived session,
    # not a turn, so pausing background work for its whole lifetime would
    # be wrong.
    _INTERACTIVE_PATHS = {"/converse", "/ask", "/say", "/transcribe"}

    @app.middleware("http")
    async def _interactive_priority(request: Request, call_next):
        if request.url.path in _INTERACTIVE_PATHS:
            with runtime.interactive_turn():
                return await call_next(request)
        return await call_next(request)

    @app.post("/auth/login")
    async def _auth_login(request: Request) -> JSONResponse:
        """Thin proxy to OpenNVR's /api/v1/auth/login-json — ONE origin
        for the page and future mobile app; status + body pass through
        verbatim so MFA / setup-required semantics stay the server's."""
        if runtime.cfg.auth_mode != "opennvr" or runtime.auth is None:
            return JSONResponse({"error": "auth is not enabled on this agent"},
                                status_code=404)
        try:
            body = await request.json()
        except Exception:
            body = {}
        username = str((body or {}).get("username") or "")
        password = str((body or {}).get("password") or "")
        if not username or not password:
            return JSONResponse({"error": "username and password are required"},
                                status_code=400)
        status, data = await runtime.auth.login(
            username, password, totp_code=(body or {}).get("totp_code"),
            # Forward the browser's device identity so the server's device
            # firewall re-recognises it instead of minting a new device row
            # per login, and the admin's device list shows the real UA.
            device_token=request.headers.get("x-device-token"),
            user_agent=request.headers.get("user-agent"))
        return JSONResponse(data, status_code=status)

    @app.post("/auth/refresh")
    async def _auth_refresh(request: Request) -> JSONResponse:
        if runtime.cfg.auth_mode != "opennvr" or runtime.auth is None:
            return JSONResponse({"error": "auth is not enabled on this agent"},
                                status_code=404)
        try:
            body = await request.json()
        except Exception:
            body = {}
        rt_token = str((body or {}).get("refresh_token") or "")
        if not rt_token:
            return JSONResponse({"error": "refresh_token is required"},
                                status_code=400)
        status, data = await runtime.auth.refresh(rt_token)
        return JSONResponse(data, status_code=status)

    @app.get("/health")
    async def _health() -> dict[str, Any]:
        return {
            "status": "ok",
            # A count, not the handles: /health is an OPEN path on a port
            # the demo UI publishes, and the roster is what /cameras
            # (authenticated, per-user) is for. /state — the contract
            # door the App Catalog proxies and scopes per viewer — still
            # carries the handle list, like every SDK app's does.
            "camera_count": len(runtime.cfg.cameras),
            # The tools actually ADVERTISED to the LLM (honours enabled_tools),
            # not every registered handler (test-report #4).
            "tools": [t["function"]["name"] for t in runtime.tool_definitions],
            "llm_model": runtime.cfg.llm_model,
            # What decides a turn besides the model — tools/eval_harness.py
            # records these with every run, so two runs are only compared
            # when they were configured alike (Discussion #607).
            "llm_temperature": runtime.cfg.llm_temperature,
            "llm_max_tokens": runtime.cfg.llm_max_tokens,
            "router": {"tier0": runtime.cfg.router_tier0,
                       "hints": runtime.cfg.router_hints},
            # For the demo header's health dot: the last describe attempt's
            # failure reason (None = last look succeeded or none ran yet) and
            # whether the events store (History) is wired.
            "vision_error": getattr(runtime.tools, "last_vision_error", None),
            # The last LLM failure from a real turn (None = answering).
            # Issue #344: the brain crash-looped for days behind a green dot.
            "llm_error": getattr(runtime, "last_llm_error", None),
            "llm_degraded": bool(getattr(runtime, "llm_degraded", False)),
            "history": getattr(runtime, "events_client", None) is not None,
        }

    # ── RFC-0002 contract parity (gap 8) ───────────────────────────
    # The two contract routes every SDK app serves, so the App Catalog's
    # status probe and the skills registry's app-manifest source finally
    # see the flagship. Same trust level as /health (open paths).

    @app.get("/manifest")
    async def _manifest() -> dict[str, Any]:
        return agent_manifest(runtime.cfg)

    @app.get("/state")
    async def _state() -> dict[str, Any]:
        return runtime.contract_state()

    @app.get("/demo", response_class=HTMLResponse)
    async def _demo() -> HTMLResponse:
        return HTMLResponse(_load_demo_html())

    # ── OpenNVR Mirror: the booth page ─────────────────────────────
    # The page is public like /demo (it logs in itself); every call below
    # is behind the same gate and camera scope as the rest of the agent.

    @app.get("/mirror", response_class=HTMLResponse)
    async def _mirror_page() -> HTMLResponse:
        return HTMLResponse(_load_mirror_html())

    @app.get("/mirror/state")
    async def _mirror_state() -> dict[str, Any]:
        m = runtime.mirror
        return {"mirror": m.to_wire() if m is not None else None,
                "cameras": [c.camera_id for c in runtime.visible_cameras()]}

    @app.post("/mirror/start")
    async def _mirror_start(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:
            body = {}
        cam = str((body or {}).get("camera") or "").strip()
        if not cam or not runtime.context.known_camera(cam):
            return JSONResponse({"error": "unknown camera"}, status_code=404)
        if not camera_in_scope(cam):
            return JSONResponse({"error": "camera not in scope"}, status_code=403)
        voice = bool((body or {}).get("voice", True))
        every = (body or {}).get("scene_every_s")
        m = await runtime.mirror_start(
            cam, voice=voice,
            scene_every_s=float(every) if every not in (None, "") else None,
            user_token=_bearer_of(request) or None)
        return JSONResponse({"mirror": m.to_wire()})

    @app.post("/mirror/stop")
    async def _mirror_stop() -> dict[str, Any]:
        m = runtime.mirror
        if m is not None:
            await m.stop()
        return {"stopped": m is not None}

    @app.post("/mirror/heartbeat")
    async def _mirror_heartbeat(request: Request) -> dict[str, Any]:
        m = runtime.mirror
        if m is None or not m.running:
            return {"running": False}
        try:
            body = await request.json()
        except Exception:
            body = {}
        if isinstance(body, dict) and "voice" in body:
            m.voice = bool(body["voice"])
        tok = _bearer_of(request)
        if tok:
            runtime.mirror_user_token = tok     # the page's token, kept fresh
        m.heartbeat()
        return {"running": True, "voice": m.voice}

    @app.get("/mirror/crop/{camera_id}/{track_id}")
    async def _mirror_crop(camera_id: str, track_id: str) -> Response:
        """Tier-0's best crop of one track — the card's picture."""
        if not runtime.context.known_camera(camera_id) or not camera_in_scope(camera_id):
            return Response(status_code=404)
        crops = runtime.mirror_crops
        if crops is None:
            return Response(status_code=404)
        try:
            jpeg = await crops.fetch(camera_id, track_id)
        except Exception:  # noqa: BLE001
            jpeg = None
        if not jpeg:
            return Response(status_code=404)
        return Response(content=jpeg, media_type="image/jpeg",
                        headers={"Cache-Control": "no-store"})

    @app.get("/system-check")
    async def _system_check() -> dict:
        """Exercise every real capability path (frame → detector → VLM → LLM →
        STT/TTS → alarms → events) and return the board. Slow by design (it
        runs real inference); the demo UI calls it on demand."""
        report = await runtime.run_system_check()
        return report.as_dict()

    @app.get("/frame/{camera_id}")
    async def _frame(camera_id: str, at: float | None = None) -> Response:
        """JPEG for one camera. No ``at`` → the CURRENT frame (rides the
        context's frame cache, TTL ~2s, so a page of thumbnails coalesces
        with tool calls instead of hammering the camera). With ``at`` (a
        wall-clock ts from /timeline) → the nearest review-ring frame,
        for the per-camera screen's scrub-back. no-store either way."""
        if at is not None:
            if not runtime.context.known_camera(camera_id):
                return Response(status_code=404)
            jpeg = runtime.context.review_frame_at(camera_id, at)
            if jpeg is None:
                return Response(status_code=404)   # ring empty (fresh boot)
            return Response(content=jpeg, media_type="image/jpeg",
                            headers={"Cache-Control": "no-store"})
        try:
            # allow_pinned=False: this endpoint claims LIVE — an operator
            # pin mid-turn must not freeze the thumbnails or the player.
            jpeg = await runtime.context.get_frame(camera_id, allow_pinned=False)
        except LookupError:
            return Response(status_code=404)
        except Exception:
            # FrameSourceError et al — camera off / unreachable. 503 lets
            # the UI show a quiet placeholder instead of a broken image.
            return Response(status_code=503)
        return Response(content=jpeg, media_type="image/jpeg",
                        headers={"Cache-Control": "no-store"})

    @app.get("/timeline/{camera_id}")
    async def _timeline(camera_id: str) -> Any:
        """The per-camera screen's scrub-back data: the review ring's
        frame timestamps (the honest "last few minutes" — real NVR
        playback lives in the main OpenNVR UI) + recent detection
        events for the timeline's markers."""
        if not runtime.context.known_camera(camera_id):
            return JSONResponse({"error": "unknown camera"}, status_code=404)
        events = runtime.context.recent_events(
            camera_id=camera_id, window_seconds=15 * 60)
        return {
            "camera_id": camera_id,
            "frames": runtime.context.review_timestamps(camera_id),
            "events": [{"ts": e.received_at, "summary": e.summary,
                        "adapter": e.adapter} for e in events[:40]],
        }

    def _bearer_of(request: Request) -> str:
        authz = request.headers.get("authorization", "")
        return authz[7:].strip() if authz.lower().startswith("bearer ") else ""

    async def _recordings_path_for(request: Request, camera_id: str):
        """Shared resolution for the two recordings proxies. Returns
        (error_response | None, path). The agent stores NO video — these
        endpoints forward to the main server with the CALLER's token."""
        cam = runtime.context.get_camera(camera_id)
        if cam is None:
            return JSONResponse({"error": "unknown camera"}, status_code=404), None
        if runtime.recordings is None:
            return JSONResponse(
                {"error": "recordings need opennvr_api_url"}, status_code=404), None
        if cam.opennvr_camera_id is None:
            return JSONResponse(
                {"error": f"camera {camera_id!r} is not linked to an OpenNVR "
                          "camera — set opennvr_camera_id in its config entry",
                 "unlinked": True}, status_code=404), None
        token = _bearer_of(request)
        if not token:
            return JSONResponse({"error": "authentication required"},
                                status_code=401), None
        status, path = await runtime.recordings.resolve_path(
            token, cam.opennvr_camera_id)
        if status != 200:
            return JSONResponse({"error": "could not reach the OpenNVR server"},
                                status_code=status), None
        if not path:
            return JSONResponse(
                {"error": "no recordings for this camera yet", "recordings": []},
                status_code=200), None
        return None, (token, path)

    @app.get("/interruptions")
    async def _interruptions() -> dict[str, Any]:
        """The interruption gate on the streaming pipeline and its recent
        decisions (viewer tier: look only). Tune from evidence: every
        phrase spoken over the agent is here with why it did or did not
        interrupt."""
        cfg = runtime.cfg
        return {
            "mode": str(getattr(cfg, "interruptions", "gated")),
            "min_ms": float(getattr(cfg, "interrupt_min_ms", 300.0)),
            "min_words": int(getattr(cfg, "interrupt_min_words", 2)),
            "addressee": bool(getattr(cfg, "interrupt_addressee", True)),
            "recent": list(runtime.interruption_log)[-50:],
        }

    @app.get("/thinking-aloud")
    async def _thinking_aloud() -> dict[str, Any]:
        """The thinking-aloud gate and its recent decisions (viewer tier):
        which tools got a line, which were too quick to need one."""
        t = runtime.thinking
        return {"enabled": t.enabled, "min_ms": t.min_ms, "source": t.source,
                "expected_ms": {k: int(t.expected_wait_ms(k)) for k in
                                ("describe_camera", "search_history", "search_footage", "recent_plates")},
                "recent": list(t.recent)}

    @app.get("/alarm-defaults")
    async def _alarm_defaults() -> dict[str, Any]:
        """The merged target→level map + which entries are UI overrides
        (the editor edits ONLY the overrides; config/built-ins show as
        inherited)."""
        return {"defaults": runtime.ring_defaults(),
                "overrides": dict(runtime._ring_overrides),
                "announce_app_alerts": runtime.announce_app_alerts()}

    @app.put("/alarm-defaults")
    async def _put_alarm_defaults(request: Request) -> JSONResponse:
        """Replace the UI-edited overrides (ADMIN: this is site policy,
        same governance shelf as skill toggles)."""
        try:
            body = await request.json()
        except Exception:
            body = {}
        body = body or {}
        overrides = body.get("overrides", dict(runtime._ring_overrides))
        if not isinstance(overrides, dict):
            return JSONResponse({"error": "overrides must be a mapping of "
                                          "target -> siren|pulse|chime|silent"},
                                status_code=400)
        if "announce_app_alerts" in body:
            try:
                runtime.set_announce_app_alerts(body.get("announce_app_alerts"))
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
        merged = runtime.set_ring_overrides(overrides)
        return JSONResponse({"defaults": merged,
                             "overrides": dict(runtime._ring_overrides),
                             "announce_app_alerts": runtime.announce_app_alerts()})

    @app.get("/events")
    async def _events() -> dict[str, Any]:
        """The merged what-happened feed (alarms + watches + app alerts).
        Viewer tier: events are LOOK; acting on them stays operator+."""
        return {"events": runtime.events_feed()}

    @app.get("/history")
    async def _history(label: str = "", camera_id: str = "",
                       hours: float = 24.0) -> dict[str, Any]:
        """Remembered visits (the events store) for the demo's History card —
        the browsable face of what search_history answers by voice. Viewer
        tier (read-only look; the auth middleware gates GETs at viewer).

        Response shapes are deliberately distinct (same honesty rule as the
        tool): ``available: false`` = history isn't wired on this deployment;
        ``ok: false`` = wired but the store couldn't be reached — which must
        never read as "no visits"."""
        client = getattr(runtime, "events_client", None)
        if client is None:
            return {"available": False, "ok": False, "events": []}
        from datetime import datetime, timedelta
        hours = max(0.25, min(float(hours or 24.0), 24.0 * 62))
        start = (datetime.now().astimezone()
                 - timedelta(hours=hours)).isoformat(timespec="seconds")
        cam_num: int | None = None
        if camera_id and camera_id not in ("all", "__any__"):
            spec = runtime.context.get_camera(camera_id)
            if spec is None:
                return JSONResponse({"error": f"unknown camera {camera_id!r}"},
                                    status_code=404)
            if spec.opennvr_camera_id is None:
                # A local/config camera the NVR doesn't record — an empty
                # window is the truthful answer, not an error.
                return {"available": True, "ok": True, "events": []}
            cam_num = int(spec.opennvr_camera_id)
        events = await client.search(label=(label or None), camera_id=cam_num,
                                     start=start, limit=60)
        if events is None:
            return {"available": True, "ok": False, "events": []}
        # Map server-side camera ids back to this agent's ids/roles so the
        # card can say "the front door", not "camera 7".
        by_srv = {int(c.opennvr_camera_id): c for c in runtime.visible_cameras()
                  if c.opennvr_camera_id is not None}
        rows = []
        for e in events:
            spec = by_srv.get(int(e.camera_id))
            if spec is None and camera_scope() is not None:
                # The store is fleet-wide (internal key); a scoped caller
                # gets only the visits on cameras they may see.
                continue
            rows.append({
                "id": e.id, "label": e.label,
                "camera_id": spec.camera_id if spec else str(e.camera_id),
                "role": (spec.role if spec else f"camera {e.camera_id}"),
                "started_at": e.started_at, "ended_at": e.ended_at,
                "plate_text": getattr(e, "plate_text", None),
                "has_evidence": bool(e.has_evidence),
            })
        return {"available": True, "ok": True, "events": rows}

    @app.get("/history/{event_id}/evidence")
    async def _history_evidence(event_id: int) -> Response:
        """A remembered visit's best-frame JPEG — the photo behind the
        History card's thumbnail and the tool's '(photo kept)'."""
        client = getattr(runtime, "events_client", None)
        jpeg = await client.evidence(int(event_id)) if client else None
        if not jpeg:
            return JSONResponse({"error": "no evidence for that visit"},
                                status_code=404)
        return Response(content=jpeg, media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=3600"})

    @app.get("/recordings/{camera_id}")
    async def _recordings_list(camera_id: str, request: Request) -> Any:
        """Recorded segments for one agent camera — the camera screen's
        Recorded row. User-token pass-through to the server's playback
        list (viewer tier: recordings are LOOK, and the server enforces
        its own per-user camera permissions on top)."""
        err, ok = await _recordings_path_for(request, camera_id)
        if err is not None:
            return err
        token, path = ok
        status, data = await runtime.recordings.playback_list(token, path)
        if status != 200:
            return JSONResponse(data, status_code=status)
        return {"camera_id": camera_id, "path": path,
                "recordings": data.get("recordings") or []}

    @app.get("/recordings/{camera_id}/play")
    async def _recordings_play(camera_id: str, request: Request,
                               start: str, duration: float) -> Any:
        """A direct player URL for one segment (mobile-safe: plain URL,
        no auth headers needed by the video element)."""
        err, ok = await _recordings_path_for(request, camera_id)
        if err is not None:
            return err
        token, path = ok
        status, data = await runtime.recordings.playback_url(
            token, path, start, duration)
        return JSONResponse(data, status_code=status)

    @app.get("/streams/{camera_id}/live")
    async def _stream_live(camera_id: str, request: Request) -> Any:
        """Real live video for the camera screen: proxies the main
        server's stream info with the CALLER's token and returns a
        ready-to-POST WHEP URL (?jwt= appended — MediaMTX accepts the
        scoped token as a query param). The agent's snapshot polling
        stays as the fallback for unlinked cameras — this is what turns
        'laggy stills' into the same WebRTC the OpenNVR Live view plays."""
        cam = runtime.context.get_camera(camera_id)
        if cam is None:
            return JSONResponse({"error": "unknown camera"}, status_code=404)
        if runtime.recordings is None or cam.opennvr_camera_id is None:
            return JSONResponse(
                {"error": "live video needs opennvr_api_url + this camera's "
                          "opennvr_camera_id", "unlinked": True},
                status_code=404)
        token = _bearer_of(request)
        if not token:
            return JSONResponse({"error": "authentication required"},
                                status_code=401)
        status, data = await runtime.recordings.stream_info(
            token, cam.opennvr_camera_id)
        if status != 200:
            return JSONResponse(data, status_code=status)
        # Prefer the low-res substream when the server offers it: the agent's
        # live view decodes a smaller frame, so a WebRTC stream costs far less
        # CPU on a single-box install (where it shares the machine with the
        # STT/LLM/TTS). Falls back to the full-res main stream when absent.
        _urls = data.get("urls") or {}
        whep = (_urls.get("webrtc_sub") or _urls.get("webrtc") or "")
        mmtx_token = data.get("token") or ""
        if not whep:
            return JSONResponse({"error": "server returned no WebRTC URL"},
                                status_code=502)
        if mmtx_token:
            whep = f"{whep}{'&' if '?' in whep else '?'}jwt={mmtx_token}"
        return {"camera_id": camera_id,
                "whep_url": whep,
                "stream_name": data.get("stream_name") or "",
                "expires_in_minutes": data.get("expires_in_minutes")}

    @app.get("/demo/camera/{camera_id}", response_class=HTMLResponse)
    async def _demo_camera(camera_id: str) -> HTMLResponse:
        """Deep link into one camera's screen — same demo page; the page
        JS reads the path and opens that camera. 404 for unknown ids so
        a typo'd link fails loudly instead of showing an empty player."""
        if not runtime.context.known_camera(camera_id):
            return HTMLResponse("<h1>unknown camera</h1>", status_code=404)
        return HTMLResponse(_load_demo_html())

    @app.get("/cameras")
    async def _cameras() -> dict[str, Any]:
        """Camera roster for the demo dropdown (id + role description)."""
        return {
            "cameras": [
                {"camera_id": cam.camera_id, "role": cam.role}
                for cam in runtime.visible_cameras()
            ]
        }

    @app.get("/devices")
    async def _devices() -> dict[str, Any]:
        """Cameras attached to THIS machine (laptop webcam / USB / Pi / drone).
        Listed, not yet in use — POST /devices/use to start using them."""
        return {"devices": runtime.list_local_devices()}

    @app.post("/devices/use")
    async def _devices_use(request: Request) -> dict[str, Any]:
        """Register this machine's camera(s) at runtime — zero provisioning.
        Body: {"all_devices": false}. Returns the cameras now available."""
        try:
            body = await request.json()
        except Exception:
            body = {}
        all_devices = bool((body or {}).get("all_devices", False))
        added = runtime.use_local_cameras(all_devices=all_devices)
        return {
            "added": [{"camera_id": c.camera_id, "frame_url": c.frame_url} for c in added],
            "cameras": [
                {"camera_id": c.camera_id, "role": c.role} for c in runtime.visible_cameras()
            ],
        }

    @app.get("/agent")
    async def _agent() -> dict[str, Any]:
        """Lightweight identity for the UI (name + voice + mode + wake) — no TTS."""
        wake = (runtime.cfg.wake_words[0] if runtime.cfg.wake_words
                else runtime.agent_name)
        return {"name": runtime.agent_name, "voice_gender": runtime.cfg.voice_gender,
                "text_mode": runtime.cfg.text_mode,
                # Dictation (the input bar's mic → /transcribe): available on
                # voice installs, where the Whisper adapter is deployed. Text
                # installs ship no STT, so the mic button must not appear.
                "stt_available": not runtime.cfg.text_mode,
                "wake_phrase": f"Hey {wake.title()}",
                "wake_required": runtime.cfg.wake_word_required,
                "avatar_video": runtime.cfg.avatar_video,
                # Deep-link base for the main OpenNVR UI (recordings /
                # playback live there, not in this agent). "" = unset.
                "opennvr_ui_url": runtime.cfg.opennvr_ui_url or "",
                # "none" | "opennvr" — the page shows its login overlay
                # (and every client must send bearer tokens) when "opennvr".
                "auth_mode": runtime.cfg.auth_mode,
                # target→annunciation defaults (site-configurable) — the
                # alarm forms preselect from this map.
                "ring_defaults": runtime.ring_defaults()}

    @app.get("/skills")
    async def _skills() -> dict[str, Any]:
        """The agent's capabilities for the UI's Skills panel. Each entry reports
        what it ``uses`` (model/adapter/app), whether it's ``enabled`` now, and
        whether it's ``available`` to enable (its backend is configured) — with a
        ``hint`` otherwise, so the panel never promises something it can't do.
        Also refreshes (60s TTL, never raises) the live KAI-C capabilities view
        behind each entry's ``backing_tasks`` / ``tasks_available`` fields, and
        the installed-apps list behind the source:"app" entries (read-only)."""
        await runtime.kaic_capabilities.refresh()
        if runtime.app_registry is not None:
            await runtime.app_registry.list_apps()   # 60s TTL; never raises
        if runtime.skills_registry is not None:
            await runtime.skills_registry.refresh()  # 60s TTL; never raises
        return {"skills": runtime.skills_payload()}

    @app.get("/hardware")
    async def _hardware() -> dict[str, Any]:
        """Hardware guidance for the ENABLED skills (the UI's Hardware
        panel): editorial rows from tasks.yml + the live GPU/CPU line
        from KAI-C's declared adapter permissions. Advisory only."""
        await runtime.kaic_capabilities.refresh()   # 60s TTL; never raises
        return runtime.hardware_recommendation()

    @app.post("/skills/restore")
    async def _skills_restore() -> JSONResponse:
        """One-click "Restore defaults" for the Skills panel: clear every
        runtime skill toggle. Fresh-boot state is all-on; backend-gated
        skills stay gated by availability, never by the toggle."""
        restored = runtime.restore_default_skills()
        await runtime.kaic_capabilities.refresh()   # 60s TTL; never raises
        if restored:
            logger.info("skills restored to defaults (%d toggle(s) cleared, "
                        "%d tools advertised)", restored,
                        len(runtime.tool_definitions))
        return JSONResponse({"restored": restored,
                             "skills": runtime.skills_payload()})

    @app.post("/skills/app/{app_id}/speech")
    async def _skill_app_speech(app_id: str, request: Request) -> JSONResponse:
        """Speak this app's relayed alerts, or don't.

        Per-app because the site-wide policy is the wrong grain for the
        problem it was causing: an operator wants the doorbell to speak
        and ANPR to stay quiet, not one switch for both. Body
        {"speak": true|false} sets it; {"speak": null} clears the
        override so the app follows the site policy again."""
        try:
            body = await request.json()
        except Exception:
            body = {}
        speak = (body or {}).get("speak", None)
        if speak is not None and not isinstance(speak, bool):
            return JSONResponse({"error": "speak must be true, false or null"},
                                status_code=400)
        try:
            runtime.set_app_announce(app_id, speak)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        logger.info("app speech set: app:%s -> %s", app_id, speak)
        return JSONResponse({"app_announce": runtime.app_announce_overrides(),
                             "skills": runtime.skills_payload()})

    @app.post("/skills/{skill_id}/{action}")
    async def _skill_toggle(skill_id: str, action: str) -> JSONResponse:
        """Turn a skill on/off. This reconfigures the agent's live toolset, so
        the LLM immediately can (or can't) use those tools."""
        if action not in ("enable", "disable"):
            return JSONResponse({"error": "action must be enable or disable"},
                                status_code=400)
        await runtime.kaic_capabilities.refresh()   # 60s TTL; never raises
        ok = runtime.set_skill_enabled(skill_id, action == "enable")
        if not ok and skill_id.startswith("app:"):
            return JSONResponse({"error": f"no installed app {skill_id[4:]!r} — "
                                          "install and enable it in the App Catalog first"},
                                status_code=404)
        if not ok:
            # Unknown skill, or its backend isn't configured yet.
            skill = next((s for s in runtime.skills_payload() if s["id"] == skill_id), None)
            if skill is None:
                return JSONResponse({"error": f"unknown skill {skill_id!r}"},
                                    status_code=404)
            if action == "disable":
                return JSONResponse({"error": "skill can't be disabled", "hint": skill["hint"]},
                                    status_code=409)
            return JSONResponse(
                {"error": "skill can't be enabled yet", "hint": skill["hint"]},
                status_code=409)
        # A toggle is durable agent state (persist() writes disabled_skills)
        # — without this, an off-switch silently reverts on restart unless
        # some later alarm/watch action happened to save state.
        runtime.persist()
        logger.info("skill %r %sd — tools reconfigured (%d advertised)",
                    skill_id, action, len(runtime.tool_definitions))
        return JSONResponse({"skills": runtime.skills_payload()})

    @app.get("/demo/avatar/{name}")
    async def _demo_avatar(name: str) -> Response:
        """Serve the bundled talking-avatar clips (idle/speaking/thinking ·
        webm/mp4). Whitelisted names only — no path traversal, no arbitrary file
        read. The clips are placeholders; replace the files to use your own
        avatar (e.g. a HeyGen export). ``thinking`` is optional — the UI falls
        back to the idle clip if it's absent."""
        from fastapi.responses import FileResponse
        allowed = {
            "idle.webm": "video/webm", "idle.mp4": "video/mp4",
            "speaking.webm": "video/webm", "speaking.mp4": "video/mp4",
            "thinking.webm": "video/webm", "thinking.mp4": "video/mp4",
        }
        media = allowed.get(name)
        path = Path(__file__).parent / "demo" / "avatar" / name
        if media is None or not path.is_file():
            return Response(status_code=404)
        return FileResponse(path, media_type=media)

    @app.get("/notify")
    async def _notify_status() -> dict[str, Any]:
        """External-notification status (channel count + recent deliveries)."""
        return runtime.notifier.status()

    @app.post("/notify/test")
    async def _notify_test() -> JSONResponse:
        """Send a test notification to the configured webhooks."""
        if not runtime.notifier.enabled:
            return JSONResponse({"error": "no webhooks configured"}, status_code=400)
        ok = await runtime.notifier.send({
            "type": "test", "title": "Test notification",
            "text": f"This is a test from {runtime.agent_name}.", "severity": "info",
        })
        return JSONResponse({"delivered": ok, "channels": runtime.notifier.status()["channels"]})

    @app.get("/intro")
    async def _intro(hour: int | None = None) -> JSONResponse:
        """The agent's greeting — text always; audio when Piper is reachable.
        ``?hour=<0-23>`` is the operator's local hour (the browser's clock)
        so a remote operator hears the right time of day; without it the
        site's clock decides."""
        greeting = greeting_for(runtime.agent_name, hour)
        audio_b64 = None
        try:
            audio = await runtime.piper.synthesize(greeting)
            if audio:
                audio_b64 = base64.b64encode(audio).decode("ascii")
        except Exception:
            logger.info("intro: TTS unavailable; returning text only")
        return JSONResponse({"name": runtime.agent_name, "text": greeting, "audio_b64": audio_b64})

    @app.get("/tasks")
    async def _tasks() -> dict[str, Any]:
        """The agent's background tasks (the UI polls this to surface results)."""
        return {"tasks": runtime.tasks.list()}

    @app.post("/tasks")
    async def _create_task(request: Request) -> JSONResponse:
        """Manually queue a background task (UI 'register a task' action)."""
        try:
            body = await request.json()
        except Exception:
            body = {}
        query = str((body or {}).get("query") or "").strip()
        if not query:
            return JSONResponse({"error": "query is required"}, status_code=400)
        task = runtime.tasks.create(query)
        return JSONResponse(task.to_dict(), status_code=202)

    @app.post("/say")
    async def _say(request: Request) -> JSONResponse:
        """Synthesize arbitrary text so the UI can speak things the agent produces
        outside a /converse turn — e.g. announcing a finished background task
        aloud. Text-only fallback when Piper is unreachable."""
        try:
            body = await request.json()
        except Exception:
            body = {}
        text = str((body or {}).get("text") or "").strip()[:600]
        if not text:
            return JSONResponse({"error": "text is required"}, status_code=400)
        audio_b64 = None
        try:
            audio = await runtime.piper.synthesize(text)
            if audio:
                audio_b64 = base64.b64encode(audio).decode("ascii")
        except Exception:
            logger.info("say: TTS unavailable; returning text-only")
        return JSONResponse({"audio_b64": audio_b64})

    @app.get("/monitors")
    async def _monitors() -> dict[str, Any]:
        """Standing monitors + any new notifications (UI polls this)."""
        return {
            "monitors": _scoped_rules(runtime.monitors.list()),
            "notifications": _scoped_notes(runtime.monitors.notifications()),
        }

    @app.post("/monitors")
    async def _create_monitor(request: Request) -> JSONResponse:
        """Manually register a monitor (UI 'add watch' action)."""
        try:
            body = await request.json()
        except Exception:
            body = {}
        msg = await runtime._handle_create_monitor(body or {})
        if msg.startswith("ERROR:") or msg.endswith("?"):
            return JSONResponse({"error": msg}, status_code=400)
        return JSONResponse({"message": msg,
                             "monitors": _scoped_rules(runtime.monitors.list())},
                            status_code=202)

    @app.delete("/monitors/{monitor_id}")
    async def _stop_monitor(monitor_id: int) -> JSONResponse:
        """The UI's ✕: stop AND forget — idempotent, same contract as
        DELETE /alarms/{id} (already-gone is success)."""
        if not _rule_visible(runtime.monitors.list(), monitor_id):
            return JSONResponse({"stopped": False, "already_gone": True})
        ok = runtime.monitors.remove(monitor_id)
        runtime.persist()
        return JSONResponse({"stopped": ok, "already_gone": not ok})

    @app.get("/alarms")
    async def _alarms() -> dict[str, Any]:
        """Armed alarms + recent trigger events (UI polls; rings while any
        alarm is triggered)."""
        alarms = _scoped_rules(runtime.alarms.list())
        return {
            "alarms": alarms,
            "events": _scoped_notes(runtime.alarms.events()),
            # Ring only for ACTIVE, triggered alarms. list() also returns
            # disarmed ones; without the active check a stale triggered flag on a
            # disarmed alarm left the siren banner up while the panel showed
            # "No alarms armed" (observed: banner stuck the whole session).
            "ringing": any(a["triggered"] and a["active"] for a in alarms),
            # which sound: a latched CRITICAL siren always wins over URGENT
            "ringing_kind": ("siren" if any(
                a["triggered"] and a["active"] and a.get("ring") != "pulse"
                for a in alarms) else ("pulse" if any(
                    a["triggered"] and a["active"] for a in alarms) else None)),
        }

    @app.get("/alarm-targets")
    async def _alarm_targets() -> dict[str, Any]:
        """What can actually set off an alarm/watch on THIS install — feeds
        the target inputs' pick-list so operators aren't left guessing what
        the detector can see. ``targets`` = labels the live detection path
        recognises (common security-relevant ones first, then the rest
        alphabetically); ``special`` = armable intents (fire/smoke/…) that
        need a dedicated detector or app before they can ever ring — the
        presets row is where those surface, greyed, with the reason."""
        detectable = runtime._detectable_labels()
        common = [l for l in (
            "person", "car", "truck", "motorcycle", "bicycle", "bus",
            "dog", "cat", "bird", "backpack", "suitcase", "handbag",
        ) if l in detectable]
        rest = sorted(detectable - set(common))
        return {"targets": common + rest,
                "special": sorted(_EXTRA_ALARM_TARGETS - detectable)}

    @app.get("/alarm-presets")
    async def _alarm_presets() -> dict[str, Any]:
        """Curated one-click alarms with HONEST availability: presets whose
        target the live detection path can't see come back with
        ``available: false`` and a ``requires`` sentence naming what to
        run — the UI greys them out instead of arming an alarm that could
        never ring. Read-only, viewer tier."""
        return {"presets": runtime.alarm_presets()}

    @app.post("/alarms")
    async def _create_alarm(request: Request) -> JSONResponse:
        """Arm an alarm (UI presets + 'add alarm' use this)."""
        try:
            body = await request.json()
        except Exception:
            body = {}
        msg = await runtime._handle_create_alarm(body or {})
        if msg.startswith("ERROR:") or msg.endswith("?"):
            return JSONResponse({"error": msg}, status_code=400)
        return JSONResponse({"message": msg,
                             "alarms": _scoped_rules(runtime.alarms.list())},
                            status_code=202)

    @app.post("/alarms/ack")
    async def _ack_alarms(request: Request) -> JSONResponse:
        """Acknowledge/silence a ringing alarm (or all). Keeps it armed."""
        try:
            body = await request.json()
        except Exception:
            body = {}
        aid = body.get("alarm_id")
        if aid is not None:
            if not _rule_visible(runtime.alarms.list(), int(aid)):
                return JSONResponse({"silenced": 0})
            return JSONResponse({"silenced": runtime.alarms.acknowledge(int(aid))})
        # "Silence everything" silences MY alarms — the ones on cameras I
        # can see; someone else's yard alarm keeps ringing for them.
        n = sum(runtime.alarms.acknowledge(int(a["id"]))
                for a in _scoped_rules(runtime.alarms.list()))
        return JSONResponse({"silenced": n})

    @app.delete("/alarms/{alarm_id}")
    async def _delete_alarm(alarm_id: int) -> JSONResponse:
        """The UI's ✕: stop AND forget (see AlarmManager.remove).

        IDEMPOTENT: deleting an alarm that is already gone is success,
        not an error. A slow refresh can leave a removed alarm's row on
        screen; every extra click then hit 404 and the UI reported
        'couldn't remove' six times for an alarm that WAS removed —
        alarming (sic) and wrong. Deletion's contract is 'make it not
        exist', and it already doesn't."""
        if not _rule_visible(runtime.alarms.list(), alarm_id):
            return JSONResponse({"stopped": False, "already_gone": True})
        ok = runtime.alarms.remove(alarm_id)
        runtime.persist()
        return JSONResponse({"stopped": ok, "already_gone": not ok})

    @app.get("/turn-stats")
    async def _turn_stats(recent: int = 20) -> dict[str, Any]:
        """What turns cost, by tier and by tool, over the last ~1000 turns
        in this process — p50/p95 wall time, LLM time, tool time, how
        often each tool ran and failed, and the last few turns."""
        return runtime.turn_stats.summary(recent=max(0, min(int(recent), 200)))

    @app.get("/reports")
    async def _reports() -> dict[str, Any]:
        """Scheduled reports + recently generated report results."""
        return {"schedules": runtime.reports.list(), "reports": runtime.reports.reports()}

    @app.post("/reports")
    async def _create_report(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:
            body = {}
        msg = await runtime._handle_create_report(body or {})
        if msg.endswith("?"):
            return JSONResponse({"error": msg}, status_code=400)
        return JSONResponse({"message": msg, "schedules": runtime.reports.list()}, status_code=202)

    @app.post("/reports/{report_id}/run")
    async def _run_report(report_id: int) -> JSONResponse:
        result = await runtime.reports.run_now(report_id)
        if result is None:
            return JSONResponse({"error": "no such report"}, status_code=404)
        return JSONResponse({"result": result})

    @app.delete("/reports/{report_id}")
    async def _delete_report(report_id: int) -> JSONResponse:
        """The UI's ✕: stop AND forget — idempotent like the others."""
        ok = runtime.reports.remove(report_id)
        runtime.persist()
        return JSONResponse({"stopped": ok, "already_gone": not ok})

    @app.get("/people")
    async def _people() -> JSONResponse:
        """Enrolled watchlist people (empty list when faces aren't configured)."""
        if not runtime.faces:
            return JSONResponse({"configured": False, "people": []})
        try:
            people = await runtime.faces.list_people()
        except Exception:
            return JSONResponse({"configured": True, "people": [], "error": "recognizer unreachable"})
        return JSONResponse({"configured": True, "people": people})

    @app.post("/people")
    async def _enroll(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:
            body = {}
        msg = await runtime._handle_enroll_face(body or {})
        ok = msg.startswith("Got it")
        return JSONResponse({"message": msg}, status_code=202 if ok else 400)

    @app.delete("/people/{name}")
    async def _forget(name: str) -> JSONResponse:
        msg = await runtime._handle_forget_face({"name": name})
        return JSONResponse({"message": msg})

    # Demo-local conversation memory (single user). Kept tiny and turn-text
    # only; reset via POST /reset. A multi-user UI would key this per session.
    demo_history: list[dict[str, str]] = []
    # The in-flight voice turn, cancellable from /converse/cancel. One slot on
    # purpose: the demo UI serialises turns (``busy`` gate), so at most one
    # LLM turn is ever running; Stop must be able to kill it — a 25 s
    # LLM+VLM turn that can't be abandoned is the "Stop doesn't stop"
    # complaint in code form.
    _inflight: dict[str, asyncio.Task | None] = {"turn": None}
    _MAX_HISTORY_TURNS = 8  # 4 user + 4 assistant

    @app.post("/reset")
    async def _reset() -> dict[str, str]:
        demo_history.clear()
        return {"status": "ok"}

    @app.post("/ask")
    async def _ask(request: Request) -> JSONResponse:
        """Lightweight TEXT turn: {text, camera?} in → {reply, cameras_used} out.

        The fast, low-resource path — no microphone, no Whisper, no Piper. Just
        the LLM tool-calling loop over the live vision tools. This is what the
        'lite' profile uses so the agent is useful in seconds on a modest box
        (issue #82) while the full voice loop stays opt-in."""
        try:
            body = await request.json()
        except Exception:
            body = {}
        text = str((body or {}).get("text") or "").strip()
        if not text:
            return JSONResponse({"error": "text is required"}, status_code=400)

        configured = {cam.camera_id for cam in runtime.visible_cameras()}
        camera_hint = None
        for part in str((body or {}).get("camera") or "").split(","):
            part = part.strip()
            if part in configured:
                camera_hint = part
                break

        # Optional pinned frame ("ask about THIS frame"): the UI sends the
        # exact JPEG the user clicked, base64. For this ONE turn the vision
        # tools see that frame for the pinned camera instead of fetching
        # live — cleared in the finally, so the next question is live again.
        pinned_jpeg: bytes | None = None
        raw_pin = (body or {}).get("pinned_jpeg_b64")
        if raw_pin:
            if not camera_hint:
                # Silently answering from LIVE frames while the caller
                # believes the pin applied would be a lie — fail loudly.
                return JSONResponse(
                    {"error": "pinned_jpeg_b64 requires a valid 'camera'"},
                    status_code=400)
            try:
                pinned_jpeg = base64.b64decode(str(raw_pin), validate=True)
            except (binascii.Error, ValueError):
                return JSONResponse({"error": "pinned_jpeg_b64 is not valid base64"},
                                    status_code=400)
            if len(pinned_jpeg) > 2_000_000:   # same cap as _frames_for
                return JSONResponse({"error": "pinned frame too large (2 MB cap)"},
                                    status_code=400)

        import time as _t
        t0 = _t.perf_counter()
        runtime.tools.last_cameras_used = []
        runtime.tools.last_evidence_frames = []
        # Fresh frame per question (see /converse): each turn sees the current
        # moment, not a frame cached from a question seconds ago.
        runtime.context.invalidate_frame_cache()
        pin_token: int | None = None
        if pinned_jpeg is not None:
            pin_token = runtime.context.pin_frame(camera_hint, pinned_jpeg)
        # THIS turn's trace — a background task may replace the shared
        # runtime.last_turn_trace while this one is in flight.
        turn_trace: list[dict[str, Any]] = []
        try:
            reply = await _run_conversation_turn(
                runtime, demo_history, text, preferred_camera=camera_hint,
                tool_definitions=runtime.tools_for_tier(
                    getattr(request.state, "agent_tier", "admin")),
                speak_progress="text",
                trace=turn_trace,
            )
            # Capture "what I saw" while the pin is still visible — a
            # racing thumbnail fetch may have overwritten the cache seed,
            # and the chat must show the frame the answer was ABOUT.
            frames = _frames_for(runtime)
            runtime.thinking.record_stages(turn_trace)
        except LLMTurnError as exc:
            # The diagnosis IS the message (issue #344): "model X not found,
            # try pulling it first" must reach the operator, not the log.
            logger.error("ask: %s", exc)
            return JSONResponse({"error": str(exc)}, status_code=502)
        except Exception:
            logger.exception("ask: turn failed")
            return JSONResponse({"error": "assistant failed"}, status_code=502)
        finally:
            if pin_token is not None:
                # Token-scoped: a concurrent request's cleanup can never
                # wipe this turn's pin, and vice versa.
                runtime.context.clear_pins(pin_token)

        demo_history.append({"role": "user", "content": text})
        demo_history.append({"role": "assistant", "content": reply})
        del demo_history[:-_MAX_HISTORY_TURNS]

        return JSONResponse({
            "reply": reply,
            "cameras_used": list(runtime.tools.last_cameras_used),
            "frames": frames,
            "trace": list(turn_trace),
            "latency_ms": int((_t.perf_counter() - t0) * 1000),
            "end": bool(getattr(runtime, "last_turn_closed", False)),
        })

    @app.post("/transcribe")
    async def _transcribe(request: Request) -> JSONResponse:
        """Dictation: one audio blob in → {text} out. STT ONLY — no LLM turn,
        no TTS. Powers the input bar's mic button (chat mode): the user
        speaks, the words land in the text box for them to edit and send —
        the Claude/ChatGPT mic pattern. Same transcode + noise filter as
        /converse, so the two paths can't drift."""
        blob = await request.body()
        if not blob:
            return JSONResponse({"error": "empty audio"}, status_code=400)
        try:
            wav = await asyncio.to_thread(_transcode_to_wav16k, blob)
        except Exception as exc:
            logger.warning("transcribe: transcode failed: %s", exc)
            return JSONResponse({"error": "could not decode audio"},
                                status_code=400)
        try:
            text = (await runtime.whisper.transcribe(wav)).strip()
        except Exception:
            logger.exception("transcribe: STT failed")
            return JSONResponse(
                {"error": "transcription failed (is the Whisper adapter running?)"},
                status_code=502)
        if not text or (runtime.cfg.stt_noise_filter and looks_like_noise(text)):
            # Same honesty as /converse: silence/noise hallucinations
            # ("Thank you.") must not land in the user's input box.
            return JSONResponse({"text": "", "note": "nothing intelligible"})
        return JSONResponse({"text": text})

    @app.post("/converse")
    async def _converse(request: Request) -> JSONResponse:
        """Voice turn: audio blob in → {transcript, reply, audio_b64} out.

        Optional ``?camera=<id>`` query param is the UI-selected camera; it
        becomes the default when the user doesn't name a camera out loud."""
        blob = await request.body()
        if not blob:
            return JSONResponse(
                {"error": "empty audio"}, status_code=400
            )

        # UI-selected camera hint: one id, a comma list, or "all". Use the
        # first concrete configured camera as the grounding default; "all"
        # or empty leaves it to the agent.
        configured = {cam.camera_id for cam in runtime.visible_cameras()}
        raw_hint = request.query_params.get("camera") or ""
        camera_hint = None
        for part in raw_hint.split(","):
            part = part.strip()
            if part in configured:
                camera_hint = part
                break

        import time as _t

        t0 = _t.perf_counter()
        timings: dict[str, int] = {}

        def _mark(key: str, since: float) -> float:
            now = _t.perf_counter()
            timings[key] = int((now - since) * 1000)
            return now

        # 1) Normalise the recording to 16 kHz mono WAV (ffmpeg handles
        #    whatever container MediaRecorder produced).
        try:
            wav = await asyncio.to_thread(_transcode_to_wav16k, blob)
        except Exception as exc:
            logger.warning("converse: transcode failed: %s", exc)
            return JSONResponse({"error": "could not decode audio"}, status_code=400)
        t1 = _mark("transcode", t0)

        # 2) Transcribe.
        try:
            transcript = (await runtime.whisper.transcribe(wav)).strip()
        except Exception:
            logger.exception("converse: STT failed")
            return JSONResponse({"error": "transcription failed"}, status_code=502)
        t2 = _mark("stt", t1)
        logger.info("converse: transcript=%r", transcript)
        if not transcript or (runtime.cfg.stt_noise_filter and looks_like_noise(transcript)):
            # Nothing intelligible, or a noise/silence hallucination ("Thank
            # you.", "you", …) — tell the UI to keep listening rather than
            # sending the LLM a phantom turn triggered by background noise.
            if transcript:
                logger.info("converse: dropped noise hallucination %r", transcript)
            timings["total"] = int((_t.perf_counter() - t0) * 1000)
            logger.info("converse: timings_ms=%s (dropped: noise)", timings)
            return JSONResponse({"transcript": "", "reply": "", "audio_b64": None,
                                 "timings_ms": timings, "noise": bool(transcript)})

        # 3) Wake-word gate (voice only). Unless the UI turned it off, only
        #    respond when the utterance is addressed to the agent by name — so
        #    it ignores the TV, side-chatter, and its own echoed reply (the main
        #    source of spurious/looping answers in a live room).
        wake_q = request.query_params.get("wake")
        require_wake = (
            runtime.cfg.wake_word_required if wake_q is None
            else wake_q.strip().lower() not in ("0", "false", "off", "no")
        )
        question = transcript
        if require_wake:
            invoked, stripped = match_wake(
                transcript, runtime.agent_name,
                runtime.cfg.wake_words, runtime.cfg.wake_fuzzy,
                runtime.cfg.wake_require_prefix)
            if not invoked:
                # Log the near-miss score so an operator can see what STT heard
                # vs the wake word and tune wake_fuzzy / add a wake_words alias.
                score = wake_best_score(transcript, runtime.agent_name,
                                        runtime.cfg.wake_words)
                logger.info("converse: not addressed to %s (heard %r, wake "
                            "score=%.2f, need>=%.2f); ignoring",
                            runtime.agent_name, transcript, score,
                            runtime.cfg.wake_fuzzy)
                timings["total"] = int((_t.perf_counter() - t0) * 1000)
                logger.info("converse: timings_ms=%s (dropped: wake)", timings)
                return JSONResponse({"transcript": transcript, "reply": "",
                                     "audio_b64": None, "timings_ms": timings,
                                     "invoked": False})
            question = stripped

        # 4) Answer. A bare wake word ("Hey <name>") with no question ARMS the
        #    agent, Hey-Siri style: she acknowledges, and the UI then treats the
        #    NEXT utterance as the question without needing the wake word again.
        runtime.tools.last_cameras_used = []
        runtime.tools.last_evidence_frames = []
        armed = bool(require_wake and not question)
        # THIS turn's trace. Empty for an armed turn (no LLM ran), so the
        # previous turn's stages are never recorded twice.
        turn_trace: list[dict[str, Any]] = []
        if armed:
            reply = "Yes?"
        else:
            # Fresh frame per question: drop any cached frame so each turn sees
            # the current moment, not a frame cached seconds ago (a cause of the
            # same answer repeating when the scene has actually changed).
            runtime.context.invalidate_frame_cache()
            turn = asyncio.create_task(_run_conversation_turn(
                runtime, demo_history, question, preferred_camera=camera_hint,
                tool_definitions=runtime.tools_for_tier(
                    getattr(request.state, "agent_tier", "admin")),
                speak_progress="voice",
                trace=turn_trace,
            ), name="converse-turn")
            _inflight["turn"] = turn
            try:
                reply = await turn
            except asyncio.CancelledError:
                # Two ways to get here, and they need different handling:
                #  a) /converse/cancel cancelled THE TURN (user tapped Stop) —
                #     answer the still-open request with {cancelled: true}.
                #  b) THIS ENDPOINT was cancelled (client aborted the request /
                #     disconnected) while the turn task is still running. The
                #     turn is a separate task, so it would survive as an
                #     orphan and keep burning the LLM — cancel it here, then
                #     re-raise so the teardown proceeds. Without this, Stop's
                #     fetch-abort raced /converse/cancel and could leave the
                #     turn running to completion.
                if not turn.done():
                    turn.cancel()
                    raise
                logger.info("converse: turn cancelled by user")
                timings["total"] = int((_t.perf_counter() - t0) * 1000)
                return JSONResponse({"transcript": transcript, "reply": "",
                                     "audio_b64": None, "timings_ms": timings,
                                     "cancelled": True})
            except LLMTurnError as exc:
                logger.error("converse: %s", exc)
                return JSONResponse({"error": str(exc)}, status_code=502)
            except Exception:
                logger.exception("converse: LLM turn failed")
                return JSONResponse({"error": "assistant failed"}, status_code=502)
            finally:
                _inflight["turn"] = None
        t3 = _mark("llm", t2)
        logger.info("converse: reply=%r", reply[:160])

        # Persist this turn's text (bounded). Skip the bare-wake-word ack.
        if question:
            demo_history.append({"role": "user", "content": question})
            demo_history.append({"role": "assistant", "content": reply})
            del demo_history[:-_MAX_HISTORY_TURNS]

        # 4) Synthesise the reply. One retry (a transient 503 from a
        #    just-restarted / briefly starved Piper adapter shouldn't mute a
        #    whole turn); a persistent failure is REPORTED to the UI via
        #    ``tts_error`` instead of silently degrading to text-only.
        audio_b64 = None
        tts_error = False
        for attempt in (1, 2):
            try:
                audio = await runtime.piper.synthesize(reply)
                if audio:
                    audio_b64 = base64.b64encode(audio).decode("ascii")
                break
            except Exception:
                if attempt == 1:
                    logger.warning("converse: TTS failed; retrying once")
                    await asyncio.sleep(0.4)
                else:
                    tts_error = True
                    logger.exception(
                        "converse: TTS failed after retry — check the piper "
                        "adapter (docker logs, /health); text-only reply")
        _mark("tts", t3)
        timings["total"] = int((_t.perf_counter() - t0) * 1000)
        runtime.thinking.record_stages(turn_trace, timings)
        # Log the per-stage breakdown so a slow turn can be diagnosed straight
        # from the agent logs (grep "converse: timings_ms") instead of only the
        # browser's Network tab: transcode / stt / llm / tts / total, in ms.
        logger.info("converse: timings_ms=%s", timings)

        return JSONResponse({
            "transcript": transcript, "reply": reply, "audio_b64": audio_b64,
            "cameras_used": list(runtime.tools.last_cameras_used),
            "frames": _frames_for(runtime),
            "trace": list(turn_trace),
            "timings_ms": timings, "invoked": True, "armed": armed,
            "tts_error": tts_error,
            # A goodbye: the page leaves talk mode once this reply has played.
            "end": bool(getattr(runtime, "last_turn_closed", False)),
        })

    @app.post("/converse/cancel")
    async def _converse_cancel() -> JSONResponse:
        """Abandon the in-flight voice turn (the demo's Stop while thinking).
        Idempotent: cancelling when nothing is running is a no-op."""
        turn = _inflight.get("turn")
        if turn is not None and not turn.done():
            turn.cancel()
            return JSONResponse({"cancelled": True})
        return JSONResponse({"cancelled": False})

    @app.websocket("/updates")
    async def _updates_ws(websocket: WebSocket) -> None:
        """Push channel for the demo page's status panels (tasks, monitors,
        reports, events, alarms) — one connection instead of five HTTP polls
        every 2-3s. Sends the SAME payload each GET endpoint returns, keyed by
        panel, and only when the state actually changed. The page falls back
        to HTTP polling whenever this socket is unavailable, so the GET
        endpoints stay the source of truth."""
        # WebSockets bypass the HTTP auth middleware — token + device identity
        # arrive as query params and are checked here (same gate as /ws).
        if runtime.cfg.auth_mode == "opennvr":
            _dev = websocket.query_params.get("device_token") or None
            if runtime.auth and not await runtime.auth.device_allowed(_dev):
                await websocket.close(code=4403)   # 4403 = device blocked
                return
            _tok = websocket.query_params.get("token", "")
            try:
                _user = await runtime.auth.me(_tok) if (_tok and runtime.auth) else None
            except AuthUnavailable:
                # 1013 "try again later" — the socket is refused, not the
                # session (#540): the page reconnects instead of logging out.
                await websocket.close(code=1013)
                return
            if _user is None:
                await websocket.close(code=4401)   # 4401 = auth required
                return
            # Same per-camera scope as the HTTP gate, for the life of the
            # voice session (the pipeline's tool calls run in this task).
            set_camera_scope(await _scope_for(_tok, _user))
        await websocket.accept()
        last: str | None = None
        inbox = runtime.subscribe_updates()
        try:
            while True:
                # Anything published (a "working" line while a tool runs)
                # goes out at once; the panel diff below every 2 s.
                try:
                    pushed = await asyncio.wait_for(inbox.get(), timeout=2.0)
                except asyncio.TimeoutError:
                    pushed = None
                if pushed is not None:
                    if not _tracks_push_visible(pushed):
                        continue
                    await websocket.send_text(json.dumps(pushed, default=str))
                    continue
                alarms = runtime.alarms.list()
                payload = {
                    "tasks": {"tasks": runtime.tasks.list()},
                    "monitors": {
                        "monitors": runtime.monitors.list(),
                        "notifications": runtime.monitors.notifications(),
                    },
                    "reports": {
                        "schedules": runtime.reports.list(),
                        "reports": runtime.reports.reports(),
                    },
                    "events": {"events": runtime.events_feed()},
                    "alarms": {
                        "alarms": alarms,
                        "events": runtime.alarms.events(),
                        # Mirror GET /alarms exactly (active-check rationale there).
                        "ringing": any(a["triggered"] and a["active"] for a in alarms),
                        "ringing_kind": ("siren" if any(
                            a["triggered"] and a["active"] and a.get("ring") != "pulse"
                            for a in alarms) else ("pulse" if any(
                                a["triggered"] and a["active"] for a in alarms) else None)),
                    },
                }
                text = json.dumps(payload, default=str)
                if text != last:
                    await websocket.send_text(text)
                    last = text
        except Exception:
            # Disconnect (or send on a closed socket) ends the loop; the page
            # reconnects with backoff and polls in the meantime.
            return
        finally:
            runtime.unsubscribe_updates(inbox)

    @app.websocket("/ws")
    async def _ws(websocket: WebSocket) -> None:
        # The ``websocket: WebSocket`` annotation is REQUIRED — without it
        # FastAPI treats ``websocket`` as a query parameter and rejects the
        # handshake with 403 Forbidden before this handler runs.
        # WebSockets bypass the HTTP auth middleware, so the streaming
        # voice channel checks its own token (?token=<bearer>) — same
        # OpenNVR-issued token, viewer tier suffices (voice = chat).
        if runtime.cfg.auth_mode == "opennvr":
            # Device firewall first (parity with the HTTP gate); the client
            # passes its device identity as ?device_token=.
            _dev = websocket.query_params.get("device_token") or None
            if runtime.auth and not await runtime.auth.device_allowed(_dev):
                await websocket.close(code=4403)   # 4403 = device blocked
                return
            _tok = websocket.query_params.get("token", "")
            try:
                _user = await runtime.auth.me(_tok) if (_tok and runtime.auth) else None
            except AuthUnavailable:
                # 1013 "try again later" — the socket is refused, not the
                # session (#540): the page reconnects instead of logging out.
                await websocket.close(code=1013)
                return
            if _user is None:
                await websocket.close(code=4401)   # 4401 = auth required
                return
        # Lazy-imported so the module loads without Pipecat installed.
        from pipecat.transports.websocket.fastapi import (
            FastAPIWebsocketParams,
            FastAPIWebsocketTransport,
        )
        from serializer import RawPcmSerializer

        await websocket.accept()
        # RawPcmSerializer is camera-agent-local — it speaks raw int16
        # PCM on both directions of the WebSocket so the self-contained
        # /demo HTML page can use vanilla JS + AudioContext without
        # bundling the Pipecat JS client. Production deployments can
        # swap to ProtobufFrameSerializer + @pipecat-ai/client-js for
        # richer frame types (transcripts, control frames, etc.).
        transport = FastAPIWebsocketTransport(
            websocket=websocket,
            params=FastAPIWebsocketParams(
                audio_in_enabled=True,
                audio_in_sample_rate=16000,
                audio_in_channels=1,
                audio_out_enabled=True,
                audio_out_sample_rate=22050,
                audio_out_channels=1,
                add_wav_header=False,
                # VAD and turn-taking live on the user aggregator now
                # (build_pipeline_task) — the transport just moves audio.
                serializer=RawPcmSerializer(),
            ),
        )

        task = build_pipeline_task(runtime, transport)
        from pipecat.workers.runner import WorkerRunner
        runner = WorkerRunner(handle_sigint=False)
        try:
            await runner.run(task)
        except Exception:
            logger.exception("websocket conversation crashed")

    return app


# ── Request/response conversation turn (push-to-talk path) ─────────
#
# The /converse endpoint below is the reliable, demo-friendly path: the
# browser records ONE complete utterance with MediaRecorder and POSTs the
# whole blob. We transcode it to clean 16 kHz mono WAV with ffmpeg (so the
# input format never matters), transcribe it, run the tool-calling LLM loop,
# synthesise the reply, and return text + audio in one JSON response. No
# streaming, no custom resampler, no server-side VAD — none of the moving
# parts that made the live WebSocket path hallucinate.


def _transcode_to_wav16k(blob: bytes) -> bytes:
    """Any audio container (WebM/Opus, Ogg, MP4, …) → 16 kHz mono PCM WAV.

    MediaRecorder emits whatever the browser supports (usually
    ``audio/webm;codecs=opus``); ffmpeg normalises it to exactly what
    Whisper wants. Raises on failure so the caller can report it cleanly.
    """
    proc = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-loglevel", "error",
            "-i", "pipe:0",
            "-ar", "16000", "-ac", "1",
            "-f", "wav", "pipe:1",
        ],
        input=blob,
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        err = (proc.stderr or b"").decode("utf-8", "replace").strip()[:300]
        raise RuntimeError(f"ffmpeg transcode failed: {err or 'no output'}")
    return proc.stdout


#: Limits on what a traced argument may carry. The trace rides on every
#: /ask and /converse response; a model that writes a multi-KB query, or
#: a list of thousands of ids, must not make every reply carry it. The
#: running turn's trace itself is ``context.TURN_TRACE`` (_TURN_TRACE).
_TRACE_ARG_CHARS = 500
_TRACE_ARG_ITEMS = 50


#: Sentinel: arguments that are present but not an object (unparseable
#: JSON, "[1]", "3", a parsed non-empty list) — distinct from "none".
_MALFORMED = object()


def _parse_tool_args(raw: Any) -> Any:
    """A tool call's ``arguments`` as a dict, or ``_MALFORMED``.

    One rule for every reader (the invoker and the thinking-aloud line):
    a JSON string is parsed; absent, "", null and an empty list mean no
    arguments — some OpenAI-compatible servers serialise an empty map as
    [] — so a zero-argument tool still runs; anything else that is not an
    object is malformed.
    """
    try:
        args = (json.loads(raw) if raw.strip() else {}) if isinstance(raw, str) else raw
    except (json.JSONDecodeError, ValueError):
        return _MALFORMED
    if args is None or (isinstance(args, list) and not args):
        return {}
    return dict(args) if isinstance(args, dict) else _MALFORMED


async def _invoke_tool(runtime: "CameraAgentRuntime", call: dict[str, Any], *,
                       by: str = "model", hint: str | None = None) -> tuple[str, str]:
    """Run one tool call; return (name, result_string). Never raises.

    ``by`` says who chose the call — "model", "router" (tier 0) or
    "forced" (the anti-fabrication grounding) — and goes into the trace,
    so an eval can tell what the model did from what the agent did for it.
    ``hint`` is the tool a tier-1 router hint named in the user turn: a
    model call to that tool is traced ``hinted`` — the model chose it, but
    not unaided.
    """
    func = call.get("function") or {}
    name = str(func.get("name") or "").strip()
    args_raw = func.get("arguments")
    _tool_t0 = time.perf_counter()
    args = _parse_tool_args(args_raw)
    if args is _MALFORMED:
        # The handlers all take keyword-style dicts (see _parse_tool_args).
        name = name or "<unknown>"
        _trace_tool(runtime, name, {}, "malformed arguments", _tool_t0, by=by,
                    asked={}, raw_args=args_raw, ran=False)
        return name, f"ERROR: tool '{name}' received malformed arguments."
    # As asked, before the handler normalises anything (_handle_create_alarm
    # rewrites times and targets) — the eval scores the model on these.
    # Only built inside a turn: outside one nothing is traced, and a large
    # payload need not be serialised just to be thrown away.
    asked = _cap_strings(_json_safe(args)) if _TURN_TRACE.get() is not None else None
    hinted = bool(hint) and by == "model" and name == hint
    handler = runtime.tool_handlers.get(name)
    if handler is None:
        _trace_tool(runtime, name or "<unknown>", args, "not registered", _tool_t0,
                    by=by, asked=asked, ran=False, hinted=hinted)
        return name, f"ERROR: tool '{name}' is not registered."
    try:
        result = await handler(args)
    except Exception:
        logger.exception("Tool %s raised", name)
        _trace_tool(runtime, name, args, "ERROR", _tool_t0, by=by, asked=asked,
                    hinted=hinted)
        return name, f"ERROR: tool '{name}' failed unexpectedly."
    result = str(result)
    # Most handlers report failure by RETURNING "ERROR: …" (an unknown
    # camera, history not configured), not by raising: not ok either. A
    # create that answers with a question ("Which camera should I watch?")
    # created nothing — the POST routes treat that reply as a failure too.
    failed = result.lstrip().startswith("ERROR") or (
        name.startswith("create_") and result.rstrip().endswith("?"))
    _trace_tool(runtime, name, args, None, _tool_t0, by=by, asked=asked, hinted=hinted,
                failed=failed)
    # The last look, for a dispute ("there should be more than that"): the
    # same call is made again and answered from its result, with no model.
    if not failed and name in ("detect_objects", "describe_camera", "camera_snapshot"):
        runtime.last_look = {"tool": name, "args": dict(args), "at": time.time()}
    if len(result) > 1200:
        result = result[:1200] + " …(truncated)"
    return name, result


def _cap_strings(value: Any, limit: int = _TRACE_ARG_CHARS,
                 items: int = _TRACE_ARG_ITEMS) -> Any:
    """``value`` bounded for the trace: every string cut to ``limit``
    characters (a cut one ends in "…"), every list and object to
    ``items`` entries (a cut list ends in an "…(+N more)" marker)."""
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + "…"
    if isinstance(value, dict):
        kept = list(value.items())[:items]
        out = {k: _cap_strings(v, limit, items) for k, v in kept}
        if len(value) > items:
            out["…"] = f"+{len(value) - items} more"
        return out
    if isinstance(value, list):
        out = [_cap_strings(v, limit, items) for v in value[:items]]
        if len(value) > items:
            out.append(f"…(+{len(value) - items} more)")
        return out
    return value


def _json_safe(value: Any) -> Any:
    """A JSON-serialisable copy of tool arguments (they go out on /ask)."""
    try:
        return json.loads(json.dumps(value, default=str))
    except (TypeError, ValueError):
        return str(value)


def _trace_tool(runtime, name: str, args: dict, note: str | None, t0: float, *,
                by: str = "model", asked: Any = None, raw_args: Any = None,
                ran: bool = True, hinted: bool = False, failed: bool = False) -> None:
    """Append one tool execution to the current turn's pipeline trace.

    Each tool step carries ``args`` (as the chooser asked, before the
    handler touched them) and ``by`` (model / router / forced); a model
    call to the tool a tier-1 hint named also carries ``hinted``.
    """
    trace = _TURN_TRACE.get()
    if trace is None:
        return            # not inside a turn: nothing to attribute it to
    # The camera as ASKED, like ``args`` below — a handler that resolves
    # an alias in place must not make one step name two cameras.
    source = asked if isinstance(asked, dict) else args
    detail = str(source.get("camera_id") or source.get("camera") or "").strip()
    if by == "forced":
        detail = (detail + " · forced").strip(" ·")
    if name == "describe_camera" and ran and note != "ERROR" and not failed:
        # Name the path that actually answered (vlm / detector-fallback /
        # no-frame), from THIS task's describe — never the site-wide
        # last_vision_error a concurrent turn can set. Only for a call that
        # completed: one that never ran or raised looked at nothing.
        path = getattr(runtime.tools, "describe_path", None)
        if path:
            detail = (detail + f" · {path}").strip(" ·")
    if note:
        detail = (detail + f" · {note}").strip(" ·")
    step: dict[str, Any] = {"step": name, "detail": detail, "by": by,
                            "args": asked if asked is not None else {},
                            # Did the call run and complete? Structured, so an
                            # eval need not parse ``detail`` for "ERROR" or
                            # infer "never ran" from a missing ``ms``.
                            "ok": ran and note != "ERROR" and not failed}
    if hinted:
        step["hinted"] = True
    if ran:
        step["ms"] = int((time.perf_counter() - t0) * 1000)
    # else no "ms": nothing ran, and a 0 ms entry would drag this tool's
    # median down in fillers.record_stages.
    if raw_args is not None:
        # The JSON as sent; a value that arrived already parsed is dumped
        # back to JSON (not a Python repr) so an eval can re-parse it.
        if not isinstance(raw_args, str):
            try:
                raw_args = json.dumps(raw_args)
            except (TypeError, ValueError):
                raw_args = str(raw_args)
        step["raw_args"] = _cap_strings(raw_args)
    trace.append(step)


def _user_turn(runtime: "CameraAgentRuntime", user_text: str, *,
               hint: str | None = None) -> str:
    """The user message as the model sees it: the per-turn clock, the
    router's hint when there is one (router.py, Tier 1), then the user's
    own words.

    The clock is NOT a system message after the history. Ollama's chat
    path collects every system-role message into the one leading system
    block (template.go ``collate``), which the Qwen and Llama templates
    render BEFORE the tool schemas — so a "trailing" system clock still
    lands ahead of ~3.5k cached tokens and re-prefills the prefix every
    minute. Several OpenAI-compatible servers (Gemma, Mistral templates)
    reject a system turn after the first outright. The user turn is the
    one message that is rendered last, wherever it is sent; the clock
    rides in it. History keeps the user's bare words (what the UI shows),
    so only that short tail re-prefills, never the system + tools.
    """
    head = f"[{runtime._clock_line()}]"
    if hint:
        head += f"\n\n[{hint}]"
    return f"{head}\n\n{user_text}"


def _prefix_fingerprint(system_prompt: str, tools: Any) -> tuple[str, str]:
    """Short hashes of the two parts of the prompt Ollama caches as one
    prefix: the system text and the tool schemas rendered after it. Equal
    tuples mean a cached prefill is reused; a differing part names what
    changed."""
    import hashlib
    sys_h = hashlib.sha1((system_prompt or "").encode("utf-8")).hexdigest()[:10]
    tools_h = hashlib.sha1(json.dumps(tools or [], sort_keys=True).encode("utf-8")).hexdigest()[:10]
    return sys_h, tools_h


def _note_prefix_cache(runtime: Any, system_prompt: str, tools: Any,
                       trace: list[dict[str, Any]] | None) -> None:
    """Say so when this turn's prefix is not the one the LLM was warmed
    with. The prefill is the whole cost of a turn on a CPU host (16 tokens
    a second idle, under 5 beside twenty cameras), and a miss used to look
    exactly like a slow model."""
    warm = getattr(runtime, "_warm_prefix", None)
    if not warm:
        return
    now = _prefix_fingerprint(system_prompt, tools)
    if now == warm:
        return
    changed = [name for name, a, b in (("system prompt", now[0], warm[0]),
                                       ("tool schemas", now[1], warm[1])) if a != b]
    what = " and ".join(changed)
    logger.warning(
        "converse: the %s differ from the pre-warmed prefix — Ollama re-prefills the "
        "whole system+tools prefix for this turn (minutes on a CPU host). A "
        "per-caller camera scope or a tier-specific toolset does this; the "
        "selected camera, the router hint and the clock already ride in the "
        "user turn.", what)
    if trace is not None:
        trace.append({"step": "prefix", "detail": f"changed: {what}", "ms": 0})


class LLMTurnError(RuntimeError):
    """The LLM leg of a turn failed, with a message worth SHOWING.

    Issue #344's shape: httpx raised, the generic handler said "assistant
    failed", and the one line that named the fix — Ollama's own error body,
    literally "model not found, try pulling it first" — was thrown away.
    Handlers turn this into a 502 whose ``error`` is the diagnosis, and the
    same text lands in ``runtime.last_llm_error`` for /health.
    """


async def _chat_or_explain(runtime: "CameraAgentRuntime", **kw: Any) -> dict[str, Any]:
    """One LLM call that either succeeds (clearing ``last_llm_error``) or
    raises :class:`LLMTurnError` carrying a human-usable reason.

    The URL in the message is the one the AGENT dials — on a compose install
    that is ``host.docker.internal:11434``, and naming it is what turns
    "assistant failed" into "go start Ollama on the host"."""
    where = (runtime.cfg.llm_base_url or runtime.cfg.ollama_url
             if runtime.cfg.llm_provider.strip().lower() == "openai"
             else runtime.cfg.ollama_url)
    try:
        response, where = await _chat_with_fallback(runtime, where, **kw)
    except httpx.HTTPStatusError as exc:
        # The body is the diagnosis ("model X not found, try pulling it
        # first") — keep it. Cap it: error pages can be arbitrarily long.
        body = ""
        try:
            body = (exc.response.text or "").strip()[:300]
        except Exception:  # pragma: no cover - defensive
            pass
        msg = (f"LLM at {where} answered HTTP "
               f"{exc.response.status_code}: {body or 'no detail'}")
        runtime.last_llm_error = msg
        raise LLMTurnError(msg) from exc
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        msg = (f"LLM unreachable at {where} ({exc.__class__.__name__}) — "
               f"is the runtime (e.g. Ollama) running and reachable from "
               f"the agent?")
        runtime.last_llm_error = msg
        raise LLMTurnError(msg) from exc
    except httpx.TimeoutException as exc:
        msg = f"LLM at {where} timed out ({exc.__class__.__name__})"
        runtime.last_llm_error = msg
        raise LLMTurnError(msg) from exc
    # Answers clear the flag — the dot goes green again on the next /health
    # poll, no separate probe, no extra traffic.
    runtime.last_llm_error = None
    return response


async def _chat_within_window(
    runtime: "CameraAgentRuntime",
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    *,
    history_len: int,
    user_text: str,
    hint: str | None,
    trace: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]] | None]:
    """One LLM iteration that survives the runtime refusing the prompt as
    too long (``context_length_exceeded``, which a fixed-window runtime
    answers instead of truncating): a tool result mid-turn can push a
    prompt that fitted over the edge. The history goes first, then all
    but the three best-ranked tools (prompt_budget.shrink_for_retry);
    ``messages`` is shrunk in place so the rest of the turn sees it.
    Returns the response and the tools the turn should carry on with."""
    for attempt in range(3):
        try:
            response = await _chat_or_explain(
                runtime, messages=messages, tools=tools,
                temperature=runtime.cfg.llm_temperature,
                max_tokens=runtime.cfg.llm_max_tokens)
            return response, tools
        except LLMTurnError as exc:
            if "context_length_exceeded" not in str(exc) or attempt == 2:
                raise
            shrunk = _prompt_budget.shrink_for_retry(
                messages, tools, history_len=history_len, user_text=user_text, hint=hint)
            if shrunk is None:
                raise
            new_messages, tools, what = shrunk
            messages[:] = new_messages
            history_len = 0
            trace.append({"step": "prompt", "detail": f"too long for the window; {what}", "ms": 0})
            logger.warning("converse: the prompt did not fit the LLM's window; %s and retrying", what)
    raise AssertionError("unreachable")


#: How often, while on the fallback, the primary LLM is tried again.
LLM_PROBE_INTERVAL_S = 60.0


def _is_llm_outage(exc: BaseException) -> bool:
    """The failures that mean "the brain is not there", as opposed to a bad
    request: no connection, a timeout, or a 5xx (the adapter answers 503
    model_not_loaded while its engine comes up)."""
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.TimeoutException)):
        return True
    return isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code >= 500


async def _chat_with_fallback(runtime: "CameraAgentRuntime", where: str, **kw: Any) -> tuple[dict[str, Any], str]:
    """One LLM call on the primary, or on the fallback Ollama when the
    primary is away: returns (response, the URL that answered).

    The primary is tried first unless we are already on the fallback and
    the last probe was under LLM_PROBE_INTERVAL_S ago — then the fallback
    answers directly, and the primary is tried again on the next probe.
    An outage on the primary (connection refused, timeout, 5xx) with a
    fallback configured marks the episode (health DEGRADED, one spoken
    notice) and the same request goes to the fallback; its errors, and
    every non-outage error of the primary, propagate as before."""
    fb = getattr(runtime, "llm_fallback", None)
    if fb is None:
        return await runtime.ollama.chat(**kw), where
    now = time.monotonic()
    fb_where = f"{runtime.cfg.llm_fallback_url} ({runtime.cfg.llm_fallback_model}, backup)"
    if runtime.llm_degraded and now - runtime._llm_probe_at < LLM_PROBE_INTERVAL_S:
        return await fb.chat(**kw), fb_where
    try:
        response = await runtime.ollama.chat(**kw)
    except Exception as exc:  # noqa: BLE001 — classified below
        if not _is_llm_outage(exc):
            raise
        runtime._llm_probe_at = now
        if not runtime.llm_degraded:
            runtime.llm_degraded = True
            runtime.llm_degraded_since = time.time()
            runtime._llm_notice_pending = True
            logger.warning("LLM at %s unreachable (%s: %s); answering on the backup model at %s "
                           "until it is back", where, type(exc).__name__, str(exc)[:120], fb_where)
        return await fb.chat(**kw), fb_where
    if runtime.llm_degraded:
        logger.info("LLM at %s is back; leaving the backup model", where)
        runtime.llm_degraded = False
        runtime.llm_degraded_since = None
    return response, where


def _with_llm_notice(runtime: "CameraAgentRuntime", reply: str) -> str:
    """The once-per-episode spoken notice that the backup model answered."""
    if getattr(runtime, "_llm_notice_pending", False) and getattr(runtime, "llm_degraded", False):
        runtime._llm_notice_pending = False
        return f"I'm on my slower backup model for now. {reply}".strip()
    return reply


async def _run_conversation_turn(
    runtime: "CameraAgentRuntime",
    history: list[dict[str, str]],
    user_text: str,
    *,
    max_iterations: int = 4,
    preferred_camera: str | None = None,
    tool_definitions: list[dict[str, Any]] | None = None,
    speak_progress: str | None = None,
    trace: list[dict[str, Any]] | None = None,
) -> str:
    """Run the tool-calling LLM loop for one user utterance and return the
    final spoken reply. ``speak_progress``: "voice" / "text" for an
    interactive turn (the agent may think aloud — fillers.py — before a
    slow tool; audio only for voice), None for background work. ``history`` holds prior user/assistant text turns
    (tool internals are kept turn-local, not persisted).

    Anti-fabrication guard: small CPU models sometimes answer a camera
    question straight from the prompt ("I see a dog") without calling a
    tool. If that happens we FORCE a real detection on the target camera
    and make the model answer from that result — so a reply about a camera
    is always grounded in an actual frame, never imagined.
    """
    # Per-turn pipeline trace: ordered (step, detail, ms) of everything this
    # turn executed — LLM iterations, every tool, forced groundings — so the
    # UI can show "llm → describe_camera → llm" and a slow or degraded turn
    # explains itself. The caller may pass its own list (the /ask and
    # /converse endpoints do, and read THAT list back — never the shared
    # runtime.last_turn_trace, which a background turn can replace).
    if trace is None:
        trace = []
    runtime.last_turn_trace = trace
    token = _TURN_TRACE.set(trace)
    _turn_t0 = time.perf_counter()
    if speak_progress is not None and getattr(runtime, "status_client", None) is not None:
        # A person is talking: core holds its enrichment backfill so the
        # answer never queues behind history on the shared adapters (and
        # the one NPU). Fire and forget; rate-limited in the client.
        try:
            asyncio.get_running_loop().create_task(runtime.status_client.beacon())
        except RuntimeError:
            pass
    try:
        return await _conversation_turn_body(
            runtime, history, user_text, trace,
            max_iterations=max_iterations, preferred_camera=preferred_camera,
            tool_definitions=tool_definitions, speak_progress=speak_progress)
    finally:
        _TURN_TRACE.reset(token)
        stats = getattr(runtime, "turn_stats", None)
        if stats is not None:
            try:
                stats.record(trace, int((time.perf_counter() - _turn_t0) * 1000), speak_progress)
            except Exception:  # noqa: BLE001 — bookkeeping never fails a turn
                logger.debug("turn stats: record failed", exc_info=True)


async def _conversation_turn_body(
    runtime: CameraAgentRuntime,
    history: list[dict[str, str]],
    user_text: str,
    trace: list[dict[str, Any]],
    *,
    max_iterations: int,
    preferred_camera: str | None,
    tool_definitions: list[dict[str, Any]] | None,
    speak_progress: str | None,
) -> str:
    """The turn itself; ``_run_conversation_turn`` owns its trace."""
    # Roster/config questions ("how many cameras are configured?") are answered
    # deterministically from the config — the model can't reliably count them and
    # tends to narrate a phantom tool. Short-circuit BEFORE the LLM loop so these
    # are instant: previously they ran the full tool loop (tens of seconds on a
    # CPU model) only to have the roster answer override the result at the end.
    runtime.last_turn_closed = False
    if _is_config_question(user_text):
        trace.append({"step": "reply", "detail": "roster"})
        return _roster_answer(runtime.visible_cameras())
    # The user is done: a goodbye, no model. ("I don't want to talk more"
    # drew "Understood. I will stop monitoring now." from the model — an
    # action it never took.)
    if _router_is_closing(user_text):
        trace.append({"step": "reply", "detail": "closing"})
        runtime.last_turn_closed = True
        return "Alright, goodbye. I'll be here when you need me."
    # The user doubts the last look: look again, the same way, and answer
    # from what the look says — never from the user's number. (Told "there
    # are three chairs", the model called the detector, was told one, and
    # replied "I see three chairs".)
    look = getattr(runtime, "last_look", None)
    if look and _router_is_dispute(user_text) and time.time() - float(look.get("at") or 0) < LAST_LOOK_TTL_S:
        call = {"id": "recheck-0", "type": "function",
                "function": {"name": look["tool"], "arguments": dict(look["args"])}}
        name, result = await _invoke_tool(runtime, call, by="recheck")
        said = _humanize_for_speech(result, runtime.visible_cameras()).rstrip(".")
        hedge = (" The detector can miss things that are partly hidden or overlapping."
                 if name == "detect_objects" else "")
        trace.append({"step": "reply", "detail": "recheck"})
        logger.info("converse: RECHECK %s %s -> %s", name, look["args"], result[:120])
        return f"Looking again: {said}.{hedge}"

    # No clock in the system prompt: Ollama renders the tool schemas right
    # after it, and a line that changes every minute in front of ~3.5k
    # tokens of schemas re-prefilled the whole prefix on every turn — the
    # 17 s "iter 1" of the field trace. The clock rides in the USER turn
    # (see _user_turn), the last thing in the prompt.
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": runtime.build_system_prompt(clock=False)}
    ]
    tools = tool_definitions if tool_definitions is not None else runtime.tool_definitions
    cameras = [cam.camera_id for cam in runtime.visible_cameras()]
    # UI-selected camera: when the user doesn't name one, bias the model
    # toward the camera the operator picked in the dropdown. In the USER
    # turn with the clock, never a second system message: Ollama collates
    # every system message into the one leading block, BEFORE the tool
    # schemas, so this one line in front of ~3.5k cached tokens re-prefilled
    # the whole prefix on every turn that had a camera selected — measured:
    # 1,267 of 4,958 tokens reused, 288 s on a CPU host.
    turn_hints: list[str] = []
    if preferred_camera and preferred_camera in cameras:
        turn_hints.append(
            f"The user is currently viewing camera '{preferred_camera}'. If they "
            f"ask about a camera without naming one, assume they mean "
            f"'{preferred_camera}'.")
    messages.extend(history)
    messages.append({"role": "user", "content": _user_turn(
        runtime, user_text, hint=" ".join(turn_hints) or None)})
    # The question itself, for tools that decide by it (face matching only
    # when somebody asked WHO — tools.search_history). Task-local: a
    # background task's or a scheduled report's turn does not overwrite
    # the one a person is waiting on.
    runtime.tools.current_question = user_text

    thinking = getattr(runtime, "thinking", None)
    if thinking is not None:
        thinking.new_turn()

    def _think_aloud(call: dict[str, Any], model_line: str) -> None:
        """Say what the first slow tool is about to do — in parallel with it."""
        if thinking is None or not speak_progress:
            return
        func = call.get("function") or {}
        name = str(func.get("name") or "")
        args = _parse_tool_args(func.get("arguments"))
        if args is _MALFORMED:
            return        # the call will fail; say nothing about running it
        try:
            line = thinking.line_for(name, args, cameras=runtime.visible_cameras(), model_line=model_line)
        except Exception:  # noqa: BLE001
            line = None
        if line:
            logger.info("thinking aloud (%s): %r", name, line)
            asyncio.create_task(runtime.say_working(line, voice=(speak_progress == "voice")),
                                name="thinking-aloud")

    final = ""
    grounded = False   # did any tool actually run this turn?
    forced = False     # have we already injected a forced detection?
    tools_called = 0   # how many tool calls ran (for the turn-outcome log)
    last_tool_result = ""  # most recent tool output — used as a fallback when
    #                        the model returns empty content on the compose turn
    #                        (small/thinking models sometimes do), so the user
    #                        gets the real detection/caption instead of "Sorry".
    # ── The router: decide before the model does (router.py) ─────────
    # Tier 0 — every slot resolves: run the tool now and ask the model only
    # to SAY the answer, with a ~200-token compose prompt and no tools.
    # That skips the tool-calling iteration entirely (the 17 s "iter 1"
    # of the field trace). Tier 1 — a likely tool but a missing slot: the
    # full prompt goes out UNCHANGED (the prefix cache holds) with one
    # line in the user turn. Tier 2 — the loop below, as is.
    import router as _router

    _advertised = {t["function"]["name"] for t in (tools or ())}
    decision = _router.decide(
        user_text, cameras=cameras, advertised=_advertised,
        preferred=preferred_camera,
        roles={c.camera_id: c.role for c in runtime.visible_cameras()},
        tier0=bool(getattr(runtime.cfg, "router_tier0", True)),
        hints=bool(getattr(runtime.cfg, "router_hints", True)),
        last_kind=(getattr(runtime, "last_standing", None) or (None, None))[0],
    )
    trace.append({"step": "route", "detail": f"tier{decision.tier}"
                  + (f" {decision.tool}" if decision.tool else "")
                  + (f" hint={decision.hint}" if decision.hint else "")
                  + (" ask" if decision.ask else ""), "ms": 0})
    if decision.ask:
        # No camera named, several to choose from, and a description of
        # every one would be a caption per camera: ask, with the cameras
        # by their locations. No model, no tool.
        trace.append({"step": "reply", "detail": "router"})
        return decision.ask
    routed = decision.routed
    small_talk = routed and decision.tool is None
    direct_tool_reply = False
    reasked = False
    if small_talk:
        # Small talk (router): the loop as usual, with NO tools, so the
        # model cannot sweep the cameras on "thanks". A reply that claims
        # a sighting anyway is a fabrication (nothing was looked at), and
        # the answer to a goodbye is not a look: the model is asked once
        # more, plainly, and failing that gets a fixed line. Measured:
        # with the forced look kept, granite4:micro answered "thanks,
        # that's all" with "I can't see right now" 5/5.
        tools = None
        routed = False
    if routed:
        call = {"id": "route-0", "type": "function",
                "function": {"name": decision.tool, "arguments": dict(decision.args)}}
        _think_aloud(call, "")
        name, result = await _invoke_tool(runtime, call, by="router")
        logger.info("converse: ROUTED %s %s -> %s", name, decision.args, result[:120])
        grounded = True
        tools_called += 1
        last_tool_result = result or last_tool_result
        if name in _DIRECT_SPEECH_TOOLS and result and not result.startswith("ERROR"):
            # The tool already answered in a sentence ("Stopped and removed
            # watch #1 'cars'."). Asking a model to restate it is only a
            # chance to say the opposite — granite4:micro answered "I'm
            # watching for cars" to that very result (Ventuno Q CPU eval,
            # 2026-11-10), and cost 19 s doing it.
            direct_tool_reply = True
            final = result
            trace.append({"step": "compose", "detail": "tier0 direct", "ms": 0})
        else:
            _llm_t0 = time.perf_counter()
            response = await _chat_or_explain(
                runtime,
                messages=[
                    {"role": "system", "content": runtime.build_compose_prompt()},
                    *history,
                    {"role": "user", "content": user_text},
                    {"role": "assistant", "content": "", "tool_calls": [call]},
                    {"role": "tool", "tool_call_id": "route-0", "name": name, "content": result},
                ],
                tools=None,
                temperature=runtime.cfg.llm_temperature,
                max_tokens=runtime.cfg.llm_max_tokens,
            )
            # Its own step name: fillers.py takes the median of "llm" to size
            # the thinking-aloud wait, and a 1 s compose must not make a 17 s
            # tool-calling iteration look short.
            trace.append({"step": "compose", "detail": "tier0",
                          "ms": int((time.perf_counter() - _llm_t0) * 1000)})
            final = ((response.get("message") or {}).get("content") or "").strip()
    elif decision.hint:
        # In the user turn, next to the clock — the one message rendered
        # last. Not a system message: Ollama would hoist it into the
        # leading system block, ahead of the cached tool schemas.
        assert messages[-1]["role"] == "user"
        messages[-1] = {"role": "user", "content": _user_turn(
            runtime, user_text,
            hint=" ".join(turn_hints + [
                f"This question most likely needs the {decision.hint} tool."]))}

    # A window the runtime cannot grow (llm_window_tokens; the NPU bundle):
    # send only the tool schemas this question is likely to need and the
    # newest history, so the prompt and the answer fit. Decided AFTER the
    # router so its hint is the first tool kept. Off (0), the prompt goes
    # out whole and the Ollama prefix cache keeps working.
    window = int(getattr(runtime.cfg, "llm_window_tokens", 0) or 0)
    history_len = len(history)
    if window and not routed:
        fitted = _prompt_budget.fit(
            system=messages[0]["content"], history=history,
            user_turn=messages[-1]["content"], tools=tools, window=window,
            max_tokens=runtime.cfg.llm_max_tokens, user_text=user_text,
            hint=decision.hint)
        if fitted.trimmed:
            messages[:] = [messages[0], *fitted.history, messages[-1]]
            if tools:
                tools = fitted.tools
            history_len = len(fitted.history)
            detail = (f"window {window}: {len(fitted.tools)} of {len(tools or [])} tools, "
                      f"{len(fitted.history)} of {len(history)} history, ~{fitted.tokens} tokens")
            if fitted.dropped_tools:
                detail += " (left out: " + ", ".join(fitted.dropped_tools) + ")"
            trace.append({"step": "prompt", "detail": detail, "ms": 0})
            logger.info("converse: prompt %s", detail)
    elif not window:
        _note_prefix_cache(runtime, messages[0]["content"], tools, trace)

    if not routed:
        for iteration in range(max_iterations):
            _llm_t0 = time.perf_counter()
            response, tools = await _chat_within_window(
                runtime, messages, tools, history_len=history_len,
                user_text=user_text, hint=decision.hint, trace=trace)
            trace.append({"step": "llm", "detail": f"iter {iteration + 1}",
                          "ms": int((time.perf_counter() - _llm_t0) * 1000)})
            message = response.get("message") or {}
            tool_calls = message.get("tool_calls") or []
            content = (message.get("content") or "").strip()
            logger.info(
                "converse: LLM iter %d content=%r tool_calls=%d",
                iteration, content[:120], len(tool_calls),
            )

            if tool_calls:
                grounded = True
                messages.append({
                    "role": "assistant", "content": content, "tool_calls": tool_calls,
                })
                for call in tool_calls:
                    _think_aloud(call, content)
                    name, result = await _invoke_tool(runtime, call, hint=decision.hint)
                    logger.info("converse: tool %s -> %s", name, result[:120])
                    tools_called += 1
                    last_tool_result = result or last_tool_result
                    messages.append({
                        "role": "tool",
                        "tool_call_id": call.get("id", ""),
                        "name": name,
                        "content": result,
                    })
                continue

            # No tool call. If the model tried to answer a camera question
            # without looking — judged from EITHER the user's question or the
            # model's own reply mentioning a camera/scene — force a grounding
            # detection and re-ask. Checking the reply too catches cases where
            # STT garbled the camera word (e.g. "what's on hammer 2") but the
            # model still fabricated "camera 2 is ...". After pure small talk
            # ("thanks", "hi, what can you do?") the reply must claim a
            # sighting, not just mention cameras: small models answer "thanks"
            # with "happy to help you monitor the cameras", and looking then
            # turned a goodbye into "I can't see anything right now"
            # (router._should_force_grounding; measured in MODELS_AND_LATENCY).
            if small_talk and _should_force_grounding(user_text, content):
                if not reasked:
                    reasked = True
                    messages.append({"role": "assistant", "content": content})
                    messages.append({"role": "user", "content": (
                        "That was only a greeting or a goodbye. Answer it in one "
                        "short sentence and do not describe any camera.")})
                    trace.append({"step": "reask", "detail": "small talk claimed a sighting"})
                    continue
                final = "Happy to help. Say the word when you want me to look at a camera."
                break
            if (
                not grounded and not forced and cameras
                and _should_force_grounding(user_text, content)
            ):
                forced = True
                grounded = True
                cam = _pick_camera(user_text, cameras, preferred_camera)
                # Route to the detector for presence/count questions, to the
                # BLIP caption for open "what's there?" questions, and — for
                # PAST-TENSE questions — to the history tools (search_history /
                # recent_events), never a live look. Small models often refuse
                # or fabricate instead of calling a tool, so this forced path is
                # what most camera questions actually hit — picking the RIGHT
                # tool here is what makes "is there a person?" get a detector
                # answer and "did you see a person today?" get the NVR's memory
                # instead of whatever happens to be in the current frame.
                tool_name, tool_args = _pick_forced_call(
                    user_text, cam,
                    {t["function"]["name"] for t in (tools or ())},
                )
                call = {
                    "id": "forced-0", "type": "function",
                    "function": {"name": tool_name, "arguments": tool_args},
                }
                _think_aloud(call, "")
                name, result = await _invoke_tool(runtime, call, by="forced")
                logger.info("converse: FORCED grounding (%s) on %s -> %s",
                            tool_name, cam, result[:120])
                tools_called += 1
                last_tool_result = result or last_tool_result
                messages.append({"role": "assistant", "content": "", "tool_calls": [call]})
                messages.append({
                    "role": "tool", "tool_call_id": "forced-0",
                    "name": name, "content": result,
                })
                continue

            # Accept the reply (genuine chit-chat, or already grounded).
            final = content
            break
        else:
            logger.warning("converse: tool loop exhausted")

    # Prefer the model's composed reply (stripped of <think> reasoning + ids).
    # If it's empty after stripping (a thinking model burned its budget on
    # reasoning) but a tool ran, surface that result. Roster/config
    # questions never reach here: they are answered before the loop.
    cleaned = _clean_for_speech(final, runtime.visible_cameras())
    extra_issues: list[str] = []
    if direct_tool_reply:
        # A stop or a view switch: the tool's own sentence, spoken as is.
        reply, source = _humanize_for_speech(final, runtime.visible_cameras()), "tool"
    elif cleaned and not _is_deflection(cleaned):
        reply, source = cleaned, "llm"
        # The reply must agree with the tool it rests on. A count the model
        # states for a thing the detector just counted differently is the
        # detector's count, hedged; an action the model claims when no tool
        # ran did not happen.
        corrected = _count_disagreement(cleaned, last_tool_result, runtime.visible_cameras())
        if corrected:
            reply, source = corrected, "tool_fallback"
            extra_issues.append("count_mismatch")
        elif tools_called == 0 and _claims_action(cleaned):
            reply, source = ("Nothing has been changed. Say 'stop the monitor' or 'cancel the "
                             "alarm' if that is what you want."), "none"
            extra_issues.append("action_claim")
    elif last_tool_result:
        reply, source = _humanize_for_speech(last_tool_result, runtime.visible_cameras()), "tool_fallback"
    else:
        reply, source = (cleaned or "Sorry, I'm having trouble answering that right now."), "none"

    # One structured line that explains WHY the reply was what it was — so a bad
    # answer is diagnosable from the logs (camera offline, adapter down, the LLM
    # not calling tools, a deflection, etc.) without re-running.
    degraded = _degradation_reasons(last_tool_result, final, cleaned,
                                    grounded, tools_called) + extra_issues
    # Where the answer came from. No "ms": it is a label, not a stage, so
    # the latency medians (fillers.record_stages) and the demo's flow line
    # leave it out.
    trace.append({"step": "reply", "detail": source})
    log = logger.warning if degraded else logger.info
    log("converse: TURN reply_source=%s grounded=%s forced=%s tools=%d "
        "issues=%s reply=%r", source, grounded, forced, tools_called,
        ",".join(degraded) or "none", reply[:90])
    return _with_llm_notice(runtime, reply)


#: Routed tools whose result is already the spoken answer: no compose
#: model in between (see the routed branch of the turn).
_DIRECT_SPEECH_TOOLS = frozenset({"stop_alarm", "stop_monitor", "stop_report", "show_camera"})

# Hollow "acknowledgement" replies a small model emits instead of answering
# ("I see… I'll check the camera.") — treat as no-answer so we ground/fallback.
_DEFLECTION_RE = re.compile(
    r"^(i see\b.*?)?(i'?ll|let me|i will|i am going to|i'?m going to|checking|"
    r"i'?m calling|calling|going to call|let me call|i need to|trying to|"
    r"one moment|hold on|give me a)\b", re.IGNORECASE)


def _is_deflection(text: str) -> bool:
    t = (text or "").strip().lower().lstrip(".… ")
    return bool(_DEFLECTION_RE.match(t)) and len(t) < 80


#: How long a look stays "the last look" a dispute refers to.
LAST_LOOK_TTL_S = 180.0

_NUMBER_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
                 "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}
_COUNT_RE = re.compile(r"\b(\d+|an?|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+([a-z][a-z-]*)")
_ACTION_CLAIM_RE = re.compile(
    r"\bI(?:'ll| will| have|'ve| am|'m)?\s+(?:now\s+|just\s+)?(?:stop(?:ped)?|cancel(?:l?ed)?|disarm(?:ed)?|"
    r"silenced?|arm(?:ed)?|set(?:\s+up)?|creat(?:e|ed)|start(?:ed)?|turn(?:ed)?\s+(?:on|off)|"
    r"(?:am|will be)\s+monitoring|monitor(?:ing)?)\b", re.IGNORECASE)
_OFFER_RE = re.compile(r"\b(?:can|could|would|if you|say the word|let me know)\b", re.IGNORECASE)


def _singular(label: str) -> str:
    w = label.lower()
    irregular = {"people": "person", "men": "man", "women": "woman", "children": "child", "buses": "bus"}
    if w in irregular:
        return irregular[w]
    if w.endswith("ies"):
        return w[:-3] + "y"
    if w.endswith("es") and w[:-2].endswith(("s", "x", "ch", "sh")):
        return w[:-2]
    if w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def _counts_in(text: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for num, label in _COUNT_RE.findall((text or "").lower()):
        n = int(num) if num.isdigit() else _NUMBER_WORDS.get(num)
        if n is None:
            continue
        out[_singular(label)] = n
    return out


def _count_disagreement(reply: str, tool_result: str, cameras=None) -> str | None:
    """When the model's reply states a different count than the detector's
    result for the same thing, the detector's count, hedged — else None.
    Only detector results carry counts ("On cam23: 2 chairs."); a caption
    ("several chairs") is prose and is left alone."""
    if not tool_result or "no objects" in tool_result or not re.match(r"^(On |Across )", tool_result or ""):
        return None
    tool_counts = _counts_in(tool_result)
    if not tool_counts:
        return None
    said = _counts_in(reply)
    clash = [label for label, n in said.items() if label in tool_counts and tool_counts[label] != n]
    if not clash:
        return None
    seen = _humanize_for_speech(tool_result, cameras).rstrip(".")
    return (f"I can make out {seen[0].lower() + seen[1:]}. The detector can miss things that are "
            f"partly hidden or overlapping, so there may be more.")


def _claims_action(reply: str) -> bool:
    """The reply says an alarm, monitor or report was set, stopped or
    changed — as a statement, not an offer or a question."""
    r = (reply or "").strip()
    if not r or r.endswith("?") or _OFFER_RE.search(r):
        return False
    return bool(_ACTION_CLAIM_RE.search(r))


def _degradation_reasons(last_tool_result: str, final: str, cleaned: str,
                         grounded: bool, tools_called: int) -> list[str]:
    """Classify why a turn might have produced a poor answer, for the TURN log.
    Returns short tags (camera_offline, adapter_unavailable, llm_think_only, …)
    so a bad reply is diagnosable straight from the logs."""
    issues: list[str] = []
    lt = (last_tool_result or "").lower()
    if "appears to be offline" in lt:
        issues.append("camera_offline")
    if "is not configured" in lt:
        issues.append("camera_not_configured")
    if any(s in lt for s in ("unavailable", "isn't enabled",
                             "not yet", "couldn't", "can't be reached")):
        issues.append("adapter_unavailable")
    if (final or "").strip() and not (cleaned or "").strip():
        issues.append("llm_think_only")       # whole token budget went to <think>
    elif not (final or "").strip() and not grounded:
        issues.append("llm_empty")
    elif cleaned and _is_deflection(cleaned):
        issues.append("llm_deflection")
    return issues


def _roster_answer(cameras) -> str:
    """Deterministic answer for 'how many cameras / which cameras' — never
    relies on the model."""
    cams = list(cameras or [])
    if not cams:
        return "No cameras are configured yet."
    names = [(getattr(c, "role", "") or c.camera_id) for c in cams]
    names = [n for n in names if n and n != "(no role configured)"] or \
            [c.camera_id for c in cams]
    if len(cams) == 1:
        return f"There is one camera: {names[0]}."
    return f"There are {len(cams)} cameras: {', '.join(names)}."


def _load_demo_html() -> str:
    """Read the static demo page off disk. Kept as a separate file
    so designers can iterate on the HTML without restarting Python."""
    path = Path(__file__).parent / "demo" / "index.html"
    if not path.is_file():
        return "<h1>demo/index.html missing</h1>"
    return path.read_text(encoding="utf-8")


def _load_mirror_html() -> str:
    """The Mirror page (demo/mirror.html), same arrangement as the demo."""
    path = Path(__file__).parent / "demo" / "mirror.html"
    if not path.is_file():
        return "<h1>demo/mirror.html missing</h1>"
    return path.read_text(encoding="utf-8")


# ── CLI entry point ────────────────────────────────────────────────


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "OpenNVR camera-agent — voice agent grounded in live cameras."
        )
    )
    parser.add_argument("--config", required=True, help="Path to config.yml")
    parser.add_argument("--log-level", default="INFO", help="Python log level")
    return parser.parse_args(argv)


class _RedactTokensFilter(logging.Filter):
    """Blank credential-bearing query values in log lines.

    MediaMTX accepts its scoped streaming JWT as a ``?jwt=`` query param, so
    any URL that carries one (e.g. a WHEP request logged by uvicorn's access
    logger) would otherwise land in the logs verbatim — a live read token for
    whoever can read the logs. Same for our own bearer-ish params.
    """

    _SENSITIVE = re.compile(
        # ``device_token`` needs its own alternative: ``\btoken`` cannot
        # match inside it (the ``_`` is a word character, so no boundary).
        r"\b(jwt|device_token|token|access_token|refresh_token|api_key)=[^&\s\"']+",
        re.IGNORECASE)

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str) and "=" in record.msg:
            record.msg = self._SENSITIVE.sub(r"\1=[redacted]", record.msg)
        if isinstance(record.args, tuple) and record.args:
            record.args = tuple(
                self._SENSITIVE.sub(r"\1=[redacted]", a)
                if isinstance(a, str) else a
                for a in record.args)
        return True


def _setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-5s %(name)s: %(message)s",
    )
    redact = _RedactTokensFilter()
    for h in logging.getLogger().handlers:
        h.addFilter(redact)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    _setup_logging(args.log_level)
    cfg = load_config(args.config)
    runtime = CameraAgentRuntime(cfg)
    app = build_app(runtime)
    logger.info("turn-taking: %s", describe_turn_profile(cfg))

    import uvicorn
    config = uvicorn.Config(
        app, host=cfg.host, port=cfg.port, log_level=args.log_level.lower(),
        # TLS (LAN exposure): serve https directly when a cert pair is
        # configured (agent-certs volume in the compose overlay). Also what
        # makes the mic work from LAN devices — getUserMedia needs a secure
        # origin.
        ssl_certfile=cfg.tls_certfile or None,
        ssl_keyfile=cfg.tls_keyfile or None,
    )
    server = uvicorn.Server(config)
    # uvicorn installs its own handlers (no propagation to root), so the
    # access log needs the redaction filter attached directly. After
    # uvicorn.Config so its dictConfig can't wipe the filter.
    redact = _RedactTokensFilter()
    for name in ("uvicorn.access", "uvicorn.error"):
        logging.getLogger(name).addFilter(redact)

    def _sig(signum: int, frame: Any) -> None:
        logger.info("received signal %d; stopping", signum)
        server.should_exit = True

    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)

    server.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
