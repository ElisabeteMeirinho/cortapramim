"""Bounded editorial sampling and conservative webcam geometry for gameplay."""
import math
import re
import unicodedata


def _normalize(text):
    return "".join(c for c in unicodedata.normalize("NFKD", str(text).lower())
                   if not unicodedata.combining(c))


REACTIONS = re.compile(
    r"\b(?:wow|whoa|amazing|incredible|awesome|nice|clutch|victory|won|no way|oh my god|"
    r"let'?s go|got it|got him|watch out|look at that|what the|so close|"
    r"caraca|nossa|meu deus|incrivel|sensacional|boa|ganhamos|vitoria|matei|"
    r"peguei|consegui|cuidado|olha isso|foi por pouco|nao acredito|que isso)\b"
)


def _cue_score(text, keywords):
    normalized = _normalize(text)
    return (3 * len(REACTIONS.findall(normalized))
            + 4 * sum(1 for word in keywords if word and word in normalized)
            + min(2, normalized.count("!")) + int("?" in normalized))


def visual_windows(body, duration, lower=0.0, subtitles=()):
    """Make bounded, non-overlapping candidates distributed across the full timeline.

    For gameplay, each time band favors a reaction/keyword from the full transcript.
    This is still sampling, not a claim to analyze every video frame.
    """
    span = duration - lower
    if span < body.min_seconds:
        return []
    length = min(span, body.max_seconds, max(body.min_seconds,
                 min(35, (body.min_seconds + body.max_seconds) / 2, span / body.quantity)))
    gameplay = "gameplay" in body.focus.lower()
    if not gameplay:
        count = min(6, max(1, math.ceil((span-length) / max(1, length/2)) + 1))
        return [{"id": i+1, "start": lower + (span-length)*i/max(1, count-1),
                 "end": min(duration, lower + (span-length)*i/max(1, count-1)+length)}
                for i in range(count)]

    count = min(12, max(1, int(span // length)))
    keywords = [_normalize(w).strip() for w in body.keywords if str(w).strip()]
    cues = []
    for item in subtitles:
        try:
            a, b = float(item["start"]), float(item["end"])
            if not math.isfinite(a) or not math.isfinite(b) or b <= a or b <= lower or a >= duration:
                continue
            score = _cue_score(item.get("text", ""), keywords)
            if score:
                cues.append((score, max(lower, a), min(duration, b)))
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    windows = []
    for i in range(count):
        band_start = lower + span*i/count
        band_end = lower + span*(i+1)/count
        last_start = max(band_start, band_end-length)
        eligible = [c for c in cues if band_start <= (c[1]+c[2])/2 < band_end]
        if eligible:
            # Give the reaction approximately a third of the clip for context before it.
            _, a, b = max(eligible, key=lambda c: (c[0], -abs((c[1]+c[2])/2-(band_start+band_end)/2)))
            start = max(band_start, min(last_start, (a+b)/2-length/3))
        elif count == 1:
            start = band_start
        elif i == 0:
            start = band_start
        elif i == count-1:
            start = last_start
        else:
            start = (band_start+last_start)/2
        windows.append({"id": i+1, "start": start, "end": min(band_end, start+length)})
    return windows


def valid_creator_box(value):
    """Only accept a credible fixed rectangular webcam; never guess coordinates."""
    if not isinstance(value, dict) or value.get("present") is not True:
        return None
    try:
        x, y, w, h = (float(value[k]) for k in ("x", "y", "w", "h"))
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not all(math.isfinite(v) for v in (x, y, w, h)):
        return None
    if not (0 <= x < 1 and 0 <= y < 1 and .10 <= w <= .45 and .10 <= h <= .45
            and x+w <= 1 and y+h <= 1 and w*h <= .18):
        return None
    return {"x": x, "y": y, "w": w, "h": h}
