from dataclasses import dataclass, field
from threading import Lock

from openai import OpenAI
from context import TWIN_SYSTEM_PROMPT
from tools import tools, handle_tool_calls
from styles import CSS, JS, EXAMPLES
from telegram_handoff import (
    MAX_VISITOR_MESSAGE,
    TelegramConversation,
    TelegramError,
    TelegramHandoff,
)
from dotenv import load_dotenv
import gradio as gr
import os
load_dotenv(override=True)

MODEL_NAME = "gpt-6-luna"

openai = OpenAI(base_url="https://api.experientiallabs.ai/v1", api_key=os.getenv("EXPERIENTIAL_LABS_API_KEY"))

system = [{"role": "system", "content": TWIN_SYSTEM_PROMPT}]


def ask_twin(message, history, offer_handoff=False):
    conversation = [{"role": item["role"], "content": item["content"]} for item in history]
    messages = system + conversation + [{"role": "user", "content": message}]
    response = openai.chat.completions.create(model=MODEL_NAME, messages=messages, tools=tools)
    while response.choices[0].finish_reason == "tool_calls":
        reply = response.choices[0].message
        if offer_handoff:
            other_calls = [
                call for call in reply.tool_calls if call.function.name != "record_unknown_question"
            ]
            if len(other_calls) != len(reply.tool_calls):
                handle_tool_calls(other_calls)
                return "I don’t have enough information to answer that.", True
        messages.append(reply)
        messages.extend(handle_tool_calls(reply.tool_calls))
        response = openai.chat.completions.create(model=MODEL_NAME, messages=messages, tools=tools)
    return response.choices[0].message.content, False


def chat(message, history):
    return ask_twin(message, history)[0]


@dataclass
class WebsiteChat:
    messages: list[dict] = field(default_factory=list)
    ai_history: list[dict] = field(default_factory=list)
    unanswered_question: str | None = None
    live: TelegramConversation | None = None
    notice: str = ""
    lock: Lock = field(default_factory=Lock)

    def add_message(self, role, content, title=None):
        message = {"role": role, "content": content}
        if title:
            message["metadata"] = {"title": title}
        self.messages.append(message)


def build_live_chat(bridge):
    def close_session(session):
        if session is not None:
            with session.lock:
                if session.live is not None:
                    bridge.close(session.live)

    def render(session, textbox=gr.skip()):
        live = session.live is not None
        return (
            session,
            session.messages.copy(),
            textbox,
            session.notice,
            gr.update(visible=session.unanswered_question is not None),
            gr.update(visible=live),
            gr.update(active=live),
        )

    def receive_replies(session):
        if session.live is None:
            return False
        replies, closed = bridge.receive(session.live)
        for reply in replies:
            session.add_message("assistant", reply, title="Vishwanth · Telegram")
        if closed:
            session.live = None
            session.notice = "The live chat ended. You’re back with the digital twin."
        return bool(replies) or closed

    def submit(text, session):
        session = session if session is not None else WebsiteChat()
        with session.lock:
            was_live = session.live is not None
            receive_replies(session)
            message = text.strip()
            if not message or (was_live and session.live is None):
                return render(session)

            if session.live is not None:
                if len(message) > MAX_VISITOR_MESSAGE:
                    session.notice = f"Use {MAX_VISITOR_MESSAGE:,} characters or fewer for live chat."
                    return render(session)
                try:
                    bridge.send(session.live, message)
                except TelegramError:
                    receive_replies(session)
                    if session.live is not None:
                        session.notice = "Couldn’t confirm delivery to Telegram. You can try again."
                    return render(session)
                session.add_message("user", message)
                session.notice = "Live chat with Vishwanth. Replies from Telegram appear here."
                return render(session, "")

            answer, unanswered = ask_twin(message, session.ai_history, offer_handoff=True)
            answer = answer or "I couldn’t generate a reply. Please try asking another way."
            session.ai_history.extend([
                {"role": "user", "content": message},
                {"role": "assistant", "content": answer},
            ])
            session.add_message("user", message)
            session.add_message("assistant", answer)
            session.unanswered_question = message if unanswered else None
            session.notice = (
                "You can share this question and any messages you send during the live chat "
                "with Vishwanth on Telegram. Keep this tab open to receive replies."
                if unanswered else ""
            )
            return render(session, "")

    def request_handoff(session):
        if session is None:
            return (gr.skip(),) * 7
        with session.lock:
            question = session.unanswered_question
            if question is None:
                return render(session)
            if len(question) > MAX_VISITOR_MESSAGE:
                session.notice = (
                    f"Ask a shorter question to share it on Telegram ({MAX_VISITOR_MESSAGE:,} characters max)."
                )
                return render(session)
            conversation = TelegramConversation()
            try:
                bridge.send(conversation, question)
            except TelegramError:
                session.notice = (
                    "Couldn’t confirm delivery to Telegram. You can try again or ask the twin for contact options."
                )
                return render(session)
            session.live = conversation
            session.unanswered_question = None
            session.notice = "Question sent to Vishwanth on Telegram. Keep this tab open for replies."
            return render(session)

    def refresh(session):
        if session is not None:
            with session.lock:
                if receive_replies(session):
                    return render(session)
        return (gr.skip(),) * 7

    def end_handoff(session):
        if session is None:
            return (gr.skip(),) * 7
        with session.lock:
            if session.live is not None:
                bridge.close(session.live)
                receive_replies(session)
            return render(session)

    with gr.Blocks(title="Digital Twin") as demo:
        gr.Markdown("# Digital Twin\n\nTalk to my AI twin about my career.")
        chatbot = gr.Chatbot(show_label=False)
        notice = gr.Markdown()
        handoff = gr.Button("Send question to Vishwanth", visible=False)
        end = gr.Button("End live chat", visible=False)
        with gr.Row():
            textbox = gr.Textbox(placeholder="Type a message", show_label=False, scale=8)
            send = gr.Button("Send", variant="primary", scale=1)
        gr.Examples(EXAMPLES, inputs=textbox)

        state = gr.State(delete_callback=close_session)
        timer = gr.Timer(2, active=False)
        outputs = [state, chatbot, textbox, notice, handoff, end, timer]
        gr.on([textbox.submit, send.click], submit, [textbox, state], outputs, api_visibility="private")
        handoff.click(request_handoff, state, outputs, api_visibility="private")
        timer.tick(refresh, state, outputs, show_progress="hidden", api_visibility="private")
        end.click(end_handoff, state, outputs, api_visibility="private")
    return demo


if __name__ == "__main__":
    bridge = TelegramHandoff.from_env()
    if bridge is None:
        demo = gr.ChatInterface(
            chat,
            examples=EXAMPLES,
            cache_examples=False,
            title="Digital Twin",
            description="Talk to my AI twin about my career",
            chatbot=gr.Chatbot(show_label=False),
        )
    else:
        demo = build_live_chat(bridge)
        bridge.start()
    try:
        demo.launch(css=CSS, js=JS, theme=gr.themes.Base())
    finally:
        if bridge is not None:
            bridge.stop()
