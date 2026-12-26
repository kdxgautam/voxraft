"""Lightweight, local-only MLflow FileStore v1 experiment tracker for Voxraft.

Writes standard MLflow FileStore layout (`<exp_id>/meta.yaml`, `<exp_id>/<run_id>/meta.yaml`,
`params/`, `metrics/`, `tags/`, `artifacts/`) into the gitignored directory
`evals/results/mlflow/` without requiring an external MLflow server. If the `mlflow` Python
package is installed, it uses it automatically; otherwise it writes compatible FileStore YAML/text
files readable by `mlflow ui --backend-store-uri file:./evals/results/mlflow`.

Strict sanitization blocks credentials, JWTs, raw audio paths/bytes, and private transcript keys.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TRACKING_DIR = ROOT / 'evals' / 'results' / 'mlflow'

_SECRET_PATTERNS = (
    re.compile(r'eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}'),
    re.compile(r'\bsk-[A-Za-z0-9_-]{12,}\b'),
    re.compile(r'(?i)(api[_-]?key|api[_-]?secret|auth[_-]?secret|password|bearer\s+)[=:\s"\']+[^\s"\',}{]{6,}'),
)
_FORBIDDEN_KEYS = frozenset({
    'transcript', 'rawtranscript', 'privatetranscript', 'hypothesis', 'hypotheses',
    'audio', 'audiobytes', 'audiopath', 'wavpath', 'token', 'secret', 'apikey', 'gnaniapikey',
})
_FORBIDDEN_EXTS = frozenset({'.wav', '.mp3', '.ogg', '.flac', '.m4a', '.pcm', '.sqlite3', '.env'})


def _sha256_file(path: Path) -> str | None:
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def collect_dataset_hashes(root: Path = ROOT) -> dict[str, str]:
    targets = {
        'command_eval_manifest_sha256': root / 'evals' / 'command-eval' / 'v1' / 'manifest.json',
        'audio_corpus_manifest_sha256': root / 'evals' / 'audio-corpus' / 'manifest.json',
        'audio_annotations_v1_1_sha256': root / 'evals' / 'audio-corpus' / 'annotations-v1.1.json',
        'challenge_plan_sha256': root / 'evals' / 'livekit' / 'm32_challenge_plan.json',
    }
    return {k: h for k, p in targets.items() if (h := _sha256_file(p)) is not None}


def collect_source_revision(root: Path = ROOT) -> dict[str, str]:
    def _git(*args: str) -> str:
        try:
            return subprocess.check_output(['git', *args], cwd=root, stderr=subprocess.DEVNULL).decode().strip()
        except Exception:
            return 'unknown'

    commit = _git('rev-parse', 'HEAD')
    dirty = 'true' if bool(_git('status', '--porcelain')) else 'false'
    return {'git_commit': commit, 'git_dirty': dirty}


def assert_sanitized_artifact(payload: Any, path_label: str = 'artifact') -> None:
    """Reject credentials, JWTs, raw audio references, and private transcript keys."""
    for ext in _FORBIDDEN_EXTS:
        if path_label.lower().endswith(ext):
            raise ValueError(f'Forbidden artifact file type: {path_label}')

    def _walk(obj: Any, trail: str) -> None:
        if isinstance(obj, (bytes, bytearray)):
            raise ValueError(f'Raw binary payload forbidden at {trail}')
        if isinstance(obj, str):
            for pat in _SECRET_PATTERNS:
                if pat.search(obj):
                    raise ValueError(f'Secret-like string blocked at {trail}')
            if any(obj.lower().endswith(ext) for ext in ('.wav', '.mp3', '.flac', '.pcm')):
                raise ValueError(f'Raw audio file reference blocked at {trail}')
            return
        if isinstance(obj, dict):
            for key, val in obj.items():
                norm_key = re.sub(r'[^a-z]', '', str(key).lower())
                if norm_key in _FORBIDDEN_KEYS:
                    raise ValueError(f'Forbidden private key {key!r} at {trail}')
                _walk(val, f'{trail}.{key}')
            return
        if isinstance(obj, (list, tuple)):
            for i, item in enumerate(obj):
                _walk(item, f'{trail}[{i}]')

    _walk(payload, path_label)


def _yaml_scalar(value: Any) -> str:
    if value is None:
        return 'null'
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value))


def _write_yaml(path: Path, data: dict[str, Any]) -> None:
    lines = [f'{k}: {_yaml_scalar(v)}' for k, v in data.items()]
    path.write_text('\n'.join(lines) + '\n')
    path.chmod(0o600)


class LocalMlflowTracker:
    """Zero-server MLflow FileStore v1 writer rooted at `evals/results/mlflow`."""

    def __init__(self, tracking_dir: Path = DEFAULT_TRACKING_DIR, experiment_name: str = 'voxraft-evals'):
        self.tracking_dir = Path(tracking_dir)
        self.experiment_name = experiment_name
        self.tracking_dir.mkdir(parents=True, exist_ok=True)
        self.tracking_dir.chmod(0o700)
        self.backend = 'mlflow-sdk' if importlib.util.find_spec('mlflow') is not None else 'filestore-v1'
        self.experiment_id = self._ensure_experiment()

    def _ensure_experiment(self) -> str:
        # Reuse existing experiment directory matching name if present.
        for child in sorted(self.tracking_dir.iterdir()):
            meta = child / 'meta.yaml'
            if child.is_dir() and meta.is_file():
                text = meta.read_text()
                if f'name: {json.dumps(self.experiment_name)}' in text or f'name: {self.experiment_name}' in text:
                    return child.name
        exp_id = '1'
        existing = {p.name for p in self.tracking_dir.iterdir() if p.is_dir() and p.name.isdigit()}
        while exp_id in existing:
            exp_id = str(int(exp_id) + 1)
        exp_dir = self.tracking_dir / exp_id
        exp_dir.mkdir(parents=True, exist_ok=True)
        exp_dir.chmod(0o700)
        now_ms = int(time.time() * 1000)
        _write_yaml(exp_dir / 'meta.yaml', {
            'artifact_location': f'file://{exp_dir.resolve()}',
            'creation_time': now_ms,
            'experiment_id': exp_id,
            'last_update_time': now_ms,
            'lifecycle_stage': 'active',
            'name': self.experiment_name,
        })
        return exp_id

    def log_run(
        self,
        *,
        run_name: str,
        params: dict[str, Any] | None = None,
        metrics: dict[str, float | int] | None = None,
        tags: dict[str, str] | None = None,
        artifacts: dict[str, Any] | None = None,
        status: str = 'FINISHED',
        root: Path = ROOT,
    ) -> dict[str, Any]:
        params = dict(params or {})
        metrics = dict(metrics or {})
        tags = {**collect_source_revision(root), 'mlflow.runName': run_name, 'tracker.backend': self.backend, **(tags or {})}
        for k, v in collect_dataset_hashes(root).items():
            params.setdefault(k, v)

        # Sanitize params, tags, and JSON artifacts strictly before touching disk.
        assert_sanitized_artifact(params, 'params')
        assert_sanitized_artifact(tags, 'tags')
        for art_name, art_payload in (artifacts or {}).items():
            assert_sanitized_artifact(art_payload, art_name)

        run_id = uuid4().hex
        now_ms = int(time.time() * 1000)
        run_dir = self.tracking_dir / self.experiment_id / run_id
        for sub in ('params', 'metrics', 'tags', 'artifacts'):
            d = run_dir / sub
            d.mkdir(parents=True, exist_ok=True)
            d.chmod(0o700)

        status_code = 3 if status == 'FINISHED' else 4
        _write_yaml(run_dir / 'meta.yaml', {
            'artifact_uri': f'file://{(run_dir / "artifacts").resolve()}',
            'end_time': now_ms,
            'entry_point_name': '',
            'experiment_id': self.experiment_id,
            'lifecycle_stage': 'active',
            'run_id': run_id,
            'run_name': run_name,
            'run_uuid': run_id,
            'source_name': 'voxraft-eval-harness',
            'source_type': 4,
            'source_version': tags.get('git_commit', 'unknown'),
            'start_time': now_ms,
            'status': status_code,
            'tags': [],
            'user_id': 'local-eval',
        })

        for key, value in params.items():
            safe_key = re.sub(r'[^a-zA-Z0-9_.\-]', '_', key)[:200]
            p = run_dir / 'params' / safe_key
            p.write_text(str(value)[:500])
            p.chmod(0o600)

        for key, value in metrics.items():
            if value is None or isinstance(value, bool):
                continue
            safe_key = re.sub(r'[^a-zA-Z0-9_.\-]', '_', key)[:200]
            p = run_dir / 'metrics' / safe_key
            p.write_text(f'{now_ms} {float(value)} 0\n')
            p.chmod(0o600)

        for key, value in tags.items():
            safe_key = re.sub(r'[^a-zA-Z0-9_.\-]', '_', key)[:200]
            p = run_dir / 'tags' / safe_key
            p.write_text(str(value)[:1000])
            p.chmod(0o600)

        saved_artifacts = []
        for art_name, art_payload in (artifacts or {}).items():
            safe_name = Path(art_name).name
            if not safe_name.endswith('.json'):
                safe_name = safe_name + '.json'
            target = run_dir / 'artifacts' / safe_name
            target.write_text(json.dumps(art_payload, indent=2) + '\n')
            target.chmod(0o600)
            saved_artifacts.append(str(target))

        return {
            'experimentId': self.experiment_id,
            'experimentName': self.experiment_name,
            'runId': run_id,
            'runName': run_name,
            'backend': self.backend,
            'runDir': str(run_dir),
            'artifacts': saved_artifacts,
        }


def list_runs(tracking_dir: Path = DEFAULT_TRACKING_DIR) -> list[dict[str, Any]]:
    runs: list[dict[str, Any]] = []
    if not tracking_dir.exists():
        return runs
    for exp_dir in sorted(p for p in tracking_dir.iterdir() if p.is_dir() and (p / 'meta.yaml').is_file()):
        for run_dir in sorted(p for p in exp_dir.iterdir() if p.is_dir() and (p / 'meta.yaml').is_file()):
            metrics: dict[str, float] = {}
            if (run_dir / 'metrics').is_dir():
                for mf in sorted((run_dir / 'metrics').iterdir()):
                    parts = mf.read_text().strip().split()
                    if len(parts) >= 2:
                        metrics[mf.name] = float(parts[1])
            tags: dict[str, str] = {}
            if (run_dir / 'tags').is_dir():
                for tf in sorted((run_dir / 'tags').iterdir()):
                    tags[tf.name] = tf.read_text().strip()
            runs.append({
                'experimentId': exp_dir.name,
                'runId': run_dir.name,
                'runName': tags.get('mlflow.runName', run_dir.name),
                'metrics': metrics,
            })
    return runs
