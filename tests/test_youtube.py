import json

import httplib2
from googleapiclient.errors import HttpError

from p2y.youtube import YouTube


class Flaky:
    def __init__(self, failures):
        self.failures = failures

    def execute(self):
        if self.failures:
            self.failures -= 1
            body = {"error": {"errors": [{"domain": "youtube.CoreErrorDomain", "reason": "SERVICE_UNAVAILABLE"}]}}
            raise HttpError(httplib2.Response({"status": 409}), json.dumps(body).encode())
        return {"ok": True}


def test_retries_youtube_service_unavailable():
    yt = YouTube(None, None, sleep=lambda s: None)
    assert yt._call(Flaky(2)) == {"ok": True}
