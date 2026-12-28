"""Static files that prefer a precompressed sibling.

`scripts/build_assets.mjs` writes `<file>.br` and `<file>.gz` next to each JS and CSS file during
the Docker build. Serving those instead of compressing on every request takes the work off a
0.5 vCPU box and sends fewer bytes than runtime gzip can (brotli at quality 11 is ~15% smaller than
gzip level 6 on this frontend, measured over the critical path).

Nothing about URLs changes: the browser still asks for `/assets/js/app.js?v=<hash>`, and the hash is
still the hash of the file at that path. The compressed sibling is chosen per request from
`Accept-Encoding`, which is why every response here carries `Vary: Accept-Encoding`.

Where no sibling exists -- a plain checkout, local development, or any file the build stage skipped
-- this behaves exactly like `StaticFiles`, and the runtime gzip middleware still applies.
"""
from __future__ import annotations

import mimetypes
import os
from typing import Any

from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.staticfiles import StaticFiles

# Preference order: the smaller encoding first.
ENCODINGS: tuple[tuple[str, str], ...] = (("br", ".br"), ("gzip", ".gz"))


def _accepts(header: str, encoding: str) -> bool:
    """True when the client offered this encoding and did not refuse it with q=0."""
    for part in header.split(","):
        token, _, params = part.strip().partition(";")
        if token.strip().lower() not in {encoding, "*"}:
            continue
        quality = params.strip().lower()
        if quality.startswith("q=") and quality[2:].strip() in {"0", "0.0", "0.00", "0.000"}:
            return False
        return True
    return False


class PrecompressedStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope: Any) -> Response:
        headers = Headers(scope=scope)
        # A Range request asks for bytes of the identity representation. Answering it with a slice of
        # a compressed file would hand back nonsense, so those always get the plain file.
        if "range" not in headers and scope.get("method") in {"GET", "HEAD"}:
            accept = headers.get("accept-encoding", "")
            for encoding, suffix in ENCODINGS:
                if not _accepts(accept, encoding):
                    continue
                candidate = path + suffix
                try:
                    full_path, stat_result = self.lookup_path(candidate)
                except (OSError, ValueError):
                    continue
                if stat_result is None or not os.path.isfile(full_path):
                    continue
                response = await super().get_response(candidate, scope)
                if response.status_code != 200:
                    break
                # The media type must describe the original resource, not the ".br" filename.
                media_type, _ = mimetypes.guess_type(path)
                if media_type:
                    response.headers["Content-Type"] = media_type
                response.headers["Content-Encoding"] = encoding
                response.headers["Vary"] = "Accept-Encoding"
                return response

        response = await super().get_response(path, scope)
        # Set even with no sibling present: the answer still depends on Accept-Encoding, both because
        # a sibling may appear in a later deploy and because the gzip middleware may compress this.
        if "vary" not in response.headers:
            response.headers["Vary"] = "Accept-Encoding"
        return response
