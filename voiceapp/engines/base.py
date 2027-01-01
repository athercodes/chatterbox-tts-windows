"""What every engine connector must provide.

To add an engine: write one file like chatterbox_turbo.py and add it to "engines" in settings.json.
The interface draws itself from describe(), so no interface code needs to change.

Keep heavy imports (torch and so on) inside load(). The helper imports this file only to read
the description; the model itself is loaded in a separate worker process.
"""


class Stopped(Exception):
    """Raised inside speak() when the user pressed Stop."""


class Engine:
    id = ""                 # short, unique, never changes (history refers to it)
    name = ""               # shown in the interface
    kind = "voice"          # room for other kinds of engine later
    summary = ""            # one plain sentence
    controls = []           # dials: id, name, help, min, max, step, default
    needed_files = []       # file names that must exist in the model folder
    min_sample_seconds = 1  # a voice sample must be LONGER than this
    seconds_per_letter = 0.5  # first guess on a normal laptop; the app measures the real speed
    load_seconds = 20
    memory_gb = 4
    best_likeness = False   # true for the engine that came out most like the chosen voice in Act it out
    changer = ""            # optional connector, using the same folder, that can put a recording in another voice

    def __init__(self, folder):
        self.folder = folder

    # ----- read by the helper -----
    def tag_groups(self):
        """List of {id, name, help, applies, tags}. applies is 'here' or 'following'."""
        return []

    def problem(self):
        """A plain sentence if the engine can't be used, otherwise an empty string."""
        missing = [name for name in self.needed_files if not (self.folder / name).is_file()]
        if missing:
            return f"Some model files are missing from {self.folder}: {', '.join(missing)}"
        return ""

    def describe(self):
        return {
            "id": self.id, "name": self.name, "kind": self.kind, "summary": self.summary,
            "controls": self.controls, "tag_groups": self.tag_groups(),
            "min_sample_seconds": self.min_sample_seconds, "problem": self.problem(),
        }

    # ----- used only inside the worker process -----
    def load(self, check_stop):
        """Load the model. check_stop() raises Stopped; call it often while speaking."""
        raise NotImplementedError

    def change(self, recording, voice):
        """Only for connectors named as a changer: return (samples, rate) of the recording in another voice."""
        raise NotImplementedError

    def speak(self, text, settings, voice):
        """Return (samples as a 1-D float array, sample rate). voice is a file path or None."""
        raise NotImplementedError
