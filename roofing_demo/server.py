"""Loopback demo app and the room participant that owns the booking tools."""

import asyncio
import hmac
import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from secrets import token_urlsafe
from typing import Annotated, Literal

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException
from fastapi.staticfiles import StaticFiles
from livekit import rtc
from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from roofing_demo import AGENT_NAME, BOOKING_METHOD, BOOKING_PARTICIPANT
from roofing_demo.booking import LEAD, BookingStore

load_dotenv()
ROOT = Path(__file__).resolve().parents[1]
PROJECT = os.environ.get("LIVEKIT_PROJECT")
ROOM_LIFETIME_SECONDS = 12 * 60
logger = logging.getLogger(__name__)


class Availability(BaseModel):
    action: Literal["availability"]


class Offer(BaseModel):
    action: Literal["offer"]
    slot_id: str
    address: str
    zip_code: str
    project: str
    turn: int = Field(ge=0)


class Book(BaseModel):
    action: Literal["book"]
    offer_id: str
    turn: int = Field(ge=0)


Request = TypeAdapter(
    Annotated[Availability | Offer | Book, Field(discriminator="action")]
)


def perform_booking_request(
    store: BookingStore, session_id: str, token: str, raw: str
) -> dict:
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            return {"status": "invalid_request"}
        secret = payload.pop("token", None)
        if not isinstance(secret, str) or not hmac.compare_digest(secret, token):
            return {"status": "unauthorized"}
        request = Request.validate_python(payload)
    except (ValueError, ValidationError, TypeError):
        return {"status": "invalid_request"}

    if isinstance(request, Availability):
        return store.availability(session_id)
    if isinstance(request, Offer):
        return store.offer(
            session_id,
            request.slot_id,
            request.address,
            request.project,
            request.turn,
            zip_code=request.zip_code,
        )
    return store.book(session_id, request.offer_id, request.turn)


async def livekit_cli(*arguments: str) -> str:
    if not PROJECT:
        raise RuntimeError("Set LIVEKIT_PROJECT to your LiveKit CLI project alias.")
    process = await asyncio.create_subprocess_exec(
        "lk",
        *arguments,
        "--project",
        PROJECT,
        "--quiet",
        "--yes",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=25)
    except TimeoutError:
        process.kill()
        await process.communicate()
        raise
    if process.returncode:
        logger.warning(
            "LiveKit CLI command failed: %s (%s)",
            " ".join(arguments[:2]),
            stderr.decode().strip()[:250],
        )
        raise RuntimeError(f"LiveKit {arguments[0]} command failed")
    return stdout.decode().strip()


class DemoRooms:
    def __init__(self):
        self.rooms: dict[str, tuple[rtc.Room, asyncio.TimerHandle]] = {}

    async def close(self, session_id: str) -> None:
        entry = self.rooms.pop(session_id, None)
        if entry:
            room, expiry = entry
            expiry.cancel()
            await room.disconnect()
            try:
                await livekit_cli("room", "delete", f"summit-{session_id}")
            except (RuntimeError, OSError, TimeoutError):
                logger.info(
                    "Room cleanup could not be confirmed for demo %s", session_id
                )

    async def open(
        self, store: BookingStore, session_id: str, *, block_slot: str | None = None
    ) -> dict:
        project_url = os.environ.get("LIVEKIT_URL")
        if not project_url:
            projects = json.loads(await livekit_cli("project", "list", "--json"))
            project_url = next(
                project["url"]
                for project in projects
                if project.get("alias") == PROJECT
            )
        room_name = f"summit-{session_id}"
        caller = f"homeowner-{session_id}"
        worker_token = token_urlsafe(32)
        room = rtc.Room()
        fixture_id = store.snapshot(session_id)["fixture_id"]

        @room.on("participant_disconnected")
        def close_when_caller_leaves(participant: rtc.RemoteParticipant) -> None:
            if participant.identity == caller:
                asyncio.create_task(self.close(session_id))

        contested_offer = None

        async def booking_handler(invocation: rtc.RpcInvocationData) -> str:
            nonlocal contested_offer
            if contested_offer and matches_booking(
                invocation.payload, worker_token, contested_offer
            ):
                await asyncio.to_thread(
                    reserve_for_other_caller, store, fixture_id, block_slot
                )
                contested_offer = None
            result = await asyncio.to_thread(
                perform_booking_request,
                store,
                session_id,
                worker_token,
                invocation.payload,
            )
            if (
                block_slot
                and result.get("slot_id") == block_slot
                and result["status"] == "offer_ready"
            ):
                contested_offer = result["offer_id"]
            return json.dumps(result)

        try:
            broker_token, caller_token = await asyncio.gather(
                livekit_cli(
                    "token",
                    "create",
                    "--join",
                    "--room",
                    room_name,
                    "--identity",
                    BOOKING_PARTICIPANT,
                    "--valid-for",
                    "15m",
                    "--token-only",
                    "--grant",
                    '{"canPublish":false,"canSubscribe":false,"canPublishData":true}',
                ),
                livekit_cli(
                    "token",
                    "create",
                    "--join",
                    "--room",
                    room_name,
                    "--identity",
                    caller,
                    "--valid-for",
                    "5m",
                    "--allow-source",
                    "microphone",
                    "--token-only",
                    "--name",
                    LEAD["name"],
                ),
            )
            await asyncio.wait_for(room.connect(project_url, broker_token), timeout=20)
            room.local_participant.register_rpc_method(BOOKING_METHOD, booking_handler)
            await livekit_cli(
                "dispatch",
                "create",
                "--room",
                room_name,
                "--agent-name",
                AGENT_NAME,
                "--metadata",
                json.dumps(
                    {
                        "session_id": session_id,
                        "caller": caller,
                        "worker_token": worker_token,
                    }
                ),
            )
        except BaseException:
            await room.disconnect()
            raise
        deadline = asyncio.get_running_loop().call_later(
            ROOM_LIFETIME_SECONDS, lambda: asyncio.create_task(self.close(session_id))
        )
        self.rooms[session_id] = (room, deadline)
        return {"server_url": project_url, "access_token": caller_token}


def matches_booking(raw: str, token: str, offer_id: str) -> bool:
    try:
        payload = json.loads(raw)
        return (
            isinstance(payload, dict)
            and payload.get("token") == token
            and (
                payload.get("action") == "book" and payload.get("offer_id") == offer_id
            )
        )
    except ValueError:
        return False


def reserve_for_other_caller(
    store: BookingStore, fixture_id: str, slot_id: str
) -> None:
    """Reserve a slot only for the opt-in evaluation fixture."""
    competitor = store.create_session(fixture_id=fixture_id)["id"]
    offer = store.offer(competitor, slot_id, "22 Test Lane", "inspection", 0)
    if offer["status"] == "offer_ready":
        store.book(competitor, offer["offer_id"], 1)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.store = BookingStore(
        Path(os.environ.get("DEMO_DB", ROOT / ".data" / "bookings.sqlite3"))
    )
    app.state.rooms = DemoRooms()
    yield
    await asyncio.gather(
        *(app.state.rooms.close(key) for key in list(app.state.rooms.rooms))
    )


app = FastAPI(lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


@app.get("/api/lead")
def lead():
    return LEAD


def require_demo_action(value: str | None):
    if value != "roofing-demo":
        raise HTTPException(status_code=403, detail="Demo header required")


@app.post("/api/sessions")
async def start_session(
    x_demo_action: Annotated[str | None, Header()] = None,
    eval_stale_slot: bool = False,
    eval_mode: bool = False,
):
    require_demo_action(x_demo_action)
    store = app.state.store
    state = await asyncio.to_thread(
        store.create_session, shared_calendar=not (eval_mode or eval_stale_slot)
    )
    try:
        connection = await app.state.rooms.open(
            store, state["id"], block_slot="slot-1" if eval_stale_slot else None
        )
    except (
        RuntimeError,
        TimeoutError,
        StopIteration,
        OSError,
        ValueError,
        rtc.ConnectError,
    ) as error:
        logger.warning("Demo session could not start: %s", type(error).__name__)
        raise HTTPException(
            status_code=503,
            detail="Couldn't start the call. Check the LiveKit project and try again.",
        ) from error
    return {**state, **connection}


@app.get("/api/sessions/{session_id}")
async def read_session(session_id: str):
    state = await asyncio.to_thread(app.state.store.snapshot, session_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Demo session not found")
    return state


@app.post("/api/sessions/{session_id}/close", status_code=204)
async def close_session(
    session_id: str, x_demo_action: Annotated[str | None, Header()] = None
):
    require_demo_action(x_demo_action)
    await app.state.rooms.close(session_id)


if (ROOT / "frontend" / "dist").is_dir():
    app.mount(
        "/",
        StaticFiles(directory=ROOT / "frontend" / "dist", html=True),
        name="frontend",
    )
