"""Create the six requested LOCAL reference|render comparisons and pixel measurements."""
import json
import subprocess
from pathlib import Path
from PIL import Image, ImageChops, ImageDraw, ImageStat

DATA = Path(__file__).resolve().parents[2] / 'data'
OUT = DATA / 'calibration'
rows = []
for number in [1, 2]:
    manifest = json.loads((OUT / f'render-{number}.log').read_text())
    for time in [5, 23, 96]:
        frames = []
        for label, source in [('reference', DATA / f'templates/reference/reference-{number}.mp4'), ('ours', Path(manifest['path']))]:
            frame = OUT / f'comparison-{number}-{time:03d}-{label}.png'
            subprocess.run(['ffmpeg','-hide_banner','-nostdin','-y','-loglevel','error','-ss',str(time),'-i',str(source),'-frames:v','1','-update','1',str(frame)], check=True)
            image = Image.open(frame).convert('RGB')
            assert image.size == (1920, 1080)
            frames.append(image)
        comparison = Image.new('RGB', (3840, 1110), '#111827')
        comparison.paste(frames[0], (0, 30)); comparison.paste(frames[1], (1920, 30))
        draw = ImageDraw.Draw(comparison)
        draw.text((16, 8), f'Reference {number} | t={time}s', fill='white')
        draw.text((1936, 8), f'ac-video | t={time}s (see provenance for capture limits)', fill='white')
        filename = f'comparison-{number}-{time:03d}.png'
        comparison.save(OUT / filename)
        difference = ImageChops.difference(frames[0], frames[1])
        rows.append({'reference': number, 'timeSec': time, 'image': str(OUT / filename),
                     'meanAbsoluteRgbError': round(sum(ImageStat.Stat(difference).mean) / 3, 3),
                     'backgroundLeft1536pxError': round(sum(ImageStat.Stat(difference.crop((0,0,1536,1080))).mean) / 3, 3),
                     'independentBackground': number == 2, 'independentHeader': False,
                     'renderElapsedSec': manifest['elapsedSec']})
assert len(rows) == 6
(OUT / 'comparison-metrics.json').write_text(json.dumps(rows, indent=2) + '\n')
print(json.dumps(rows, indent=2))
