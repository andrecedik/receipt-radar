"""An in-process stub of the platform that hosts the shared Product Catalog,
per docs/catalog-format.md. Tests reach it through httpx.MockTransport."""

import json

import httpx


class Platform:
    """A stub of the platform, per docs/catalog-format.md."""

    def __init__(self, catalogs=None):
        self.catalogs = catalogs or {}  # url retailer -> catalog document
        self.requests: list[httpx.Request] = []
        self.status: dict[str, int] = {}  # path -> forced status code
        self.accept_only: set[str] | None = None
        self.received: list[dict] = []
        self.unknown_keys: set[str] = set()  # answered with 401
        self.blocked_keys: set[str] = set()  # answered with 403
        self.forget_every_key = False
        self.submission_requests = 0
        self.fail_submission_requests_from: int | None = None  # 1-based; 503 from that request on

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path in self.status:
            return httpx.Response(self.status[path])
        if path == "/v1/installations" and request.method == "POST":
            return httpx.Response(200, json={"installation_key": f"ik_{len(self.requests)}"})
        key = request.headers.get("Authorization", "").split(" ")[-1]
        if key == "" or key in self.unknown_keys or self.forget_every_key:
            return httpx.Response(401)
        if key in self.blocked_keys:
            return httpx.Response(403)
        if path.startswith("/v1/catalogs/"):
            doc = self.catalogs.get(path.rsplit("/", 1)[1])
            if doc is None:
                return httpx.Response(404)
            if request.headers.get("If-None-Match") == f'"{doc["catalog_version"]}"':
                return httpx.Response(304)
            return httpx.Response(200, json=doc)
        if path == "/v1/submissions":
            self.submission_requests += 1
            if self.fail_submission_requests_from and self.submission_requests >= self.fail_submission_requests_from:
                return httpx.Response(503)
            body = json.loads(request.content)
            self.received.extend(body["submissions"])
            ids = [s["id"] for s in body["submissions"]]
            accepted = [i for i in ids if self.accept_only is None or i in self.accept_only]
            return httpx.Response(200, json={"accepted": accepted})
        return httpx.Response(404)

    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]
