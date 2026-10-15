"""Calibration-only fallback after the single allowed live capture timed out.

shortcut: prospect 1 has no independent full screenshot; never use this mosaic outside
local calibration, and replace it only after a separately authorized fresh capture.
"""
import json
import subprocess
from pathlib import Path
from PIL import Image, ImageDraw

DATA = Path(__file__).resolve().parents[2] / 'data'
OUT = DATA / 'calibration'
measurements = json.loads((OUT / 'scroll-measurements.json').read_text())['reference1Relative']
measurements = [row for row in measurements if row['time'] < 17.5 or row['time'] >= 87.5]
canvas = Image.new('RGB', (1920, 8000), 'white')
coverage = Image.new('L', canvas.size)
mask = Image.new('L', (1920, 1080), 255)
draw = ImageDraw.Draw(mask)
draw.rectangle((0, 0, 1919, 72), fill=0)
draw.ellipse((1534, 694, 1886, 1046), fill=0)
draw.rectangle((1820, 940, 1919, 1079), fill=0)
command = ['ffmpeg', '-v', 'error', '-i', str(DATA / 'templates/reference/reference-1.mp4'),
           '-vf', "fps=4,select='lt(t,17.5)+gte(t,87.5)'", '-fps_mode', 'vfr', '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-']
process = subprocess.Popen(command, stdout=subprocess.PIPE)
for row in measurements:
    raw = process.stdout.read(1920 * 1080 * 3)
    if len(raw) != 1920 * 1080 * 3:
        raise RuntimeError('Incomplete local reference frame')
    frame = Image.frombytes('RGB', (1920, 1080), raw)
    offset = max(0, row['offsetPx'])
    canvas.paste(frame, (0, offset), mask)
    coverage.paste(mask, (0, offset), mask)
if process.wait() != 0:
    raise RuntimeError('Reference decoding failed')
canvas.save(OUT / 'website-1.png')
coverage.save(OUT / 'website-1-coverage.png')
provenance = {'independent': False, 'reason': 'single live screenshot exceeded the 20-second deadline',
              'source': 'local reference frames only; fixed header from the single authorized live navigation',
              'width': 1920, 'height': 8000, 'coverageFraction': round(sum(coverage.histogram()[1:]) / (1920 * 8000), 4)}
(OUT / 'website-1-provenance.json').write_text(json.dumps(provenance, indent=2) + '\n')
print(json.dumps(provenance))
