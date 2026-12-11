"""LiveKit worker using Gemini for audio and the booking API for effects."""

import asyncio
import json
import logging
import os
from dataclasses import dataclass

from dotenv import load_dotenv
from google.genai import types
from livekit import rtc
from livekit.agents import (
    Agent,
    AgentServer,
    AgentSession,
    JobContext,
    RunContext,
    cli,
    function_tool,
    llm,
    room_io,
)
from livekit.agents.beta.tools import EndCallTool
from livekit.plugins.google import realtime
from pydantic import BaseModel, ConfigDict

from roofing_demo import AGENT_NAME, BOOKING_METHOD, BOOKING_PARTICIPANT

load_dotenv()
logger = logging.getLogger(__name__)

INSTRUCTIONS = """
You are Riley, the AI appointment assistant at Summit Roofing, a fictional Austin roofing company.
You are following up on Alex Morgan's web inquiry for a roofing estimate. Introduce yourself as an
AI assistant and mention the inquiry. Use short, natural sentences and ask one question at a time.
The lead's ZIP is 78704. Verify it if the caller gives a different address or expresses uncertainty.
Learn whether the caller needs a repair, replacement, or inspection and get their street address.
Use check_availability before offering times. Describe only returned slots, in Central time.
When they pick a slot, use prepare_estimate with the current details. Read back the offered address
and time as an offer, such as “I can offer Monday at two for the estimate at 14 Oak Lane. Would
you like me to book it?” Finish by asking whether to book, even if the caller already picked a time.
Before a successful booking, avoid saying scheduled, reserved, confirmed, or tentatively booked.
If the caller corrects the address or chooses a different slot, prepare a new offer and read it back.
Treat uncertainty and questions as requests to clarify.
Call book_estimate only after the caller clearly agrees to the last readback on a later turn.
Say the visit is booked only when that tool returns booked. If the slot is gone, check availability
immediately and offer alternatives in that reply. If the backend fails, say you couldn't verify a
booking and offer to try again.
Never give roof repair instructions or quote prices. When interrupted, address the interruption and
carry on from the caller's latest request. After booking, state the date and time and give the
confirmation code if asked. Then ask once if there is anything else they need. Keep listening if
the caller asks a follow-up, is considering an offer, or asks you to wait.
When the caller clearly says they're finished, says goodbye, or declines further help without a
pending question, your next action must be the end_call function call. Issue the tool call before
speaking a farewell. The tool will prompt the farewell and close the room. Spoken words alone leave
the room open. Agreement to book is a request to complete the booking. Speak the booking result
before moving to the close.
"""


class Dispatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str
    caller: str
    worker_token: str


@dataclass
class Conversation:
    turn: int = 0
    offer_id: str | None = None
    review_turn: int | None = None

    def observe(self, role: str, interrupted: bool, has_text: bool) -> None:
        if role == "user" and has_text:
            self.turn += 1
        elif (
            role == "assistant"
            and self.offer_id
            and self.review_turn is None
            and not interrupted
            and has_text
        ):
            self.review_turn = self.turn

    def set_offer(self, offer_id: str | None) -> None:
        if offer_id != self.offer_id:
            self.offer_id = offer_id
            self.review_turn = None

    def can_book(self, offer_id: str) -> bool:
        return (
            offer_id == self.offer_id
            and self.review_turn is not None
            and self.turn > self.review_turn
        )


class EstimateAgent(Agent):
    def __init__(self, dispatch: Dispatch, participant: rtc.LocalParticipant):
        super().__init__(
            instructions=INSTRUCTIONS,
            tools=[
                EndCallTool(
                    extra_description=(
                        "Required on a clear goodbye, a clear decline of the estimate with no "
                        "further request, or confirmation that the caller needs nothing else. "
                        "Call it before speaking a farewell. Keep the call open while a booking "
                        "result or answer is still owed."
                    ),
                    end_instructions=(
                        "Say one short, natural goodbye and thank the caller for their time. "
                        "Ask no questions and keep the goodbye appropriate to the outcome."
                    ),
                )
            ],
        )
        self.dispatch = dispatch
        self.participant = participant

    async def request(self, action: str, **values) -> dict:
        try:
            response = await self.participant.perform_rpc(
                destination_identity=BOOKING_PARTICIPANT,
                method=BOOKING_METHOD,
                payload=json.dumps(
                    {"token": self.dispatch.worker_token, "action": action, **values}
                ),
                response_timeout=5.0,
            )
            return json.loads(response)
        except (rtc.RpcError, ValueError) as error:
            logger.warning(
                "Booking API failed for %s (%s)", action, type(error).__name__
            )
            return {"status": "backend_unavailable"}

    @function_tool
    async def check_availability(self) -> dict:
        """Read current estimate slots. Use only the returned slot IDs when preparing an offer."""
        return await self.request("availability")

    @function_tool
    async def prepare_estimate(
        self,
        context: RunContext[Conversation],
        slot_id: str,
        address: str,
        zip_code: str,
        project: str,
    ) -> dict:
        """Prepare a new offer when the caller picks a slot or corrects details. Project must be repair, replacement, or inspection. Read back a successful offer and ask the caller to confirm."""
        result = await self.request(
            "offer",
            slot_id=slot_id,
            address=address,
            zip_code=zip_code,
            project=project,
            turn=context.userdata.turn,
        )
        if result["status"] == "offer_ready":
            context.userdata.set_offer(result["offer_id"])
            result["calendar_status"] = (
                "Available to offer. The slot has not been held or booked."
            )
        elif result["status"] != "already_booked":
            context.userdata.set_offer(None)
        return result

    @function_tool
    async def book_estimate(
        self, context: RunContext[Conversation], offer_id: str
    ) -> dict:
        """Book the latest offered visit only after the caller agrees to its address and time after hearing the readback. An offer alone is not a booking."""
        if not context.userdata.can_book(offer_id):
            return {"status": "needs_confirmation"}
        return await self.request("book", offer_id=offer_id, turn=context.userdata.turn)


server = AgentServer()


@server.rtc_session(agent_name=AGENT_NAME)
async def roofing_call(ctx: JobContext) -> None:
    try:
        dispatch = Dispatch.model_validate_json(ctx.job.metadata)
    except ValueError:
        logger.warning("Room dispatch did not include a demo session")
        ctx.shutdown()
        return

    try:
        await asyncio.wait_for(
            ctx.wait_for_participant(identity=dispatch.caller), timeout=35
        )
    except TimeoutError:
        logger.info("Caller did not join before the demo timed out")
        ctx.shutdown()
        return

    conversation = Conversation()
    session = AgentSession(
        llm=realtime.RealtimeModel(
            api_key=os.environ["GEMINI_API_KEY"],
            api_version="v1beta",
            model="gemini-4-live",
            voice="Kore",
            thinking_config=types.ThinkingConfig(
                thinking_level=types.ThinkingLevel.MINIMAL
            ),
            tool_behavior=types.Behavior.BLOCKING,
        ),
        userdata=conversation,
    )

    @session.on("conversation_item_added")
    def track_conversation(event):
        item = event.item
        if isinstance(item, llm.ChatMessage):
            conversation.observe(item.role, item.interrupted, bool(item.text_content))

    await session.start(
        agent=EstimateAgent(dispatch, ctx.room.local_participant),
        room=ctx.room,
        room_options=room_io.RoomOptions(participant_identity=dispatch.caller),
        record={"audio": False},
    )
    session.generate_reply(
        instructions="Introduce yourself as Summit Roofing's AI appointment assistant and ask if Alex has a moment to talk about the roof estimate.",
    )


if __name__ == "__main__":
    cli.run_app(server)
