import streamlit as st
from groq import Groq
import edge_tts
import asyncio
import os
import yt_dlp
import subprocess
import sys
import re
from pypdf import PdfReader
from pydub import AudioSegment
from pedalboard import Pedalboard, Reverb, Compressor, Delay
from pedalboard.io import AudioFile
from dotenv import load_dotenv
from mutagen.mp3 import MP3
import time
import shutil

# ---------------- SETUP ----------------
load_dotenv()
groq_client = Groq(api_key=os.getenv("GROQ_API_KEY"))

BASE_DIRS = ["temp_audio", "output", "separated/htdemucs", "final_library"]
for d in BASE_DIRS:
    os.makedirs(d, exist_ok=True)

st.set_page_config(page_title="Chameleon Tutor Studio", layout="wide")
st.title("Chameleon Tutor: Verified Studio")

# ---------------- SESSION STATE ----------------
DEFAULTS = {
    "editable_lyrics": "",
    "current_song_title": "",
    "playlist": [],
    "repeat_playlist": False,
}
for k, v in DEFAULTS.items():
    if k not in st.session_state:
        st.session_state[k] = v

# ---------------- HELPERS ----------------
def verify_lyrics(text):
    prompt = (
        "If this text contains numbers, symbols, or non-English characters, "
        "output FAIL. Otherwise output PASS."
    )
    r = groq_client.chat.completions.create(
        messages=[{"role": "system", "content": prompt},
                  {"role": "user", "content": text}],
        model="llama-3.3-70b-versatile",
    )
    return r.choices[0].message.content.strip()

def get_clean_id(t):
    return re.sub(r"\W+", "_", t)[:30]

# -------- YT-DLP (403 SAFE) --------
def get_yt_info_and_download(url):
    ydl_opts = {
        "format": "bestaudio/best",
        "quiet": True,
        "noplaylist": True,
        "user_agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
        "http_headers": {
            "Accept-Language": "en-US,en;q=0.9",
        },
        # OPTIONAL but powerful — include if you exported cookies
        "cookiefile": "cookies.txt" if os.path.exists("cookies.txt") else None,
    }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=False)
        vid = info["id"]
        title = info["title"]
        out = f"temp_audio/{vid}.mp3"

        if not os.path.exists(out):
            ydl_opts["outtmpl"] = f"temp_audio/{vid}.%(ext)s"
            ydl_opts["postprocessors"] = [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
            }]
            with yt_dlp.YoutubeDL(ydl_opts) as ydl2:
                ydl2.download([url])

    return out, title, vid

def split_audio(v_id):
    inst = f"separated/htdemucs/{v_id}/no_vocals.wav"
    voc = f"separated/htdemucs/{v_id}/vocals.wav"
    if not (os.path.exists(inst) and os.path.exists(voc)):
        subprocess.run([
            sys.executable, "-m", "demucs",
            "--two-stems", "vocals",
            "-d", "cpu",
            f"temp_audio/{v_id}.mp3",
            "-o", "separated"
        ])
    return inst, voc

async def generate_voice(text, out, speed):
    rate = f"{speed:+d}%"
    tts = edge_tts.Communicate(text, "en-US-AndrewNeural", rate=rate)
    await tts.save(out)

def apply_fx(inp, out, wet, delay):
    with AudioFile(inp) as f:
        audio = f.read(f.frames)
        sr = f.samplerate
    board = Pedalboard([
        Compressor(threshold_db=-18, ratio=4),
        Reverb(room_size=0.6, wet_level=wet),
        Delay(delay_seconds=0.3, feedback=delay, mix=delay / 2)
        if delay > 0 else Compressor()
    ])
    effected = board(audio, sr)
    with AudioFile(out, "w", sr, effected.shape[0]) as f:
        f.write(effected)

def get_song_lyrics(song):
    p = f"final_library/{song}.txt"
    return open(p).read() if os.path.exists(p) else ""

# ---------------- SIDEBAR ----------------
st.sidebar.header("Final Library")
library = [f for f in os.listdir("final_library") if f.endswith(".mp3")]

if library:
    sel = st.sidebar.selectbox("Saved Sessions", ["None"] + library)
    if sel != "None":
        st.sidebar.audio(f"final_library/{sel}")
        st.session_state.editable_lyrics = get_song_lyrics(sel)

# Playlist
st.sidebar.markdown("---")
st.session_state.playlist = st.sidebar.multiselect(
    "Playlist", library, default=st.session_state.playlist
)
st.session_state.repeat_playlist = st.sidebar.checkbox(
    "Repeat Playlist", value=st.session_state.repeat_playlist
)

# Mixer
st.sidebar.markdown("---")
ai_vol = st.sidebar.slider("AI Voice", -20, 20, 8)
ghost_vol = st.sidebar.slider("Ghost Vocal", -100, 10, -100)
beat_vol = st.sidebar.slider("Beat", -20, 10, 0)
voice_speed = st.sidebar.slider("Voice Speed", -50, 50, 12)
rev = st.sidebar.slider("Reverb", 0.0, 1.0, 0.25)
echo = st.sidebar.slider("Echo", 0.0, 1.0, 0.05)

# ---------------- MAIN ----------------
col1, col2 = st.columns(2)
with col1:
    pdf = st.file_uploader("Upload Study Notes (PDF)", type="pdf")
with col2:
    beats = [d for d in os.listdir("separated/htdemucs")
             if os.path.isdir(f"separated/htdemucs/{d}")]
    beat_sel = st.selectbox("Reuse Beat", ["None"] + beats)
    yt = st.text_input("OR YouTube Link")

c1, c2, c3 = st.columns(3)
gen = c1.button("Refresh / Write Lyrics")
render = c2.button("Render Audio")

if c3.button("Save to Library") and os.path.exists("output/final_mix.mp3"):
    name = f"Save_{get_clean_id(st.session_state.current_song_title)}.mp3"
    shutil.copy("output/final_mix.mp3", f"final_library/{name}")
    with open(f"final_library/{name}.txt", "w") as f:
        f.write(st.session_state.editable_lyrics)
    st.success("Saved to library")

# ---------------- LYRIC GENERATION ----------------
if gen and pdf:
    raw = "".join(p.extract_text() for p in PdfReader(pdf).pages)
    for _ in range(3):
        r = groq_client.chat.completions.create(
            messages=[
                {"role": "system", "content": "Write catchy English-only lyrics."},
                {"role": "user", "content": raw[:5000]}
            ],
            model="llama-3.3-70b-versatile",
        )
        draft = r.choices[0].message.content
        if "PASS" in verify_lyrics(draft):
            st.session_state.editable_lyrics = draft
            break

# ---------------- LYRICS EDITOR ----------------
st.text_area("Current Lyrics", height=300, key="editable_lyrics")

# ---------------- RENDER ----------------
if render and st.session_state.editable_lyrics:
    try:
        if yt:
            _, title, v_id = get_yt_info_and_download(yt)
            st.session_state.current_song_title = title
        else:
            v_id = beat_sel
            st.session_state.current_song_title = v_id

        inst, voc = split_audio(v_id)

        asyncio.run(generate_voice(
            st.session_state.editable_lyrics,
            "output/voice.wav",
            voice_speed
        ))
        apply_fx("output/voice.wav", "output/voice_fx.wav", rev, echo)

        ai = AudioSegment.from_wav("output/voice_fx.wav") + ai_vol
        beat = AudioSegment.from_wav(inst) + beat_vol

        final = beat.overlay(ai)
        if ghost_vol > -99:
            final = final.overlay(AudioSegment.from_wav(voc) + ghost_vol)

        final.export("output/final_mix.mp3", format="mp3")
        st.audio("output/final_mix.mp3")

    except Exception as e:
        st.error(f"Render failed: {e}")
