# My Voice App: offline text to speech and voice cloning for Windows

Type it, draw it or act it out. My Voice App is a free desktop app for
[Chatterbox TTS](https://github.com/resemble-ai/chatterbox), the open-source voice model by Resemble AI. You can
clone a voice, draw the melody of a sentence with your mouse, or record a line your way and hear another voice say
it. It runs on an ordinary CPU, and after setup nothing you type or record leaves your computer.

![Drawing the intonation of a sentence on a graph in My Voice App, a Chatterbox TTS app for Windows](docs/shape.png)

**Listen:** [plain](https://github.com/athercodes/chatterbox-tts-windows/releases/download/v2.0.0/spoken.mp3) · [the same sentence after drawing on the graph](https://github.com/athercodes/chatterbox-tts-windows/releases/download/v2.0.0/shaped.mp3) ·
[acted out from a recording](https://github.com/athercodes/chatterbox-tts-windows/releases/download/v2.0.0/acted.mp3) ·
[all 26 voices](https://github.com/athercodes/chatterbox-tts-windows/releases/download/v2.1.0/all-26-voices.mp3)

## What it does

- **Text to speech for any length.** Each sentence is saved as it finishes, so you can stop, close the app and
  resume later.
- **Shape how it's said.** Draw a line over the words: up is higher and stronger, down is lower and softer. You can
  also change pitch, loudness, pace and pauses one at a time.
- **Act it out (speech to speech).** Record a line. The app writes down your words, turns your delivery into a graph,
  and the chosen voice says it fresh, following your melody, rhythm and pauses as closely as you like.
- **Voice cloning** from a 10 to 15 second WAV or MP3.
- **26 free voices for content creation and social media:** hooks, stories, news, comedy, podcasts and explainers.
  Public domain (CC0), and each one was listened to by me. [See the list](docs/VOICES.md).
- **Two models:** Chatterbox Turbo (faster, understands tags like `[laugh]` and `[sigh]`) and Chatterbox Original
  (slower, with a dial for expression).

![Act it out: your recorded words and the melody of your voice as a graph](docs/act-it-out.png)

## Install

You need Windows, [Git](https://git-scm.com/), [Python 3.12](https://www.python.org/downloads/), Microsoft Edge and
about 6 GB of free memory. The downloads are about 4 GB in all.

```powershell
git clone https://github.com/athercodes/chatterbox-tts-windows.git
cd chatterbox-tts-windows
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\hf download ResembleAI/chatterbox-turbo --exclude s3gen.safetensors --local-dir models/turbo
.\.venv\Scripts\hf download Systran/faster-whisper-small.en
.\.venv\Scripts\python -m voiceapp.shortcut
```

The last line puts **My Voice App** on your desktop. The second download is the speech recogniser that finds your
words, offline.

Optional: the 26 voices (20 MB). You then choose them by category and gender in the app.

```powershell
Invoke-WebRequest https://github.com/athercodes/chatterbox-tts-windows/releases/download/v2.1.0/my-voice-app-voices.zip -OutFile voices.zip
Expand-Archive voices.zip voices
```

Optional, about 3 GB more: the Original model, which sounds closest to the chosen voice in Act it out.

```powershell
.\.venv\Scripts\hf download ResembleAI/chatterbox ve.safetensors t3_cfg.safetensors s3gen.safetensors tokenizer.json conds.pt --local-dir models/original
```

## Try it

Paste this, press **Generate**, then **Shape how it's said**, and draw:

```
[happy] Welcome to the old lighthouse. [chuckle] Mind the stairs, there are quite a few of them.
```

WAV files are saved in `outputs`. To keep voices, models or recordings elsewhere, copy `settings.example.json` to
`settings.json` and change the folders.

## Known limitations

- **Windows only**, and it uses the CPU even if you have a graphics card.
- **Not instant.** On the laptop it was built on, Turbo takes 1 to 1.5 minutes to load, then roughly 25 seconds per
  60 letters. Original takes about twice as long.
- **English.** Act it out writes down English words only.
- Act it out does not copy whispers, laughs or breathiness, and strong shaping can sound artificial.
- Jobs that run for hours have not been tested with the real models.
- Chatterbox puts an inaudible watermark in the speech it makes. This app does not try to remove it.

Only clone a voice if you have that person's permission.

## AI disclosure

Built with AI assistance (Claude Code): most of the code, tests and this README were written by AI, directed and tried
out by me. It works for my use case. Bug reports and pull requests are welcome.

## Development

`.\.venv\Scripts\python tests\run.py` runs the fast tests with a pretend engine, so no model is needed.
`tests\end_to_end.py` goes through the real app with the real models. To add another voice engine, start from
[`voiceapp/engines/base.py`](voiceapp/engines/base.py). The graph's sound editing is in
[`voiceapp/shape.py`](voiceapp/shape.py).

## Licence

[MIT](LICENSE) for this app. Chatterbox and its models are separate downloads by Resemble AI, also under MIT, as is
the faster-whisper speech recogniser. The 26 voices are [CC0](docs/VOICES.md), from LibriVox recordings. This project is not affiliated with Resemble AI.
