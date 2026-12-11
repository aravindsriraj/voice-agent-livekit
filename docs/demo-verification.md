# Interview demo verification

## Evidence to show

The local browser renders the LiveKit transcript, the booking tool trail, and the saved SQLite appointment. The deployed worker connects directly to Gemini 4 Live. The model interprets the conversation and decides when to propose an action. The booking service checks the current offer and turn order, applies the business rules, and issues the receipt after the write commits.

The test suite covers confirmation ordering, rejected credentials, unavailable slots, replay, two callers competing for one slot, and failed writes. The browser smoke test connected to the hosted agent, displayed its greeting, muted the microphone, and ended the call.

## Audio evaluations

The evaluation sends recorded synthetic caller turns through LiveKit and compares the spoken result with the database. The project uses fictional leads and seeded calendar slots. Full transcripts and event records are in the local evaluation report. The [README](../README.md#verification) has the rerun command.

| Scenario | Observed result |
| --- | --- |
| First choice | One booking for the morning slot. Riley spoke the saved day and time. |
| Changed choice | Only the afternoon slot was saved after the caller confirmed it. |
| Declined offer | The database had no booking and Riley acknowledged the decline. |
| Interrupted readback | The caller started over agent audio and only the corrected slot was saved. |
| Slot taken after offer | The first commit was refused. Riley offered the remaining times and booked the confirmed replacement. |

The eval archive contains passing runs across two worker revisions. The slot-conflict case was rerun on the deployed revision after the booking service began returning remaining availability in its conflict response. An earlier run waited after Riley reported the conflict because Riley had no alternative times to offer in that response.

A useful example for the interview is the interruption case. The test waits for agent audio, sends a correction during the readback, then confirms the replacement time. It checks that the caller began speaking while agent audio was active and that only the corrected visit was written.

## Automatic call ending

In the browser test, Riley played a farewell after a clear decline, disconnected the room, and left the transcript on screen. In the booking audio test, Riley answered a follow-up about the booked time, waited for the caller to say they were done, then played a farewell and disconnected. The appointment was still available in the local database.
