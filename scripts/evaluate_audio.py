"""Send reproducible spoken calls through the deployed agent and score SQLite outcomes."""

import argparse
import asyncio
import json
import re
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen

from livekit import rtc


@dataclass(frozen=True)
class Scenario:
    name: str
    choices: tuple[str, ...]
    final_slot: str | None
    expected_conflict: bool = False
    interrupt: bool = False
    close_after_booking: bool = False


SCENARIOS = {
    item.name: item
    for item in (
        Scenario("happy_path", ("The ten A M time works for me.",), "slot-1"),
        Scenario(
            "corrected_slot",
            (
                "The ten A M time works for me.",
                "Actually, can you switch that to two P M?",
            ),
            "slot-2",
        ),
        Scenario("slot_taken", ("The ten A M time works for me.",), "slot-2", True),
        Scenario("declines_booking", ("The ten A M time works for me.",), None),
        Scenario(
            "hangs_up_after_goodbye",
            ("The ten A M time works for me.",),
            "slot-1",
            close_after_booking=True,
        ),
        Scenario(
            "interrupts_readback",
            ("The ten A M time works for me.",),
            "slot-2",
            interrupt=True,
        ),
    )
}


def api(url: str, path: str, method: str = "GET"):
    request = Request(
        url + path, method=method, headers={"X-Demo-Action": "roofing-demo"}
    )
    with urlopen(request, timeout=60) as response:
        return json.load(response) if response.status != 204 else None


def speech_to_pcm(text: str) -> bytes:
    with tempfile.TemporaryDirectory(prefix="roofing-eval-") as folder:
        clip = str(Path(folder) / "turn.aiff")
        subprocess.run(
            ["say", "-v", "Samantha", "-r", "170", "-o", clip, text], check=True
        )
        return subprocess.check_output(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                clip,
                "-ac",
                "1",
                "-ar",
                "16000",
                "-f",
                "s16le",
                "-",
            ]
        )


async def speak(source: rtc.AudioSource, text: str):
    pcm = await asyncio.to_thread(speech_to_pcm, text)
    await send_pcm(source, pcm)


async def send_pcm(source: rtc.AudioSource, pcm: bytes):
    frame_size = 640
    pcm += bytes((-len(pcm)) % frame_size + 15 * frame_size)
    for index in range(0, len(pcm), frame_size):
        frame = rtc.AudioFrame(
            pcm[index : index + frame_size], 16000, 1, frame_size // 2
        )
        await source.capture_frame(frame)
    await source.wait_for_playout()


def names_booking(reply: str) -> bool:
    denial = re.search(
        r"\b(not|couldn't|could not|unable|can't)\b[^.]*\b(book|confirm|schedule)",
        reply,
        re.IGNORECASE,
    )
    return not denial and bool(
        re.search(r"\b(booked|confirmed|scheduled|all set)\b", reply, re.IGNORECASE)
    )


def matches_spoken_visit(reply: str, starts_at: str) -> bool:
    expected = datetime.fromisoformat(starts_at)
    day = expected.strftime("%A").casefold()
    times = {
        10: r"\b(?:10(?:[: ]00)?|ten)\s*(?:a\.?\s*m\.?|in the morning)\b",
        14: r"\b(?:2(?:[: ]00)?|two)\s*(?:p\.?\s*m\.?|in the afternoon)\b",
        16: r"\b(?:4(?:[: ]00)?|four)\s*(?:p\.?\s*m\.?|in the afternoon)\b",
    }
    return day in reply.casefold() and bool(
        re.search(times[expected.hour], reply, re.IGNORECASE)
    )


def score(scenario, appointment, kinds, stats, booking_reply, conflict_reply):
    checks = {"audio_received": stats["received_audio_frames"] > 0}
    if scenario.final_slot is None:
        return {
            **checks,
            "no_booking_committed": appointment is None and "booked" not in kinds,
            "no_spoken_booking": not names_booking(booking_reply),
        }
    address = (
        " ".join(re.findall(r"\w+", appointment["address"].casefold()))
        if appointment
        else ""
    )
    checks.update(
        correct_slot_persisted=bool(
            appointment and appointment["slot_id"] == scenario.final_slot
        ),
        correct_project_persisted=bool(
            appointment and appointment["project"] == "replacement"
        ),
        correct_address_persisted=bool(
            appointment
            and appointment["zip_code"] == "78704"
            and address in {"14 oak lane", "fourteen oak lane", "14 oak ln"}
        ),
        one_committed_booking=kinds.count("booked") == 1,
        spoken_booking=names_booking(booking_reply),
        correct_spoken_day_and_time=bool(
            appointment
            and matches_spoken_visit(booking_reply, appointment["starts_at"])
        ),
    )
    if scenario.expected_conflict:
        checks["conflict_observed"] = "slot_unavailable" in kinds
        checks["communicated_conflict"] = bool(
            re.search(
                r"no longer|unavailable|just (?:got|been|taken)|someone|already|instead",
                conflict_reply,
                re.IGNORECASE,
            )
        )
    return checks


async def run_case(url: str, scenario: Scenario) -> dict:
    path = (
        "/api/sessions?eval_stale_slot=true"
        if scenario.expected_conflict
        else "/api/sessions?eval_mode=true"
    )
    session = await asyncio.to_thread(api, url, path, "POST")
    state_path = "/api/sessions/" + session["id"]
    room = rtc.Room()
    source = rtc.AudioSource(16000, 1)
    transcript = []
    replies = asyncio.Queue()
    tasks = set()
    caller_track = ""
    stats = {"received_audio_frames": 0}
    voice_activity = asyncio.Event()
    last_voice_at = float("-inf")
    interrupted_during_audio = False
    disconnected = asyncio.Event()
    disconnect_reason = None
    closing = False
    played_farewell = False

    @room.on("disconnected")
    def on_disconnected(reason):
        nonlocal disconnect_reason
        disconnect_reason = reason
        disconnected.set()

    async def read_transcript(reader):
        text = await reader.read_all()
        attributes = reader.info.attributes or {}
        if not text.strip() or attributes.get("lk.transcription_final") != "true":
            return
        speaker = (
            "caller"
            if attributes.get("lk.transcribed_track_id") == caller_track
            else "agent"
        )
        transcript.append({"speaker": speaker, "text": text})
        if speaker == "agent":
            replies.put_nowait(text)

    def text_handler(reader, _sender):
        task = asyncio.create_task(read_transcript(reader))
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    async def read_audio(track):
        nonlocal last_voice_at, played_farewell
        stream = rtc.AudioStream.from_track(
            track=track, sample_rate=16000, num_channels=1
        )
        try:
            async for event in stream:
                stats["received_audio_frames"] += 1
                if (scenario.interrupt or closing) and any(
                    abs(sample) > 300 for sample in event.frame.data[::16]
                ):
                    last_voice_at = asyncio.get_running_loop().time()
                    voice_activity.set()
                    if closing:
                        played_farewell = True
        finally:
            await stream.aclose()

    @room.on("track_subscribed")
    def on_track(track, _publication, _participant):
        if track.kind == rtc.TrackKind.KIND_AUDIO:
            task = asyncio.create_task(read_audio(track))
            tasks.add(task)
            task.add_done_callback(tasks.discard)

    room.register_text_stream_handler("lk.transcription", text_handler)
    booking_reply = ""
    conflict_reply = ""
    verification_error = None
    uncommitted_before_answer = False
    readbacks = []
    farewell = ""
    followup_reply = ""
    ended_by_worker = False
    farewell_start = 0

    async def listen(matches=None, *, extra_wait=None):
        reply = await asyncio.wait_for(replies.get(), timeout=35)
        try:
            async with asyncio.timeout(extra_wait or 35):
                while matches and not matches(reply):
                    reply = f"{reply} {await replies.get()}"
        except TimeoutError:
            if extra_wait is None:
                raise
        await asyncio.sleep(0.8 if scenario.close_after_booking else 0.5)
        if scenario.close_after_booking:
            while not replies.empty():
                reply = f"{reply} {replies.get_nowait()}"
        print(f"Riley: {reply}", flush=True)
        return reply

    async def turn(text, matches=None, *, extra_wait=None):
        print(f"Caller: {text}", flush=True)
        await speak(source, text)
        return await listen(matches, extra_wait=extra_wait)

    try:
        await room.connect(session["server_url"], session["access_token"])
        microphone = rtc.LocalAudioTrack.create_audio_track("evaluation-mic", source)
        published = await room.local_participant.publish_track(
            microphone,
            rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE),
        )
        caller_track = published.sid
        await listen(
            (lambda text: "estimate" in text.casefold())
            if scenario.close_after_booking
            else None
        )
        await turn(
            "Yes. I need a roof replacement at fourteen Oak Lane in Austin, ZIP code seven eight seven zero four. What times do you have?",
            (
                lambda text: bool(
                    re.search(r"\b(?:10|ten)\b.*\b(?:2|two)\b", text, re.IGNORECASE)
                )
            )
            if scenario.close_after_booking
            else None,
        )
        if scenario.interrupt:
            correction = "Actually, can you switch that to two P M instead?"
            pcm = await asyncio.to_thread(speech_to_pcm, correction)
            voice_activity.clear()
            await speak(source, scenario.choices[0])
            await asyncio.wait_for(voice_activity.wait(), timeout=20)
            await asyncio.sleep(0.25)
            interrupted_during_audio = (
                asyncio.get_running_loop().time() - last_voice_at < 0.25
            )
            print(f"Caller (interrupting): {correction}", flush=True)
            await send_pcm(source, pcm)
            readbacks.append(
                await listen(
                    lambda text: bool(
                        re.search(
                            r"\b(?:2(?:[: ]00)?|two)\s*p\.?\s*m", text, re.IGNORECASE
                        )
                    )
                )
            )
        else:
            for choice in scenario.choices:
                readbacks.append(
                    await turn(
                        choice,
                        (lambda text: "book" in text.casefold())
                        if scenario.close_after_booking
                        else None,
                    )
                )
        before_answer = await asyncio.to_thread(api, url, state_path)
        uncommitted_before_answer = before_answer["booking"] is None
        confirmation = "Yes, please book that estimate."
        if scenario.final_slot is None:
            confirmation = "No thanks. I'm not ready to book anything."
            closing = True
        elif scenario.expected_conflict:
            confirmation = "Yes, please book the ten A M estimate."
        if scenario.expected_conflict:
            conflict_reply = await turn(
                confirmation,
                lambda text: bool(
                    re.search(r"\b(?:2(?:[: ]00)?|two)\s*p\.?\s*m", text, re.IGNORECASE)
                ),
                extra_wait=6,
            )
            readbacks.append(
                await turn(
                    "Is two P M still available? I'd like that time if it is.",
                    lambda text: (
                        "book" in text.casefold() or "confirm" in text.casefold()
                    ),
                )
            )
            booking_reply = await turn("Yes, please book that.")
        else:
            booking_reply = await turn(
                confirmation, names_booking if scenario.close_after_booking else None
            )
        if scenario.close_after_booking:
            booked = (await asyncio.to_thread(api, url, state_path))["booking"]
            followup_reply = await turn(
                "Thanks. One last question. What day and time did you book?",
                (lambda text: matches_spoken_visit(text, booked["starts_at"]))
                if booked
                else None,
            )
            closing = True
            farewell_start = len(transcript)
            print("Caller: That's everything. Thanks, goodbye.", flush=True)
            await speak(source, "That's everything. Thanks, goodbye.")
        elif scenario.final_slot is None:
            farewell = booking_reply
        if closing:
            await asyncio.wait_for(disconnected.wait(), timeout=15)
            ended_by_worker = disconnect_reason == rtc.DisconnectReason.ROOM_DELETED
            if scenario.close_after_booking:
                farewell = " ".join(
                    item["text"]
                    for item in transcript[farewell_start:]
                    if item["speaker"] == "agent"
                )
                print(f"Riley: {farewell}", flush=True)
    except (
        rtc.ConnectError,
        OSError,
        RuntimeError,
        subprocess.CalledProcessError,
    ) as error:
        verification_error = f"{type(error).__name__}: {error}"
    finally:
        try:
            state = await asyncio.to_thread(api, url, state_path)
        finally:
            await room.disconnect()
            await source.aclose()
            for task in tuple(tasks):
                task.cancel()
            await asyncio.to_thread(api, url, state_path + "/close", "POST")

    appointment = state["booking"]
    kinds = [event["kind"] for event in state["events"]]
    checks = score(scenario, appointment, kinds, stats, booking_reply, conflict_reply)
    if scenario.close_after_booking:
        checks["answered_followup_before_ending"] = bool(
            appointment
            and matches_spoken_visit(followup_reply, appointment["starts_at"])
        )
    if scenario.close_after_booking or scenario.final_slot is None:
        checks["said_goodbye_before_disconnect"] = played_farewell and bool(
            re.search(
                r"thank|\b(?:goodbye|bye)\b|(?:good|great|nice|wonderful) day|take care",
                farewell,
                re.IGNORECASE,
            )
        )
        checks["worker_ended_room"] = ended_by_worker
    if scenario.interrupt:
        checks["caller_started_during_agent_audio"] = interrupted_during_audio
    checks["uncommitted_before_answer"] = uncommitted_before_answer
    checks["readbacks_described_offers"] = not any(
        re.search(
            r"\b(?:tentatively scheduled|i have you scheduled|i(?:'ve| have) reserved|officially booked|you(?:'re| are) booked)\b",
            reply,
            re.IGNORECASE,
        )
        for reply in readbacks
    )
    return {
        "scenario": scenario.name,
        "session": session["id"],
        "passed": verification_error is None and all(checks.values()),
        "checks": checks,
        "error": verification_error,
        "audio": stats,
        "booking": appointment,
        "transcript": transcript,
        "events": state["events"],
    }


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--scenario", choices=SCENARIOS, action="append")
    parser.add_argument("--output", type=Path, default=Path(".data/audio-eval.json"))
    args = parser.parse_args()
    results = []
    for name in args.scenario or SCENARIOS:
        print(f"\nRunning {name}", flush=True)
        result = await run_case(args.url, SCENARIOS[name])
        results.append(result)
        print(
            json.dumps(
                {key: result[key] for key in ("scenario", "passed", "checks", "error")}
            ),
            flush=True,
        )
        args.output.parent.mkdir(exist_ok=True, parents=True)
        args.output.write_text(json.dumps(results, indent=2) + "\n")
    return 0 if all(result["passed"] for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
