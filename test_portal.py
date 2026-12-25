from contextlib import closing
from pathlib import Path
from unittest.mock import patch
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest

import backup
import live
import test_backup

SCHEMA = """
CREATE TABLE records(kind TEXT NOT NULL, id TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY(kind,id)) WITHOUT ROWID;
INSERT INTO records VALUES('item','a','{"title":"Made-up news"}');
INSERT INTO records VALUES('file','picture1','{"name":"a.png"}');
"""


class Portal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.app = self.home / "Employee-portal-main"
        self.app.mkdir()
        (self.app / "server.mjs").touch()
        self.store = self.home / "Central Storage Backups"
        self.store.mkdir()
        self.file = self.home / "Business Suite Data/Portal/portal.sqlite"

    def create(self):
        (self.file.parent / "files").mkdir(parents=True)
        (self.file.parent / "files/picture1").write_bytes(b"picture")
        # The portal's own daily copies stay out of the archive.
        (self.file.parent / "backups/2026-12-24-090000").mkdir(parents=True)
        (self.file.parent / "backups/2026-12-24-090000/portal.sqlite").write_bytes(b"old")
        with closing(sqlite3.connect(self.file)) as db:
            db.executescript(SCHEMA)

    def discover(self, env=None):
        return live.discover(self.home, self.home, env or {})

    def test_records_and_uploads(self):
        self.assertEqual(self.discover(), {"projects/Employee Portal": self.app})
        self.create()
        paths = self.discover()
        self.assertEqual(paths[backup.PORTAL_DB], self.file)
        package, info = live.archive(paths, self.store, False)
        self.assertEqual({name for name in info["entries"] if name.startswith("portal/")},
                         {"portal/portal.sqlite", "portal/files", "portal/files/picture1"})
        target = self.home / "restore"
        live.unpack(package, target)
        self.assertEqual((target / "data/portal/files/picture1").read_bytes(), b"picture")
        with closing(sqlite3.connect(target / "data" / backup.PORTAL_DB)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM records").fetchone(), (2,))
        self.file.unlink()
        with self.assertRaisesRegex(ValueError, "databases missing"):
            live.archive(self.discover(), self.store, False, info["databases"])

    def test_papers_are_not_the_app(self):
        papers = self.home / "Employee Portal"
        papers.mkdir()
        self.assertEqual(self.discover(), {"projects/Employee Portal": self.app})
        (self.app / "server.mjs").unlink()
        (self.home / "Sales").mkdir()
        self.assertNotIn("projects/Employee Portal", self.discover())

    def test_custom_and_offline(self):
        self.file = self.home / "private/portal.sqlite"
        self.create()
        env = {"PORTAL_HOME": str(self.file.parent)}
        self.assertEqual(self.discover(env)[backup.PORTAL_FILES], self.file.parent / "files")
        fixture = test_backup.Recovery()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        with patch.object(Path, "home", return_value=self.home):
            folder = backup.backup(fixture.store, {**fixture.env, **env})
            backup.restore(folder, self.home / "offline")
        self.assertEqual((self.home / "offline" / backup.PORTAL_DB).read_bytes(), self.file.read_bytes())
        self.assertEqual((self.home / "offline/portal/files/picture1").read_bytes(), b"picture")
        self.file.unlink()
        with self.assertRaisesRegex(ValueError, "Missing Employee Portal"):
            self.discover(env)

    def test_register(self):
        with patch.object(live, "BASE", self.home), patch.object(live, "HOME", self.store):
            live.register_project("Employee Portal", self.app)
        self.assertEqual(self.discover()["projects/Employee Portal"], self.app)

    def test_invalid(self):
        self.create()
        with closing(sqlite3.connect(self.file)) as db:
            db.executescript("INSERT INTO records VALUES('item','b','{broken')")
        with self.assertRaises(json.JSONDecodeError):
            live.archive(self.discover(), self.store, False)
        with closing(sqlite3.connect(self.file)) as db:
            db.executescript("DROP TABLE records; CREATE TABLE other(id)")
        with self.assertRaisesRegex(ValueError, "Invalid Employee Portal"):
            live.archive(self.discover(), self.store, False)

    def test_real_app(self):
        # PORTAL_SOURCE=../Employee-portal python -m unittest test_portal
        source = os.environ.get("PORTAL_SOURCE")
        if not source:
            self.skipTest("Set PORTAL_SOURCE to an Employee Portal checkout")
        self.file.parent.mkdir(parents=True)
        script = ("import {openStore} from './store.mjs'; import {createEngine} from './public/engine.js';"
                  "import {seed} from './public/sample.js';"
                  "const store=openStore(process.argv[1]); store.write(()=>seed(createEngine(store.tables),store.tables));"
                  "console.log('ready'); process.stdin.resume()")
        with subprocess.Popen(["node", "--input-type=module", "-e", script, str(self.file)], cwd=source,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
            try:
                self.assertEqual(proc.stdout.readline().strip(), "ready")
                package, _ = live.archive(self.discover(), self.store, False)
            finally:
                proc.terminate()
        target = self.home / "restore"
        live.unpack(package, target)
        with closing(sqlite3.connect(self.file)) as old, \
                closing(sqlite3.connect(target / "data" / backup.PORTAL_DB)) as new:
            query = "SELECT * FROM records"
            self.assertEqual(old.execute(query).fetchall(), new.execute(query).fetchall())
            self.assertTrue(new.execute("SELECT count(*) FROM records WHERE kind='item'").fetchone()[0])
