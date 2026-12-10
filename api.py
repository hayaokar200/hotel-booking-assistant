from fastapi import FastAPI
from hotel_booking_assistant.chat import run_chat,new_session
from hotel_booking_assistant.tools import confirm_booking,system_prompt
import uuid

app = FastAPI(title="Hotel Booking Assistant API")
sessions = []
@app.post("/chat")
def chat(message: str, history: list[dict],session_id: str | None = None):
    if not session_id:
        session_id = str(uuid.uuid4())
        session = new_session()
        sessions.append(session)
    else:
        session = sessions.get(session_id)
    return {"session_id": session_id, "message": run_chat(message, history,session)}

@app.post("/confirm")
def confirm(session_id: str):
    session = sessions.get(session_id)
    if not session:
        return {"error": "Session not found"}
    return confirm_booking(session)
