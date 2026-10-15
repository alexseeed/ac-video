"""Local-only reference analysis; Pillow is already installed, no network or secrets."""
import json
import subprocess
from pathlib import Path
from PIL import Image, ImageChops, ImageStat

DATA = Path(__file__).resolve().parents[2] / 'data'
OUT = DATA / 'calibration'
SCALE = 8
TIMES = [n / 4 for n in range(444) if n / 4 < 17.5 or n / 4 >= 87.375]

def frames(number):
    raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(DATA / f'templates/reference/reference-{number}.mp4'), '-vf', 'fps=4,scale=240:135,format=gray', '-f', 'rawvideo', '-'])
    return {t: Image.frombytes('L', (240, 135), raw[round(t * 4) * 32400:(round(t * 4) + 1) * 32400]) for t in TIMES}

def error(a, b):
    return ImageStat.Stat(ImageChops.difference(a, b)).mean[0]

def independent_offsets(images, number):
    screenshot = Image.open(OUT / f'website-{number}.png').convert('L')
    screenshot = screenshot.resize((240, round(screenshot.height / SCALE)))
    rows = []
    for t, frame in images.items():
        region = frame.crop((45, 15, 190, 95))
        score, offset = min((error(region, screenshot.crop((45, y + 15, 190, y + 95))), y) for y in range(screenshot.height - 135 + 1))
        rows.append({'time': t, 'offsetPx': offset * SCALE, 'meanLumaError': round(score, 3)})
    return rows

def relative_offsets(images):
    rows = []
    previous = None
    position = 0
    for t, frame in images.items():
        if previous is None or t == 87.5:
            position, score = 0, 0
        else:
            # Only quarter-second neighbours: ±384px is enough for the recorded wheel moves.
            candidates = []
            for dy in range(-48, 49):
                y = max(15, 15 - dy)
                height = min(120 - y, 120 - y - dy)
                if height < 40:
                    continue
                a = frame.crop((40, y, 190, y + height))
                b = previous.crop((40, y + dy, 190, y + dy + height))
                candidates.append((error(a, b), dy))
            score, dy = min(candidates)
            position += dy * SCALE
        rows.append({'time': t, 'offsetPx': position, 'meanLumaError': round(score, 3)})
        previous = frame
    return rows

images = {number: frames(number) for number in [1, 2]}
assert all(len(items) == len(TIMES) and all(frame.size == (240, 135) for frame in items.values()) for items in images.values())
measurements = {'scalePx': SCALE, 'sampleIntervalSec': .25,
                'reference2Independent': independent_offsets(images[2], 2),
                'reference2Relative': relative_offsets(images[2]),
                'reference1Relative': relative_offsets(images[1])}
assert len(measurements['reference2Independent']) == len(TIMES)
assert all(0 <= row['offsetPx'] <= 8000 - 1080 for row in measurements['reference2Independent'])
(OUT / 'scroll-measurements.json').write_text(json.dumps(measurements, indent=2) + '\n')
for key in ['reference2Independent', 'reference1Relative']:
    print(key)
    print([(row['time'], row['offsetPx'], row['meanLumaError']) for row in measurements[key] if row['time'] % 1 == 0])
