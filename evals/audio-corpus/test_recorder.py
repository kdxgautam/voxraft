import io
import json
import threading
import unittest
import urllib.error
import urllib.request
import wave
from datetime import date
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

import recorder


def wav_bytes(seconds=1):
    output = io.BytesIO()
    with wave.open(output, 'wb') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b'\0\0' * (16000 * seconds))
    return output.getvalue()


class RecorderTests(unittest.TestCase):
    def test_wav_validation(self):
        self.assertEqual(recorder.audio_info(wav_bytes()), 1)
        with self.assertRaises(ValueError):
            recorder.audio_info(b'not a wav')

    def test_local_upload_replace_and_metadata(self):
        old_audio, old_meta = recorder.AUDIO, recorder.META
        with TemporaryDirectory() as tmp:
            recorder.AUDIO = Path(tmp) / 'audio'
            recorder.META = Path(tmp) / 'local-recordings.json'
            server = ThreadingHTTPServer(('127.0.0.1', 0), recorder.Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f'http://127.0.0.1:{server.server_port}'
            def send(path, method='GET', body=None):
                request = urllib.request.Request(base + path, data=body, method=method)
                try:
                    with urllib.request.urlopen(request) as response:
                        return response.status, response.read()
                except urllib.error.HTTPError as error:
                    body = error.read()
                    error.close()
                    return error.code, body
            try:
                audio = wav_bytes()
                self.assertEqual(send('/api/audio/rec-0001', 'PUT', audio)[0], 200)
                self.assertEqual(send('/api/audio/rec-0001', 'PUT', audio)[0], 409)
                self.assertEqual(send('/audio/rec-0001')[1], audio)
                today = date.today().isoformat()
                metadata = dict(referenceTranscript='Add Redis', speakerId='spk-001', accentGroup='Indian English',
                    nativeLanguages=['English'], ageBand='undisclosed', microphoneType='headset',
                    microphoneModel='Test mic', noiseCondition='quiet_room', consentGiven=True,
                    consentDate=today, consentVersion='v1', allowedUses=['internal_evaluation'],
                    recordedAt=today, freeSpeech=False, verifiedByListening=True,
                    speechStartSeconds=.2, speechEndSeconds=.7)
                self.assertEqual(send('/api/metadata/rec-0001', 'POST', json.dumps(metadata).encode())[0], 200)
                unknown = dict(metadata, accentGroup='undisclosed', nativeLanguages=['undisclosed'],
                    microphoneType='unknown', microphoneModel='unknown', noiseCondition='unknown',
                    consentVersion='recorder-checkbox-v1')
                self.assertEqual(send('/api/metadata/rec-0001', 'POST', json.dumps(unknown).encode())[0], 200)
                self.assertEqual(send('/api/audio/rec-0001?replace=1', 'PUT', audio)[0], 200)
                saved = json.loads(recorder.META.read_text())['slots']['rec-0001']
                self.assertEqual(saved['referenceTranscript'], '')
                self.assertFalse(saved['verifiedByListening'])
                self.assertEqual(send('/api/audio/rec-9999', 'PUT', audio)[0], 404)
            finally:
                server.shutdown(); server.server_close(); thread.join(timeout=2)
                recorder.AUDIO, recorder.META = old_audio, old_meta


if __name__ == '__main__':
    unittest.main()
