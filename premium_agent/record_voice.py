"""Record the sentences that have no recording yet:  python -m premium_agent.record_voice

Run by hand on a Mac, only when the wording changes. It needs a Google key in VOICE_KEY. It records
several sentences in one request, cuts them apart at the pauses, and keeps a clip only if a second
model, given that clip alone, hears the right words. If a limit stops it, run it again later to continue.
"""
import array
import base64
import json
import re
import subprocess
import tempfile
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from .provider import setting
from .voice import FOLDER, everything, file_name

URL = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
SPEAKER, LISTENER, VOICE = "gemini-2.5-flash-preview-tts", "gemini-3.1-flash-lite", "Sulafat"
STYLE = ("Say warmly and calmly, in an Indian English accent. Read each line below as a separate sentence, "
         "with a one second pause between lines:\n\n")
RATE, STEP = 24000, 240                      # samples a second; sound is checked 10 ms at a time
BATCH = 7
TAKES = FOLDER.parents[1] / ".voice-takes"    # the uncut recordings; not in git


def spoken(sentence: str) -> str:
    return re.sub(r"₹([\d,]*\d)", r"\1 rupees", sentence)


def ask(model: str, body: dict) -> dict:
    for wait in (20, 40, 0):
        reply = httpx.post(URL.format(model), json=body, headers={"x-goog-api-key": setting("VOICE_KEY")}, timeout=60)
        if reply.status_code != 429 or "PerDay" in reply.text:
            break
        time.sleep(wait)                     # too many requests this minute
    if reply.status_code == 429 and "PerDay" in reply.text:
        raise RuntimeError(f"{model}: daily limit reached")
    if reply.status_code != 200:
        raise RuntimeError(f"{model}: HTTP {reply.status_code}")
    return reply.json()["candidates"][0]["content"]["parts"][0]


def record(lines: list[str]) -> array.array:
    part = ask(SPEAKER, {
        "contents": [{"parts": [{"text": STYLE + "\n\n".join(map(spoken, lines))}]}],
        "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {
            "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": VOICE}}}}})
    return array.array("h", base64.b64decode(part["inlineData"]["data"]))


def cut(sound: array.array, pause: int = 30) -> list[tuple[int, int]]:
    """Find the stretches of speech between pauses of at least 0.3 seconds."""
    loud = [i for i in range(len(sound) // STEP) if max(map(abs, sound[i * STEP:(i + 1) * STEP])) > 1000]
    starts = [b for a, b in zip([-pause, *loud], loud) if b - a >= pause]
    ends = [a for a, b in zip(loud, [*loud[1:], loud[-1] + pause]) if b - a >= pause]
    return [(a, b) for a, b in zip(starts, ends) if b - a >= 25]      # shorter is a click, not a word


def match(lines: list[str], words: list[str]) -> dict[str, tuple[int, int]]:
    """Find each sentence in what was heard. A sentence with a pause inside covers several stretches."""
    found = {}
    for line in lines:
        for first in range(len(words)):
            for last in range(first, min(first + 4, len(words))):
                if plain(" ".join(words[first:last + 1])) == plain(line):
                    found.setdefault(line, (first, last))
    return found


def write_wav(path: Path, sound: array.array) -> None:
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1), f.setsampwidth(2), f.setframerate(RATE), f.writeframes(sound.tobytes())


def heard(clips: list[Path]) -> list[str]:
    """What a second model hears in each clip."""
    parts = [{"text": "Write down exactly the words spoken in each audio clip, in order. Use digits for numbers."}]
    parts += [{"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(c.read_bytes()).decode()}} for c in clips]
    schema = {"type": "array", "items": {"type": "string"}}
    part = ask(LISTENER, {"contents": [{"parts": parts}],
                          "generationConfig": {"responseMimeType": "application/json", "responseJsonSchema": schema}})
    return json.loads(part["text"])


def sounds_right(line: str, path: Path, seconds: float) -> bool:
    """Check a clip by itself. Heard among others, a cut-off sentence can be "completed" by guessing."""
    if len(spoken(line)) / seconds >= 21:        # far faster than anyone talks, so some of it is missing
        return False
    return any(plain(" ".join(heard([path]))) == plain(line) for _ in range(3))      # it sometimes mishears


def plain(text: str) -> str:
    text = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", spoken(text).lower().replace(",", "").replace("i am ", "i'm ").replace("you will ", "you'll "))
    return " ".join(re.findall(r"[a-z0-9]+", text.replace("'", "").replace("’", "")))


def batch(lines: list[str]) -> str:
    try:
        sound = record(lines)
        TAKES.mkdir(exist_ok=True)               # requests are scarce, so never lose what one gave us
        write_wav(TAKES / f"{file_name(lines[0])[:-4]}-{time.time():.0f}.wav", sound)
        return keep(lines, sound)
    except (RuntimeError, httpx.HTTPError, KeyError, IndexError, ValueError) as error:
        return f"0 of {len(lines)} kept: {error or type(error).__name__}"


def keep(lines: list[str], sound: array.array) -> str:
    """Save each sentence whose words were heard exactly, with a short natural pause around it."""
    stretches = cut(sound)
    with tempfile.TemporaryDirectory() as folder:
        files = [Path(folder) / f"{n}.wav" for n in range(len(stretches))]
        for path, (a, b) in zip(files, stretches):
            write_wav(path, sound[max(0, a - 6) * STEP:(b + 18) * STEP])
        words = heard(files)
        if len(words) != len(files):             # it skipped or split one, so ask about each alone
            words = [" ".join(heard([f])) for f in files]
        found = match(lines, words)
        for line, (first, last) in list(found.items()):
            path = Path(folder) / "sentence.wav"
            clip = sound[max(0, stretches[first][0] - 6) * STEP:(stretches[last][1] + 18) * STEP]
            write_wav(path, clip)
            if not sounds_right(line, path, len(clip) / RATE):
                del found[line]
                continue
            subprocess.run(["afconvert", "-f", "m4af", "-d", "aac", "-b", "48000", path, FOLDER / file_name(line)], check=True)
    if len(found) < len(lines):
        print(f"  not kept: {[x for x in lines if x not in found]}\n  heard: {words}")
    return f"{len(found)} of {len(lines)} kept"


def main():
    if not setting("VOICE_KEY"):
        raise SystemExit("Missing setting: VOICE_KEY. Add a Google key to the .env file.")
    FOLDER.mkdir(exist_ok=True)
    wanted = everything()
    for take in TAKES.glob("*.wav"):             # look again in audio we already have, before asking for more
        with wave.open(str(take)) as f:
            sound = array.array("h", f.readframes(f.getnframes()))
        try:
            print(f"{take.name}: {keep([s for s in wanted if not (FOLDER / file_name(s)).exists()], sound)}", flush=True)
        except (RuntimeError, httpx.HTTPError) as error:
            raise SystemExit(f"Stopped: {error or type(error).__name__}. Saved audio is kept, so run it again later.")
        take.unlink()
    for old in {p.name for p in FOLDER.glob("*.m4a")} - {file_name(s) for s in wanted}:
        (FOLDER / old).unlink()              # the wording changed, so this can never be played
    missing = [s for s in wanted if not (FOLDER / file_name(s)).exists()]
    with ThreadPoolExecutor(2) as pool:
        for result in pool.map(batch, [missing[i:i + BATCH] for i in range(0, len(missing), BATCH)]):
            print(result, flush=True)
    left = sum(not (FOLDER / file_name(s)).exists() for s in wanted)
    print(f"{len(wanted) - left} of {len(wanted)} sentences recorded." + (" Run it again for the rest." if left else ""))


if __name__ == "__main__":
    main()
