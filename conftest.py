# 試験は手元だけで回す。127.0.0.1 / localhost 以外へは繋がせない。
# 2026-12-03: 偽の鍵のまま本物の Google（Drive 一覧・Sheets・エンジンの入れ直し・デプロイ）へ繋ぎに行く試験があり、
# 1 本で 18 秒、全体で 70 秒のうち 40 秒ほどが外との往復だった。
# requests の呼び出しには、本物が偽の鍵に返すのと同じ「401」をすぐ返す（試験の流れは前と同じになる）。
# ほかの道（httpx・urllib など）は名前引きの所で止めて、すぐ「繋がらない」にする。
import socket
from urllib.parse import urlsplit

import pytest
import requests

_LOCAL = {"127.0.0.1", "localhost", "::1", "0.0.0.0", ""}
_real_getaddrinfo = socket.getaddrinfo
_real_request = requests.Session.request


def _local_only_getaddrinfo(host, *args, **kwargs):
    h = host.decode() if isinstance(host, bytes) else (host or "")
    if h not in _LOCAL:
        raise socket.gaierror(socket.EAI_NONAME, f"試験中は外に繋がない: {h}")
    return _real_getaddrinfo(host, *args, **kwargs)


def _offline_request(self, method, url, *args, **kwargs):
    if (urlsplit(str(url)).hostname or "") in _LOCAL:
        return _real_request(self, method, url, *args, **kwargs)
    res = requests.Response()
    res.status_code = 401
    res.url = str(url)
    res.headers["Content-Type"] = "application/json"
    res._content = b'{"error": {"code": 401, "message": "offline test", "status": "UNAUTHENTICATED"}}'
    return res


@pytest.fixture(autouse=True)
def _no_outside_network(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _local_only_getaddrinfo)
    monkeypatch.setattr(requests.Session, "request", _offline_request)


# 2026-12-05: 前の試験が分け合う鍵（gas_ws_direct._TOK）に偽の鍵を残し、後の試験がそれを本物の控えへ書いて、
# 受け手が偽の鍵で Sheets API に断られていた。試験ごとに分け合う鍵を空に戻す。
@pytest.fixture(autouse=True)
def _fresh_direct_token():
    import gas_ws_direct
    gas_ws_direct._TOK.update(token="", until=0.0, last_use=0.0)
    yield
    gas_ws_direct._TOK.update(token="", until=0.0, last_use=0.0)
