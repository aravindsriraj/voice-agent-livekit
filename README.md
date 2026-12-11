# Voice Agent LiveKit Demo

A browser voice agent for a fictional roofing company. Riley follows up on a sample homeowner inquiry, checks a shared calendar, and books an estimate after the caller confirms. The browser displays the live transcript, booking trace, and saved appointment.

## Architecture

```mermaid
flowchart LR
    Browser["React browser app"] -->|"Start call and read booking state"| API["Local FastAPI server"]
    API -->|"Mint room token and dispatch worker"| Cloud["LiveKit Cloud"]
    Browser <-->|"Microphone and agent audio"| Cloud
    Cloud <-->|"Room media and data"| Agent["Python LiveKit agent"]
    Agent <-->|"Realtime audio and tool responses"| Gemini["Gemini 4 Live"]
    Cloud <-->|"Booking RPC via a data participant"| API
    API -->|"Calendar and atomic booking writes"| DB[("Local SQLite")]
```

1. The local server uses the signed-in LiveKit CLI to mint short-lived room tokens and dispatch the named cloud worker. The browser joins the room and publishes microphone audio.
2. The worker streams audio directly to Gemini 4 Live through LiveKit's Google plugin. Gemini interprets what the caller says and requests booking actions.
3. The worker calls the local server through room RPC. The server verifies a per-session capability, checks the current offer, and writes the booking in a SQLite transaction. If callers compete for the same slot, the first successful commit gets it.
4. Riley speaks from the tool result. The browser reads the saved booking and trace from the local server. A clear goodbye triggers a spoken farewell and disconnects the room.

## Setup

You need [uv](https://docs.astral.sh/uv/), Node.js 22.12 or newer, the [LiveKit CLI](https://docs.livekit.io/reference/developer-tools/livekit-cli/), a LiveKit Cloud project, and a [Gemini API key](https://aistudio.google.com/apikey). Run these commands from the repository root.

### 1. Sign in to LiveKit

```sh
git clone https://github.com/aravindsriraj/voice-agent-livekit-demo.git
cd voice-agent-livekit-demo
lk cloud auth
lk project list
cp .env.example .env
```

Set `LIVEKIT_PROJECT` in `.env` to the alias shown by `lk project list`.

### 2. Deploy the worker

Create an ignored file named `.env.agent` with this line, using your own key.

```dotenv
GEMINI_API_KEY=your-gemini-api-key
```

Deploy to the same project alias you put in `.env`. The CLI prompts for a deployment region and writes the local `livekit.toml` configuration.

```sh
lk agent create --project your-project-alias --secrets-file .env.agent
lk agent status --project your-project-alias
```

LiveKit Cloud injects the Gemini key into the worker. Gemini usage goes through your Google account. For later code changes, run `lk agent deploy --project your-project-alias` from the same checkout. [LiveKit deployment guide](https://docs.livekit.io/deploy/agents/quickstart/) · [Secret management](https://docs.livekit.io/deploy/agents/secrets/)

### 3. Start the browser app and booking server

```sh
uv sync --python 3.12 --locked
npm --prefix frontend ci
npm --prefix frontend run build
uv run --python 3.12 uvicorn roofing_demo.server:app --host 127.0.0.1 --port 8765
```

Open [localhost:8765](http://127.0.0.1:8765), choose **Start demo call**, and allow microphone access. Keep this process running while you use the demo.

## Try a call

1. Tell Riley you need a roof replacement at 14 Oak Lane, Austin, ZIP code 78704.
2. Ask for an available time. Pick one, then change your mind before confirming.
3. Confirm the updated time. Check **Booking outcome** and **Booking trace** for the saved appointment.
4. Say “That’s everything. Thanks, goodbye.” The transcript and booking stay visible after the call.
5. Start another call and ask for the same time. It should be unavailable on the shared calendar.

Use fictional homeowner information. Bookings persist locally in `.data/bookings.sqlite3`. Automated voice evaluations use isolated calendars so they can run repeatedly.

## Tests and evaluations

```sh
uv run --python 3.12 pytest -q
uv run --python 3.12 ruff check roofing_demo tests scripts
```

For a live voice evaluation, keep the browser backend running. This optional check uses macOS `say` and FFmpeg to speak a scripted caller turn through a real LiveKit room.

```sh
uv run --python 3.12 python scripts/evaluate_audio.py --scenario hangs_up_after_goodbye
```

Run the script without `--scenario` to run the suite sequentially. It compares the spoken outcome with database state and writes a local report to `.data/audio-eval.json`. [Verification notes](docs/demo-verification.md)

## Repository layout

| Path | Role |
| --- | --- |
| `roofing_demo/agent.py` | Gemini Live session, conversation instructions, and agent tools |
| `roofing_demo/server.py` | Local HTTP API, room dispatch, and booking RPC |
| `roofing_demo/booking.py` | Shared calendar, offer validation, and transactional booking |
| `frontend/` | React call controls, transcript, and booking trace |
| `tests/` and `scripts/` | Automated tests and live audio evaluations |

## License

[MIT](LICENSE)
