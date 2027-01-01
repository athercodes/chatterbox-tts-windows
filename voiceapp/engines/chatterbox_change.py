"""Act it out: keeps how a line was said and replaces who says it. Uses the decoder from Chatterbox Turbo's own files."""
import os

from .base import Engine


class Change(Engine):
    id = "chatterbox-change"
    name = "Act it out"
    kind = "change"
    summary = "Your performance in another voice."
    needed_files = ["s3gen_meanflow.safetensors", "conds.pt"]
    min_sample_seconds = 2
    seconds_per_letter = 1.4   # here: seconds of work for each second of recording
    load_seconds = 20
    memory_gb = 2.5
    can_follow = True

    def load(self, check_stop):
        import perth
        import torch
        from chatterbox.models.s3gen import S3GEN_SR, S3Gen
        from safetensors.torch import load_file
        self.check_stop, self.rate = check_stop, S3GEN_SR
        self.model = S3Gen(meanflow=True)
        self.model.load_state_dict(load_file(self.folder / "s3gen_meanflow.safetensors"), strict=True)
        self.model.eval()
        self.built_in = torch.load(self.folder / "conds.pt", map_location="cpu", weights_only=True)["gen"]
        self.voice, self.current = self.built_in, None
        self.mark = perth.PerthImplicitWatermarker()  # the same inaudible mark the other models add
        for part in self.model.flow.decoder.estimator.children():
            part.register_forward_pre_hook(lambda module, args: check_stop())

    def _use_voice(self, voice):
        if voice is None:
            self.voice, self.current = self.built_in, None
            return
        info = os.stat(voice)
        key = (str(voice), info.st_mtime_ns, info.st_size)
        if key != self.current:
            import librosa
            sample, _ = librosa.load(voice, sr=self.rate, duration=10)
            self.current = None
            self.voice = self.model.embed_ref(sample, self.rate, device="cpu")
            self.current = key

    def change(self, recording, voice):
        import librosa
        import torch
        self._use_voice(voice)
        self.check_stop()
        with torch.inference_mode():
            sound, _ = librosa.load(recording, sr=16000)
            tokens, _ = self.model.tokenizer(torch.from_numpy(sound).float()[None])
            self.check_stop()
            wav, _ = self.model.inference(speech_tokens=tokens, ref_dict=self.voice, n_cfm_timesteps=2)
        return self.mark.apply_watermark(wav.squeeze(0).cpu().numpy(), sample_rate=self.rate), self.rate
