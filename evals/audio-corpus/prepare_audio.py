#!/usr/bin/env python3
"""Reversibly prepare verified local WAVs for the frozen corpus.

Copies the original to ignored audio/original/, adds 0.5 s of digital silence at
each end, and scales the speech peak to -9 dBFS. The waveform is otherwise
unchanged. This is preparation for evaluation, not a new human recording.
"""
from array import array
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sys
import tempfile
import wave

HERE = Path(__file__).resolve().parent
AUDIO = HERE / 'audio'
LOCAL = HERE / 'local-recordings.json'
PROVENANCE = HERE / 'audio-preparation.json'
PAD_FRAMES = 8000
TARGET_PEAK = 32768 * 10 ** (-9 / 20)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--write', action='store_true')
    args = parser.parse_args()
    if PROVENANCE.exists():
        parser.error('audio-preparation.json already exists; refusing to pad twice')
    metadata = json.loads(LOCAL.read_text())
    slots = metadata.get('slots', {})
    if len(slots) != 30 or not all(row.get('verifiedByListening') is True for row in slots.values()):
        parser.error('all 30 references must be human verified before preparation')
    original = AUDIO / 'original'
    if original.exists():
        parser.error('audio/original already exists; inspect it before preparation')
    results = []
    prepared: dict[str, bytes] = {}
    for slot, row in sorted(slots.items()):
        path = AUDIO / f'{slot}.wav'
        with wave.open(str(path), 'rb') as wav:
            if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth(), wav.getcomptype()) != (16000, 1, 2, 'NONE'):
                parser.error(f'{slot}: expected mono PCM16 16 kHz WAV')
            raw = array('h');raw.frombytes(wav.readframes(wav.getnframes()))
            if sys.byteorder != 'little':raw.byteswap()
        if not raw:parser.error(f'{slot}: empty WAV')
        peak = max(abs(value) for value in raw)
        gain = TARGET_PEAK / peak
        adjusted = array('h', (max(-32768, min(32767, round(value * gain))) for value in raw))
        samples = array('h', [0]) * PAD_FRAMES + adjusted + array('h', [0]) * PAD_FRAMES
        if sys.byteorder != 'little':samples.byteswap()
        with tempfile.NamedTemporaryFile(suffix='.wav') as temp:
            with wave.open(temp.name, 'wb') as wav:
                wav.setnchannels(1);wav.setsampwidth(2);wav.setframerate(16000)
                wav.writeframes(samples.tobytes())
            prepared[slot] = Path(temp.name).read_bytes()
        results.append({'slot': slot, 'originalSha256': digest(path),
                        'preparedSha256': hashlib.sha256(prepared[slot]).hexdigest(),
                        'gainDb': round(20 * math.log10(gain), 3),
                        'addedSilenceSecondsEachSide': 0.5,
                        'originalFrames': len(raw), 'preparedFrames': len(raw) + 2 * PAD_FRAMES})
    print(json.dumps({'clips': len(results), 'originalSeconds': round(sum(r['originalFrames'] for r in results)/16000, 3),
                      'preparedSeconds': round(sum(r['preparedFrames'] for r in results)/16000, 3),
                      'maxGainDb': max(abs(r['gainDb']) for r in results)}, indent=2))
    if not args.write:return 0
    original.mkdir(mode=0o700)
    for slot in sorted(slots):
        path = AUDIO / f'{slot}.wav'
        shutil.copy2(path, original / path.name)
        path.write_bytes(prepared[slot]);os.chmod(path, 0o600)
        row = slots[slot]
        row['speechStartSeconds'] = round(row['speechStartSeconds'] + 0.5, 3)
        row['speechEndSeconds'] = round(row['speechEndSeconds'] + 0.5, 3)
        note = row.get('notes', '').strip()
        row['notes'] = (note + ' | ' if note else '') + 'Evaluation copy: peak normalized to -9 dBFS and 0.5 s digital silence added at each end; original stored locally.'
    LOCAL.write_text(json.dumps(metadata, indent=2) + '\n')
    os.chmod(LOCAL, 0o600)
    PROVENANCE.write_text(json.dumps({'method': 'pcm16-linear-gain-and-digital-silence-v1', 'clips': results}, indent=2) + '\n')
    os.chmod(PROVENANCE, 0o600)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
