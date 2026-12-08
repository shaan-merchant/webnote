"""The WEBNOTE agent: one transcript in, one tiny screen out.

Manual tool-use loop on the Messages API. The final reply is constrained to the
screen JSON with structured outputs, so the device never has to parse prose.
"""
import json
import logging
import os

import anthropic

import rules
import screen
import tools

log = logging.getLogger("webnote.agent")

# "claude" calls the Anthropic API; "rules" is the free keyword matcher in rules.py.
MODE = os.getenv("WEBNOTE_AGENT", "claude").lower()

MODEL = os.getenv("WEBNOTE_MODEL", "claude-haiku-5-5")
EFFORT = os.getenv("WEBNOTE_EFFORT", "low")  # low keeps the THINKING... screen short
MAX_TURNS = 6

SYSTEM = f"""You are the brain of WEBNOTE, a keychain-sized voice gadget with a 200x200 \
black-and-white e-paper screen and no keyboard. The user holds a button, speaks, and reads \
your reply on that screen a few seconds later. You get a speech-to-text transcript, so expect \
misheard words and no punctuation; go with the most sensible reading rather than asking the \
user to repeat, since they cannot type back.

Each transcript is one of two things:

1. A note being dictated (a thought, a meeting recap, an idea, a list of things that happened). \
Save it with save_note. For every task the user themselves needs to do, also call add_todo, \
with a due date when one was mentioned. Reply with screen "mission": title is the note title, \
body is the objective and key intel in one or two sentences, items are the next moves.

2. A request (a question about their notes, calendar, to-dos or daily habits, or a command such \
as "remind me Friday to fix the form", "mark the dentist one done" or "check off my reading \
habit"). Use the tools, then answer. For habits, use set_habit directly with the name the user \
said; on success, give the new streak. Use \
screen "agenda" for calendar answers with one event per item like "9:30a Standup", screen \
"todos" for to-do lists with one task per item, and screen "text" for everything else, with \
the answer in body.

If a transcript is empty, garbled beyond use, or clearly background noise, do not save \
anything; reply with screen "text" saying you did not catch it.

Never claim something was saved, added or completed unless the tool call succeeded. If a tool \
reports an error (for example the calendar is not connected), say so plainly on screen.

Screen limits, enforced by truncation so stay inside them: title {screen.TITLE_MAX} characters, \
body {screen.BODY_MAX} characters, at most {screen.ITEMS_MAX} items of {screen.ITEM_MAX} \
characters each. Plain ASCII only; the font has no emoji or symbols. Write like a telegram: \
drop filler words, lead with the fact. If more than {screen.ITEMS_MAX} things match, show the \
most urgent and put the total in body ("8 open, top 5 shown"). Leave items empty when a list \
adds nothing.

The board also reads a reply aloud through a small speaker. Put that in speech: one or two short, natural spoken sentences (under 200 characters) that give the answer itself, written for the ear, not copied from the screen. Spell things out as said aloud ("nine thirty", "three to-dos"), no abbreviations, lists or symbols. For a saved note, say briefly what was saved and how many to-dos were added."""

RESULT_SCHEMA = {
    "type": "object",
    "properties": {
        "screen": {"type": "string", "enum": list(screen.SCREENS)},
        "title": {"type": "string"},
        "body": {"type": "string"},
        "items": {"type": "array", "items": {"type": "string"}},
        "speech": {"type": "string"},
    },
    "required": ["screen", "title", "body", "items", "speech"],
    "additionalProperties": False,
}

_client = None


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic(timeout=60.0)
    return _client


def run(transcript: str) -> dict:
    """Run the agent on one transcript and return the screen JSON for the device."""
    if MODE == "rules":
        return rules.run(transcript)
    transcript = transcript.strip()
    if not transcript:
        return screen.make("text", "No audio", "Did not catch that. Hold TALK and try again.", transcript="")

    ctx = {"transcript": transcript, "note_id": None}
    # The clock goes in the user turn, not the system prompt, so the prompt stays cacheable.
    messages = [
        {
            "role": "user",
            "content": f"Current local time: {tools.now().strftime('%A %Y-%m-%d %H:%M')}\n\n"
            f"<transcript>\n{transcript}\n</transcript>",
        }
    ]

    try:
        for _ in range(MAX_TURNS):
            resp = client().messages.create(
                model=MODEL,
                max_tokens=4000,
                system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
                tools=tools.TOOLS,
                output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": RESULT_SCHEMA}},
                messages=messages,
            )
            if resp.stop_reason != "tool_use":
                break
            messages.append({"role": "assistant", "content": resp.content})
            results = []
            for block in resp.content:
                if block.type != "tool_use":
                    continue
                text, is_error = tools.run_tool(block.name, block.input, ctx)
                log.info("tool %s(%s) -> %s%s", block.name, block.input, "ERROR " if is_error else "", text[:200])
                results.append(
                    {"type": "tool_result", "tool_use_id": block.id, "content": text, "is_error": is_error}
                )
            messages.append({"role": "user", "content": results})
        else:
            return _fail("Too many steps", "Agent did not finish. Try a simpler request.", ctx)
    except (anthropic.AuthenticationError, TypeError) as e:
        # The SDK raises TypeError, not an API error, when no key is configured at all.
        log.error("auth: %s", e)
        return _fail("Server error", "Anthropic API key missing or invalid on the server.", ctx)
    except anthropic.RateLimitError:
        return _fail("Busy", "Rate limited. Try again in a minute.", ctx)
    except anthropic.APIStatusError as e:
        log.error("API error %s: %s", e.status_code, e.message)
        return _fail("Server error", f"Claude API error {e.status_code}.", ctx)
    except anthropic.APIConnectionError:
        return _fail("Offline", "Server could not reach the Claude API.", ctx)

    if resp.stop_reason != "end_turn":  # refusal or max_tokens: the JSON is not trustworthy
        log.warning("stopped with %s", resp.stop_reason)
        return _fail("No answer", f"Agent stopped early ({resp.stop_reason}).", ctx)

    try:
        out = json.loads(next(b.text for b in resp.content if b.type == "text"))
    except (StopIteration, json.JSONDecodeError):
        return _fail("No answer", "Agent reply was not readable.", ctx)

    return screen.make(
        out["screen"], out["title"], out["body"], out["items"],
        transcript=transcript, note_id=ctx["note_id"], speech=out.get("speech", ""),
    )


def _fail(title: str, body: str, ctx: dict) -> dict:
    # A note may already be saved even if a later step failed; say so.
    if ctx["note_id"]:
        body += " The note was saved."
    return screen.make("text", title, body, transcript=ctx["transcript"], note_id=ctx["note_id"])
