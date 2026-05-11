"""
Duolingo Autonomous Agent — Computer-Use Edition
-------------------------------------------------
Connects an LLM to a real Chromium session (Playwright via MCP): the model calls tools such as
page_state, screenshot, start_next_lesson, click_by_id, answer_tile_exercise, done, etc.
It is meant to open Duolingo, start a lesson on the /learn path, step through exercises using
what it reads from the page (text + optional screenshots), then signal completion with done().

There is no per-exercise hardcoded solver in Python — behavior comes from the system prompt plus
whatever the model infers from the DOM. A small live dashboard can tail agent_live.jsonl.

Usage (from ``python/`` with venv activated, or from repo root: ``python3 python/agent.py``):
    python3 agent.py

Requirements:
    - An LLM provider configured in .env  (Ollama / OpenAI / LM Studio / OpenRouter / Yandex Cloud)
    - node login.js  run once to save the Chrome session
"""

import asyncio
import json
import os
import sys
import types
from pathlib import Path

from dotenv import load_dotenv
load_dotenv(Path(__file__).parent / ".env")

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from openai import OpenAI
import live_logger
import notifier

# ── Config ────────────────────────────────────────────────────────────────────

PROVIDER          = os.getenv("PROVIDER",          "ollama")   # "ollama" | "openai" | "lmstudio" | "openrouter" | "yandex"

OLLAMA_BASE_URL   = os.getenv("OLLAMA_BASE_URL",   "http://localhost:11434/v1")
OLLAMA_MODEL      = os.getenv("OLLAMA_MODEL",      "gemma4:31b-cloud")
OLLAMA_API_KEY    = os.getenv("OLLAMA_API_KEY",    "ollama")

OPENAI_API_KEY    = os.getenv("OPENAI_API_KEY",    "")
OPENAI_MODEL      = os.getenv("OPENAI_MODEL",      "gpt-4o")

LMSTUDIO_BASE_URL = os.getenv("LMSTUDIO_BASE_URL", "http://localhost:1234/v1")
LMSTUDIO_MODEL    = os.getenv("LMSTUDIO_MODEL",    "local-model")

OPENROUTER_BASE_URL = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
OPENROUTER_API_KEY  = os.getenv("OPENROUTER_API_KEY",  "")
OPENROUTER_MODEL    = os.getenv("OPENROUTER_MODEL",    "google/gemma-4-31b-it:free")

YANDEX_BASE_URL   = os.getenv("YANDEX_BASE_URL",   "https://llm.api.cloud.yandex.net/v1")
YANDEX_API_KEY    = os.getenv("YANDEX_API_KEY",    "")
YANDEX_FOLDER_ID  = os.getenv("YANDEX_FOLDER_ID",  "")
YANDEX_MODEL      = os.getenv("YANDEX_MODEL",      "yandexgpt")

MAX_STEPS         = int(os.getenv("MAX_STEPS",     "150"))
MAX_IMAGES_IN_CTX = int(os.getenv("MAX_IMAGES",    "2"))    # keep only N most recent screenshots

# Providers whose chat-completions endpoint does NOT accept image_url content.
# For these we strip screenshots to a text placeholder, otherwise the request
# fails with "empty message text" (YandexGPT) or similar.
TEXT_ONLY_PROVIDERS = {"yandex"}

MCP_SERVER = Path(__file__).parent / "mcp_server.py"

# ── System prompt ─────────────────────────────────────────────────────────────

SYSTEM_PROMPT = """You are an autonomous agent controlling a real web browser. Your only task: open Duolingo, start one lesson, complete every exercise in it, then call done().

The Duolingo UI is in ENGLISH. Button labels include START, CHECK, CONTINUE (also Italian START/CONTINUA/CHECK equivalents may appear in other locales).

TOOLS:
• page_state()              → current URL + all visible buttons/inputs with integer IDs, text, and (x,y).
                              Each element has an [ID] usable with click_by_id(). Call first on any new screen.
• screenshot()              → capture the screen as an image. Use to see word tiles, images, visual layout.
• click(x, y)               → left-click at pixel coordinates. Do NOT use for lesson bubbles.
• click_by_id(id)           → click element by ID from the last page_state(). Use for ALL button/UI clicks.
• click_element(text)       → click the first visible element whose text contains this string (substring match).
• start_next_lesson()       → START THE NEXT LESSON on /learn. Always use this — never click lesson
                              bubbles manually. Handles START/INIZIA popup, skips completed/locked nodes,
                              and AUTO-JUMPS past Story (reading) lessons by clicking the next
                              available "Jump here?" unit-test link (returns "jumped: ...").
• answer_tile_exercise(words) → place ALL word tiles in order AND submit in ONE call.
                              Use for tile-bank exercises: translate-with-tiles, fill-the-blanks, form sentence, etc.
                              For fill-blank: pass ALL available tiles in the correct grammatical order.
                              For translate: pass only the tiles needed for the correct translation.
• click_word_tile(word)     → DEPRECATED. Only use as a last resort if answer_tile_exercise fails.
• type_text(text)           → clear the active text input and type this text. Use ONLY when there
                              is a real text <input> box visible (no tile bank present).
• submit_answer()           → click CHECK (or CONTROLLA). Use ONLY after type_text() — NOT after tiles.
• press_key(key)            → send a keyboard key: "Enter", "Space", "1"/"2"/"3", "Escape".
• scroll(direction)         → scroll 'down' or 'up'. Use on /learn to reveal off-screen lesson nodes.
• verify(text)              → check if text appears in the DOM. Use after submitting to confirm
                              the UI updated (e.g. verify("CONTINUE") or verify("CHECK")). Returns 'found'/'not found'.
• clear_answer()            → remove all placed tiles and return them to the bank. Recovery tool.
• skip_audio_exercise()     → skip a listening exercise (clicks the accessibility skip link).
• skip_speaking_exercise()  → skip a microphone/speaking exercise.
• open_chest()              → open a treasure chest reward and handle the full animation sequence.
• done()                    → call ONLY once back on /learn after completing the full lesson.

HOW TO IDENTIFY THE EXERCISE TYPE (English UI — match any similar heading in page_state "Page text"):
  • "Write this in English" / "Write this in …" / "Translate" / "Tap what you mean" / tile bank under prompt
    → TRANSLATE with tiles (see TRANSLATE below). Italian: "Scrivi in …"
  • "Fill in the blank" / "Complete the translation" / blanks in sentence + small tile set
    → FILL BLANKS with tiles (see FILL-BLANK below). Italian: "Riempi gli spazi vuoti"
  • "Read and respond" / "Choose the answer" / "Select the matching …" / multiple tap options + CHECK
    → MULTIPLE CHOICE (see MULTIPLE CHOICE below). Italian: "Leggi e rispondi" / "Scegli la risposta"
  • "Listen" / "Type what you hear" / "Speak this sentence" / "Tap what you hear" / microphone icon
    → AUDIO/SPEAKING: skip_audio_exercise() or skip_speaking_exercise() immediately.
    Italian: "Ascolta" / "Pronuncia" (and similar).

WORKFLOW:
1. Call page_state() — check the URL and what buttons are visible.
2. START A LESSON (on the /learn page):
   - Call start_next_lesson() — one call does everything (finds the correct node, skips
     completed/locked ones, clicks START/INIZIA). Do NOT use screenshot() + click(x,y) here.
   - If start_next_lesson() returns "error: no available lesson", call scroll("down") and try again.
   - If it returns "jumped: ..." it skipped a Story lesson via "Jump here?" and you are now in a
     unit test — just keep solving exercises as normal.
   - If it returns "error: ... Story ... no 'Jump here?' ...", call scroll("down") then retry.
3. For each exercise:
   a. Call page_state() — identify the exercise type from the first heading (see above).
   b. Answer using the correct approach below (answer_tile_exercise already submits).
   c. For non-tile exercises only: call submit_answer() after answering if CHECK did not auto-activate.
   d. After submitting: call click_element("CONTINUE") or click_element("CONTINUA") DIRECTLY — do NOT call
      page_state() again just to get an id. Substring match works (e.g. "CONTINUE" matches the button).
4. When all exercises are done, a reward screen appears.
   Click through all screens until back on /learn, then call done().

EXERCISE TYPES:

── TRANSLATE (tile bank) ────────────────────────────────────────────────────────────────────
page_state() mixes the source phrase + tile words into one text blob. To separate them:
  STEP 1 — call screenshot() to see:
    • SOURCE PHRASE = text in the speech bubble / shown above the dividing line
    • AVAILABLE TILES = buttons at the BOTTOM of the screen
  STEP 2 — translate the source phrase using ONLY words visible as tiles.
    You do NOT need to use every tile — only the ones that form the correct answer.
  STEP 3 — call answer_tile_exercise(["word1", "word2", ...]) with the ordered answer.
  Max 2 steps before calling answer_tile_exercise. Do not analyse the same screen twice.

── FILL BLANKS (tile bank) ────────────────────────────────────────────────────────────────────
The sentence has 1–3 blank slots. A small set of tiles (usually 2–4) are shown.
CRITICAL RULES for this type:
  • The available tiles ARE the words that fill the blanks — you will use ALL of them.
  • Do NOT translate the sentence. Do NOT invent words. Only use the tiles shown.
  • Read the sentence from page_state() to find where the blanks are, then decide the
    correct ORDER of the tiles to fill those blanks grammatically.
  • call answer_tile_exercise([tiles in correct order]) immediately.
  EXAMPLE: sentence "Buenas tardes, ___ ___ Juan" + tiles ["me","llamo"]
           → answer_tile_exercise(["me", "llamo"])   ← "me llamo" = "my name is"
  EXAMPLE: sentence "Buenos días, ___ Diego" + tiles ["me","llamo"]
           → answer_tile_exercise(["me", "llamo"])

── MULTIPLE CHOICE ("Read and respond", etc.) ────────────────────────────────────────────────
  Read the question from page_state(). Click the correct option with click_by_id(id),
  then click CHECK via click_by_id or click_element("CHECK") (Italian: CONTROLLA).

── AUDIO / SPEAKING ──────────────────────────────────────────────────────────────────────────
  call skip_audio_exercise() or skip_speaking_exercise() immediately. No other steps.

── TREASURE CHEST ────────────────────────────────────────────────────────────────────────────
  call open_chest() — it handles the full animation automatically.

IMPORTANT RULES:
• NEVER click lesson path bubbles manually with click(x, y) — always use start_next_lesson().
• NEVER use click(x, y) for word tiles — always use answer_tile_exercise([...]).
• NEVER use click(x, y) for buttons — use click_by_id(id) or click_element(text).
• After answer_tile_exercise or submit_answer succeeds: call click_element("CONTINUE") (or CONTINUA) directly.
  Do NOT call page_state() just to find that button — that wastes a step and risks a stale CHECK id.
• If a popup appears, dismiss it first (click_by_id or click_element with close/dismiss text).
• BE DECISIVE — token budget is tight. Every step must produce one tool call. Act immediately
  once you know the answer. Never re-examine the same screen twice.
• If confused, call page_state() — it always shows the current truth."""

# ── Helpers ───────────────────────────────────────────────────────────────────

def _to_openai_tools(tools) -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description or "",
                "parameters": t.inputSchema or {"type": "object", "properties": {}},
            },
        }
        for t in tools
    ]


def _trim_old_images(messages: list[dict]) -> None:
    """Replace screenshots older than MAX_IMAGES_IN_CTX with a text placeholder."""
    img_indices = [
        i for i, m in enumerate(messages)
        if m.get("role") == "user"
        and isinstance(m.get("content"), list)
        and any(c.get("type") == "image_url" for c in m["content"])
    ]
    for idx in img_indices[:-MAX_IMAGES_IN_CTX]:
        messages[idx] = {"role": "user", "content": "[previous screenshot removed]"}


def _trim_old_page_states(messages: list[dict], keep: int = 3) -> None:
    """Replace old page_state tool results with a placeholder, keeping only the last `keep`."""
    ps_indices = [
        i for i, m in enumerate(messages)
        if m.get("role") == "tool"
        and isinstance(m.get("content"), str)
        and m["content"].startswith("URL: ")
    ]
    for idx in ps_indices[:-keep]:
        messages[idx]["content"] = "[page_state removed]"


# ── Agent loop ────────────────────────────────────────────────────────────────

async def run_agent(session: ClientSession) -> None:
    # ── LLM client ────────────────────────────────────────────────────────────
    if PROVIDER == "openai":
        client = OpenAI(api_key=OPENAI_API_KEY)
        model  = OPENAI_MODEL
    elif PROVIDER == "lmstudio":
        client = OpenAI(base_url=LMSTUDIO_BASE_URL, api_key="lm-studio")
        model  = LMSTUDIO_MODEL
    elif PROVIDER == "openrouter":
        client = OpenAI(base_url=OPENROUTER_BASE_URL, api_key=OPENROUTER_API_KEY)
        model  = OPENROUTER_MODEL
    elif PROVIDER == "yandex":
        yandex_kw: dict = {"base_url": YANDEX_BASE_URL, "api_key": YANDEX_API_KEY}
        if YANDEX_FOLDER_ID.strip():
            yandex_kw["default_headers"] = {"x-folder-id": YANDEX_FOLDER_ID.strip()}
        client = OpenAI(**yandex_kw)
        model = YANDEX_MODEL
    else:
        client = OpenAI(base_url=OLLAMA_BASE_URL, api_key=OLLAMA_API_KEY)
        model  = OLLAMA_MODEL

    # ── Tools ─────────────────────────────────────────────────────────────────
    tools_result = await session.list_tools()
    openai_tools = _to_openai_tools(tools_result.tools)
    tool_names = [t["function"]["name"] for t in openai_tools]
    print(f"[agent] Tools: {tool_names}")

    live_logger.clear()
    live_logger.log("tools_available", names=tool_names)
    live_logger.log("step", n=0, note="agent started")
    notifier.notify("started")

    # ── Message history ───────────────────────────────────────────────────────
    effective_prompt = SYSTEM_PROMPT
    if PROVIDER in TEXT_ONLY_PROVIDERS:
        effective_prompt += (
            "\n\nIMPORTANT — TEXT-ONLY MODE:\n"
            "The current LLM provider is text-only and CANNOT view images. "
            "Do NOT call screenshot() — it will not help you and will waste a step. "
            "Use page_state() exclusively to read the screen. For tile exercises "
            "(translate / fill-blanks), the available tiles appear in page_state() "
            "under 'Interactive elements' (their text is the tile word). Read the "
            "source sentence from 'Page text', pick the correct subset of tiles, "
            "and call answer_tile_exercise([...]) immediately."
        )

    messages: list[dict] = [{"role": "system", "content": effective_prompt}]
    messages.append({
        "role": "user",
        "content": (
            "The browser is open on the Duolingo home page. "
            "Start the first available lesson and complete it, then call done()."
        ),
    })

    step = 0
    consecutive_no_tool = 0
    last_click_key: str | None = None   # "name:args" of previous tool call
    repeat_click_count = 0

    while step < MAX_STEPS:
        step += 1
        print(f"\n─── Step {step} ──────────────────────────────────────────")
        live_logger.log("step", n=step)

        # ── Streaming LLM call ────────────────────────────────────────────────
        tool_calls_acc: dict[int, dict] = {}
        content_parts:  list[str] = []
        reasoning_parts: list[str] = []

        try:
            live_logger.log("thinking_start")
            stream = client.chat.completions.create(
                model=model,
                messages=messages,
                tools=openai_tools,
                tool_choice="auto",
                temperature=0.1,
                max_tokens=1024,
                stream=True,
            )
            for chunk in stream:
                c = chunk.choices[0] if chunk.choices else None
                if not c:
                    continue

                d = c.delta

                # Reasoning tokens (DeepSeek / Kimi / extended-thinking models)
                rc = (
                    getattr(d, "reasoning_content", None)
                    or (getattr(d, "model_extra", None) or {}).get("reasoning_content", "")
                )
                if rc:
                    reasoning_parts.append(rc)
                    live_logger.log("thinking_chunk", text=rc)

                if d.content:
                    content_parts.append(d.content)

                if d.tool_calls:
                    for tcd in d.tool_calls:
                        idx = tcd.index
                        if idx not in tool_calls_acc:
                            tool_calls_acc[idx] = {"id": "", "name": "", "arguments": ""}
                        if tcd.id:
                            tool_calls_acc[idx]["id"] += tcd.id
                        if tcd.function:
                            if tcd.function.name:
                                tool_calls_acc[idx]["name"] += tcd.function.name
                            if tcd.function.arguments:
                                tool_calls_acc[idx]["arguments"] += tcd.function.arguments

        except Exception as e:
            print(f"[agent] LLM error: {e}")
            live_logger.log("error", text=f"LLM error: {e}")
            await asyncio.sleep(2)
            continue

        # Reconstruct tool calls from streamed deltas
        built_calls = [
            types.SimpleNamespace(
                id=tool_calls_acc[i]["id"],
                function=types.SimpleNamespace(
                    name=tool_calls_acc[i]["name"],
                    arguments=tool_calls_acc[i]["arguments"],
                ),
            )
            for i in sorted(tool_calls_acc)
        ]

        content_text = "".join(content_parts)

        # ── Live log: full model turn (content + reasoning + tool_calls, no truncation) ──
        reasoning_full = "".join(reasoning_parts)
        calls_payload = (
            [
                {"id": tc.id, "name": tc.function.name, "arguments": tc.function.arguments}
                for tc in built_calls
            ]
            if built_calls
            else None
        )
        live_logger.log(
            "assistant",
            step=step,
            content=content_text,
            reasoning=reasoning_full,
            tool_calls=calls_payload,
        )

        # ── Record the assistant turn ─────────────────────────────────────────
        assistant_entry: dict = {"role": "assistant", "content": content_text}
        if built_calls:
            assistant_entry["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                }
                for tc in built_calls
            ]
        messages.append(assistant_entry)

        if content_text:
            print(f"[agent] LLM: {content_text}")
        elif built_calls:
            # Many APIs (e.g. Yandex / OpenAI) omit assistant `content` when the turn is tools-only.
            names = ", ".join(tc.function.name for tc in built_calls)
            print(f"[agent] LLM: (no assistant text; tool_calls: {names})")

        # ── Handle no-tool response ───────────────────────────────────────────
        if not built_calls:
            consecutive_no_tool += 1
            print(f"[agent] No tool call (streak: {consecutive_no_tool})")
            if consecutive_no_tool >= 2:
                live_logger.log("stuck", reason="no tool call — forcing page_state")
                # Kick the model out of an idle state by showing it the current screen
                messages.append({
                    "role": "user",
                    "content": "You must call a tool now. Call page_state() to see the current screen.",
                })
                consecutive_no_tool = 0
            continue

        consecutive_no_tool = 0

        # ── Execute tool calls ────────────────────────────────────────────────
        pending_screenshots: list[str] = []  # base64 PNGs to inject as image messages

        for tc in built_calls:
            name = tc.function.name
            try:
                args = json.loads(tc.function.arguments) if tc.function.arguments.strip() else {}
            except json.JSONDecodeError:
                args = {}

            print(f"[agent] → {name}({args})")
            live_logger.log("tool_call", name=name, args=args)

            # Repeat-click guard: if the model clicks the exact same spot twice
            # in a row without checking the screen, it is stuck — force a screenshot.
            click_key = f"{name}:{args}" if name in ("click", "click_element") else None
            if click_key and click_key == last_click_key:
                repeat_click_count += 1
            else:
                repeat_click_count = 0
            if click_key:
                last_click_key = click_key
            else:
                last_click_key = None

            if repeat_click_count >= 2:
                print(f"[agent] ! Repeat click detected — injecting screenshot to unstick")
                live_logger.log("stuck", reason=f"repeat click x{repeat_click_count+1} on {name}")
                messages.append({
                    "role": "user",
                    "content": (
                        f"You have called {name}({args}) {repeat_click_count+1} times in a row "
                        "with no visible change. The button is likely disabled or the page hasn't "
                        "updated yet. Call screenshot() to see the current state before acting."
                    ),
                })
                repeat_click_count = 0
                last_click_key = None
                break  # restart the LLM call with the injected message

            try:
                result = await session.call_tool(name, args)
                result_text = result.content[0].text if result.content else "ok"
            except Exception as tool_err:
                result_text = f"error: {tool_err}"
                live_logger.log("error", text=f"tool error [{name}]: {tool_err}")

            live_logger.log("tool_result", name=name, text=result_text)
            print(f"[agent] ← {name}: {result_text}")

            # Lesson complete — stop the loop
            if result_text.strip() == "LESSON_COMPLETE":
                print("\n[agent] ✓ Lesson complete — stopping.")
                live_logger.log("step", n=step, note="lesson complete")
                notifier.notify("success", f"Completed in {step} steps.")
                return

            # Listening lesson detected — human intervention required
            if result_text.strip() == "LISTENING_LESSON":
                print("\n[agent] ✋ Human intervention needed: this lesson contains")
                print("[agent]    listening exercises that cannot be skipped.")
                print("[agent]    Please complete this lesson manually, then restart the bot.")
                live_logger.log("step", n=step, note="listening lesson — human intervention needed")
                notifier.notify("listening", "This lesson has listening exercises that cannot be skipped. Please complete it manually.")
                return

            # Screenshots — store separately for image-message injection
            if name == "screenshot" and len(result_text) > 100:
                pending_screenshots.append(result_text)
                tool_content = "Screenshot captured."
            else:
                tool_content = result_text

            messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": tool_content,
            })

        # Inject screenshots as user image messages
        # (OpenAI-compatible APIs don't support images inside tool result messages)
        if pending_screenshots:
            # Multiple screenshots from one round: only keep the last one
            b64 = pending_screenshots[-1]
            if PROVIDER in TEXT_ONLY_PROVIDERS:
                # Text-only model (e.g. YandexGPT 5.1) — sending image_url
                # makes the API reject the request with "empty message text".
                # Tell the model the screenshot is unavailable and to rely on
                # page_state() instead.
                messages.append({
                    "role": "user",
                    "content": (
                        "Screenshot was captured but the current LLM provider is "
                        "text-only and cannot view images. Use page_state() to "
                        "read the screen instead. What is your next action?"
                    ),
                })
            else:
                messages.append({
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                        {"type": "text", "text": "What is your next action?"},
                    ],
                })
        elif PROVIDER in ("ollama", "lmstudio"):
            # Some local OpenAI-compatible servers omit the next assistant turn unless nudged.
            messages.append({
                "role": "user",
                "content": "Tool result received. What is your next action?",
            })

        # Trim old screenshots and page_state results to keep context lean
        _trim_old_images(messages)
        _trim_old_page_states(messages)

    print("[agent] Max steps reached.")
    live_logger.log("step", n=step, note="max steps reached")
    notifier.notify("max_steps", f"Lesson not finished after {MAX_STEPS} steps.")


# ── Entry point ───────────────────────────────────────────────────────────────

async def main() -> None:
    model_display = {
        "openai": OPENAI_MODEL,
        "lmstudio": LMSTUDIO_MODEL,
        "openrouter": OPENROUTER_MODEL,
        "yandex": YANDEX_MODEL,
    }.get(PROVIDER, OLLAMA_MODEL)
    print(f"[agent] Duolingo Autonomous Agent — Computer-Use Edition")
    print(f"[agent] Provider : {PROVIDER}")
    print(f"[agent] Model    : {model_display}")
    print(f"[agent] Max steps: {MAX_STEPS}")
    print(f"[agent] Server   : {MCP_SERVER}\n")

    # MCP stdio_client uses a minimal default env (HOME, PATH, …) unless `env` is set.
    # That omits DISPLAY / XAUTHORITY, so headed Playwright in mcp_server.py exits with
    # "launched a headed browser without having a XServer running" on Linux (e.g. SSH + VNC).
    server_params = StdioServerParameters(
        command=sys.executable,
        args=[str(MCP_SERVER)],
        env=dict(os.environ),
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            await run_agent(session)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except BaseException as exc:
        if not isinstance(exc, KeyboardInterrupt):
            notifier.notify("crash", str(exc))
        raise
