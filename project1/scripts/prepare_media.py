"""Download an authorized Blender film and produce aligned fragmented MP4 clips."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import zipfile
import httpx
import imageio_ffmpeg

ROOT = Path(__file__).resolve().parents[1]
URL = 'https://download.blender.org/peach/bigbuckbunny_movies/BigBuckBunny_640x360.m4v.zip'
SOURCE = ROOT / 'media' / 'source'
ATTR = '(c) copyright 2008, Blender Foundation / www.bigbuckbunny.org'

def main():
    SOURCE.mkdir(parents=True, exist_ok=True)
    archive = SOURCE / 'bbb.zip'
    movie = SOURCE / 'bbb.m4v'
    if not movie.exists():
        if not archive.exists():
            part = archive.with_suffix('.part')
            with httpx.stream('GET', URL, timeout=90, follow_redirects=True) as r:
                r.raise_for_status()
                with part.open('wb') as out:
                    for chunk in r.iter_bytes(1024 * 1024):
                        out.write(chunk)
            part.replace(archive)
        with zipfile.ZipFile(archive) as z:
            name = next(n for n in z.namelist() if n.lower().endswith(('.mp4', '.m4v')) and not n.startswith('__MACOSX'))
            with z.open(name) as src, movie.open('wb') as out:
                shutil.copyfileobj(src, out)
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    catalog = []
    for cid, title, start, desc in [
        ('bbb-meadow', '森林初醒', 30, '晨光、草地与一位温柔的森林住客。'),
        ('bbb-trouble', '不速之客', 180, '平静被打破，一场林间追逐即将开始。'),
        ('bbb-flight', '林间奇遇', 360, '换一个角度，重返这片充满惊喜的森林。'),
    ]:
        base = ROOT / 'media' / 'node-a' / cid
        base.mkdir(parents=True, exist_ok=True)
        variants = []
        for quality, width, height, bitrate in [('low', 426, 240, 260000), ('high', 640, 360, 1000000)]:
            dest = base / quality
            dest.mkdir(exist_ok=True)
            subprocess.run([ff, '-hide_banner', '-loglevel', 'error', '-y', '-ss', str(start), '-i', str(movie),
                '-t', '64', '-vf', f'scale={width}:{height},setsar=1', '-r', '24', '-c:v', 'libx264',
                '-profile:v', 'main', '-level', '3.0', '-pix_fmt', 'yuv420p', '-preset', 'fast',
                '-b:v', str(bitrate), '-minrate', str(bitrate), '-maxrate', str(bitrate), '-bufsize', str(bitrate*2),
                '-x264-params', 'nal-hrd=cbr:force-cfr=1', '-g', '96', '-keyint_min', '96', '-sc_threshold', '0',
                '-c:a', 'aac', '-b:a', '64000', '-ac', '2', '-ar', '48000',
                '-f', 'hls', '-hls_time', '4', '-hls_list_size', '0', '-hls_segment_type', 'fmp4',
                '-hls_fmp4_init_filename', 'init.mp4', '-hls_segment_filename', str(dest/'seg%03d.m4s'),
                str(dest/'index.m3u8')], check=True, cwd=dest)
            files = {p.name: {'size': p.stat().st_size, 'sha256': hashlib.sha256(p.read_bytes()).hexdigest()}
                     for p in dest.iterdir() if p.suffix in ('.m4s', '.mp4')}
            durations = [float(line.split(':')[1].rstrip(',')) for line in (dest/'index.m3u8').read_text().splitlines() if line.startswith('#EXTINF')]
            variants.append({'id': quality, 'label': f'{height}p', 'bandwidth': bitrate+64000,
                             'width': width, 'height': height, 'files': files, 'durations': durations})
        poster = ROOT / 'web' / 'posters' / f'{cid}.jpg'
        poster.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([ff, '-hide_banner', '-loglevel', 'error', '-y', '-ss', str(start+12), '-i', str(movie),
                        '-frames:v', '1', '-vf', 'scale=960:-1', str(poster)], check=True)
        catalog.append({'id': cid, 'title': title, 'description': desc, 'duration': sum(durations),
                        'segments': len(durations), 'segment_seconds': 4, 'source_start': start,
                        'poster': f'/static/posters/{cid}.jpg', 'variants': variants,
                        'attribution': ATTR, 'license': 'CC BY 3.0', 'source_url': URL,
                        'license_url': 'https://peach.blender.org/about/',
                        'mime': 'video/mp4; codecs="avc1.4d401e, mp4a.40.2"'})
        print(f'Prepared {cid}', flush=True)
    shutil.copytree(ROOT/'media'/'node-a', ROOT/'media'/'node-b', dirs_exist_ok=True)
    (ROOT/'media'/'catalog.json').write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding='utf-8')
    (SOURCE/'provenance.json').write_text(json.dumps({'download_url': URL, 'license_url': 'https://peach.blender.org/about/',
        'license': 'CC BY 3.0', 'attribution': ATTR, 'modifications': 'Three 64-second excerpts, scaled and transcoded into aligned 240p/360p H.264/AAC fMP4 segments.',
        'original_sha256': hashlib.sha256(movie.read_bytes()).hexdigest()}, ensure_ascii=False, indent=2), encoding='utf-8')

if __name__ == '__main__':
    main()
