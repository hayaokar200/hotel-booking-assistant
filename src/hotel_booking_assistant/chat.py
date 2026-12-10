import os
from dotenv import load_dotenv
from openai import OpenAI
import hotel_booking_assistant.tools as tools
from hotel_booking_assistant.tools import system_prompt, TOOLS,handle_tool_calls

load_dotenv(override=True)

groq_api_key = os.getenv('GROQ_API_KEY')
if groq_api_key:
    print(f"Groq API Key exists.")
else:
    raise ValueError("Groq Key is not set.")
    
MODEL = os.getenv('MODEL')
MODEL_BASE_URL = os.getenv("MODEL_BASE_URL")
client = OpenAI(base_url=MODEL_BASE_URL,api_key=groq_api_key )


def new_session():
    return {"last_search": None, "pending_booking": None, "history": []}
     
def run_chat(message,session) :
    session["history"].append({"role": "user", "content": message})
    if message.strip().lower() == "confirm" and session.get("pending_booking") is not None:
        result = tools.confirm_booking(session)
        session["history"].append({"role":"assistant","content":result})
        return result
    messages = [{"role":"system","content":system_prompt()}] +  session["history"]

    response = client.chat.completions.create(model=MODEL, reasoning_effort="low", messages=messages, tools=TOOLS)

    while response.choices[0].finish_reason == "tool_calls":
        assistant_message = response.choices[0].message
        responses = handle_tool_calls(assistant_message,session)
        session["history"].append(assistant_message)
        session["history"].extend(responses)
        messages.append(assistant_message)
        messages.extend(responses)
        response = client.chat.completions.create(model=MODEL, reasoning_effort="low", messages=messages, tools=TOOLS)

    reply = response.choices[0].message.content or ""
    if session.get("pending_booking") is not None:
        reply += "\n\n" + tools.confirmation_prompt(session)   # the total comes from code, not from the model
    
    session["history"].append({"role": "assistant", "content": reply})
    
    return reply
    