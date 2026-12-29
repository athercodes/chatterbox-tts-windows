# My Voice App: offline text to speech and voice cloning for Windows

A small desktop app for [Chatterbox TTS](https://github.com/resemble-ai/chatterbox), the open-source voice
model by Resemble AI. Paste text, pick a voice, get a WAV file. It runs on an ordinary CPU, and after setup
nothing you type or record leaves your computer.

![My Voice App on Windows: text box, model switch, a finished recording and tags such as laugh and sigh](docs/screenshot.png)

[Hear a sample](https://github.com/athercodes/chatterbox-tts-windows/releases/download/v1.0.0/sample.mp3) (9 seconds,
Turbo with its built-in voice)

## What it does

- **Text to speech for any length.** Each sentence is saved as it finishes, so you can stop, close the app
  and resume later.
- **Voice cloning** from a 10 to 15 second WAV or MP3.
- **Two models:** Chatterbox Turbo (faster, understands tags like `[laugh]` and `[sigh]`) and Chatterbox
  Original (slower, with a dial for expression).
- **History:** replay, reuse, rename or delete what you made.

## Install

You need Windows, [Git](https://git-scm.com/), [Python 3.12](https://www.python.org/downloads/), Microsoft
Edge, about 6 GB of free memory, and disk space for the Python packages plus about 3 GB for each model.

```powershell
git clone https://github.com/athercodes/chatterbox-tts-windows.git
cd chatterbox-tts-windows
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\hf download ResembleAI/chatterbox-turbo --exclude s3gen.safetensors --local-dir models/turbo
.\.venv\Scripts\python -m voiceapp.shortcut
```

The last line puts **My Voice App** on your desktop. Turbo is enough to start. To add the Original model:

```powershell
.\.venv\Scripts\hf download ResembleAI/chatterbox ve.safetensors t3_cfg.safetensors s3gen.safetensors tokenizer.json conds.pt --local-dir models/original
```

## Try it

Open the app, paste this and press **Generate**:

```
[happy] Welcome to the old lighthouse. [chuckle] Mind the stairs, there are quite a few of them.
```

The WAV file is saved in `outputs`. To keep voices, models or recordings somewhere else, copy
`settings.example.json` to `settings.json` and change the folders.

## Known limitations

- **Windows only**, and it uses the CPU even if you have a graphics card.
- **Not instant.** On the laptop it was built on, Turbo takes 1 to 1.5 minutes to load, then roughly 25
  seconds per 60 letters. Original takes about twice as long.
- Only short recordings have been tested with the real models, not jobs that run for hours.
- Chatterbox adds an inaudible watermark to everything it makes, and this app leaves it in.

Only clone a voice if you have that person's permission.

## AI disclosure

Built with AI assistance (Claude Code): most of the code, tests and this README were written by AI, directed
by me. It works for my use case. Bug reports and pull requests are welcome.

## Development

`.\.venv\Scripts\python tests\run.py` runs the tests with a pretend engine, so no model is needed. To add
another voice engine, start from [`voiceapp/engines/base.py`](voiceapp/engines/base.py).

## Licence

[MIT](LICENSE) for this app. Chatterbox and its models are separate downloads by Resemble AI, also under
MIT. This project is not affiliated with Resemble AI.
