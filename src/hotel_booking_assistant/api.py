from fastapi import FastAPI,HTTPException
from hotel_booking_assistant.chat import run_chat,new_session
from hotel_booking_assistant.tools import book_save_history
import uuid
from pydantic import BaseModel 

class ChatRequest(BaseModel):
    message: str


app = FastAPI(title="Hotel Booking Assistant API")
sessions = dict()
@app.post("/chat")
def chat(request: ChatRequest ,session_id: str | None = None):
    if not session_id:
        session_id = str(uuid.uuid4())
        session = new_session()
        sessions[session_id] = session
    else:
        session = sessions.get(session_id)
        if session is None:
            raise HTTPException(
                status_code=404,
                detail="Session not found"
            )
    message = run_chat(request.message,session)
    pending_booking = session.get("pending_booking")
    booking_details = None
    if pending_booking is not None:
        details = pending_booking["details"]
        total_price = details["total_price"]
        currency = details["currency"]
        free_cancellation_until = details["free_cancellation_until"]
        booking_details = {"total_price": total_price,"currency":currency,"free_cancellation_until":free_cancellation_until}

    return {"session_id": session_id, "message": message,"booking_details":booking_details}

@app.post("/confirm")
def confirm(session_id: str):
    session = sessions.get(session_id)
    if not session:
        raise HTTPException(
                status_code=404,
                detail="Session not found"
            )
    pending_booking = session.get("pending_booking")
    if pending_booking is None:
        raise HTTPException(
                status_code=409,
                detail="No pending booking"
            )
    return book_save_history(session)
