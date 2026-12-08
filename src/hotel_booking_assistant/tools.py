"""Tools the model can call, and the code that runs them.

The model can only search and prepare a booking. Booking itself is never a tool:
the person must confirm, and then the chat code (not the model) calls confirm_booking.
"""
import json
import os
from datetime import date, datetime

import httpx

from hotel_booking_assistant.b2b_client import (
    HOTEL_ID,
    HOTEL_NAME,
    book_room,
    build_paxes,
    get_room_details,
    new_client_reference,
    search_rooms,
)

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "search_rooms",
            "description": f"Search available rooms at {HOTEL_NAME}. Returns numbered options, cheapest first.",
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
                "Get the final price and cancellation rules for one option from the latest search "
                "and check the guest names. Does NOT book: the guest confirms in the app afterwards."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "option": {"type": "integer", "description": "Option number from the latest search_rooms result"},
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
                "required": ["option", "guests"],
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
        "- When you list search results, show each option's number so the user can choose by number.\n"
        "- Only state prices, rooms and cancellation rules that come from tool results. Never invent them.\n"
        "- Before prepare_booking, ask for the first and last name of every guest.\n"
        "- You cannot make the booking yourself. After prepare_booking, the app shows the total and asks "
        "the user to type CONFIRM; never say the room is booked.\n"
        "- If a tool returns an error, explain it simply and ask how to continue.\n"
        "- Reply in the user's language."
    )


# State kept in code, not in the chat: the model never sees or retypes room IDs.
# A single global is fine for one user; the web version will need one per chat session.
last_search = None       # set by search_rooms: dates and the options, in the order the model saw them
pending_booking = None   # set by prepare_booking; the chat code reads it to ask the person to confirm


def _search_rooms(check_in: str, check_out: str, rooms: list[dict]) -> dict:
    global last_search, pending_booking
    options = search_rooms(HOTEL_ID, check_in, check_out, rooms)
    last_search = {"check_in": check_in, "check_out": check_out, "options": options}
    pending_booking = None   # a new search means the guest is choosing again
    numbered = [
        {"option": number, **{k: v for k, v in o.items() if k != "room_id"}}
        for number, o in enumerate(options, start=1)
    ]
    return {"options": numbered}


def _prepare_booking(option: int, guests: list[dict], remark: str = "") -> dict:
    global pending_booking
    if last_search is None or not last_search["options"]:
        raise ValueError("There are no search results yet. Search for rooms first.")
    options = last_search["options"]
    option = int(option)
    if not 1 <= option <= len(options):
        raise ValueError(f"Option must be a number from 1 to {len(options)}.")
    chosen = options[option - 1]

    guests_by_room = {}
    for g in guests:
        if "room_number" not in g:
            raise ValueError("Every guest needs a room_number.")
        guests_by_room.setdefault(int(g["room_number"]), []).append(g)

    details = get_room_details(chosen["room_id"])
    build_paxes(details, guests_by_room)   # raises ValueError if names don't match the rooms

    pending_booking = {
        "room_id": chosen["room_id"],
        "check_in": last_search["check_in"],
        "check_out": last_search["check_out"],
        "details": details,
        "guests": guests_by_room,
        "remark": remark,
    }
    summary = {k: v for k, v in details.items() if k != "room_id_db"}   # the model doesn't need internal IDs
    return {"summary": summary, "next_step": "Show this summary. The app then shows the total and asks the user to type CONFIRM."}


HANDLERS = {"search_rooms": _search_rooms, "prepare_booking": _prepare_booking}


def handle_tool_call(name: str, arguments: str) -> str:
    """Run one tool call from the model and return the result as JSON text for the tool message.

    Errors become a result the model can explain, instead of crashing the chat.
    """
    handler = HANDLERS.get(name)
    if handler is None:
        return json.dumps({"error": f"Unknown tool: {name}"})
    try:
        result = handler(**json.loads(arguments))
    except (ValueError, TypeError) as e:          # bad dates, names that don't match the rooms, bad arguments
        result = {"error": str(e)}
    except httpx.HTTPError:                        # B2B system down, timeout, 4xx/5xx, broken answer
        result = {"error": "The booking system is not responding. Please try again in a moment."}
    except KeyError:                               # a field missing from the B2B system's answer
        result = {"error": "The booking system sent an unexpected answer. Please try again in a moment."}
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


# ---------- Confirming: code only, the model is not involved ----------

def _format_time(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%d %b %Y, %H:%M UTC")


def confirmation_prompt() -> str:
    """The total and cancellation terms, written by code from the stored booking, not by the model."""
    b = pending_booking
    d = b["details"]
    if d["free_cancellation_until"]:
        cancellation = f"Free cancellation until {_format_time(d['free_cancellation_until'])}."
    else:
        cancellation = "This booking is NOT free to cancel: a cancellation fee applies from now."
    return (
        f"**{d['hotel']}**, {b['check_in']} to {b['check_out']}\n"
        f"Total to pay: **{d['total_price']} {d['currency']}**\n"
        f"{cancellation}\n\n"
        "Type CONFIRM to book."
    )


def _price_terms(details: dict) -> tuple:
    """What the guest agreed to: if any of this changes, they must confirm again."""
    return (details["total_price"], details["currency"], details["free_cancellation_until"], details["rooms"])


def _unknown_reply(reference: str) -> str:
    return (
        "Sorry, we are not sure whether your booking went through. "
        f"Please don't book again; contact our support team at {os.getenv('SUPPORT_MAIL')} "
        f"and give them this reference: {reference}."
    )


def confirm_booking() -> str:
    """Run when the guest types CONFIRM and a booking is pending. Returns the message for the guest."""
    global pending_booking
    booking = pending_booking
    pending_booking = None   # cleared first, so a second CONFIRM can never book twice

    # The price can change between prepare and confirm, so check it again before booking
    try:
        fresh = get_room_details(booking["room_id"])
    except (httpx.HTTPError, KeyError, ValueError):
        return "Sorry, I couldn't check this room again, so nothing was booked. Would you like me to search again?"

    if _price_terms(fresh) != _price_terms(booking["details"]):
        pending_booking = {**booking, "details": fresh}
        return "The price or cancellation rules have changed. Nothing was booked yet.\n\n" + confirmation_prompt()

    reference = new_client_reference()   # created before booking, so the guest has it even after a timeout
    try:
        result = book_room(fresh, booking["guests"], booking["remark"], reference)
    except ValueError as e:              # names no longer match the rooms; raised before anything is sent
        return f"Sorry, nothing was booked: {e}"
    except httpx.HTTPError:              # the request may have reached the system: never say failed
        return _unknown_reply(reference)

    if result["outcome"] == "confirmed":
        return f"Your booking is confirmed. Your confirmation number is {result['confirmation']}."
    if result["outcome"] == "failed":
        return f"Sorry, the booking failed: {result['message']}\n\nYou can pick another option."
    return _unknown_reply(reference)
