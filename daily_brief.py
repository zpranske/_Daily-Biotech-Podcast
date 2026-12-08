import feedparser
import requests
from bs4 import BeautifulSoup
import anthropic
import os
import datetime
import re

import config

# --- CONFIGURATION ---
# Text steps (script, summary, phonetic rewrite) run on Claude (Anthropic);
# audio synthesis runs on ElevenLabs. No OpenAI dependency anymore.
ANTHROPIC_API_KEY = os.environ["ANTHROPIC_API_KEY"]
ELEVENLABS_API_KEY = os.environ["ELEVENLABS_API_KEY"]

# ElevenLabs multi-speaker audio endpoint (renders the two-host dialogue).
ELEVEN_TTD_URL = "https://api.elevenlabs.io/v1/text-to-dialogue"
TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

RSS_URL = "https://www.fiercebiotech.com/rss/biotech/xml"

# Prompts live in plain-text files under prompts/ so they can be edited
# without touching this script.
PROMPTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prompts")

# Permanent, git-committed archive of every generated episode (full transcripts).
# Kept as a human-readable record; it is NO LONGER the context window.
ARCHIVE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "archive")

# Git-committed folder of condensed ~100-word "context_summary" notes, one per
# episode. The workflow checks the repo out fresh each run, so these summaries
# are already on disk and act as the lightweight "context window" fed to the
# script model — far cheaper than re-feeding whole transcripts.
SUMMARIES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "summaries")

# Beta-testing mode: write and send the script only. Skips the phonetic rewrite,
# TTS, and archive, so test runs don't affect the context window or dedupe.
SCRIPT_ONLY = os.environ.get("SCRIPT_ONLY", "").lower() in ("1", "true", "yes")

# No-audio mode: do everything EXCEPT the ElevenLabs synthesis — write the
# script, send the transcript, and commit the archive + context summary (so the
# context window and URL dedupe advance normally). Meant for read-only mornings,
# and the pipeline also falls back to this behaviour automatically if a render
# fails (e.g. out of ElevenLabs credits). SCRIPT_ONLY takes precedence over this.
NO_AUDIO = os.environ.get("NO_AUDIO", "").lower() in ("1", "true", "yes")

anthropic_client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)


def load_prompt(filename):
    """Loads a prompt's text from the prompts/ directory."""
    with open(os.path.join(PROMPTS_DIR, filename), "r", encoding="utf-8") as f:
        return f.read()


def load_recent_summaries(n=config.CONTEXT_WINDOW_EPISODES):
    """Reads the most recent n daily context summaries.

    Returns a list of dicts (oldest first): {"date", "sources", "summary"}.
    A missing/empty summaries folder just yields an empty list, so the first
    runs after switching over (before any summaries exist) work fine.
    """
    if n <= 0 or not os.path.isdir(SUMMARIES_DIR):
        return []

    files = sorted(f for f in os.listdir(SUMMARIES_DIR) if f.endswith(".md"))
    episodes = []
    for filename in files[-n:]:
        with open(os.path.join(SUMMARIES_DIR, filename), "r", encoding="utf-8") as f:
            content = f.read()

        # Format written by save_context_summary(): a "## Sources" block of
        # "- Title | URL" lines, then a "## Summary" block.
        if "## Summary" in content:
            header, summary = content.split("## Summary", 1)
        else:
            header, summary = content, ""

        sources = []
        for line in header.splitlines():
            line = line.strip()
            if line.startswith("- ") and " | " in line:
                _, url = line[2:].rsplit(" | ", 1)
                sources.append(url.strip())

        episodes.append({
            "date": filename[:-3],  # strip ".md"
            "sources": sources,
            "summary": summary.strip(),
        })

    return episodes


def recent_source_urls(episodes):
    """Flat set of every source URL covered across the given episodes."""
    return {url for ep in episodes for url in ep["sources"]}


def build_recent_context(episodes):
    """Builds the 'recent coverage' block injected into the script prompt."""
    if not episodes:
        return ""
    return "\n\n".join(
        f"--- EPISODE {ep['date']} ---\n{ep['summary']}" for ep in episodes
    )


def save_archive(date, sources, transcript):
    """Writes a permanent, git-committable record of one episode.

    `sources` is a list of (title, url) tuples for the articles actually used.
    """
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    lines = [f"# Daily Biotech Brief — {date}", "", "## Sources", ""]
    lines += [f"- {title} | {url}" for title, url in sources]
    lines += ["", "## Transcript", "", transcript, ""]

    path = os.path.join(ARCHIVE_DIR, f"{date}.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"Archived episode to {path}")
    return path


def save_context_summary(date, sources, summary):
    """Writes the condensed context_summary record for one episode.

    Same shape as save_archive (a "## Sources" block, then a "## Summary"
    block), so load_recent_summaries can parse it and still dedupe by URL.
    """
    os.makedirs(SUMMARIES_DIR, exist_ok=True)
    lines = [f"# Context Summary — {date}", "", "## Sources", ""]
    lines += [f"- {title} | {url}" for title, url in sources]
    lines += ["", "## Summary", "", summary, ""]

    path = os.path.join(SUMMARIES_DIR, f"{date}.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"Saved context summary to {path}")
    return path

def get_latest_articles_from_rss():
    """Fetches the latest articles directly from the RSS feed."""
    print(f"Fetching news from {RSS_URL}...")
    feed = feedparser.parse(RSS_URL)
    
    if not feed.entries:
        print("Error: No entries found in RSS feed.")
        return []
    
    articles = []
    print(f"Found {len(feed.entries)} entries. Grabbing top 20...")

    for entry in feed.entries[:20]:
        print(f" - Found: {entry.title}")
        articles.append({"title": entry.title, "url": entry.link})

    return articles

def scrape_article_text(url):
    """Visits the link and scrapes the body text."""
    try:
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
        }
        response = requests.get(url, headers=headers, timeout=10)
        soup = BeautifulSoup(response.content, "html.parser")
        
        paragraphs = soup.find_all('p')
        text = " ".join([p.get_text() for p in paragraphs])
        
        if len(text) < 200: 
            return ""
            
        return text[:3000] 
    except Exception as e:
        print(f"Error scraping {url}: {e}")
        return ""

def generate_clean_script(raw_text, recent_context=""):
    """Generates the readable text script for the user.

    `recent_context` is the transcripts of the last few episodes (see
    build_recent_context). When present, it's handed to the model so it can
    avoid repeating stories and connect today's news to running themes.
    """
    if not raw_text.strip():
        return "No news found today."

    neuro_prompt = load_prompt("neuro_prompt.txt")

    # Claude takes instructions in a top-level `system` parameter (a list of
    # text blocks), not as "system" messages in the conversation. The persona
    # prompt goes first; the recent-coverage context (if any) follows it.
    system_blocks = [{"type": "text", "text": neuro_prompt}]

    if recent_context:
        system_blocks.append({
            "type": "text",
            "text": (
                "RECENT COVERAGE CONTEXT — below are condensed summaries of the last "
                "few episodes, oldest first. The listener has already heard these.\n"
                "Use them to:\n"
                "1. Avoid repeating stories. If today's articles overlap with something "
                "already covered, only bring it up if there's a genuinely new "
                "development, and make clear what's changed.\n"
                "2. Surface running threads. Connect today's headlines to ongoing "
                "storylines so recent news lands in the context of what else has been "
                "happening recently.\n"
                "Do NOT recap these prior episodes — reference them only where it adds "
                "context to today's news.\n\n"
                + recent_context
            ),
        })

    response = anthropic_client.beta.messages.create(
        model=config.SCRIPT_MODEL,
        # Must cover reasoning tokens + the script — see config.SCRIPT_MAX_TOKENS.
        max_tokens=config.SCRIPT_MAX_TOKENS,
        output_config={"effort": config.SCRIPT_EFFORT},
        # If a safety classifier ever declines, transparently retry on another
        # Claude model instead of failing the run. Remove `betas`/`fallbacks`
        # (and switch to anthropic_client.messages.create) if you don't want it.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        system=system_blocks,
        messages=[
            {
                "role": "user",
                "content": f"Here is the raw text from today's top articles:\n\n{raw_text}",
            }
        ],
    )

    # Log usage + stop reason so cost and truncation are visible in the run log.
    usage = response.usage
    print(
        f"Claude usage — stop_reason={response.stop_reason}, "
        f"input={usage.input_tokens} tok, output={usage.output_tokens} tok"
    )

    if response.stop_reason == "refusal":
        detail = getattr(response.stop_details, "explanation", "") or ""
        print(f"⚠️  Claude declined to generate the script. {detail}")
        return "The script could not be generated today (model declined the request)."

    # The response is a list of content blocks; grab the text ones (adaptive
    # thinking may also emit empty `thinking` blocks, which we skip).
    script = "".join(block.text for block in response.content if block.type == "text")

    # Guard: if the response was truncated mid-reasoning (stop_reason "max_tokens")
    # there may be no visible script text. Don't silently write/send an empty file.
    if not script.strip():
        print(
            "⚠️  Claude returned no script text "
            f"(stop_reason={response.stop_reason}). "
            "Raise config.SCRIPT_MAX_TOKENS or lower config.SCRIPT_EFFORT."
        )
        return (
            "Script generation returned no text this run "
            f"(stop_reason={response.stop_reason}). "
            "This usually means max_tokens was exhausted by reasoning — "
            "raise SCRIPT_MAX_TOKENS or lower SCRIPT_EFFORT."
        )

    return script


def generate_context_summary(clean_script):
    """Condenses ONE day's script into a ~100-word topic summary.

    Saved to SUMMARIES_DIR and used as lightweight 'recent coverage' context on
    future runs, instead of re-feeding whole transcripts. Runs on a cheap Claude
    model with thinking off — it's a trivial extraction task.
    """
    if not clean_script.strip():
        return ""

    summary_prompt = load_prompt("summary_prompt.txt")

    response = anthropic_client.messages.create(
        model=config.SUMMARY_MODEL,
        max_tokens=512,
        thinking={"type": "disabled"},  # trivial task — keep it cheap + fast
        output_config={"effort": "low"},
        system=summary_prompt,
        messages=[{"role": "user", "content": clean_script}],
    )

    return "".join(block.text for block in response.content if block.type == "text").strip()

def optimize_script_for_audio(script_text):
    """Rewrites acronyms phonetically so TTS pronounces them correctly.

    Runs on the labelled dialogue script, so it must leave the HOST:/EXPERT:
    turn labels untouched (parse_dialogue relies on them afterward).
    """
    print("Optimizing script for TTS pronunciation...")

    system_prompt = load_prompt("abbreviation_prompt.txt") + (
        "\n\nIMPORTANT: The script is a two-speaker dialogue. Preserve every "
        "'HOST:' and 'EXPERT:' speaker label exactly as written, each at the "
        "start of its own line. Do not add, remove, rename, merge, or move "
        "these labels, and do not change the order of turns."
    )

    # This is only a pronunciation polish step. If it fails for any reason, fall
    # back to the original (correctly labelled) script so the run still produces
    # audio rather than crashing after the billed script + summary steps.
    try:
        response = anthropic_client.messages.create(
            model=config.ABBREVIATION_MODEL,
            max_tokens=config.ABBREVIATION_MAX_TOKENS,
            thinking={"type": "disabled"},  # light rewrite — keep it cheap + fast
            output_config={"effort": "low"},
            system=system_prompt,
            messages=[{"role": "user", "content": script_text}],
        )
        rewritten = "".join(
            block.text for block in response.content if block.type == "text"
        ).strip()
        if not rewritten:
            print("⚠️  Phonetic rewrite came back empty; using the original script.")
            return script_text
        return rewritten
    except Exception as exc:  # noqa: BLE001 — don't let a polish step kill the run
        print(f"⚠️  Phonetic rewrite failed ({exc}); using the original script.")
        return script_text


# Matches a speaker label (HOST:/EXPERT:) at the start of a line.
_SPEAKER_RE = re.compile(r"^[ \t]*(HOST|EXPERT)[ \t]*:[ \t]*", re.IGNORECASE | re.MULTILINE)


def parse_dialogue(script):
    """Splits a labelled script into ordered turns [{"speaker", "text"}].

    Speakers are tagged HOST:/EXPERT: at the start of a line. If no labels are
    found, the whole script becomes a single HOST turn so audio still renders.
    """
    matches = list(_SPEAKER_RE.finditer(script))
    if not matches:
        text = script.strip()
        return [{"speaker": "HOST", "text": text}] if text else []

    turns = []
    for i, m in enumerate(matches):
        speaker = m.group(1).upper()
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(script)
        text = script[start:end].strip()
        if text:
            turns.append({"speaker": speaker, "text": text})
    return turns


def strip_speaker_labels(script):
    """Removes the HOST:/EXPERT: turn labels for a clean human-readable transcript."""
    return _SPEAKER_RE.sub("", script)


def _split_long_text(text, budget):
    """Splits a single turn's text into <=budget pieces at whitespace."""
    if len(text) <= budget:
        return [text]
    pieces = []
    remaining = text.strip()
    while len(remaining) > budget:
        cut = remaining.rfind(" ", 0, budget)
        if cut <= 0:
            cut = budget  # no space found; hard cut
        pieces.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()
    if remaining:
        pieces.append(remaining)
    return pieces


def _batch_inputs(inputs, budget):
    """Groups {text, voice_id} inputs into batches under `budget` total chars."""
    batches, current, current_len = [], [], 0
    for item in inputs:
        tlen = len(item["text"])
        if current and current_len + tlen > budget:
            batches.append(current)
            current, current_len = [], 0
        current.append(item)
        current_len += tlen
    if current:
        batches.append(current)
    return batches


def render_dialogue_audio(script):
    """Renders the labelled two-host script to one MP3 via ElevenLabs.

    Parses the script into turns, maps each speaker to a voice id, batches the
    turns under the per-request character budget, calls the Text-to-Dialogue
    endpoint, and stitches the returned MP3 segments. Returns the file path, or
    None if nothing could be synthesized.
    """
    turns = parse_dialogue(script)
    if not turns:
        print("⚠️  No dialogue turns parsed; skipping audio.")
        return None

    missing = sorted({t["speaker"] for t in turns} - set(config.SPEAKER_VOICES))
    if missing:
        print(f"⚠️  No voice id configured for speaker(s): {', '.join(missing)}")

    # Build the flat inputs list (splitting any over-long turn), preserving order.
    inputs = []
    fallback_voice = config.SPEAKER_VOICES.get("HOST")
    for turn in turns:
        voice_id = config.SPEAKER_VOICES.get(turn["speaker"], fallback_voice)
        for piece in _split_long_text(turn["text"], config.DIALOGUE_CHAR_BUDGET):
            inputs.append({"text": piece, "voice_id": voice_id})

    batches = _batch_inputs(inputs, config.DIALOGUE_CHAR_BUDGET)
    headers = {
        "xi-api-key": ELEVENLABS_API_KEY,
        "Content-Type": "application/json",
        "Accept": "audio/mpeg",
    }
    params = {"output_format": config.ELEVEN_OUTPUT_FORMAT}

    output_filename = "daily_update.mp3"
    prior_request_ids = []
    wrote_any = False

    # Optional top-level voice settings (stability dials expressiveness down).
    settings = {}
    if getattr(config, "ELEVEN_STABILITY", None) is not None:
        settings["stability"] = config.ELEVEN_STABILITY

    with open(output_filename, "wb") as f:
        for i, batch in enumerate(batches):
            body = {"inputs": batch, "model_id": config.ELEVEN_MODEL}
            if settings:
                body["settings"] = settings
            if prior_request_ids:
                # Carry recent request ids so prosody stays continuous across batches.
                body["previous_request_ids"] = prior_request_ids[-3:]

            chars = sum(len(b["text"]) for b in batch)
            print(f"Synthesizing dialogue batch {i + 1}/{len(batches)} ({chars} chars)...")
            try:
                r = requests.post(
                    ELEVEN_TTD_URL, headers=headers, params=params, json=body, timeout=120
                )
            except Exception as e:
                print(f"❌ Error on batch {i + 1}: {e}")
                continue

            if r.status_code != 200:
                print(f"❌ ElevenLabs failed (batch {i + 1}): {r.status_code} {r.text[:500]}")
                continue

            # Strip each segment's ID3 tag + Xing/Info header frame so the stitched
            # file is one continuous CBR stream (mid-stream headers break seeking).
            frames = _strip_mp3_headers(r.content)
            if not frames:
                print(f"⚠️  Batch {i + 1} returned no decodable audio; skipping.")
                continue
            f.write(frames)
            wrote_any = True
            rid = r.headers.get("request-id")
            if rid:
                prior_request_ids.append(rid)

    if not wrote_any:
        print("⚠️  No audio was generated.")
        return None

    _append_trailing_silence(
        output_filename, getattr(config, "ELEVEN_TRAILING_SILENCE_SECONDS", 0)
    )
    return output_filename


# --- MP3 stream helpers (keep the stitched file a clean, seekable CBR stream) ---
# MPEG-1 Layer III header lookup tables.
_MP3_BITRATES_KBPS = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0]
_MP3_SAMPLERATES_HZ = [44100, 48000, 32000, 0]


def _parse_mp3_frame(b, off):
    """Parses an MPEG-1 Layer III frame header at `off`; returns None if it isn't one."""
    if off + 4 > len(b) or b[off] != 0xFF or (b[off + 1] & 0xE0) != 0xE0:
        return None
    version_id = (b[off + 1] >> 3) & 0x03    # 0b11 = MPEG-1
    layer = (b[off + 1] >> 1) & 0x03         # 0b01 = Layer III
    bitrate = _MP3_BITRATES_KBPS[(b[off + 2] >> 4) & 0x0F] * 1000
    samplerate = _MP3_SAMPLERATES_HZ[(b[off + 2] >> 2) & 0x03]
    padding = (b[off + 2] >> 1) & 0x01
    channel_mode = (b[off + 3] >> 6) & 0x03  # 0b11 = mono
    if version_id != 0b11 or layer != 0b01 or not bitrate or not samplerate:
        return None
    return {
        "header": b[off:off + 4],
        "bitrate": bitrate,
        "samplerate": samplerate,
        "channel_mode": channel_mode,
        "frame_len": (144 * bitrate) // samplerate + padding,
    }


def _find_first_frame(b, start=0):
    """Returns the offset of the first valid MP3 frame at/after `start`, or -1."""
    i = b.find(b"\xff", start)
    while i != -1:
        if (i + 1 < len(b)) and (b[i + 1] & 0xE0) == 0xE0 and _parse_mp3_frame(b, i):
            return i
        i = b.find(b"\xff", i + 1)
    return -1


def _is_xing_info_frame(b, off, frame):
    """True if the frame at `off` carries a Xing/Info/VBRI tag (metadata, not audio)."""
    side_info = 17 if frame["channel_mode"] == 0b11 else 32  # MPEG-1 side-info size
    if b[off + 4 + side_info:off + 4 + side_info + 4] in (b"Xing", b"Info"):
        return True
    return b[off + 4 + 32:off + 4 + 36] == b"VBRI"


def _strip_mp3_headers(segment):
    """Returns just the audio frames of one ElevenLabs MP3 segment.

    Each batch comes back as a standalone MP3 with its own ID3v2 tag and a leading
    Xing/Info metadata frame. Concatenating whole segments embeds a metadata header
    mid-stream for every batch, and the first one describes only batch 1 — which
    breaks a player's time->byte seek math (the scrubber and the audio disagree,
    and pause/resume jumps). Dropping the ID3 tag and the metadata frame from each
    segment leaves one continuous CBR stream that seeks linearly.
    """
    i = 0
    # Skip a leading ID3v2 tag (10-byte header + syncsafe size + optional footer).
    if segment[:3] == b"ID3" and len(segment) >= 10:
        size = (segment[6] << 21) | (segment[7] << 14) | (segment[8] << 7) | segment[9]
        footer = 10 if (segment[5] & 0x10) else 0
        i = 10 + size + footer
    i = _find_first_frame(segment, i)
    if i == -1:
        return b""
    frame = _parse_mp3_frame(segment, i)
    if frame and _is_xing_info_frame(segment, i, frame):
        i += frame["frame_len"]  # drop the metadata-only frame
    return segment[i:]


def _append_trailing_silence(path, seconds):
    """Appends `seconds` of silence to an MP3 by writing matching silent frames.

    ElevenLabs has no trailing-silence parameter and eleven_v4 ignores <break>
    tags, so we synthesize the silence ourselves: reuse the stream's own first
    frame header (same bitrate, sample rate, and channel mode) and append
    constant-length frames whose body is all zeros, which decode as silence.
    Needs no extra audio dependencies.
    """
    if not seconds or seconds <= 0:
        return
    try:
        with open(path, "rb") as f:
            data = f.read()
        i = _find_first_frame(data)
        frame = _parse_mp3_frame(data, i) if i != -1 else None
        if not frame:
            print("⚠️  No MP3 frame header found; skipping trailing silence.")
            return
        h = frame["header"]
        # Clear the padding bit so every appended frame is the same length.
        header = bytes([h[0], h[1], h[2] & ~0x02, h[3]])
        frame_len = (144 * frame["bitrate"]) // frame["samplerate"]
        silent_frame = header + b"\x00" * (frame_len - 4)
        n_frames = int(round(seconds * frame["samplerate"] / 1152))  # MPEG-1 L3
        with open(path, "ab") as f:
            f.write(silent_frame * n_frames)
        print(f"Appended ~{seconds}s of trailing silence ({n_frames} frames).")
    except Exception as exc:  # noqa: BLE001 — never let a trailing tweak kill the run
        print(f"⚠️  Could not append trailing silence ({exc}); continuing.")

def send_via_telegram(audio_file, text_file):
    """Pushes the audio file AND the transcript to your phone."""
    url_audio = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendAudio"
    url_doc = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendDocument"
    
    print(f"Attempting to send to Chat ID: {TELEGRAM_CHAT_ID}")
    
    # 1. Send Audio (skipped in SCRIPT_ONLY mode)
    if audio_file:
        try:
            with open(audio_file, 'rb') as audio:
                payload = {'chat_id': TELEGRAM_CHAT_ID, 'title': f"Biotech Update {datetime.date.today()}"}
                files = {'audio': audio}
                r = requests.post(url_audio, data=payload, files=files, timeout=30)
                if r.status_code == 200:
                    print("✅ Audio sent successfully.")
                else:
                    print(f"❌ Audio failed: {r.text}")
        except Exception as e:
            print(f"❌ Error sending audio: {e}")

    # 2. Send Transcript
    try:
        with open(text_file, 'rb') as doc:
            if SCRIPT_ONLY:
                tag = "[BETA] "
            elif audio_file is None:
                tag = "[TEXT-ONLY] "  # NO_AUDIO mode, or an audio render that failed
            else:
                tag = ""
            caption = f"{tag}Transcript {datetime.date.today()}"
            payload = {'chat_id': TELEGRAM_CHAT_ID, 'caption': caption}
            files = {'document': doc}
            r = requests.post(url_doc, data=payload, files=files, timeout=30)
            if r.status_code == 200:
                print("✅ Transcript sent successfully.")
            else:
                print(f"❌ Transcript failed: {r.text}")
    except Exception as e:
        print(f"❌ Error sending transcript: {e}")

def main():
    # 1. Get articles (title + url)
    articles = get_latest_articles_from_rss()
    if not articles:
        print("No articles found. Exiting.")
        return

    # 1b. Load recent summaries — used both as generation context and to skip
    #     articles we've already covered.
    recent_episodes = load_recent_summaries()
    seen_urls = recent_source_urls(recent_episodes)
    if seen_urls:
        before = len(articles)
        articles = [a for a in articles if a["url"] not in seen_urls]
        print(f"Skipped {before - len(articles)} article(s) already covered in the "
              f"last {len(recent_episodes)} episode(s).")

    # 2. Scrape Text (tracking which sources actually made it in)
    full_content = ""
    scraped_sources = []
    print(f"Scraping {len(articles)} articles...")
    for article in articles:
        url = article["url"]
        print(f"Processing: {url}")
        text = scrape_article_text(url)
        if text:
            scraped_sources.append((article["title"], url))
            full_content += f"\n\n--- ARTICLE SOURCE: {url} ---\n{text}"

    if not full_content.strip():
        print("Scraped content is empty. Stopping.")
        return

    # 3. Generate CLEAN Script (For Humans), grounded in recent coverage
    print("Generating clean script...")
    recent_context = build_recent_context(recent_episodes)
    clean_script = generate_clean_script(full_content, recent_context)

    # Save Readable Transcript (speaker labels stripped for the delivered file).
    transcript_filename = "daily_brief.txt"
    with open(transcript_filename, "w", encoding="utf-8") as f:
        f.write(strip_speaker_labels(clean_script))
    print("Clean transcript saved.")

    if SCRIPT_ONLY:
        print("SCRIPT_ONLY mode: skipping archive, TTS, and audio.")
        send_via_telegram(None, transcript_filename)
        print("Done!")
        return

    # 3b. Write the permanent archive record (committed by the workflow).
    today = datetime.date.today().isoformat()
    save_archive(today, scraped_sources, clean_script)

    # 3c. Condense today's script into a context_summary for future runs.
    print("Generating context summary...")
    summary = generate_context_summary(clean_script)
    if summary:
        save_context_summary(today, scraped_sources, summary)
    else:
        print("⚠️  Empty context summary; skipping save.")

    # 4. Audio — unless we're skipping it. NO_AUDIO is the deliberate read-only
    #    mode; the same text-only path also catches an ElevenLabs failure below,
    #    so a run out of credits still delivers the transcript (archive + summary
    #    above are already committed).
    audio_path = None
    if NO_AUDIO:
        print("NO_AUDIO mode: skipping the phonetic rewrite and ElevenLabs "
              "synthesis; delivering the transcript only.")
    else:
        # 4a. PHONETIC Script (For Robots), labels preserved.
        audio_script = optimize_script_for_audio(clean_script)
        # 4b. Render two-host audio via ElevenLabs Text-to-Dialogue.
        print("Synthesizing audio...")
        audio_path = render_dialogue_audio(audio_script)
        if audio_path is None:
            print("⚠️  Audio synthesis produced nothing (ElevenLabs error or out "
                  "of credits?). Falling back to text-only delivery.")

    # 5. Send: the transcript always, plus the audio when we have it.
    print("Sending to Telegram...")
    send_via_telegram(audio_path, transcript_filename)
    print("Done!")

if __name__ == "__main__":
    main()












