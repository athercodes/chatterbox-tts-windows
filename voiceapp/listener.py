"""Runs in the listener's own Python (faster-whisper), not the app's. Reads file names, answers with timed words. Offline."""
import json
import os
import sys
import wave


def main():
    os.environ["HF_HUB_OFFLINE"] = "1"
    out, sys.stdout = sys.stdout, sys.stderr
    sys.stdin.reconfigure(encoding="utf-8")
    model = None
    for line in sys.stdin:
        try:
            import numpy as np
            if model is None:
                from faster_whisper import WhisperModel
                model = WhisperModel(sys.argv[1], device="cpu", compute_type="int8", cpu_threads=4, local_files_only=True)
            with wave.open(json.loads(line)["path"]) as sound:  # 16-bit mono, written by the app
                rate = sound.getframerate()
                audio = np.frombuffer(sound.readframes(sound.getnframes()), "<i2").astype("float32") / 32768
            lead = 0.4  # a moment of silence first, or it can miss the opening word
            audio = np.interp(np.arange(0, len(audio) / rate, 1 / 16000), np.arange(len(audio)) / rate, audio)
            audio = np.concatenate([np.zeros(int(lead * 16000)), audio, np.zeros(4800)]).astype("float32")
            parts, _ = model.transcribe(audio, beam_size=5, word_timestamps=True, condition_on_previous_text=False)
            words = [{"word": w.word.strip(), "start": round(float(w.start) - lead, 3), "end": round(float(w.end) - lead, 3)}
                     for part in parts for w in part.words or []]
            answer = {"words": [w for w in words if w["end"] > 0]}
            for word in answer["words"]:
                word["start"] = max(0.0, word["start"])
        except Exception as error:
            answer = {"error": f"{type(error).__name__}: {error}"[:300]}
        out.write(json.dumps(answer) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
