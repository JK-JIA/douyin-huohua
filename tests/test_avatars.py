import tempfile
import unittest
from unittest.mock import MagicMock

from app.avatars import AvatarCache, cached_file, image_type


class CacheTests(unittest.TestCase):
    def test_scoped_cache_and_pruning(self):
        with tempfile.TemporaryDirectory() as directory:
            page = MagicMock()
            handler = AvatarCache(page, directory)
            url = "https://p3.douyinpic.com/avatar/a.jpg"
            req = MagicMock(resource_type="image", url=url)
            req.response.return_value.status = 200
            req.response.return_value.headers = {}
            req.response.return_value.body.return_value = b"\xff\xd8\xffexample"
            handler._loaded(req)
            friends = [dict(avatar=url), dict(avatar="https://example.org/image.jpg")]
            handler.save(friends)
            path = cached_file(directory, friends[0]["avatar_key"])
            self.assertEqual(image_type(path.read_bytes()), "image/jpeg")
            self.assertNotIn("avatar_key", friends[1])
            self.assertIsNone(cached_file(directory, "../profile"))
            self.assertFalse(image_type(b"<svg></svg>"))
            handler.prune(friends)
            self.assertTrue(path.is_file())
            handler.prune([])
            self.assertFalse(path.exists())
