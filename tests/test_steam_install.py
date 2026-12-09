import hashlib
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import steam_appinfo as appinfo
import steam_install as registration


BUILD = 26929763
OTHER_APP = 123456
OTHER_RECORD = b"\x08"


def stock_record(build=BUILD):
    """An original Windows-only record with no osextended field."""
    keys = []

    def object_bytes(fields):
        data = bytearray()
        for key, value in fields.items():
            name = key.encode("utf-8")
            if name not in keys:
                keys.append(name)
            kind = 0 if isinstance(value, dict) else 2 if isinstance(value, int) else 1
            data.extend(struct.pack("<BI", kind, keys.index(name)))
            if kind == 0:
                data.extend(object_bytes(value))
            elif kind == 1:
                data.extend(value.encode("utf-8") + b"\0")
            else:
                data.extend(struct.pack("<I", value))
        data.append(8)
        return bytes(data)

    tree = {"appinfo": {
        "common": {"name": appinfo.TITLE, "oslist": "windows"},
        "config": {"installdir": appinfo.TITLE, "launch": {
            "0": {"executable": appinfo.TITLE + ".exe", "type": "default",
                  "config": {"oslist": "windows", "osarch": 64}},
        }},
        "depots": {"branches": {"public": {"buildid": build}}},
    }}
    return object_bytes(tree), keys


def key_blob(keys):
    return b"".join(key + b"\0" for key in keys)


def v41_entry(app_id, payload):
    contents = b"\0" * 40 + hashlib.sha1(payload).digest() + payload
    return struct.pack("<II", app_id, len(contents)) + contents


def v41_cache(build=BUILD):
    stock, keys = stock_record(build)
    entries = v41_entry(appinfo.APP_ID, stock) + v41_entry(OTHER_APP, OTHER_RECORD) + b"\0" * 4
    return (appinfo.MONOLITHIC_HEADER + struct.pack("<Q", 16 + len(entries)) + entries
            + struct.pack("<I", len(keys)) + key_blob(keys))


def v41_read(data):
    key_at = struct.unpack_from("<Q", data, 8)[0] + 4
    keys = data[key_at:].split(b"\0")[:-1]
    our_size = struct.unpack_from("<I", data, 20)[0]
    our_end = 24 + our_size
    raw = data[84:our_end]
    assert data[64:84] == hashlib.sha1(raw).digest()
    _, length = struct.unpack_from("<II", data, our_end)
    return appinfo._decode_record(raw, keys), data[our_end:our_end + 8 + length], keys


def v42_cache():
    stock, keys = stock_record()
    own = hashlib.sha1(stock).digest() + stock
    other = hashlib.sha1(OTHER_RECORD).digest() + OTHER_RECORD
    summary = b"opaque Valve summary"
    index = (struct.pack("<4I", appinfo.APP_ID, 0, len(own), len(summary)) + summary
             + struct.pack("<4I", OTHER_APP, len(own), len(other), 0))
    key_bytes = key_blob(keys)
    header = appinfo.SHARDED_MAGIC + struct.pack("<9I", 1, appinfo.shard_index(), 256, 2, len(index),
                                                len(keys), len(key_bytes), len(own + other), zlib.crc32(index + key_bytes))
    return header + struct.pack("<I", zlib.crc32(header)) + index + key_bytes + own + other, summary, other


def shortcut_record(index, title, executable):
    # Keep custom data as an independent byte pattern in unrelated records.
    return (b"\0" + str(index).encode() + b"\0\x01AppName\0" + title.encode() + b"\0\x01Exe\0" +
            str(executable).encode() + b'\0\x01LaunchOptions\0--custom value\0\0tags\0\x01zero\0kept\0\x08\x08')


class SteamAppInfoTests(unittest.TestCase):
    def test_v41_preserves_windows_launch_other_records_and_key_indexes(self):
        original = v41_cache()
        before, other, keys = v41_read(original)
        updated = appinfo.patch_cache(original, BUILD, True)
        self.assertEqual(appinfo.patch_cache(updated, BUILD, True), updated)
        after, after_other, after_keys = v41_read(updated)
        self.assertEqual(other, after_other)
        self.assertEqual(keys, after_keys[:len(keys)])
        info, before_info = after["appinfo"][1], before["appinfo"][1]
        self.assertEqual(info["depots"], before_info["depots"])
        launches = info["config"][1]["launch"][1]
        self.assertEqual(launches["0"], before_info["config"][1]["launch"][1]["0"])
        self.assertEqual(launches["1"][1]["executable"], (1, b"Risk of Rain 2.app\0"))
        self.assertEqual(launches["1"][1]["config"], (0, {"oslist": (1, b"macos\0")}))
        self.assertEqual(info["common"][1]["osextended"], (1, b"macos64,macosapplesilicon\0"))
        intel, _, _ = v41_read(appinfo.patch_cache(updated, BUILD, False))
        self.assertEqual(intel["appinfo"][1]["common"][1]["osextended"], (1, b"macos64\0"))

    def test_v42_updates_checksums_and_preserves_summaries_and_other_record(self):
        original, summary, other = v42_cache()
        updated = appinfo.patch_cache(original, BUILD, True)
        fields = struct.unpack_from("<11I", updated)
        self.assertEqual(fields[-1], zlib.crc32(updated[:40]))
        key_at = 44 + fields[5]
        data_at = key_at + fields[7]
        self.assertEqual(fields[-2], zlib.crc32(updated[44:data_at]))
        self.assertEqual(updated[60:60 + len(summary)], summary)
        _, start, size, _ = struct.unpack_from("<4I", updated, 60 + len(summary))
        self.assertEqual(updated[data_at + start:data_at + start + size], other)
        self.assertEqual(appinfo.patch_cache(updated, BUILD, True), updated)

    def test_wrong_public_build_is_not_registered(self):
        with self.assertRaisesRegex(ValueError, "supports"):
            appinfo.patch_cache(v41_cache(BUILD + 1), BUILD, True)


class SteamRegistrationTests(unittest.TestCase):
    def test_library_app_insert_keeps_unrelated_fields_and_text_format(self):
        with tempfile.TemporaryDirectory() as temp:
            library = Path(temp).resolve()
            value = registration._quoted(library)
            text = ('"libraryfolders"\r\n{\r\n\t"0"\r\n\t{\r\n'
                    f'\t\t"path"\t\t{value}\r\n'
                    '\t\t// keep this line\r\n\t\t"apps"\r\n\t\t{\r\n'
                    '\t\t\t"42"\t\t"17"\r\n\t\t}\r\n\t}\r\n}\r\n')
            raw = b"\xef\xbb\xbf" + text.encode()
            updated = registration._library_update(raw, library, 128)
            self.assertEqual(updated.replace(b'\t\t\t"632360"\t\t"128"\r\n', b""), raw)
            self.assertEqual(registration._library_update(updated, library, 129), updated)
            apps = registration.parse_keyvalues(updated.decode("utf-8-sig"))["libraryfolders"]["0"]["apps"]
            self.assertEqual(apps, {"42": "17", "632360": "128"})

    def test_complete_existing_windows_manifest_keeps_every_field(self):
        original = registration._manifest_contents(100, BUILD, appinfo.TITLE)
        original = original[:-2] + b'"InstalledDepots" { "632361" { "manifest" "123" } }\n}\n'
        self.assertEqual(registration._manifest_update(original, None, 200, BUILD, appinfo.TITLE), (original, None))
        pending = original.replace(b'"4"', b'"6"')
        with self.assertRaisesRegex(ValueError, "pending"):
            registration._manifest_update(pending, registration.MARKER_CONTENT, 200, BUILD, appinfo.TITLE)

    def test_only_an_owned_native_install_can_change_steam_builds(self):
        newer = 27153641
        marker = registration.MARKER_CONTENT
        for installed, requested in ((BUILD, newer), (newer, BUILD)):
            with self.subTest(installed=installed, requested=requested):
                original = registration._manifest_contents(100, installed, appinfo.TITLE)
                pending = original[:-2].replace(b'"4"', b'"6"')
                expected = registration._manifest_contents(200, requested, appinfo.TITLE)
                current_target = pending + f'"TargetBuildID" "{requested}"\n}}\n'.encode()
                for manifest in (original, current_target):
                    self.assertEqual(registration._manifest_update(manifest, marker, 200, requested, appinfo.TITLE),
                                     (expected, marker))
                windows = original[:-2] + b'"InstalledDepots" { "632361" { "manifest" "123" } }\n}\n'
                other_target = pending + f'"TargetBuildID" "{newer + 1}"\n}}\n'.encode()
                for manifest, receipt in ((original, None), (windows, marker), (other_target, marker)):
                    with self.assertRaisesRegex(ValueError, "different build"):
                        registration._manifest_update(manifest, receipt, 200, requested, appinfo.TITLE)

    def test_scoped_previous_shortcut_migration_keeps_unrelated_records_byte_for_byte(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            library = root / "secondary"
            previous = root / "steamapps/common/Risk of Rain 2/Risk of Rain 2.app"
            direct = library / "steamapps/common/Risk of Rain 2/Risk of Rain 2.app/Contents/MacOS/Risk of Rain 2"
            # The old shortcut targeted the primary or external library and
            # loginusers.vdf may no longer exist. Either owned name/path matches.
            path = root / "userdata/12345/config/shortcuts.vdf"
            path.parent.mkdir(parents=True)
            (root / "steamapps").mkdir()
            (library / "steamapps").mkdir(parents=True)
            title = registration.SHORTCUT_NAME
            removed = shortcut_record(0, title, f'"{previous}"') + shortcut_record(1, title, direct)
            renamed = shortcut_record(2, "My own controller shortcut", previous)
            elsewhere = shortcut_record(3, title, root / "unregistered/Risk of Rain 2.app")
            kept = renamed + elsewhere
            raw = registration.SHORTCUT_HEADER + removed + kept + b"\x08\x08"
            path.write_bytes(raw)
            expected = registration.SHORTCUT_HEADER + kept + b"\x08\x08"
            self.assertEqual(registration._legacy_shortcuts(root, {root: False, library: True}),
                             [(path, raw, expected, 2)])
            self.assertEqual(path.read_bytes(), raw)
            path.write_bytes(expected)
            self.assertEqual(registration._legacy_shortcuts(root, {root: False, library: True}), [])

    def test_metadata_transaction_restores_earlier_writes_after_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            library, manifest, appcache = (root / name for name in ("libraryfolders.vdf", "appmanifest.acf", "appinfo.vdf"))
            library.write_bytes(b"library-before")
            appcache.write_bytes(b"cache-before")
            shortcut = root / "userdata/12345/config/shortcuts.vdf"
            shortcut.parent.mkdir(parents=True)
            shortcut.write_bytes(b"old-shortcut")
            original = {library: b"library-before", manifest: None, appcache: b"cache-before", shortcut: b"old-shortcut"}
            proposed = {library: b"library-after", manifest: b"new-manifest", appcache: b"cache-after", shortcut: b"empty"}
            replace = registration._replace_metadata

            def failing_replace(path, data):
                if path == shortcut:
                    raise OSError("simulated write failure")
                replace(path, data)

            with patch.object(registration, "steam_is_open", return_value=False), patch.object(
                    registration, "_replace_metadata", side_effect=failing_replace):
                with self.assertRaisesRegex(OSError, "simulated write failure"):
                    registration._save_registration(root, original, proposed, appcache)
            self.assertEqual(library.read_bytes(), original[library])
            self.assertFalse(manifest.exists())
            self.assertEqual(appcache.read_bytes(), original[appcache])
            self.assertEqual(shortcut.read_bytes(), original[shortcut])


if __name__ == "__main__":
    unittest.main()
