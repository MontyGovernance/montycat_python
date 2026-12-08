import os
import tempfile
import unittest

from montycat.core.engine import Engine


class FakeEngine:
    """Answers export, export-download/upload/remove and import in memory."""

    def __init__(self, text: str):
        self.text = text
        self.files = {}
        self.uploads = {}
        self.requests = []

    async def __call__(self, command):
        self.requests.append(command)
        op = command[0]
        if op == "export":
            self.files["s.k.1.mcx"] = self.text
            return {"status": True, "payload": {"file": "/srv/exports/s.k.1.mcx", "count": 3,
                                                "bytes": len(self.text), "sha256": "abc"}}
        if op == "export-download":
            text = self.files[command[2]]
            offset = int(command[4])
            end = text.find("\n", offset)
            end = len(text) if end < 0 else end + 1  # one line per chunk
            return {"status": True, "payload": {"data": text[offset:end], "next": end,
                                                "done": end >= len(text), "size": len(text)}}
        if op == "export-upload":
            current = self.uploads.setdefault(command[2], "")
            assert int(command[4]) == len(current)
            current += command[6]
            self.uploads[command[2]] = current
            if command[-1] == "final":
                self.files[command[2]] = self.uploads.pop(command[2])
            return {"status": True, "payload": {"size": len(current), "done": command[-1] == "final"}}
        if op == "import":
            name = command[command.index("file") + 1]
            return {"status": True, "payload": {"import": "done", "count": 3,
                                                "file": self.files.get(name)}}
        if op == "export-remove":
            return {"status": True, "payload": {"removed": self.files.pop(command[2], None) is not None}}
        raise AssertionError(op)


class KeyspaceTransferTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = Engine("localhost", 21210, "root", "secret", "shop")
        self.dir = tempfile.mkdtemp()

    async def test_export_downloads_to_a_private_local_file_and_cleans_up(self):
        fake = FakeEngine("header\nrecord\nend\n")
        self.engine._execute_query_with_credentials = fake
        path = os.path.join(self.dir, "docs.mcx")
        reply = await self.engine.export_keyspace("docs", path)
        self.assertTrue(reply["status"])
        self.assertEqual(reply["payload"]["saved_to"], path)
        with open(path) as file:
            self.assertEqual(file.read(), "header\nrecord\nend\n")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(fake.requests[0], ["export", "store", "shop", "keyspace", "docs"])
        self.assertEqual([r[0] for r in fake.requests].count("export-download"), 3)
        self.assertEqual(fake.requests[-1][0], "export-remove")
        self.assertEqual(fake.files, {})

        again = await self.engine.export_keyspace("docs", path)
        self.assertFalse(again["status"])
        self.assertIn("already exists", again["error"])

    async def test_import_uploads_then_imports_and_cleans_up(self):
        path = os.path.join(self.dir, "in.mcx")
        with open(path, "w") as file:
            file.write("header\nrecord\nend\n")
        fake = FakeEngine("")
        self.engine._execute_query_with_credentials = fake
        reply = await self.engine.import_keyspace("docs", path, allow_dangling=True, store="other")
        self.assertTrue(reply["status"])
        self.assertEqual(reply["payload"]["file"], "header\nrecord\nend\n")
        imported = next(r for r in fake.requests if r[0] == "import")
        self.assertEqual(imported[:6], ["import", "store", "other", "keyspace", "docs", "file"])
        self.assertTrue(imported[6].startswith("upload."))
        self.assertEqual(imported[7], "allow-dangling")
        self.assertEqual(fake.requests[-1][0], "export-remove")
        self.assertEqual(fake.files, {})

    async def test_a_failed_step_is_returned_and_the_server_copy_removed(self):
        fake = FakeEngine("header\n")
        calls = []

        async def failing(command):
            calls.append(command)
            if command[0] == "export-download":
                return {"status": False, "payload": None, "error": "boom"}
            return await fake(command)

        self.engine._execute_query_with_credentials = failing
        path = os.path.join(self.dir, "fail.mcx")
        reply = await self.engine.export_keyspace("docs", path)
        self.assertEqual(reply["error"], "boom")
        self.assertFalse(os.path.exists(path))
        self.assertFalse(os.path.exists(path + ".partial"))
        self.assertEqual(calls[-1][0], "export-remove")


class StoreTransferTests(unittest.IsolatedAsyncioTestCase):
    async def test_store_calls_omit_the_keyspace(self):
        engine = Engine("localhost", 21210, "root", "secret", "shop")
        directory = tempfile.mkdtemp()
        fake = FakeEngine("header\nrecord\nend\n")
        engine._execute_query_with_credentials = fake
        path = os.path.join(directory, "shop.mcx")
        self.assertTrue((await engine.export_store(path))["status"])
        self.assertEqual(fake.requests[0], ["export", "store", "shop"])
        reply = await engine.import_store(path, store="copy")
        self.assertTrue(reply["status"])
        imported = next(r for r in fake.requests if r[0] == "import")
        self.assertEqual(imported[:4], ["import", "store", "copy", "file"])


if __name__ == "__main__":
    unittest.main()
