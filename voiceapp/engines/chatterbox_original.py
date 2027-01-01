from .chatterbox_common import Chatterbox


class Original(Chatterbox):
    id = "chatterbox-original"
    name = "Chatterbox Original"
    summary = "Slower, with dials for expression. Does not understand tags."
    controls = [
        {"id": "exaggeration", "name": "Exaggeration", "min": 0.25, "max": 2.0, "step": 0.05,
         "default": 0.5, "help": "Higher sounds more dramatic, and often faster."},
        {"id": "cfg_weight", "name": "CFG weight", "min": 0.0, "max": 1.0, "step": 0.05,
         "default": 0.5, "help": "Lower often gives slower, more deliberate pacing."},
        {"id": "temperature", "name": "Temperature", "min": 0.05, "max": 2.0, "step": 0.05,
         "default": 0.8,
         "help": "Higher gives more variety between takes, but more risk of odd sounds."},
    ]
    needed_files = ["ve.safetensors", "t3_cfg.safetensors", "s3gen.safetensors",
                    "tokenizer.json", "conds.pt"]
    seconds_per_letter = 0.83
    best_likeness = True    # 0.955 against 0.91 for Turbo, comparison of January 2027
    load_seconds = 75

    def _model_class(self):
        from chatterbox.tts import ChatterboxTTS
        return ChatterboxTTS

    def speak(self, text, settings, voice):
        # chatterbox-tts 0.1.7 crashes at exactly 0, so use a value too small to hear instead.
        return super().speak(text, {**settings, "cfg_weight": max(settings["cfg_weight"], 1e-6)}, voice)
