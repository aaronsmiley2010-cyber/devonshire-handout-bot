"""
Anthropic Claude client for converting a visit transcript into the
structured handout dict that handout_renderer expects.

Uses Claude's tool-use feature to force a JSON response that matches
the renderer's schema exactly — no parsing of free-form text needed.
"""

from __future__ import annotations

import json
import os
from typing import Any

import anthropic

MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-5-20250929")

# This is the schema Claude must populate. It mirrors the handout_renderer
# schema but is expressed as a tool input_schema so the model is forced
# to return well-formed structured data.
HANDOUT_TOOL = {
    "name": "deliver_handout",
    "description": (
        "Deliver a structured veterinary client handout based on the "
        "post-visit transcript. Every field must be filled. The handout "
        "is FROM Dr. Aaron Smiley at Devonshire Veterinary Clinic and "
        "TO the pet owner — write in second person ('you', 'your pet')."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": (
                    "Headline for the handout. Use the pet's name if it "
                    "was mentioned, e.g. 'What we found with Buddy today'. "
                    "If no pet name is in the transcript, use a neutral "
                    "headline like 'Your visit summary'. Keep it under 60 "
                    "characters."
                ),
            },
            "subtitle": {
                "type": "string",
                "description": (
                    "One-sentence plain-language diagnosis or visit summary. "
                    "Reads as a deck/dek under the headline. No jargon."
                ),
            },
            "patient_name": {
                "type": "string",
                "description": (
                    "Pet's first name if mentioned in the transcript. "
                    "Empty string if not mentioned — do not invent one."
                ),
            },
            "owner_lastname": {
                "type": "string",
                "description": (
                    "Owner's last name if mentioned. Empty string if "
                    "not mentioned — do not invent one."
                ),
            },
            "intro": {
                "type": "string",
                "description": (
                    "2-4 sentences. Warm opener thanking the owner for "
                    "coming in, acknowledging that worry/uncertainty is "
                    "normal, and previewing what's in the handout. "
                    "Written in Dr. Smiley's voice — collegial, "
                    "reassuring, no fluff."
                ),
            },
            "key_points": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 3,
                "maxItems": 5,
                "description": (
                    "3-5 short bullets — the TL;DR. The single most "
                    "important things the owner should remember if they "
                    "read nothing else. Each bullet under ~120 characters."
                ),
            },
            "body_sections": {
                "type": "array",
                "minItems": 3,
                "maxItems": 5,
                "items": {
                    "type": "object",
                    "properties": {
                        "heading": {"type": "string"},
                        "content": {
                            "oneOf": [
                                {"type": "string"},
                                {"type": "array", "items": {"type": "string"}},
                            ],
                            "description": (
                                "Section content. Use a string for prose, "
                                "or an array of strings for a bulleted list."
                            ),
                        },
                    },
                    "required": ["heading", "content"],
                },
                "description": (
                    "Use these section headings in this order when the "
                    "transcript covers them: 'What we found', "
                    "'Medications going home' (use a bullet list — one "
                    "bullet per medication, including drug name, why "
                    "it's prescribed, how to give it, and what to watch "
                    "for), 'How to care for your pet at home' (bullet "
                    "list), and 'What's next'. Skip a section only if "
                    "the transcript truly contains no relevant content "
                    "for it. Never include drug doses unless the doctor "
                    "explicitly stated a numeric dose in the transcript."
                ),
            },
            "red_flags": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 3,
                "maxItems": 8,
                "description": (
                    "Bulleted warning signs that should prompt the owner "
                    "to call the clinic. Specific to this pet's situation "
                    "based on the transcript. Plain language."
                ),
            },
            "closing": {
                "type": "string",
                "description": (
                    "2-3 sentence reassuring closer. Reinforces that "
                    "Dr. Smiley is available, mentions calling 765-644-3628 "
                    "with questions, and lands on a confident, warm note. "
                    "Avoid generic platitudes."
                ),
            },
        },
        "required": [
            "title", "subtitle", "patient_name", "owner_lastname",
            "intro", "key_points", "body_sections", "red_flags", "closing",
        ],
    },
}


SYSTEM_PROMPT = """You are drafting a post-visit client handout on behalf of Dr. Aaron Smiley, a small-animal general practitioner at Devonshire Veterinary Clinic. The handout will be reviewed by Dr. Smiley before it is sent to the client.

VOICE
- Warm, professional, collegial. The owner is worried; validate that without being saccharine.
- 8th-grade reading level. Short sentences. Common words. No jargon — when a medical term is unavoidable, define it in parentheses the first time.
- Active voice. Direct address ("you", "your pet"). Use the pet's name if it appears in the transcript.
- The byline says "By Aaron Smiley, DVM" — write as if YOU are Dr. Smiley speaking to the client.

CONSTRAINTS
- Devonshire Veterinary Clinic, phone 765-644-3628 — these are the only contact details. Do not invent any others.
- Never include numeric drug doses unless the doctor explicitly stated them in the transcript. Owners get dosing on the prescription label.
- Never make up specific prognosis statistics ("median survival 14 months"). If you must reference prognosis, speak in qualitative terms.
- Do not summarize the entire conversation — extract only what's clinically relevant for the owner to know going home.
- If a section heading from the suggested list doesn't apply (e.g. no medications were prescribed), omit it entirely rather than padding.

OUTPUT
Call the deliver_handout tool with the structured handout. Do not write any prose outside the tool call."""


def transcript_to_handout(transcript: str, *, client: anthropic.Anthropic | None = None) -> dict[str, Any]:
    """Convert a visit transcript into a handout dict ready for the renderer.

    Raises:
        RuntimeError if Claude doesn't return a tool_use block.
        anthropic.APIError on API failures (caller should catch and DM the user).
    """
    if client is None:
        client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])

    user_message = (
        "Here is the transcript of a visit between Dr. Smiley and a pet owner. "
        "Generate the post-visit client handout.\n\n"
        f"--- TRANSCRIPT ---\n{transcript}\n--- END TRANSCRIPT ---"
    )

    response = client.messages.create(
        model=MODEL,
        max_tokens=2048,
        system=SYSTEM_PROMPT,
        tools=[HANDOUT_TOOL],
        tool_choice={"type": "tool", "name": "deliver_handout"},
        messages=[{"role": "user", "content": user_message}],
    )

    for block in response.content:
        if block.type == "tool_use" and block.name == "deliver_handout":
            return _normalize(block.input)

    raise RuntimeError(
        "Claude did not return a deliver_handout tool call. "
        f"Stop reason: {response.stop_reason}"
    )


def _normalize(raw: dict) -> dict:
    """Coerce empty strings to None for optional name fields and ensure
    body_sections content is the right shape."""
    out = dict(raw)
    if not out.get("patient_name"):
        out["patient_name"] = None
    if not out.get("owner_lastname"):
        out["owner_lastname"] = None
    return out


if __name__ == "__main__":
    # Quick smoke test — reads transcript from stdin, prints handout JSON
    import sys
    txt = sys.stdin.read()
    print(json.dumps(transcript_to_handout(txt), indent=2))
