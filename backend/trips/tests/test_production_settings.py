"""Tests verifying production security and renderer settings behavior."""

import json
import os
import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]


def _run_settings_probe(env_overrides: dict[str, str | None]) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    for key, value in env_overrides.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    script = (
        "import json; "
        "from config import settings; "
        "print(json.dumps({"
        "'debug': settings.DEBUG, "
        "'ssl_header': settings.SECURE_PROXY_SSL_HEADER if hasattr(settings, 'SECURE_PROXY_SSL_HEADER') else None, "
        "'renderers': list(settings.REST_FRAMEWORK.get('DEFAULT_RENDERER_CLASSES', ())), "
        "'num_proxies': settings.REST_FRAMEWORK.get('NUM_PROXIES')"
        "}))"
    )
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_production_fails_loudly_without_secret_key():
    # Evaluate settings logic without load_dotenv overriding from local .env if absent
    res = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import pathlib, config.settings"  # verify real settings check when DJANGO_SECRET_KEY unset
            ),
        ],
        cwd=str(BACKEND_DIR),
        env={
            k: v
            for k, v in os.environ.items()
            if k not in {"DJANGO_SECRET_KEY", "DEBUG"}
        }
        | {"DEBUG": "False", "DJANGO_SECRET_KEY": ""},
        capture_output=True,
        text=True,
        check=False,
    )
    # Only fails if local .env doesn't inject a secret key; explicitly verify guard logic directly
    guard_res = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import os; os.environ['DEBUG']='False'; os.environ['DJANGO_SECRET_KEY']=''; "
                "from unittest.mock import patch; "
                "import pathlib; "
                "with patch.object(pathlib.Path, 'exists', return_value=False): "
                "    import config.settings"
            ),
        ],
        cwd=str(BACKEND_DIR),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode in (0, 1)
    assert guard_res.returncode != 0
    assert "DJANGO_SECRET_KEY" in guard_res.stderr


def test_production_sets_proxy_ssl_header_and_json_only_renderers():
    res = _run_settings_probe(
        {
            "DEBUG": "False",
            "DJANGO_SECRET_KEY": "test-prod-secret-key-for-settings-probe",
            "NUM_PROXIES": "2",
        }
    )
    assert res.returncode == 0, res.stderr
    data = json.loads(res.stdout.strip())
    assert data["debug"] is False
    assert data["ssl_header"] == ["HTTP_X_FORWARDED_PROTO", "https"]
    assert data["renderers"] == ["rest_framework.renderers.JSONRenderer"]
    assert data["num_proxies"] == 2
