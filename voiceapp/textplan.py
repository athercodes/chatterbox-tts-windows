"""Split text into sentences and work out which delivery tag applies to each one.

Known tags work in any mix of capitals, and unknown ones are reported as warnings.
"""
import re

ANY_TAG = re.compile(r"\[[^\[\]]*\]")
ABBREVIATION = re.compile(r"(?:^|[\s(\"'])(?:mr|mrs|ms|dr|prof|sr|jr|st|vs|e\.g|i\.e)\.$", re.IGNORECASE)
LONGEST = 300   # characters; longer sentences are cut so the model does not run out of room
SHORTEST = 20   # characters; very short sentences are joined to a neighbour


def cut_long(sentence):
    """Cut an over-long sentence at a comma or, failing that, at a space."""
    parts, start = [], 0
    while len(sentence) - start > LONGEST:
        end = start + LONGEST
        cut = max(sentence.rfind(mark, start, end) for mark in (", ", "; ")) - start
        if cut < LONGEST // 3:
            cut = sentence.rfind(" ", start, end) - start
        # Do not cut through the middle of a tag such as [clear throat].
        opened = sentence.rfind("[", start, start + max(cut, 0)) - start
        if opened > 0 and "]" not in sentence[start + opened:start + cut]:
            cut = opened - 1
        if cut <= 0:
            cut = LONGEST - 1
        parts.append(sentence[start:start + cut + 1].strip())
        start += cut + 1
        while start < len(sentence) and sentence[start] == " ":
            start += 1
    parts.append(sentence[start:].strip())
    return [part for part in parts if part]


def sentences(text):
    found = []
    for piece in re.split(r"(?<=[.!?\u2026])\s+|(?<=[.!?\u2026][\"'\u201d\u2019)])\s+", text):
        piece = piece.strip()
        if not piece:
            continue
        if found and ABBREVIATION.search(found[-1][-12:]):
            found[-1] += " " + piece
        else:
            found.append(piece)
    merged, waiting = [], ""
    for sentence in found:
        sentence = (waiting + " " + sentence).strip()
        if len(ANY_TAG.sub("", sentence).strip()) < SHORTEST and len(sentence) < LONGEST:
            waiting = sentence
        else:
            merged.append(sentence)
            waiting = ""
    if waiting:
        if merged:
            merged[-1] += " " + waiting
        else:
            merged.append(waiting)
    return [part for sentence in merged for part in cut_long(sentence)]


def letters(text):
    """Length without tags, used for time estimates. Each sentence has a small fixed cost."""
    return len(ANY_TAG.sub("", text)) + 12


def plan(text, tag_groups):
    """Return (chunks, warnings). A chunk is {text, mood, new_paragraph}."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    warnings = []
    known = {tag.lower(): tag for group in tag_groups for tag in group["tags"]}
    moods = {tag for group in tag_groups if group["applies"] == "following" for tag in group["tags"]}

    if known:
        unknown = []

        def tidy(match):
            tag = "[" + " ".join(match.group()[1:-1].lower().split()) + "]"
            if tag in known:
                return known[tag]
            unknown.append(match.group())
            return match.group()
        text = ANY_TAG.sub(tidy, text)
        if unknown:
            warnings.append({"kind": "unknown", "text":
                             f"{shortlist(unknown)} {'is' if len(set(unknown)) == 1 else 'are'} not a tag this "
                             "model knows, so it may be read aloud or ignored."})
    else:
        removed = ANY_TAG.findall(text)
        if removed:
            warnings.append({"kind": "removed", "text":
                             "This model does not understand tags. These will be removed before "
                             f"speaking: {shortlist(removed)}"})
            text = ANY_TAG.sub("", text)
            text = re.sub(r"[ \t]+([,.!?;:])", r"\1", text)

    chunks, unused = [], []
    splitter = re.compile("(" + "|".join(re.escape(tag) for tag in sorted(moods)) + ")") if moods else None
    for paragraph in re.split(r"\n\s*\n", text):
        paragraph = " ".join(paragraph.split())
        new_paragraph, mood, used = bool(chunks), "", True
        for piece in (splitter.split(paragraph) if splitter else [paragraph]):
            if piece in moods:
                if not used:
                    unused.append(mood)
                mood, used = piece, False
                continue
            if not re.search(r"\w", piece):
                continue
            used = True
            for sentence in sentences(piece.strip()):
                chunks.append({"text": sentence, "mood": mood, "new_paragraph": new_paragraph})
                new_paragraph = False
        if not used:
            unused.append(mood)
    if unused:
        warnings.append({"kind": "unused", "text":
                         f"{shortlist(unused)} has no words after it, so it does nothing there."})

    spoken = [c for c in ANY_TAG.sub("", text) if c.isalpha()]
    if spoken and sum(ord(c) > 0x24F for c in spoken) > len(spoken) * 0.3:
        warnings.append({"kind": "language", "text":
                         "Much of this does not look like English. These models only speak English."})
    return chunks, warnings


def shortlist(tags):
    different = list(dict.fromkeys(" ".join(tag.split())[:40] for tag in tags))
    return ", ".join(different[:6]) + (f" and {len(different) - 6} more" if len(different) > 6 else "")


def spoken_text(chunk):
    """What is sent to the model: the delivery tag goes at the start, where it works best."""
    return (chunk["mood"] + " " + chunk["text"]).strip()
