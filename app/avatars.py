"""Cache only the visible avatar images the chat page already loaded."""
import hashlib
import os
import re
from pathlib import Path

from playwright.sync_api import Error

if __package__:
    from .contacts import safe_avatar
else:
    from contacts import safe_avatar


def image_type(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:12] == b"ftypavif":
        return "image/avif"
    return ""


def cached_file(directory, name):
    if isinstance(name, str) and re.fullmatch(r"[0-9a-f]{32}", name):
        return Path(directory) / "avatars" / name
    return None


class AvatarCache:
    def __init__(self, page, directory):
        self.page = page
        self.directory = directory
        self.requests = {}
        page.on("requestfinished", self._loaded)

    def _loaded(self, request):
        if request.resource_type == "image" and len(self.requests) < 2000:
            key = safe_avatar(request.url)
            if key:
                self.requests[key] = request

    def save(self, friends):
        urls = {f["avatar"] for f in friends if f.get("avatar")}
        if urls.difference(self.requests):
            self.page.wait_for_timeout(300)
        self.page.remove_listener("requestfinished", self._loaded)
        for f in friends:
            req = self.requests.get(f.get("avatar"))
            if not req:
                continue
            try:
                response = req.response()
                if not response or response.status != 200:
                    continue
                if int(response.headers.get("content-length", "0")) > 1024 * 1024:
                    continue
                data = response.body()
                if not image_type(data) or len(data) > 1024 * 1024:
                    continue
                key = hashlib.sha256(data).hexdigest()[:32]
                dest = cached_file(self.directory, key)
                dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                if not dest.exists():
                    temp = dest.with_suffix(".tmp")
                    temp.write_bytes(data)
                    os.replace(temp, dest)
                f["avatar_key"] = key
            except (Error, OSError, ValueError):
                continue

    def prune(self, friends):
        keep = {f.get("avatar_key") for f in friends}
        try:
            for item in (Path(self.directory) / "avatars").glob("*"):
                if item.name not in keep and re.fullmatch(r"[0-9a-f]{32}", item.name):
                    item.unlink(missing_ok=True)
        except OSError:
            pass
