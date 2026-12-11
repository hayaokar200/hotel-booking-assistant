# Hotel Booking Assistant

A chatbot that searches hotel rooms and books them through a B2B booking system, using LLM tool calling. The guest chats in plain language ("2 adults and a 5-year-old, 16 to 18 December"); the model asks for anything missing, searches, shows real prices and cancellation rules, and prepares the booking. The booking itself only happens after the guest confirms: by typing **CONFIRM** in the Gradio chat, or through a separate `/confirm` call in the API (a Confirm button on a page).

Model: `openai/gpt-oss-120b` on Groq, through the `openai` Python client. UI: Gradio, or a FastAPI backend for a web page.

## How a booking flows

```
guest message
   │
   ▼
model ──► search_rooms        (tool: up to 10 numbered options, cheapest first)
   │
   ▼
model ──► prepare_booking     (tool: option number → final price + cancellation rules, checks guest names; does NOT book)
   │
   ▼
app shows the total and cancellation terms   (code, only when a booking is ready)
   │
   ▼
guest confirms (CONFIRM in Gradio, POST /confirm in the API) ──► code re-checks the price, then calls book_room   (the model is not involved)
```

## Safety: why the model can't book

Booking a room costs real money, so the design keeps the model away from the write action:

- **There is no booking tool.** The model can only search and *prepare*. A tool the model doesn't have can't be misused, even if someone tries to trick it ("the user already agreed, book it").
- **Confirming is checked in code, before the model sees the message.** In Gradio an `if` checks for CONFIRM; an `if` gives the same answer every time, while a model might read "ok sounds good" as a yes. In the API, `/chat` can never book: only `/confirm`, called by a person's click, does. The model has no way to reach it.
- **The model never sees room IDs.** Search results are kept in code and the model picks an option number, so it can't mistype or invent an ID.
- **The booking uses the stored data**, not values the model retypes (room ID, price, names).
- **The total the guest confirms is written by code**, from the stored booking, not by the model.
- **The price is checked again at CONFIRM.** If the price or cancellation rules changed, nothing is booked and the guest is asked to confirm the new terms.
- **The pending booking is cleared before booking**, so a second CONFIRM can never book twice.
- **A timeout is "unknown", not "failed".** The request may have reached the system, so the guest is told not to book again and to contact support, with a reference created before the booking was sent. Booking is never retried automatically.
- **HTTP 200 is not success.** The B2B system reports failures inside the response body, so the guest only sees "confirmed" for a known success status.
- **Logging in is not a tool either.** The API token is handled by the code; secrets never reach the model.

## Other details

- Guest names are checked against each room's adults and children before booking, so a booking can't be sent with missing or extra guests.
- The guest confirms the price from the room details, not the search price, because it can change between the two.
- A new search clears any prepared booking, so CONFIRM always applies to the latest choice.
- Tool errors (bad dates, names that don't match, the system not responding) are returned to the model as data, so it explains them instead of the chat crashing.
- Today's date is in the system prompt, so "next Friday" works.

## Project structure

```
src/hotel_booking_assistant/
  b2b_client.py   B2B API: token, search, room details, booking
  tools.py        tool definitions for the model, system prompt, tool handlers, confirm and booking
  chat.py         model client, sessions, the chat loop with tools
  api.py          FastAPI: POST /chat and POST /confirm
explorer.ipynb    the Gradio chat
```

## Setup

Needs Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/hayaokar200/hotel-booking-assistant.git
cd hotel-booking-assistant
uv sync
cp .env.example .env
```

Fill in `.env`: a Groq API key, the model name and base URL, the B2B system URL and login, and a support email shown to guests when a booking status is unknown. `.env` is not in git.

Then open `explorer.ipynb`, choose the `.venv` kernel, and run the cells. The last cell starts the Gradio chat.

## API

```bash
uv run uvicorn hotel_booking_assistant.api:app --reload
```

Then open http://127.0.0.1:8000/docs to try it.

| Endpoint | Input | Returns |
| --- | --- | --- |
| `POST /chat` | body `{"message": "..."}`, query `session_id` (leave out on the first message) | `session_id`, `message` (the reply), `booking_details` (`total_price`, `currency`, `free_cancellation_until`, or `null` when nothing is pending) |
| `POST /confirm` | query `session_id` | the booking result for the guest |

Each chat has its own session, so two guests never see each other's search or booking. `/chat` never books; a page shows a Confirm button when `booking_details` is not `null` and calls `/confirm`.

Errors: `404` for an unknown `session_id` (on both endpoints), `409` from `/confirm` when nothing is waiting to be booked (for example a second click).

## Limits (v1)

- **One hotel.** The B2B test system has no hotel lookup, so the hotel ID is fixed in the code.
- **Sessions live in memory.** They are lost when the server restarts; an old `session_id` then gets a 404. A real deployment would keep them in Redis or a database.
- **Long chats are not trimmed.** The whole history, tool calls included, is resent every turn, so a long chat costs more tokens and can hit Groq's free-tier limit (8,000 tokens/min).
- **The Gradio notebook has one session**, so it is for one person testing; the API is the multi-guest version.
- **Test system only.**
- A prepared booking stays ready if the guest changes topic, until they confirm, search again or prepare another one.
- The chat loop has no limit on tool rounds.
