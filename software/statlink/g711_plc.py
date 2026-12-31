"""
g711_plc.py -- packet loss concealment for G.711: ITU-T G.711 Appendix I (09/99),
a port of the reference code in its section I.3. 8 kHz, 10 ms frames, int16.

A lost frame is filled by repeating the last pitch period; after 10 and 20 ms a
second and third period join in, from 10 ms on the level falls by 20 % per 10 ms,
and after 60 ms there is silence. The output is 30 samples (3.75 ms) late.
"""
import numpy as np

FRAME, HISTORY, LATE = 80, 390, 30          # samples
PITCH_MIN, PITCH_MAX, CORR = 40, 120, 160
FADE = 0.2                                  # per 10 ms
MIN_POWER = 250.0


def _overlap(left, right):
    up = np.arange(1, len(left) + 1) / len(left)
    return np.clip((1 - up) * left + up * right, -32768, 32767)


class Plc:
    def __init__(self):
        self.history = np.zeros(HISTORY)
        self.erased = 0

    def good(self, frame):
        s = np.asarray(frame, float).copy()
        if self.erased:                     # blend from the synthetic signal
            n = min(self.overlap + (self.erased - 1) * 32, FRAME)
            gain = max(0.0, 1 - (self.erased - 1) * FADE)
            s[:n] = np.trunc(_overlap(self._speech(n) * gain, s[:n]))
            self.erased = 0
        return self._save(s)

    def lost(self):
        if self.erased == 0:
            self.buf = self.history.copy()
            self.pitch = self._find_pitch()
            self.overlap = self.pitch >> 2
            self.last = self.buf[-self.overlap:].copy()
            self.offset, self.length = 0, self.pitch
            self._join()
            self.history[-self.overlap:] = np.trunc(self.buf[-self.overlap:])
            out = self._speech(FRAME)
        elif self.erased <= 2:              # one more period to repeat
            offset = self.offset
            old = self._speech(self.overlap)
            while offset > self.pitch:
                offset -= self.pitch
            self.offset = offset
            self.length += self.pitch
            self._join()
            out = self._speech(FRAME)
            out[:self.overlap] = np.trunc(_overlap(old, out[:self.overlap]))
            out = self._fade(out)
        elif self.erased <= 5:
            out = self._fade(self._speech(FRAME))
        else:
            out = np.zeros(FRAME)
        self.erased += 1
        return self._save(out)

    def _save(self, s):
        self.history = np.concatenate([self.history[FRAME:], s])
        return self.history[-FRAME - LATE:-LATE].astype(np.int16)

    def _join(self):
        """Make the end of the buffer run smoothly into the repeated part's start."""
        start, n = HISTORY - self.length, self.overlap
        self.buf[-n:] = _overlap(self.last, self.buf[start - n:start])

    def _speech(self, n):
        k = (self.offset + np.arange(n)) % self.length
        self.offset = (self.offset + n) % self.length
        return np.trunc(self.buf[HISTORY - self.length + k])

    def _fade(self, s):
        gain = 1 - (self.erased - 1) * FADE - np.arange(FRAME) * FADE / FRAME
        return np.trunc(s * gain)

    def _find_pitch(self):
        ref = self.buf[-CORR:]
        r = self.buf[-CORR - PITCH_MAX:]
        span = PITCH_MAX - PITCH_MIN

        def score(j, step):
            seg = r[j:j + CORR:step]
            return seg @ ref[::step] / np.sqrt(max(seg @ seg, MIN_POWER))

        coarse = range(0, span + 1, 2)
        c = [score(j, 2) for j in coarse]
        best = max(i for i, v in zip(coarse, c) if v == max(c))     # the last maximum
        fine = range(max(0, best - 1), min(span, best + 1) + 1)
        f = [score(j, 1) for j in fine]
        return PITCH_MAX - fine[int(np.argmax(f))]
