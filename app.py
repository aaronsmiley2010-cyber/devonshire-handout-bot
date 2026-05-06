"""
Devonshire Handout Bot — Flask app for Heroku.

Flow:
  1. User uploads audio (or text) to a Slack channel.
  2. User @mentions the bot in the same message or thread.
  3. Bot fetches the file's transcript, sends it to Claude to extract
     structured handout content, renders a PDF (Design A — editorial
     style, "By Aaron Smiley, DVM, Devonshire Veterinary Clinic").
  4. Bot DMs Dr. Smiley with the draft PDF + Approve / Regenerate buttons.
  5. Approve → bot shares the PDF to the original thread.
     Regenerate → bot re-runs Claude on the same transcript and replaces
     the draft.

Endpoints:
  POST /slack/events       — Slack Events API (app_mention, url_verification)
  POST /slack/interactions — Slack interactivity (button clicks)
  GET  /healthz            — health check for Heroku

Background work runs in daemon threads (we always ack Slack inside the
3-second window first).
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import traceback
from typing import Any

from flask import Flask, jsonify, request
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
from slack_sdk.signature import SignatureVerifier

from claude_client import transcript_to_handout
from handout_renderer import render_handout
from slack_helpers import (
    TranscriptUnavailable,
    get_transcript_from_file,
    share_file_to_channel,
    upload_pdf_to_user,
)
from state import Draft, store

# ---------- Setup ----------------------------------------------------------

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("handout-bot")

app = Flask(__name__)

SLACK_BOT_TOKEN = os.environ["SLACK_BOT_TOKEN"]
SLACK_SIGNING_SECRET = os.environ["SLACK_SIGNING_SECRET"]
REVIEW_USER_ID = os.environ["DR_SMILEY_SLACK_USER_ID"]

slack = WebClient(token=SLACK_BOT_TOKEN)
verifier = SignatureVerifier(signing_secret=SLACK_SIGNING_SECRET)

# Tracks event_ids we've already processed — Slack retries aggressively
# on slow webhooks, and re-processing would duplicate the DM.
_seen_events: set[str] = set()
_seen_events_lock = threading.Lock()


# ---------- Health check ---------------------------------------------------


@app.get("/healthz")
def healthz():
    return jsonify(status="ok"), 200


# ---------- Slack Events API ----------------------------------------------


@app.post("/slack/events")
def slack_events():
    if not verifier.is_valid_request(request.get_data(), request.headers):
        log.warning("Bad Slack signature on /events")
        return "invalid signature", 401

    payload = request.get_json(force=True, silent=True) or {}

    # URL verification handshake — Slack sends this when you save the
    # endpoint in the app config.
    if payload.get("type") == "url_verification":
        return jsonify(challenge=payload["challenge"]), 200

    # De-dupe retries
    event_id = payload.get("event_id")
    if event_id:
        with _seen_events_lock:
            if event_id in _seen_events:
                return "", 200
            _seen_events.add(event_id)
            # Trim memory periodically — events older than ~24h are
            # never retried by Slack.
            if len(_seen_events) > 5000:
                _seen_events.clear()

    event = payload.get("event") or {}
    if event.get("type") == "app_mention":
        # Spawn the slow work in a daemon thread; ack Slack now.
        threading.Thread(
            target=_safe_handle_mention,
            args=(event,),
            daemon=True,
        ).start()

    return "", 200


def _safe_handle_mention(event: dict[str, Any]) -> None:
    try:
        _handle_mention(event)
    except Exception:
        log.error("Unhandled error in _handle_mention:\n%s", traceback.format_exc())
        # Best-effort apology to the channel
        try:
            slack.chat_postMessage(
                channel=event["channel"],
                thread_ts=event.get("thread_ts") or event.get("ts"),
                text=(
                    "Something went wrong generating that handout. "
                    "Take a peek at the bot logs in Heroku."
                ),
            )
        except SlackApiError:
            pass


def _handle_mention(event: dict[str, Any]) -> None:
    channel = event["channel"]
    requesting_user = event["user"]
    msg_ts = event["ts"]
    thread_ts = event.get("thread_ts") or msg_ts

    # Find a file we can transcribe — either on the @mention message itself
    # or the parent message of the thread.
    file_obj = _locate_file(event, channel, thread_ts)
    if not file_obj:
        slack.chat_postMessage(
            channel=channel,
            thread_ts=thread_ts,
            text=(
                "I don't see an audio clip or transcript file to work from. "
                "Upload an audio recording (or .txt/.docx transcript) and "
                "@mention me in the same message or thread."
            ),
        )
        return

    file_id = file_obj["id"]
    log.info("Processing file %s for user %s", file_id, requesting_user)

    # Reaction emoji = lightweight progress indicator
    _safe_react(channel, msg_ts, "writing_hand")

    try:
        transcript = get_transcript_from_file(slack, file_id)
    except TranscriptUnavailable as exc:
        slack.chat_postMessage(
            channel=channel,
            thread_ts=thread_ts,
            text=str(exc),
        )
        _safe_unreact(channel, msg_ts, "writing_hand")
        return

    if len(transcript.strip()) < 50:
        slack.chat_postMessage(
            channel=channel,
            thread_ts=thread_ts,
            text=(
                "That transcript looks too short to build a handout from "
                "(under 50 characters). Try a longer recording."
            ),
        )
        _safe_unreact(channel, msg_ts, "writing_hand")
        return

    # Generate the handout via Claude, render PDF
    draft = _build_and_send_draft(
        transcript=transcript,
        origin_channel=channel,
        origin_thread_ts=thread_ts,
        requesting_user=requesting_user,
    )

    _safe_unreact(channel, msg_ts, "writing_hand")
    _safe_react(channel, msg_ts, "white_check_mark")

    # Acknowledge in the original channel
    slack.chat_postMessage(
        channel=channel,
        thread_ts=thread_ts,
        text=(
            f"Drafted a handout for *{draft.handout.get('patient_name') or 'this patient'}* — "
            f"sent to <@{REVIEW_USER_ID}> for review."
        ),
    )


def _locate_file(event: dict, channel: str, thread_ts: str) -> dict | None:
    """Look for a file we can use as the transcript source.

    Order of search:
      1. Files attached to the @mention message itself
      2. Files attached to the thread's parent message
      3. The most recent file in the thread (excluding the bot)
    """
    files = event.get("files") or []
    if files:
        return files[0]

    # Pull the thread parent
    try:
        parent = slack.conversations_replies(
            channel=channel, ts=thread_ts, limit=1
        )["messages"][0]
        if parent.get("files"):
            return parent["files"][0]
    except SlackApiError as e:
        log.warning("conversations_replies failed: %s", e)

    # Walk the recent thread for any file
    try:
        replies = slack.conversations_replies(
            channel=channel, ts=thread_ts, limit=20
        )["messages"]
        for msg in reversed(replies):
            if msg.get("bot_id"):
                continue
            if msg.get("files"):
                return msg["files"][0]
    except SlackApiError as e:
        log.warning("Thread file scan failed: %s", e)

    return None


def _build_and_send_draft(
    *,
    transcript: str,
    origin_channel: str,
    origin_thread_ts: str | None,
    requesting_user: str,
) -> Draft:
    """Run Claude → render PDF → DM Dr. Smiley with Approve/Regen buttons."""
    handout = transcript_to_handout(transcript)
    pdf_bytes = render_handout(handout)

    pet = handout.get("patient_name") or "patient"
    family = handout.get("owner_lastname")
    filename = _safe_filename(
        f"handout_{pet}{'_' + family if family else ''}.pdf"
    )

    # Save the draft state first so we have a draft_id for the buttons
    draft = store.create(
        transcript=transcript,
        handout=handout,
        origin_channel=origin_channel,
        origin_thread_ts=origin_thread_ts,
        requesting_user=requesting_user,
        review_user=REVIEW_USER_ID,
    )

    # Upload PDF to Dr. Smiley's DM, then post the action buttons
    initial_comment = (
        f"Draft handout for *{pet}* "
        f"{f'({family} family) ' if family else ''}"
        f"— review and approve or regenerate."
    )
    upload = upload_pdf_to_user(
        slack,
        user_id=REVIEW_USER_ID,
        pdf_bytes=pdf_bytes,
        filename=filename,
        initial_comment=initial_comment,
        blocks=_action_blocks(draft.draft_id),
    )

    # Capture the file_id so Approve can share the same PDF to the channel
    files_in_upload = upload.get("files") or upload.get("file") or []
    if isinstance(files_in_upload, dict):
        files_in_upload = [files_in_upload]
    if files_in_upload:
        store.update(draft.draft_id, pdf_file_id=files_in_upload[0]["id"])

    log.info(
        "Draft %s sent to %s (origin %s/%s)",
        draft.draft_id, REVIEW_USER_ID, origin_channel, origin_thread_ts,
    )
    return draft


def _action_blocks(draft_id: str) -> list[dict]:
    return [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    "*Review the draft above.* If it's good, hit Approve "
                    "and I'll post it to the original thread. If you want "
                    "another pass, hit Regenerate."
                ),
            },
        },
        {
            "type": "actions",
            "block_id": f"handout_actions_{draft_id}",
            "elements": [
                {
                    "type": "button",
                    "style": "primary",
                    "text": {"type": "plain_text", "text": "Approve & post"},
                    "action_id": "handout_approve",
                    "value": draft_id,
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Regenerate"},
                    "action_id": "handout_regenerate",
                    "value": draft_id,
                },
                {
                    "type": "button",
                    "style": "danger",
                    "text": {"type": "plain_text", "text": "Discard"},
                    "action_id": "handout_discard",
                    "value": draft_id,
                },
            ],
        },
    ]


# ---------- Slack interactivity (button clicks) ---------------------------


@app.post("/slack/interactions")
def slack_interactions():
    if not verifier.is_valid_request(request.get_data(), request.headers):
        log.warning("Bad Slack signature on /interactions")
        return "invalid signature", 401

    raw = request.form.get("payload")
    if not raw:
        return "missing payload", 400
    payload = json.loads(raw)

    if payload.get("type") != "block_actions":
        return "", 200

    actions = payload.get("actions") or []
    if not actions:
        return "", 200
    action = actions[0]
    action_id = action.get("action_id")
    draft_id = action.get("value")

    user_id = payload["user"]["id"]
    response_url = payload["response_url"]

    threading.Thread(
        target=_safe_handle_action,
        args=(action_id, draft_id, user_id, response_url),
        daemon=True,
    ).start()

    return "", 200


def _safe_handle_action(action_id, draft_id, user_id, response_url):
    try:
        _handle_action(action_id, draft_id, user_id, response_url)
    except Exception:
        log.error("Action %s failed:\n%s", action_id, traceback.format_exc())
        _respond_to_url(
            response_url,
            "Something went wrong handling that. Check Heroku logs.",
            replace_original=False,
        )


def _handle_action(action_id, draft_id, user_id, response_url):
    draft = store.get(draft_id)
    if not draft:
        _respond_to_url(
            response_url,
            "I couldn't find that draft anymore — it may have expired. "
            "Re-@mention me on the original audio to start fresh.",
            replace_original=True,
        )
        return

    if action_id == "handout_approve":
        _approve(draft, response_url)
    elif action_id == "handout_regenerate":
        _regenerate(draft, response_url)
    elif action_id == "handout_discard":
        _discard(draft, response_url)
    else:
        log.warning("Unknown action_id: %s", action_id)


def _approve(draft: Draft, response_url: str) -> None:
    if not draft.pdf_file_id:
        _respond_to_url(
            response_url,
            "I don't have a PDF file ID for this draft — try Regenerate.",
            replace_original=False,
        )
        return

    pet = draft.handout.get("patient_name") or "this patient"
    share_file_to_channel(
        slack,
        file_id=draft.pdf_file_id,
        channel=draft.origin_channel,
        thread_ts=draft.origin_thread_ts,
        comment=(
            f"Final client handout for *{pet}*, approved by "
            f"<@{draft.review_user}>."
        ),
    )
    store.delete(draft.draft_id)
    _respond_to_url(
        response_url,
        f":white_check_mark: Approved and posted to the original thread.",
        replace_original=True,
    )


def _regenerate(draft: Draft, response_url: str) -> None:
    _respond_to_url(
        response_url,
        ":arrows_counterclockwise: Regenerating — give me a moment…",
        replace_original=True,
    )

    new_handout = transcript_to_handout(draft.transcript)
    new_pdf = render_handout(new_handout)

    pet = new_handout.get("patient_name") or "patient"
    family = new_handout.get("owner_lastname")
    filename = _safe_filename(
        f"handout_{pet}{'_' + family if family else ''}.pdf"
    )

    upload = upload_pdf_to_user(
        slack,
        user_id=draft.review_user,
        pdf_bytes=new_pdf,
        filename=filename,
        initial_comment=f"Regenerated draft for *{pet}*.",
        blocks=_action_blocks(draft.draft_id),
    )
    files_in_upload = upload.get("files") or upload.get("file") or []
    if isinstance(files_in_upload, dict):
        files_in_upload = [files_in_upload]
    new_file_id = files_in_upload[0]["id"] if files_in_upload else None

    store.update(
        draft.draft_id,
        handout=new_handout,
        pdf_file_id=new_file_id,
    )


def _discard(draft: Draft, response_url: str) -> None:
    store.delete(draft.draft_id)
    try:
        slack.chat_postMessage(
            channel=draft.origin_channel,
            thread_ts=draft.origin_thread_ts,
            text=(
                f"Draft handout was reviewed by <@{draft.review_user}> and "
                f"discarded — won't go to the client."
            ),
        )
    except SlackApiError:
        pass
    _respond_to_url(
        response_url,
        ":wastebasket: Discarded.",
        replace_original=True,
    )


# ---------- Small utilities ------------------------------------------------


def _respond_to_url(url: str, text: str, replace_original: bool) -> None:
    import requests
    try:
        requests.post(
            url,
            json={"text": text, "replace_original": replace_original},
            timeout=10,
        )
    except Exception as exc:
        log.warning("response_url POST failed: %s", exc)


def _safe_react(channel: str, ts: str, name: str) -> None:
    try:
        slack.reactions_add(channel=channel, timestamp=ts, name=name)
    except SlackApiError as e:
        if e.response.get("error") not in {"already_reacted", "no_reaction"}:
            log.debug("reaction add failed (%s): %s", name, e.response.get("error"))


def _safe_unreact(channel: str, ts: str, name: str) -> None:
    try:
        slack.reactions_remove(channel=channel, timestamp=ts, name=name)
    except SlackApiError:
        pass


def _safe_filename(name: str) -> str:
    """Strip path separators / weird chars; lowercase."""
    cleaned = "".join(
        c if (c.isalnum() or c in "._-") else "_"
        for c in name.lower()
    )
    return cleaned[:120] or "handout.pdf"


# ---------- Local dev ------------------------------------------------------


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=False)
