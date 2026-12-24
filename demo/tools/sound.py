# python3 -I sound.py <sounds.json> <out.wav>
# Turns the sound list written by render.mjs into a stereo track. Every sound is computed here; no samples are used.
import array, json, math, random, sys, wave

RATE, PEAK_DB = 48000, -6
rnd = random.Random(24)
note = lambda n: 440 * 2 ** ((n - 69) / 12)  # MIDI number to Hz


def tone(sec, freq, decay, attack=.0015):
    """A sine that dies away; freq is a number or a function of time."""
    out, phase = [], 0.0
    for i in range(int(sec * RATE)):
        t = i / RATE
        phase += 2 * math.pi * (freq(t) if callable(freq) else freq) / RATE
        out.append(math.sin(phase) * math.exp(-t / decay) * min(1, t / attack))
    return out


def air(sec, start, end, shape, q=1.2):
    """Noise through a band-pass filter whose centre glides from start to end Hz."""
    out, low, band, n = [], 0.0, 0.0, int(sec * RATE)
    for i in range(n):
        x = i / n
        f = 2 * math.sin(math.pi * start * (end / start) ** x / RATE)
        low += f * band
        band += f * (rnd.uniform(-1, 1) - low - band / q)
        out.append(band * shape(x))
    return out


bell_curve = lambda x: math.sin(math.pi * x) ** 2
fade = lambda k: lambda x: math.exp(-x * k) * min(1, x * 60)


def mix(*parts):
    """Add (samples, gain, delay in seconds) together."""
    out = [0.0] * max(len(s) + int(d * RATE) for s, _, d in parts)
    for s, gain, delay in parts:
        at = int(delay * RATE)
        for i, v in enumerate(s):
            out[at + i] += v * gain
    return out


def wood(n, decay=.26):  # a marimba bar
    f = note(n)
    return mix((tone(decay * 5, f, decay), 1, 0), (tone(.3, f * 3.93, decay / 4), .22, 0), (tone(.1, f * 9.2, decay / 10), .06, 0))


def bell(n, decay=.55):
    f = note(n)
    return mix((tone(decay * 4, f, decay), 1, 0), (tone(1, f * 2.76, decay / 3), .3, 0), (tone(.5, f * 5.4, decay / 8), .12, 0))


KINDS = {  # name: (level in dB, function of the running number)
    'key': (-15, lambda n: mix((air(.03, 2600 + n * 97 % 500, 2100, fade(9), 2), .9, 0), (tone(.06, 205 + n * 13 % 30, .011), .7, 0))),
    'tap': (-9, lambda n: mix((tone(.12, lambda t: 640 + 620 * math.exp(-t / .012), .024), 1, 0), (air(.012, 3200, 2400, fade(6), 2), .5, 0))),
    'pop': (-11, lambda n: mix((tone(.2, lambda t: note(55 + n) * (1 + .9 * min(1, t / .055)), .045), 1, 0), (air(.12, 1500, 900, fade(6)), .5, 0))),
    'ask': (-9, lambda n: mix((wood(64 + n * 2, .16), .8, 0), (wood(70 + n * 2, .22), 1, .11))),
    'fall': (-14, lambda n: air(.75, 1900, 240, bell_curve)),
    'rise': (-9, lambda n: mix(*((wood(p, .34), 1 - i * .1, i * .085) for i, p in enumerate((60, 64, 67, 72))))),
    'flick': (-24, lambda n: air(.3, 800, 2300, bell_curve)),
    'slide': (-19, lambda n: air(.42, 500, 1900, bell_curve)),
    'mark': (-27, lambda n: air(.32, 3600, 5200, lambda x: min(1, x * 12, (1 - x) * 6))),
    'tick': (-20, lambda n: tone(.05, 760 + n * 48, .009)),
    'note': (-6, lambda n: wood((79, 76, 72)[n], .32)),
    'best': (-9, lambda n: mix(*((bell(p), 1 - i * .12, i * .075) for i, p in enumerate((84, 88, 91))))),
    'end': (-7, lambda n: mix(*((wood(p, .5), .9, i * .07) for i, p in enumerate((60, 67, 72, 76))), (bell(84, .8), .35, .3))),
}


def room(x):
    """A short, quiet reverb so the sounds share one space."""
    wet = [0.0] * len(x)
    for delay, back in ((1433, .74), (1601, .72), (1867, .70), (2053, .68)):
        line, at = [0.0] * delay, 0
        for i, v in enumerate(x):
            y = line[at]
            line[at] = v + y * back
            wet[i] += y * .25
            at = at + 1 if at + 1 < delay else 0
    for delay in (241, 83):
        line, at = [0.0] * delay, 0
        for i, v in enumerate(wet):
            y = line[at] - .6 * v
            line[at] = v + .6 * y
            wet[i] = y
            at = at + 1 if at + 1 < delay else 0
    return wet


plan = json.load(open(sys.argv[1], encoding='utf-8'))
size = round(plan['dur'] * RATE)
dry, report = [0.0] * size, {}
for s in plan['sounds']:
    level, make = KINDS[s['kind']]
    sample = make(s['n'])
    gain = 10 ** (level / 20) / max(map(abs, sample))
    at = round(s['at'] * RATE)
    for i, v in enumerate(sample[:size - at]):
        dry[at + i] += v * gain * min(1, (len(sample) - i) / 240)  # never end on a click
    report[s['kind']] = report.get(s['kind'], 0) + 1
wet = room(dry)
left = [a + .16 * b for a, b in zip(dry, wet)]
right = [a + .16 * b for a, b in zip(dry, [0.0] * 331 + wet)]  # a late right side makes the room wide
gain = 10 ** (PEAK_DB / 20) / max(max(map(abs, left)), max(map(abs, right)))
tail = int(.35 * RATE)
data = array.array('h')
for i, (a, b) in enumerate(zip(left, right)):
    g = gain * min(1, (size - i) / tail) * 32767
    data.append(round(a * g))
    data.append(round(b * g))
with wave.open(sys.argv[2], 'wb') as w:
    w.setnchannels(2)
    w.setsampwidth(2)
    w.setframerate(RATE)
    w.writeframes(data.tobytes())
print(round(size / RATE, 2), 's', report)
