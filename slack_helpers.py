"""
Slack helpers — fetching the transcript out of an uploaded file,
and posting/sharing PDFs via the Slack Web API.

Supports three transcript sources, in order of preference:
  1. Slack auto-transcription (audio clips, m4a/mp3/wav, on paid plans)
  2. .txt or .vtt text uploads
  3. .docx uploads (extracted with python-docx)
"""

from __future__ import annotations

import io
import logging
import os
import re
from typing import Any

import requests
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

log = logging.getLogger(__name__)

AUDIO_MIMETYPES = {
    "audio/mpeg", "audio/mp4", "audio/m4a", "audio/x-m4a",
    "audio/wav", "audio/x-wav", "audio/webm", "audio/ogg",
}
TEXT_MIMETYPES = {"text/plain", "text/vtt"}
DOCX_MIMETYPES = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


class TranscriptUnavailable(Exception):
    """Raised when we can't extract a transcript from the uploaded file."""


def get_transcript_from_file(client: WebClient, file_id: str) -> str:
    """Pull the visit transcript out of a Slack file.

    Strategy:
      - For audio files, prefer Slack's auto-transcription (paid plans).
        First check the inline preview content; if it's truncated, fetch
        the VTT/subtitle URL and concatenate.
      - For text files (.txt, .vtt), download and return as-is (stripping
        VTT timestamps if present).
      - For .docx, download and extract paragraph text.
    """
    info = client.files_info(file=file_id)
    file_obj = info["file"]
    mimetype = file_obj.get("mimetype", "")
    log.info("Pulling transcript from file %s (mimetype=%s)", file_id, mimetype)

    # ---- Audio: Slack auto-transcription
    if mimetype in AUDIO_MIMETYPES or file_obj.get("subtype") == "audio":
        return _audio_transcript(file_obj)

    # ---- Plain text
    if mimetype in TEXT_MIMETYPES or file_obj.get("filetype") in {"text", "vtt"}:
        text = _download_private_file(file_obj)
        if file_obj.get("filetype") == "vtt" or mimetype == "text/vtt":
            return _strip_vtt_timestamps(text)
        return text

    # ---- Word docs
    if mimetype in DOCX_MIMETYPES or file_obj.get("filetype") == "docx":
        return _docx_transcript(file_obj)

    raise TranscriptUnavailable(
        f"File type '{mimetype}' isn't supported. "
        f"Upload an audio clip, .txt, .vtt, or .docx transcript."
    )


def _audio_transcript(file_obj: dict) -> str:
    transcription = file_obj.get("transcription") or {}
    status = transcription.get("status")

    if status != "complete":
        raise TranscriptUnavailable(
            "Slack hasn't finished transcribing this audio yet. "
            "Wait a minute and @mention me again."
        )

    # Try inline preview first — short clips will have the full text here
    preview = (transcription.get("preview") or {}).get("content")

    # Fall back to subtitles_url (full VTT) for longer recordings
    subtitles_url = file_obj.get("subtitles_url") or file_obj.get("vtt")

    if subtitles_url:
        try:
            text = _download_url(subtitles_url)
            if text:
                return _strip_vtt_timestamps(text)
        except Exception as exc:
            log.warning("Couldn't pull subtitles_url, falling back to preview: %s", exc)

    if preview:
        return preview

    raise TranscriptUnavailable(
        "Slack auto-transcription returned no text for this audio file. "
        "Make sure transcription is enabled on your workspace."
    )


def _docx_transcript(file_obj: dict) -> str:
    raw = _download_private_file(file_obj, as_bytes=True)
    try:
        from docx import Document  # python-docx
    except ImportError as exc:
        raise TranscriptUnavailable(
            "python-docx isn't installed — can't read .docx transcripts."
        ) from exc
    doc = Document(io.BytesIO(raw))
    return "\n".join(p.text for p in doc.paragraphs if p.text.strip())


def _download_private_file(file_obj: dict, as_bytes: bool = False):
    """Download a Slack-private file using the bot token for auth."""
    url = file_obj.get("url_private_download") or file_obj["url_private"]
    headers = {"Authorization": f"Bearer {os.environ['SLACK_BOT_TOKEN']}"}
    resp = requests.get(url, headers=headers, timeout=30)
    resp.raise_for_status()
    return resp.content if as_bytes else resp.text


def _download_url(url: str) -> str:
    """Slack subtitle URLs require the bot token like other private files."""
    headers = {"Authorization": f"Bearer {os.environ['SLACK_BOT_TOKEN']}"}
    resp = requests.get(url, headers=headers, timeout=30)
    resp.raise_for_status()
    return resp.text


def _strip_vtt_timestamps(text: str) -> str:
    """Strip WEBVTT headers, cue numbers, and timestamps from a VTT file,
    leaving just the spoken text in paragraph form."""
    lines = text.splitlines()
    cleaned: list[str] = []
    timestamp_re = re.compile(r"\d{2}:\d{2}:\d{2}\.\d+\s*-->\s*\d{2}:\d{2}:\d{2}\.\d+")
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if s == "WEBVTT" or s.startswith("NOTE "):
            continue
        if timestamp_re.search(s):
            continue
        if s.isdigit():  # cue number
            continue
        cleaned.append(s)
    return " ".join(cleaned)


# ---------- File upload helpers --------------------------------------------


def upload_pdf_to_user(
    client: WebClient,
    user_id: str,
    pdf_bytes: bytes,
    filename: str,
    initial_comment: str | None = None,
    blocks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Upload a PDF to a user's DM channel and return the upload response.

    Returns the response dict — callers can pull out files[0]['id'] for
    later sharing.
    """
    # Open a DM with the user
    im = client.conversations_open(users=user_id)
    channel_id = im["channel"]["id"]

    response = client.files_upload_v2(
        channel=channel_id,
        content=pdf_bytes,
        filename=filename,
        initial_comment=initial_comment or "",
    )

    # If we have buttons to attach, send a follow-up message in the DM
    # (files_upload_v2 doesn't accept blocks directly, so we post separately)
    if blocks:
        client.chat_postMessage(
            channel=channel_id,
            blocks=blocks,
            text="Review the draft handout above.",
        )

    return response


def share_file_to_channel(
    client: WebClient,
    file_id: str,
    channel: str,
    thread_ts: str | None = None,
    comment: str | None = None,
) -> None:
    """Share an already-uploaded file into a target channel/thread."""
    # files.remote.share isn't available for normal uploads; instead
    # we get the file's permalink and post it as a message — Slack
    # auto-unfurls the file into the channel.
    info = client.files_info(file=file_id)
    permalink = info["file"]["permalink"]

    text = comment or "Final client handout"
    client.chat_postMessage(
        channel=channel,
        thread_ts=thread_ts,
        text=f"{text}\n{permalink}",
        unfurl_links=True,
        unfurl_media=True,
    )
