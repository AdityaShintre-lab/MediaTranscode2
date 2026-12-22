"""Exercise the deployment smoke client against the real Flask API locally."""

import io
import importlib
import os
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch


def test_live_release_smoke_locally():
    with tempfile.TemporaryDirectory() as directory:
        frontend = "https://smoke.example"
        api = "https://api.smoke.example"
        with patch.dict(os.environ, {
            "DATA_DIR": directory,
            "CORS_ORIGINS": frontend,
            "SMOKE_FRONTEND_URL": frontend,
            "SMOKE_API_URL": api,
        }):
            backend = importlib.import_module("backend.app")
            smoke = importlib.import_module("tools.live_release_smoke")
            client = backend.app.test_client()

            class Result(io.BytesIO):
                def __init__(self, response):
                    super().__init__(response.data)
                    self.status = response.status_code
                    self.headers = response.headers

                def __enter__(self):
                    return self

                def __exit__(self, *_):
                    self.close()

            def local_urlopen(req, timeout=None):
                if isinstance(req, str):
                    return Result(client.get("/"))
                headers = dict(req.header_items())
                response = client.open(req.full_url.removeprefix(api), method=req.get_method(),
                                       data=req.data, headers=headers)
                if response.status_code >= 400:
                    raise urllib.error.HTTPError(req.full_url, response.status_code, "", response.headers,
                                                 io.BytesIO(response.data))
                return Result(response)

            with patch.object(urllib.request, "urlopen", side_effect=local_urlopen):
                smoke.main()
