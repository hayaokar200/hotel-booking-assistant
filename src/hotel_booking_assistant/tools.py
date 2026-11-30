"""Tools the model can call, and the code that runs them.

The model can only search and prepare a booking. Booking itself is never a tool:
the person must confirm, and then the chat code (not the model) calls book_room.
"""
import json
from datetime import date

import httpx

from hotel_booking_assistant.b2b_client import (
    HOTEL_ID,
    HOTEL_NAME,
    get_room_details,
    build_paxes,
    search_rooms,
)

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "search_rooms",
            "description": f"Search available rooms at {HOTEL_NAME}. Returns options, cheapest first.",
            "parameters": {
                "type": "object",
                "properties": {
                    "check_in": {"type": "string", "description": "Check-in date, YYYY-MM-DD"},
                    "check_out": {"type": "string", "description": "Check-out date, YYYY-MM-DD"},
                    "rooms": {
                        "type": "array",
                        "description": "One item per room",
                        "items": {
                            "type": "object",
                            "properties": {
                                "adults": {"type": "integer", "minimum": 1},
                                "children_ages": {
                                    "type": "array",
                                    "items": {"type": "integer"},
                                    "description": "Age of each child in this room; empty if none",
                                },
                            },
                            "required": ["adults"],
                        },
                    },
                },
                "required": ["check_in", "check_out", "rooms"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "prepare_booking",
            "description": (
                "Get the final price and cancellation rules for one option and check the guest names. "
                "Does NOT book: the guest confirms in the app afterwards."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "room_id": {"type": "string", "description": "room_id of the chosen option from search_rooms"},
                    "guests": {
                        "type": "array",
                        "description": "Every guest, with the room number they stay in (1, 2, ...)",
                        "items": {
                            "type": "object",
                            "properties": {
                                "room_number": {"type": "integer"},
                                "first_name": {"type": "string"},
                                "last_name": {"type": "string"},
                                "is_adult": {"type": "boolean"},
                            },
                            "required": ["room_number", "first_name", "last_name", "is_adult"],
                        },
                    },
                    "remark": {"type": "string", "description": "Special request, if the guest gave one"},
                },
                "required": ["room_id", "guests"],
            },
        },
    },
]


def system_prompt() -> str:
    # The model doesn't know today's date, so "next Friday" would be a guess without this line
    return (
        f"You are a booking assistant for {HOTEL_NAME}. Today is {date.today().isoformat()}.\n"
        "Help the user find and book rooms using the tools.\n"
        "- Before searching, make sure you know: check-in, check-out, number of rooms, "
        "adults per room and the age of every child. Ask if anything is missing.\n"
        "- Only state prices, rooms and cancellation rules that come from tool results. Never invent them.\n"
        "- Before prepare_booking, ask for the first and last name of every guest.\n"
        "- You cannot make the booking yourself. After prepare_booking, the app asks the user to type CONFIRM; never say the room is booked.\n"
        "- If a tool returns an error, explain it simply and ask how to continue.\n"
        "- Reply in the user's language."
    )


# Set by prepare_booking; the chat code reads it to ask the person to confirm.
# A single global is fine in the terminal; the web version will need one per chat session.
pending_booking = None


def _search_rooms(check_in: str, check_out: str, rooms: list[dict]) -> dict:
    return {"options": search_rooms(HOTEL_ID, check_in, check_out, rooms)}


def _prepare_booking(room_id: str, guests: list[dict], remark: str = "") -> dict:
    global pending_booking
    details = get_room_details(room_id)

    guests_by_room = {}
    for g in guests:
        guests_by_room.setdefault(g["room_number"], []).append(g)
    build_paxes(details, guests_by_room)   # raises ValueError if names don't match the rooms

    pending_booking = {"details": details, "guests": guests_by_room, "remark": remark}
    summary = {k: v for k, v in details.items() if k != "room_id_db"}   # the model doesn't need internal IDs
    return {"summary": summary, "next_step": "Show this summary. The app then asks the user to type CONFIRM."}


HANDLERS = {"search_rooms": _search_rooms, "prepare_booking": _prepare_booking}


def handle_tool_call(name: str, arguments: str) -> str:
    """Run one tool call from the model and return the result as JSON text for the tool message.

    Errors become a result the model can explain, instead of crashing the chat.
    """
    try:
        result = HANDLERS[name](**json.loads(arguments))
    except KeyError as e:
        result = {"error": f"Unknown tool or missing field: {e}"}
    except (ValueError, TypeError) as e:          # bad dates, names that don't match the rooms, bad arguments
        result = {"error": str(e)}
    except httpx.HTTPError:                        # B2B system down, timeout, 4xx/5xx
        result = {"error": "The booking system is not responding. Please try again in a moment."}
    return json.dumps(result, ensure_ascii=False)


def handle_tool_calls(message) -> list[dict]:
    """Run every tool call in one model message (same idea as the course's handle_tool_calls).

    Returns one "tool" message per call, ready for messages.extend(...).
    """
    responses = []
    for tool_call in message.tool_calls:
        responses.append({
            "role": "tool",
            "tool_call_id": tool_call.id,
            "content": handle_tool_call(tool_call.function.name, tool_call.function.arguments),
        })
    return responses
