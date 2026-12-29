"""Shared by both Chatterbox connectors."""
import os

from .base import Engine


class Chatterbox(Engine):
    memory_gb = 5.5  # measured
    def _model_class(self):
        raise NotImplementedError

    def load(self, check_stop):
        self.model = self._model_class().from_local(self.folder, "cpu")
        # prepare_conditionals() replaces model.conds, so keep the built-in voice to go back to it.
        self.built_in = self.model.conds
        self.current_voice = None

        # Checking before each small step lets Stop work in the middle of a sentence.
        def hook(module, args):
            check_stop()
        self.model.t3.tfmr.register_forward_pre_hook(hook)
        for part in self.model.s3gen.flow.decoder.estimator.children():
            part.register_forward_pre_hook(hook)

    def _use_voice(self, voice, exaggeration):
        if voice is None:
            self.model.conds, self.current_voice = self.built_in, None
            return
        info = os.stat(voice)
        key = (str(voice), info.st_mtime_ns, info.st_size)
        if key != self.current_voice:
            self.current_voice = None
            self.model.prepare_conditionals(str(voice), exaggeration=exaggeration)
            self.current_voice = key

    def speak(self, text, settings, voice):
        self._use_voice(voice, settings.get("exaggeration", 0.0))
        wav = self.model.generate(text, **settings)
        return wav.squeeze(0).cpu().numpy(), self.model.sr
