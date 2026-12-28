"""Synthetic artifacts and Git index bytes only. No Git invocation or live projects."""

import hashlib
import io
import json
import os
from pathlib import Path
import plistlib
import stat
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "project-wrap-up/scripts"))
import relations as r


def index(entries, version=2, h=hashlib.sha1):
    raw = struct.pack(">4sII", b"DIRC", version, len(entries))
    for path, data in sorted(entries.items()):
        oid = h(b"blob %d\0" % len(data) + data).digest()
        name = path.encode()
        row = (
            struct.pack(">10I", 0, 0, 0, 0, 0, 0, 0o100644, 0, 0, len(data))
            + oid
            + struct.pack(">H", len(name))
            + name
            + b"\0"
        )
        raw += row + b"\0" * ((8 - len(row) % 8) % 8)
    return raw + h(raw).digest()


class Relations(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="relation-", dir=HERE)
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.a, self.b = self.work / "alpha", self.work / "beta"
        self.a.mkdir()
        self.b.mkdir()

    def file(self, name, data):
        path = self.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.encode())
        return path

    def archive(self, name, members, comment=b""):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as z:
            for leaf, value in members.items():
                z.writestr(leaf, value)
            z.comment = comment
        return self.file(name, data.getvalue())

    def plist(self, name, version, bundle="org.test.package", build="2", binary=False):
        props = dict(
            CFBundleName="Sample App",
            CFBundleShortVersionString=version,
            CFBundleIdentifier=bundle,
            CFBundleVersion=build,
        )
        return self.file(
            name, plistlib.dumps(props, fmt=plistlib.FMT_BINARY if binary else plistlib.FMT_XML)
        )

    def inspect(self, files, roots=None):
        with patch("subprocess.run", side_effect=AssertionError), patch(
            "subprocess.Popen", side_effect=AssertionError
        ):
            result = r.inspect_files(files, [self.a, self.b] if roots is None else roots)
        self.assertEqual(result["checked"] + result["skipped"], len(files))
        self.assertLessEqual(len(result["findings"]), 40)
        text = json.dumps(result, ensure_ascii=False)
        for value in (
            "Sample App",
            "main.txt",
            "org.test.package",
            "unsafeBranch",
            "confidential_data",
            str(self.work),
        ):
            self.assertNotIn(value, text)
        for row in result["findings"]:
            self.assertIn(row["level"], ["note", "review", "fix"])
            self.assertLessEqual(len(row["detail"]), 60)
            for k in ("file", "peer"):
                if k in row:
                    self.assertIn(row[k], range(len(files)))
        self.last = result
        return [row["code"] for row in result["findings"]]

    def test_distinct_duplicate_and_alias(self):
        a = self.file("alpha/main.txt", "confidential_data")
        b = self.file("beta/alt.txt", "confidential_data")
        self.assertEqual(self.inspect([a, b, a]), ["same_bytes"])
        self.assertEqual(self.last["skipped"], 1)
        self.assertEqual(self.last["findings"][0]["peer"], 0)

    def test_zip_vs_original(self):
        f = self.file("alpha/main.txt", "confidential_data")
        p = self.archive("bundle.zip", {"dir/main.txt": "confidential_data"})
        self.assertEqual(self.inspect([f, p]), ["zip_match"])
        f.write_text("changed")
        self.assertEqual(self.inspect([f, p]), ["zip_diff"])
        dup = self.file("beta/main.txt", "another")
        self.assertNotIn("zip_diff", self.inspect([f, p, dup]))
        p = self.archive(
            "bundle.zip", {"dir/main.txt": "confidential_data", "second/main.txt": "other"}
        )
        self.assertNotIn("zip_diff", self.inspect([f, p]))

    def test_zip_pairs(self):
        a = self.archive("first.zip", {"a.docx": "A", "b.docx": "B"})
        b = self.archive("second.zip", {"a.docx": "A", "b.docx": "B"}, b"changed")
        c = self.archive("third.zip", {"a.docx": "A", "b.docx": "C"})
        self.assertEqual(self.inspect([a, b, c]), ["zip_delta", "zip_delta", "zip_payload"])
        d = self.archive("fourth.zip", {"renamed/a.docx": "A", "again.docx": "B"})
        self.assertEqual(self.inspect([d, a]), ["zip_payload"])

    def test_renamed_member(self):
        f = self.file("alpha/main.txt", "confidential_data")
        z = self.archive("new.zip", {"release/final.txt": "confidential_data"})
        self.assertEqual(self.inspect([z, f]), ["zip_other_name"])
        g = self.file("beta/another.txt", "confidential_data")
        self.assertEqual(self.inspect([z, f, g]), ["same_bytes"])

    def test_zip_safety(self):
        link = zipfile.ZipInfo("inside")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        invalid = [
            self.archive("link.zip", {link: "target"}),
            self.archive("sensitive.zip", {"keys/.env": "confidential_data"}),
            self.archive("traversal.zip", {"../outside.txt": "confidential_data"}),
            self.archive("huge.zip", {"bomb": b"Z" * (2 * r.MB)}),
            self.archive("unsafe.zip", {"Main.txt": "a", "main.txt": "b"}),
            self.archive("many.zip", {str(i): str(i) for i in range(257)}),
            self.file("broken.zip", b"broken PK\x05\x06"),
        ]
        self.assertEqual(self.inspect(invalid), [])
        self.assertEqual(self.last["checked"], 0)
        self.assertFalse((self.work / "outside.txt").exists())

    def test_changed_package_wrapper(self):
        a = self.archive("first.zip", {"v1/slides.pdf": "first", "v1/deck.pptx": "source"})
        b = self.archive("second.zip", {"v2/slides.pdf": "new", "v2/deck.pptx": "source"})
        self.assertEqual(self.inspect([a, b]), ["zip_delta"])
        self.assertIn("外层目录", self.last["findings"][0]["detail"])
        with patch.object(r, "EXPANDED", 1):
            self.assertEqual(self.inspect([a, b]), [])
            self.assertEqual(self.last["skipped"], 2)

    def test_app_version_and_guide(self):
        source = self.plist("alpha/Info.plist", "2.1")
        built = self.plist("beta/Demo.app/Contents/Info.plist", "2.0", binary=True)
        guide = self.file("alpha/README.md", "# Sample App 2.0\n# history")
        self.assertEqual(self.inspect([source, built, guide]), ["app_version", "guide_older"])
        guide.write_text("当前版本：v1.4.0")
        self.assertEqual(self.inspect([source, built, guide]), ["app_version", "guide_older"])
        guide.write_text("# Sample App 2.1.0")
        self.assertEqual(self.inspect([source, built, guide]), ["app_version"])
        guide.write_text("# Other App 1.0")
        self.assertEqual(self.inspect([source, guide]), [])
        guide.write_text("Sample App 2.0\n当前版本：v2.1")
        self.assertEqual(self.inspect([source, guide]), [])
        guide.write_text("Example\n```text\nVersion: 1.2\n```")
        self.assertEqual(self.inspect([source, guide]), [])

    def test_build_same_id_only(self):
        source = self.plist("alpha/Info.plist", "2.1", build="4")
        built = self.plist("beta/Info.plist", "2.1.0", build="5")
        other = self.plist("other/Info.plist", "1.8", bundle="org.test.other")
        self.assertEqual(self.inspect([source, built, other]), ["app_build"])
        unresolved = self.plist("new/Info.plist", "1.9", bundle="$(PRODUCT_BUNDLE_IDENTIFIER)")
        self.assertEqual(self.inspect([source, unresolved]), [])
        broken = self.file("bad/Info.plist", b"<xml><plist>")
        self.assertEqual(self.inspect([broken]), [])
        self.assertEqual(self.last["skipped"], 1)

    def test_repository_paths_and_index(self):
        self.file("alpha/.git/HEAD", "ref: refs/heads/unsafeBranch\n")
        self.file("beta/.git/HEAD", "ref: refs/heads/feature\n")
        self.file("alpha/.git/index", index({"a.md": b"1", "main.txt": b"old"}))
        self.file("beta/.git/index", index({"main.txt": b"new"}, version=3, h=hashlib.sha256))
        self.file("beta/.git/config", '[filter "unsafe"]\n  clean = INVALID\n')
        a = self.file("alpha/main.txt", "confidential_data")
        b = self.file("beta/main.txt", "new")
        self.assertEqual(self.inspect([a, b]), ["git_index_diff", "git_path_diff", "git_branch"])
        self.assertEqual(self.last["findings"][0]["file"], 0)
        self.assertEqual(self.last["findings"][-1]["root"], 0)
        self.assertEqual(self.last["findings"][-1]["other_root"], 1)
        a.write_text("old")
        self.assertNotIn("git_index_diff", self.inspect([a, b]))
        self.file("alpha/.git/index", index({"main.txt": b"old"})[:-1] + b"!")
        self.assertIn("git_limited", self.inspect([a]))

    def test_refuse_external_git_metadata(self):
        self.file("alpha/.git", "gitdir: ../beta/.git\n")
        self.file("beta/.git/HEAD", "ref: refs/heads/unsafeBranch\n")
        self.file("beta/.git/index", index({"main.txt": b"old"}))
        f = self.file("alpha/main.txt", "new")
        self.assertEqual(self.inspect([f], [self.a]), ["git_limited"])

    def test_unsafe_paths_and_caps(self):
        f = self.file("alpha/main.txt", "confidential_data")
        h = self.file("alpha/another.txt", "confidential_data")
        os.link(h, self.a / "copy")
        s = self.work / "symlink"
        s.symlink_to(self.a, target_is_directory=True)
        files = [
            h,
            self.work / "missing",
            s / "main.txt",
            self.a,
            self.file("alpha/.env", "confidential_data"),
            self.file("alpha/.codex/e.txt", "confidential_data"),
            self.file("Applications/fake.txt", "confidential_data"),
        ]
        self.assertEqual(self.inspect(files), [])
        self.assertEqual(self.last["checked"], 0)
        with patch.object(r, "TOTAL", 1):
            self.assertEqual(self.inspect([f]), [])
            self.assertEqual(self.last["skipped"], 1)
        items = [self.file(f"alpha/doc-{i}.txt", "same") for i in range(134)]
        self.assertEqual(len(self.inspect(items)), 40)
        self.assertEqual(self.last["skipped"], 6)
        self.assertEqual(self.last["omitted"], 87)
        self.assertEqual(self.last["counts"], dict(note=127))


if __name__ == "__main__":
    unittest.main(verbosity=2)
