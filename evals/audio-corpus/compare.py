#!/usr/bin/env python3
"""Offline paired WER comparison. Input hypotheses must come from separately approved runs.

Usage: python3 evals/audio-corpus/compare.py --legacy legacy.json --livekit livekit.json
No audio is uploaded or provider contacted by this script.
"""
import argparse
import json
from pathlib import Path
from wer import wer_pair


def compare(manifest: dict, legacy: dict, livekit: dict) -> dict:
    recordings = [row for row in manifest.get('recordings', [])
                  if row.get('consent', {}).get('speakerConsentGiven')
                  and not row.get('consent', {}).get('withdrawn')]
    if not recordings:
        return {'status': 'no_audio', 'pairedClips': 0, 'message': 'No consented real recordings available'}
    ids = [row['id'] for row in recordings if row['id'] in legacy and row['id'] in livekit]
    totals = {'legacy': {'errors': 0, 'referenceWords': 0},
              'livekit': {'errors': 0, 'referenceWords': 0}}
    for row in recordings:
        if row['id'] not in ids:
            continue
        for name, hypotheses in (('legacy', legacy), ('livekit', livekit)):
            score = wer_pair(row['referenceTranscript'], hypotheses[row['id']])
            totals[name]['errors'] += score['errors']
            totals[name]['referenceWords'] += score['referenceWords']
    for value in totals.values():
        value['wer'] = value['errors'] / value['referenceWords'] if value['referenceWords'] else None
    return {'status': 'ok', 'pairedClips': len(ids),
            'missingLegacy': len(recordings) - sum(row['id'] in legacy for row in recordings),
            'missingLivekit': len(recordings) - sum(row['id'] in livekit for row in recordings),
            'scores': totals}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, default=Path(__file__).with_name('manifest.json'))
    parser.add_argument('--legacy', type=Path, required=True)
    parser.add_argument('--livekit', type=Path, required=True)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text())
    if not manifest.get('recordings'):
        print(json.dumps(compare(manifest, {}, {}), indent=2))
        return
    legacy = json.loads(args.legacy.read_text())['hypotheses']
    livekit = json.loads(args.livekit.read_text())['hypotheses']
    print(json.dumps(compare(manifest, legacy, livekit), indent=2))


if __name__ == '__main__':
    main()
