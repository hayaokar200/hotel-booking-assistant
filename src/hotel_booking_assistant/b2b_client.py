import os
import re
import time
import uuid
from datetime import date, datetime, timezone

import httpx
from dotenv import load_dotenv

load_dotenv(override=True)

BASE_URL = os.getenv("BOOKING_SYSTEM_URL")
CODE = os.getenv("B2B_CODE")
EMAIL = os.getenv("B2B_EMAIL")
PASSWORD = os.getenv("B2B_PASSWORD")

TOKEN_PATH = "api/v1/auth"        
DEFAULT_TOKEN_SECONDS = 30 * 60   
REFRESH_MARGIN_SECONDS = 60       

_token = None
_token_expires_at = 0.0


def get_token(force_refresh: bool = False) -> str:
    """Return a valid B2B token. Logs in only when there is no token or it is about to expire."""
    global _token, _token_expires_at

    still_valid = _token and time.time() < _token_expires_at - REFRESH_MARGIN_SECONDS
    if still_valid and not force_refresh:
        return _token

    if not (BASE_URL and EMAIL and PASSWORD and CODE):
        raise ValueError("BOOKING_SYSTEM_URL, B2B_EMAIL or B2B_PASSWORD or B2B_CODE is missing in .env")

    response = httpx.post(
        f"{BASE_URL}{TOKEN_PATH}",
        json={"code":CODE,"email": EMAIL, "password": PASSWORD},  
        timeout=15,
    )
    response.raise_for_status()
    data = response.json()

    _token = data["accessToken"]  
    _token_expires_at = time.time() + data.get("expires_in", DEFAULT_TOKEN_SECONDS)
    return _token


SEARCH_PATH = "api/v1/search"
SUPPLIER_TIMEOUT_MS = 20_000   
HTTP_TIMEOUT_SECONDS = 30     
MAX_OPTIONS = 10               


def _post(path: str, body: dict) -> dict:
    """POST to the B2B API with the token. If the token is rejected (401), get a new one and retry once."""
    for attempt in range(2):
        token = get_token(force_refresh=(attempt == 1))
        response = httpx.post(
            f"{BASE_URL}{path}",
            json=body,
            headers={"Authorization": f"Bearer {token}"},
            timeout=HTTP_TIMEOUT_SECONDS,
        )
        if response.status_code == 401 and attempt == 0:
            continue
        response.raise_for_status()
        try:
            return response.json()
        except ValueError as e:
            # Treat a broken answer like a network problem: for a booking, we don't know what happened
            raise httpx.DecodingError(
                "The booking system sent an answer that isn't JSON.", request=response.request
            ) from e


def build_passengers(rooms: list[dict]) -> list[dict]:
    """Turn [{"adults": 2, "children_ages": [5, 9]}, {"adults": 1}] into the API's passengers list.

    One entry per room. The number of children comes from the ages, so they can't disagree.
    """
    if not rooms:
        raise ValueError("At least one room is needed.")

    passengers = []
    for number, room in enumerate(rooms, start=1):
        adults = room.get("adults", 0)
        ages = room.get("children_ages", [])
        if adults < 1:
            raise ValueError(f"Room {number} needs at least 1 adult.")
        if any(not 0 <= age <= 17 for age in ages):
            raise ValueError(f"Room {number}: child ages must be between 0 and 17.")
        passengers.append({"adults": adults, "children": len(ages), "age": list(ages)})
    return passengers


def _free_cancellation_until(policies: list[dict]) -> str | None:
    """The moment the first cancellation fee starts, or None if a fee already applies.

    No policies at all also returns None: when unsure, never tell a guest it's free.
    """
    if not policies:
        return None
    first_fee = min(datetime.fromisoformat(p["from"].replace("Z", "+00:00")) for p in policies)
    if first_fee <= datetime.now(timezone.utc):
        return None
    return first_fee.isoformat()


def search_rooms(
    hotel_id: str,
    check_in: str,
    check_out: str,
    rooms: list[dict],
    nationality: str = "AE",
    currency: str = "USD",
) -> list[dict]:
    """Search one hotel and return a short list of options, cheapest first."""
    check_in_date = date.fromisoformat(check_in)    
    check_out_date = date.fromisoformat(check_out)
    if check_in_date < date.today():
        raise ValueError("Check-in can't be in the past.")
    if check_out_date <= check_in_date:
        raise ValueError("Check-out must be after check-in.")

    data = _post(SEARCH_PATH, {
        "checkIn": check_in,
        "checkOut": check_out,
        "hotels": [hotel_id],
        "currency_selected": currency,
        "nationality": nationality,
        "passengers": build_passengers(rooms),
        "timeout": SUPPLIER_TIMEOUT_MS,
        "showRooms": True,
    })

    options = []
    for hotel in data.get("hotels", []):
        for option in hotel.get("rooms", []):
            options.append({
                "room_id": option["roomId"],
                "hotel": hotel["hotel"],
                "rooms": [f'{r["name"].strip()} ({r["mealplan"]})' for r in option.get("room", [])],
                "total_price": option["net_total_selected"],
                "currency": option["currency_selected"],
                "free_cancellation_until": _free_cancellation_until(option.get("cancelationPolicies", [])),
            })

    options.sort(key=lambda o: o["total_price"])
    return options[:MAX_OPTIONS]


DETAILS_PATH = "api/v1/details"
BOOKING_PATH = "api/v1/makeBooking"
SUCCESS_STATUSES = {"CONFIRMED"}

# The test system has no hotel lookup, so the assistant works with one hotel for now
HOTEL_ID = "68749"
HOTEL_NAME = "Royal Falcon Hotel"


def _clean_text(text: str | None) -> str:
    """Remove HTML tags like <br> and <b> and extra spaces from text the API returns."""
    return " ".join(re.sub(r"<[^>]+>", " ", text or "").split())


def get_room_details(room_id: str) -> dict:
    """Get the final price, rooms and cancellation rules for one search option.

    Show this to the guest before booking: the price can differ from the search price.
    """
    detail = _post(DETAILS_PATH, {"roomId": room_id})["detail"]
    return {
        "room_id_db": detail["roomId"],   # what makeBooking needs
        "hotel": detail["hotelDetails"]["name"],
        "address": detail["hotelDetails"].get("address", ""),
        "rooms": [
            {
                "room_number": r["roomNumber"],
                "name": r["name"].strip(),
                "meal_plan": r["mealplan"],
                "adults": r["adults"],
                "children": r["children"],
                "price": r["net_total_selected"],
            }
            for r in detail["room"]
        ],
        "total_price": detail["net_total_selected"],
        "currency": detail["currency_selected"],
        "free_cancellation_until": _free_cancellation_until(detail.get("cancelationPolicies", [])),
        "cancellation_text": _clean_text(detail.get("cancelationPoliciesText")),
        "hotel_remarks": _clean_text(detail.get("Remark")),
        "price_changed": detail.get("changed", False),
        "policy_changed": detail.get("changed_policy", False),
    }


def build_paxes(details: dict, guests: dict[int, list[dict]]) -> list[dict]:
    """Turn {1: [{"first_name": "Ahmed", "last_name": "Masri", "is_adult": True}], 2: [...]} into the API's paxes.

    Checks every room from the details has a name for each adult and child, so a booking
    can't be sent with missing or extra guests.
    """
    paxes = []
    for room in details["rooms"]:
        number = room["room_number"]
        room_guests = guests.get(number, [])
        adults = sum(1 for g in room_guests if g.get("is_adult", True))
        children = len(room_guests) - adults
        if (adults, children) != (room["adults"], room["children"]):
            raise ValueError(
                f"Room {number} needs {room['adults']} adult(s) and {room['children']} child(ren), "
                f"but got {adults} adult(s) and {children} child(ren)."
            )
        for g in room_guests:
            if not g.get("first_name", "").strip() or not g.get("last_name", "").strip():
                raise ValueError(f"Room {number}: every guest needs a first and last name.")
        paxes.append({
            "roomId": str(number),
            "paxes": [
                {
                    "isAdult": "true" if g.get("is_adult", True) else "false",
                    "firstName": g["first_name"].strip(),
                    "lastName": g["last_name"].strip(),
                }
                for g in room_guests
            ],
        })

    extra = set(guests) - {room["room_number"] for room in details["rooms"]}
    if extra:
        raise ValueError(f"Guests were given for room(s) {sorted(extra)}, which are not in this booking.")
    return paxes


def new_client_reference() -> str:
    """A unique reference per booking, to spot duplicates and to give support if a booking times out."""
    return f"HBA-{uuid.uuid4().hex[:12].upper()}"


def book_room(details: dict, guests: dict[int, list[dict]], remark: str, client_reference: str) -> dict:
    """Make the booking. REAL ACTION: only call this after the guest has confirmed.

    The caller creates client_reference first, so the guest has it even if this call times out.
    Never retry after a timeout: the booking may have gone through, and a retry could book twice.
    (_post only retries on 401, when the server rejected the call and nothing was booked.)
    """
    paxes = build_paxes(details, guests)   # raises ValueError before anything is sent
    result = _post(BOOKING_PATH, {
        "roomIdDB": str(details["room_id_db"]),
        "remark": remark,
        "clientReference": client_reference,
        "paxes": paxes,
    })
    # HTTP 200 doesn't mean the booking worked: the B2B system reports failures inside the body
    booking = result.get("booking", {})
    status = str(booking.get("status", "")).upper()
    if status == "ERROR":
        outcome = "failed"
    elif status in SUCCESS_STATUSES:
        outcome = "confirmed"
    else:
        outcome = "unknown"   # never tell the guest it's booked unless we're sure
    return {
        "outcome": outcome,
        "status": status,
        "message": booking.get("message", ""),
        "confirmation": result.get("confirmation"),
        "client_reference": client_reference,
    }
