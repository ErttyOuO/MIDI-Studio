"""Repair fast upper-register phrases using the recorded attacks as evidence."""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from functools import lru_cache
from itertools import chain, pairwise
from operator import itemgetter

import numpy as np

from piano_decay import FFT_SIZE, HANN, HOP, WINDOW
from separation import RATE


def repair_fast_notes(notes, detected, audio, *, origin, start, end):
    """Supplement and shorten the selected melody while keeping existing attacks."""
    @lru_cache(maxsize=96)
    def spectrum(frame):
        center = frame * HOP
        window = audio[center - WINDOW // 2:center + WINDOW // 2]
        return np.abs(np.fft.rfft(window * HANN, FFT_SIZE))

    @lru_cache(maxsize=None)
    def attack_partials(onset, pitch):
        frame = round((onset - origin) * RATE / HOP)
        if (frame - 9) * HOP < WINDOW // 2 or (frame + 5) * HOP + WINDOW // 2 > len(audio):
            return 0
        prior = np.median([spectrum(i) for i in range(frame - 9, frame - 4)], axis=0)
        after = np.median([spectrum(i) for i in range(frame + 1, frame + 6)], axis=0)
        fundamental = 440 * 2 ** ((pitch - 69) / 12) * FFT_SIZE / RATE
        count = 0
        for harmonic in range(1, 7):
            center = fundamental * harmonic
            low = max(6, int(np.ceil(.975 * center)))
            high = min(len(after) - 6, int(1.025 * center) + 1)
            if low < high:
                peak = low + int(np.argmax(after[low:high]))
                noise = max(after[peak - 6], after[peak + 6], .04)
                if after[peak] >= 2 * max(noise, prior[peak]):
                    count += 1
        return count

    def adjacent(left, right):
        return .055 <= right[0] - left[0] <= .190 and 1 <= abs(right[2] - left[2]) <= 7

    by_pitch = defaultdict(list)
    anchors = []
    for index, note in sorted(enumerate(notes), key=lambda entry: entry[1][0]):
        onset, _, pitch, _ = note
        by_pitch[pitch].append((index, note))
        if start <= onset < end and pitch >= 60:
            if anchors and onset - anchors[-1][0] < .042:
                if pitch > anchors[-1][1][2]:
                    anchors[-1] = (anchors[-1][0], note, index)
            else:
                anchors.append((onset, note, index))
    if len(anchors) < 3:
        return notes, 0, 0

    candidates = sorted(note for note in detected if start <= note[0] < end and note[2] >= 60 and note[3] >= 50)
    candidate_start = itemgetter(0)
    groups = []
    group = []
    # A chord contributes its top attack. Keep at most one supported missing
    # strike between two original attacks so harmony does not become a run.
    for (_, note, index), (_, following, _) in pairwise(anchors):
        group.append((note, index))
        credible = attack_partials(note[0], note[2]) and attack_partials(following[0], following[2])
        bridge = None
        if credible and .110 <= following[0] - note[0] <= .380:
            first = bisect_left(candidates, note[0] + .055, key=candidate_start)
            last = bisect_right(candidates, following[0] - .055, key=candidate_start)
            options = [candidate for candidate in candidates[first:last]
                       if adjacent(note, candidate) and adjacent(candidate, following)
                       and candidate[1] - candidate[0] >= .030
                       and attack_partials(candidate[0], candidate[2]) >= 2]
            bridge = max(options, key=lambda n: (attack_partials(n[0], n[2]), n[3]), default=None)
        if bridge is not None:
            group.append((bridge, None))
        elif not credible or not adjacent(note, following):
            groups.append(group)
            group = []
    groups.append([*group, (anchors[-1][1], anchors[-1][2])])

    replacements, added = {}, []
    for group in groups:
        steps = [right[0][0] - left[0][0] for left, right in pairwise(group)]
        if len(steps) < 3 or sum(step <= .140 for step in steps) < 2:
            continue
        shortened, restored = {}, []
        for (note, index), (following, _) in pairwise(group):
            onset, offset, pitch, velocity = note
            release = following[0] - .006
            if index is None:
                offset = min(offset, release, end)
                # The candidate must fit between existing strikes of the same
                # key, including holds whose start is outside the selection.
                if offset - onset < .030 or any(
                    other[0] < offset and onset < shortened.get(i, other)[1] for i, other in by_pitch[pitch]
                ):
                    break
                restored.append([onset, offset, pitch, velocity])
            elif offset > following[0] + .020:
                shortened[index] = [onset, release, pitch, velocity]
        else:
            replacements.update(shortened)
            added.extend(restored)
    if not replacements and not added:
        return notes, 0, 0
    repaired = chain((replacements.get(i, note) for i, note in enumerate(notes)), added)
    return sorted(repaired, key=itemgetter(0)), len(added), len(replacements)
