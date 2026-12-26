#!/usr/bin/env python3
"""Local-only recorder for the frozen M2 audio plan. No provider or Cloud calls."""
import argparse
import json
import os
import re
import struct
import tempfile
import threading
import wave
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

HERE = Path(__file__).resolve().parent
PLAN = json.loads((HERE / 'recording-plan.json').read_text())
SLOTS = {item['slot']: item for item in PLAN['prompts']}
META = HERE / 'local-recordings.json'
AUDIO = HERE / 'audio'
MAX_BODY = 2_000_000
METADATA_LOCK = threading.Lock()


def audio_info(data: bytes) -> float:
    """Validate exactly one bounded PCM WAV and return submitted duration."""
    if len(data) > MAX_BODY or len(data) < 44:
        raise ValueError('Recording size is invalid')
    import io
    try:
        with wave.open(io.BytesIO(data), 'rb') as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (1, 2, 16000, 'NONE'):
                raise ValueError('Expected 16 kHz mono PCM16 WAV')
            frames = wav.getnframes()
            if frames < 3200 or frames > 480000:
                raise ValueError('Recording must be 0.2 to 30 seconds')
            wav.readframes(frames)
            return frames / 16000
    except (wave.Error, EOFError, struct.error) as exc:
        raise ValueError('Invalid WAV file') from exc


def load_metadata() -> dict:
    if META.is_symlink():
        raise ValueError('Refusing a symlink metadata path')
    if not META.exists():
        return {'slots': {}}
    value = json.loads(META.read_text())
    return value if isinstance(value, dict) and isinstance(value.get('slots'), dict) else {'slots': {}}


def atomic_write(path: Path, data: bytes) -> None:
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError('Refusing a symlink recording path')
    path.parent.mkdir(mode=0o700, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.recording-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, 0o600)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def validate_metadata(value: dict, duration_seconds: float) -> dict:
    if not isinstance(value, dict):
        raise ValueError('Metadata must be an object')
    required = ('referenceTranscript', 'speakerId', 'accentGroup', 'nativeLanguages', 'ageBand',
                'microphoneType', 'microphoneModel', 'noiseCondition', 'consentGiven',
                'consentDate', 'consentVersion', 'allowedUses', 'recordedAt', 'freeSpeech', 'verifiedByListening',
                'speechStartSeconds', 'speechEndSeconds')
    if any(key not in value for key in required):
        raise ValueError('Complete the recording metadata')
    if not isinstance(value['referenceTranscript'], str) or not value['referenceTranscript'].strip() or len(value['referenceTranscript']) > 1000:
        raise ValueError('Type the words you heard in the recording')
    if not re.fullmatch(r'spk-[0-9]{3}', value['speakerId']):
        raise ValueError('Use a pseudonymous speaker ID such as spk-001')
    if not isinstance(value['consentGiven'], bool) or not value['consentGiven']:
        raise ValueError('Speaker consent is required before saving')
    if value['consentDate'] != date.today().isoformat() and not re.fullmatch(r'20[0-9]{2}-[0-9]{2}-[0-9]{2}', str(value['consentDate'])):
        raise ValueError('Enter a valid consent date')
    if not isinstance(value['nativeLanguages'], list) or not value['nativeLanguages'] or not all(isinstance(x, str) and 0 < len(x) <= 50 for x in value['nativeLanguages']):
        raise ValueError('Enter at least one native language')
    if value['ageBand'] not in ('18-24', '25-34', '35-44', '45-54', '55+', 'undisclosed'):
        raise ValueError('Select an age band')
    if value['microphoneType'] not in ('unknown', 'headset', 'laptop_builtin', 'phone', 'usb_condenser', 'bluetooth_earbuds', 'other'):
        raise ValueError('Select a microphone type')
    if value['noiseCondition'] not in ('unknown', 'quiet_room', 'office_background', 'cafe_babble', 'street_traffic', 'fan_or_keyboard', 'other'):
        raise ValueError('Select a noise condition')
    if not isinstance(value['allowedUses'], list) or 'internal_evaluation' not in value['allowedUses']:
        raise ValueError('Internal evaluation consent is required')
    for field in ('accentGroup', 'microphoneModel', 'consentVersion'):
        if not isinstance(value[field], str) or not value[field].strip() or len(value[field]) > 100:
            raise ValueError(f'Enter {field}')
    for field in ('recordedAt', 'consentDate'):
        try:
            date.fromisoformat(value[field])
        except (TypeError, ValueError) as exc:
            raise ValueError(f'Enter a valid {field}') from exc
    if type(value['freeSpeech']) is not bool:
        raise ValueError('freeSpeech must be true or false')
    if type(value['verifiedByListening']) is not bool:
        raise ValueError('verifiedByListening must be true or false')
    start, end = value['speechStartSeconds'], value['speechEndSeconds']
    if (type(start) not in (int, float) or type(end) not in (int, float)
            or not 0 <= start < end <= duration_seconds + 0.01):
        raise ValueError('Mark speech start and end within the saved recording')
    if value.get('snrDb') is not None and (type(value['snrDb']) not in (int, float) or not -20 <= value['snrDb'] <= 100):
        raise ValueError('snrDb must be a plausible number or blank')
    if not isinstance(value.get('notes', ''), str) or len(value.get('notes', '')) > 500:
        raise ValueError('Notes are too long')
    return {key: value[key] for key in required} | {'snrDb': value.get('snrDb'), 'notes': value.get('notes', '')}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Do not put transcript content or request bodies in logs.
        pass

    def _reply(self, status: int, body: bytes, content_type='application/json'):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status, value):
        self._reply(status, json.dumps(value).encode())

    def _path(self):
        return urlsplit(self.path).path

    def _slot(self, prefix):
        slot = self._path().removeprefix(prefix)
        return slot if slot in SLOTS and self._path() == prefix + slot else None

    def _body(self):
        length = self.headers.get('Content-Length', '')
        if not length.isdecimal() or int(length) > MAX_BODY:
            raise ValueError('Request body exceeds the local recording limit')
        return self.rfile.read(int(length))

    def _safe_host(self):
        return self.headers.get('Host', '').split(':')[0] in ('127.0.0.1', 'localhost')

    def _safe_write(self):
        origin = self.headers.get('Origin')
        expected = f'http://{self.headers.get("Host", "")}'
        return self._safe_host() and (not origin or origin == expected)

    def do_GET(self):
        if not self._safe_write():
            return self._json(403, {'error': 'Localhost only'})
        path = self._path()
        if path == '/':
            return self._reply(200, (HERE / 'recorder.html').read_bytes(), 'text/html; charset=utf-8')
        if path == '/api/state':
            if AUDIO.is_symlink():
                return self._json(409, {'error': 'Refusing a symlink audio directory'})
            if META.is_symlink():
                return self._json(409, {'error': 'Refusing a symlink metadata path'})
            recordings = {}
            for slot in SLOTS:
                file = AUDIO / f'{slot}.wav'
                if file.exists():
                    if file.is_symlink():
                        recordings[slot] = {'invalid': True}
                        continue
                    try:
                        recordings[slot] = {'durationSeconds': audio_info(file.read_bytes())}
                    except ValueError:
                        recordings[slot] = {'invalid': True}
            return self._json(200, {'plan': PLAN, 'metadata': load_metadata()['slots'], 'recordings': recordings})
        slot = self._slot('/audio/')
        if slot:
            file = AUDIO / f'{slot}.wav'
            if AUDIO.is_symlink() or file.is_symlink():
                return self._json(409, {'error': 'Refusing a symlink recording path'})
            return self._reply(200, file.read_bytes(), 'audio/wav') if file.exists() else self._json(404, {'error': 'No recording'})
        self._json(404, {'error': 'Not found'})

    def do_PUT(self):
        if not self._safe_host():
            return self._json(403, {'error': 'Localhost only'})
        slot = self._slot('/api/audio/')
        if not slot:
            return self._json(404, {'error': 'Unknown slot'})
        file = AUDIO / f'{slot}.wav'
        if AUDIO.is_symlink() or file.is_symlink():
            return self._json(409, {'error': 'Refusing a symlink recording path'})
        replace = parse_qs(urlsplit(self.path).query).get('replace') == ['1']
        if file.exists() and not replace:
            return self._json(409, {'error': 'Choose Replace to overwrite this recording'})
        try:
            data = self._body()
            seconds = audio_info(data)
            atomic_write(file, data)
            with METADATA_LOCK:
                metadata = load_metadata()
                if slot in metadata['slots']:
                    metadata['slots'][slot]['verifiedByListening'] = False
                    metadata['slots'][slot]['referenceTranscript'] = ''
                    atomic_write(META, json.dumps(metadata, indent=2).encode())
        except ValueError as exc:
            return self._json(422, {'error': str(exc)})
        self._json(200, {'slot': slot, 'durationSeconds': seconds})

    def do_POST(self):
        if not self._safe_write():
            return self._json(403, {'error': 'Localhost only'})
        slot = self._slot('/api/metadata/')
        if not slot:
            return self._json(404, {'error': 'Unknown slot'})
        try:
            file = AUDIO / f'{slot}.wav'
            if not file.exists() or file.is_symlink() or AUDIO.is_symlink():
                raise ValueError('Save a local recording before metadata')
            data = validate_metadata(json.loads(self._body()), audio_info(file.read_bytes()))
            with METADATA_LOCK:
                metadata = load_metadata()
                metadata['slots'][slot] = data
                atomic_write(META, json.dumps(metadata, indent=2).encode())
        except (ValueError, json.JSONDecodeError) as exc:
            return self._json(422, {'error': str(exc)})
        self._json(200, {'slot': slot, 'saved': True})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args()
    server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    print(f'Open http://127.0.0.1:{server.server_port}/ in this computer only')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
