"""
Model and voice configuration.

Change the models or TTS voice here — no need to touch daily_brief.py.
"""

# Model used to write the clean, human-readable podcast script (generate_clean_script).
# This step runs on Anthropic's Claude API — use a Claude model id here.
SCRIPT_MODEL = "claude-sonnet-5-5"

# Reasoning effort for the script model: low | medium | high | xhigh | max.
# Higher effort = more thorough analysis (and more cost/latency). "medium" is a
# good balance for creative writing; bump to "high" if you want sharper takes.
SCRIPT_EFFORT = "medium"

# Max tokens for the script response. IMPORTANT: on Claude this ceiling must
# cover BOTH the model's (billed, usually hidden) reasoning AND the visible
# script. A 1250-1750 word script is only ~2500 tokens, but higher SCRIPT_EFFORT
# spends more reasoning tokens — if this is too low, the response is truncated
# mid-reasoning and comes back with no script text at all. 12000 leaves ample
# headroom at "medium" effort. Lower effort is the main lever to cut cost here.
SCRIPT_MAX_TOKENS = 12000

# Model used to condense each day's script into a ~100-word "context_summary"
# (generate_context_summary). A trivial task, so we use the cheapest Claude model
# with thinking off — these summaries, not full transcripts, feed the context window.
SUMMARY_MODEL = "claude-haiku-5-5"

# Model used to rewrite acronyms/abbreviations phonetically for TTS (optimize_script_for_audio).
# Runs on Anthropic's Claude API — use a Claude model id here. It's a light
# rewrite task, so the cheap Haiku model with thinking off is plenty.
ABBREVIATION_MODEL = "claude-haiku-5-5"

# Max tokens for the phonetic rewrite. The output is roughly the same length as
# the input script (~1250-1750 words ≈ 2500-3500 tokens). Thinking is disabled
# for this step, so the ceiling only needs to cover the visible rewrite; 8000
# leaves ample headroom.
ABBREVIATION_MAX_TOKENS = 8000

# --- ElevenLabs Text-to-Dialogue (audio synthesis) ---
# The script is a two-host dialogue; each turn is labelled HOST: or EXPERT:
# (see prompts/neuro_prompt.txt). We render it with ElevenLabs' multi-speaker
# Text-to-Dialogue API, giving each host a different voice.

# ElevenLabs model id. eleven_v4 is the expressive, batch-friendly flagship
# (eleven_v4_turbo is real-time/WebSocket-oriented and not a fit for a batch render).
ELEVEN_MODEL = "eleven_v4"

# Output audio format (query param on the Text-to-Dialogue endpoint).
ELEVEN_OUTPUT_FORMAT = "mp3_44100_128"

# Voice id per speaker label. FILL THESE IN with voice ids from your ElevenLabs
# dashboard (Voices → a voice → "ID", or the Voice Library). The label on the
# left must match the labels the script uses (HOST / EXPERT).
SPEAKER_VOICES = {
    "HOST": "REPLACE_WITH_HOST_VOICE_ID",
    "EXPERT": "REPLACE_WITH_EXPERT_VOICE_ID",
}

# Text-to-Dialogue is most reliable at <= ~2000 characters per request, so we
# batch turns up to this many characters and stitch the audio. Keep below 2000.
DIALOGUE_CHAR_BUDGET = 1800

# Voice expressiveness, sent as ElevenLabs' top-level `settings.stability`.
# ElevenLabs: lower values give a broader emotional range; higher values make
# the delivery calmer and more even ("monotonous voice with limited emotion").
# The API default is 0.5. There's no literal "-30%" dial — stability is a
# continuous knob and emotion also comes from the text — so raise this to pull
# back the over-acting: ~0.65 noticeably calms it, 0.75+ is quite flat, 0.5 is
# stock. Set to None to send no stability and use the API default.
ELEVEN_STABILITY = 0.65

# Seconds of silence to append to the end of the rendered MP3 (0 disables it).
# ElevenLabs has no trailing-silence option and eleven_v4 ignores <break> tags,
# so we append silent MP3 frames (format matched to the stream) after synthesis.
ELEVEN_TRAILING_SILENCE_SECONDS = 10

# How many recent daily summaries to load as "context" before writing a new
# script. These condensed summaries (not full transcripts) are fed to the script
# model so it can avoid repeating stories and connect today's news to running
# themes. Set to 0 to disable.
CONTEXT_WINDOW_EPISODES = 5
