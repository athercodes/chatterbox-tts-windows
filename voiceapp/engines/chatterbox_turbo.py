import json

from .chatterbox_common import Chatterbox

# added_tokens.json lists the tags but not what kind they are.
DELIVERY = {"whispering", "angry", "happy", "crying", "fear", "surprised", "sarcastic",
            "dramatic", "narration", "advertisement"}


class Turbo(Chatterbox):
    id = "chatterbox-turbo"
    name = "Chatterbox Turbo"
    summary = "Faster. Can laugh, cough and sigh using tags."
    controls = [
        {"id": "temperature", "name": "Temperature", "min": 0.05, "max": 2.0, "step": 0.05,
         "default": 0.8,
         "help": "Higher gives more variety between takes, but more risk of odd sounds."},
    ]
    needed_files = ["ve.safetensors", "t3_turbo_v1.safetensors", "s3gen_meanflow.safetensors",
                    "tokenizer_config.json", "vocab.json", "merges.txt", "added_tokens.json",
                    "special_tokens_map.json", "conds.pt"]
    min_sample_seconds = 5
    changer = "voiceapp.engines.chatterbox_change:Change"
    seconds_per_letter = 0.4
    load_seconds = 45

    def tag_groups(self):
        try:
            tags = sorted(json.loads((self.folder / "added_tokens.json").read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return []
        tags = [tag for tag in tags if tag.startswith("[") and tag.endswith("]")]
        return [
            {"id": "sound", "name": "Sound tags", "badge": "official", "applies": "here",
             "help": "Makes the sound exactly where you put it.",
             "tags": [tag for tag in tags if tag[1:-1] not in DELIVERY]},
            {"id": "delivery", "name": "Delivery tags", "badge": "unofficial, subtle",
             "applies": "following",
             "help": "Changes the mood of every sentence after it, until another delivery tag "
                     "or a blank line.",
             "tags": [tag for tag in tags if tag[1:-1] in DELIVERY]},
        ]

    def _model_class(self):
        from chatterbox.tts_turbo import ChatterboxTurboTTS
        return ChatterboxTurboTTS
