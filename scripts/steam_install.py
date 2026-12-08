"""Find local Steam libraries and register the native Risk of Rain 2 install."""

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import stat
import struct
import subprocess
import tempfile
import zlib

from steam_appinfo import APP_ID as STEAM_APP_ID, LAUNCH as APP_BUNDLE, TITLE as GAME_DIR
from steam_appinfo import MAX_CACHE_BYTES, REFRESH_HINT, cache_path, patch_cache


APP_ID = str(STEAM_APP_ID)
PLAYER = "Risk of Rain 2 Player"
APP_MANIFEST = f"appmanifest_{APP_ID}.acf"
INSTALL_MARKER = ".risk2mac-steam-install"
MARKER_CONTENT = b"Risk2Mac native Steam install v1\n"
PLAY_INSTALL_HINT = 'Open Steam and choose "Play" on the Risk of Rain 2 library page.'
ARCHITECTURES = {"arm64", "x86_64"}
SHORTCUT_NAME = "Risk of Rain 2 (Risk2Mac)"
PLAY_SHORTCUT_HINT = f'In the Steam Library, play the Risk2Mac shortcut ("{SHORTCUT_NAME}" by default).'
SHORTCUT_HEADER = b"\x00shortcuts\0"
VDF_LIMIT = 8 * 1024 * 1024
STEAM_ID_BASE = 76561197960265728
KV_TOKEN = re.compile(r'\s+|//[^\r\n]*|"(?:[^"\\]|\\.)*"|[{}]|[^"\s{}]+')


def steam_root():
    return (Path.home() / "Library/Application Support/Steam").resolve()


def read_small(path, limit=VDF_LIMIT):
    with path.open("rb") as file:
        data = file.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"Steam configuration exceeds the supported size: {path.name}")
    return data


@dataclass
class KeyValue:
    value: object
    begin: int
    end: int


def _keyvalues_with_positions(data):
    # Keep offsets so insertion does not rewrite other games' settings.
    def scan():
        pos = 0
        while pos < len(data):
            match = KV_TOKEN.match(data, pos)
            if not match:
                raise ValueError("Invalid Steam KeyValues syntax")
            pos = match.end()
            if not match[0].isspace() and not match[0].startswith("//"):
                yield match[0], match.start(), pos

    tokens = iter(scan())

    def string(token):
        if token.startswith('"'):
            return re.sub(r'\\([\\"])', r'\1', token[1:-1])
        return token

    def node(start=0, nested=False, depth=0):
        result = {}
        if depth > 16:
            raise ValueError("Steam configuration is nested too deeply")
        for key, _, stop in tokens:
            if key == "}" and nested:
                return KeyValue(result, start, stop)
            if key in ("{", "}"):
                raise ValueError("Invalid Steam configuration key")
            token = next(tokens, None)
            if token is None or token[0] == "}":
                raise ValueError("Missing Steam configuration value")
            name, begin, end = token
            key = string(key).casefold()
            if key in result:
                raise ValueError("Duplicate Steam configuration key")
            result[key] = (node(begin, True, depth + 1) if name == "{"
                           else KeyValue(string(name), begin, end))
        if nested:
            raise ValueError("Incomplete Steam configuration")
        return KeyValue(result, 0, len(data))

    return node().value


def parse_keyvalues(data):
    """Read Steam's text KeyValues files without treating their values as paths or commands."""
    def unwrap(node):
        if isinstance(node, dict):
            return {key: unwrap(value) for key, value in node.items()}
        return unwrap(node.value) if isinstance(node, KeyValue) else node

    return unwrap(_keyvalues_with_positions(data))


def read_keyvalues(path):
    return parse_keyvalues(read_small(path).decode("utf-8-sig"))


def libraries(root):
    """Return registered library roots and which one Steam associates with RoR2."""
    if not (root / "steamapps").is_dir():
        raise ValueError("Open the native Steam client at least once before building with Steam integration.")
    result = {root.resolve(): False}
    settings = root / "steamapps/libraryfolders.vdf"
    if settings.is_file():
        folders = read_keyvalues(settings).get("libraryfolders", {})
        if not isinstance(folders, dict):
            raise ValueError("Invalid Steam library list")
        for key, entry in folders.items():
            if not key.isdecimal():
                continue
            path = entry.get("path") if isinstance(entry, dict) else entry
            apps = entry.get("apps") if isinstance(entry, dict) else None
            if isinstance(path, str) and Path(path).is_absolute():
                resolved = Path(path).resolve()
                if (resolved / "steamapps").is_dir():
                    result[resolved] = isinstance(apps, dict) and APP_ID in apps
    return result


def install_destination(root, selected=None):
    registered = libraries(root)
    if selected is None:
        selected = next((path for path, has_game in registered.items() if has_game), root.resolve())
    else:
        selected = selected.expanduser().resolve()
        if selected not in registered:
            raise ValueError(f"Choose a library root already registered in Steam Settings → Storage: {selected}")
    steamapps = selected / "steamapps"
    directory_name = GAME_DIR
    manifest = steamapps / APP_MANIFEST
    if manifest.is_file():
        appstate = read_keyvalues(manifest).get("appstate", {})
        if isinstance(appstate, dict) and appstate.get("appid") == APP_ID:
            directory_name = appstate.get("installdir", GAME_DIR)
    if not isinstance(directory_name, str) or directory_name in ("", ".", "..") or any(c in directory_name for c in "/\\\0"):
        raise ValueError("Invalid Risk of Rain 2 folder in the Steam manifest")
    common = steamapps / "common"
    game = common / directory_name
    output = game / APP_BUNDLE
    if any(path.is_symlink() for path in (steamapps, common, game, output)):
        raise ValueError("The Steam game destination must be a real directory inside the registered library")
    return output


def _steam_recipe():
    manifest = Path(__file__).resolve().parents[1] / "manifests/assets.json"
    recipe = json.loads(manifest.read_text(encoding="utf-8"))["steam"]
    if str(recipe["app_id"]) != APP_ID or not str(recipe["build_id"]).isdecimal():
        raise ValueError("The build recipe lacks a supported Steam version for Risk of Rain 2")
    return recipe


def _application_architectures(app, recipe, expected_arch):
    info_path = app / "Contents/Info.plist"
    launcher = app / "Contents/MacOS" / GAME_DIR
    player = app / "Contents/MacOS" / PLAYER
    bridge = app / "Contents/Plugins/libRisk2MacSteamBridge.dylib"
    for path in (info_path, launcher, player, bridge):
        if not path.is_file() or path.resolve(strict=True) != path:
            raise ValueError("Choose a complete Risk2Mac app built with Steam integration")
    if not os.access(launcher, os.X_OK) or not os.access(player, os.X_OK):
        raise ValueError("Risk2Mac must be on a volume that preserves its executable permissions")
    info = plistlib.loads(read_small(info_path))
    if (not isinstance(info, dict) or info.get("CFBundleIdentifier") != "com.Hopoo-Games--LLC.Risk-of-Rain-2"
            or info.get("CFBundleExecutable") != GAME_DIR
            or str(info.get("CFBundleShortVersionString")) != str(recipe["game_version"])
            or str(info.get("CFBundleVersion")) != str(recipe["game_build"])):
        raise ValueError(f"Choose a Steam-enabled Risk2Mac app for {recipe['game_version']}#{recipe['game_build']}")
    result = subprocess.run(["/usr/bin/lipo", "-archs", str(player)], capture_output=True, text=True)
    architectures = set(result.stdout.split())
    if result.returncode or not architectures or not architectures <= ARCHITECTURES:
        raise ValueError("Could not identify the native Risk2Mac player architectures")
    if expected_arch and expected_arch not in architectures:
        raise ValueError(f"The Risk2Mac player is missing the selected {expected_arch} architecture")
    return architectures


def _quoted(text):
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _library_update(raw, library, size):
    text = raw.decode("utf-8-sig")
    folders = _keyvalues_with_positions(text).get("libraryfolders")
    if folders is None or not isinstance(folders.value, dict):
        raise ValueError("Invalid Steam library list")
    matches = []
    for key, entry in folders.value.items():
        if not key.isdecimal() or not isinstance(entry.value, dict):
            continue
        path = entry.value.get("path")
        if path and isinstance(path.value, str) and Path(path.value).is_absolute() and Path(path.value).resolve() == library:
            matches.append(entry)
    if len(matches) != 1:
        raise ValueError(f"Expected one Steam Storage entry for {library}")
    entry = matches[0]
    apps = entry.value.get("apps")
    newline = "\r\n" if "\r\n" in text else "\n"
    if apps is None:
        container = entry
        block = '\t\t"apps"\n\t\t{\n\t\t\t"%s"\t\t"%s"\n\t\t}\n' % (APP_ID, size)
    elif not isinstance(apps.value, dict):
        raise ValueError("Invalid Steam library app list")
    elif APP_ID in apps.value:
        return raw  # Preserve Steam's recorded size for an existing installation.
    else:
        container = apps
        block = '\t\t\t"%s"\t\t"%s"\n' % (APP_ID, size)
    close = container.end - 1
    line = text.rfind("\n", container.begin, close) + 1
    if line > container.begin and not text[line:close].strip():
        insertion = line
    else:
        insertion = close
        block = "\n" + block
    updated = (text[:insertion] + block.replace("\n", newline) + text[insertion:]).encode("utf-8")
    if raw.startswith(b"\xef\xbb\xbf"):
        updated = b"\xef\xbb\xbf" + updated
    return updated


def _manifest_contents(size, build_id, installed_directory):
    values = {
        "appid": APP_ID,
        "universe": "1",
        "name": GAME_DIR,
        "StateFlags": "4",
        "installdir": installed_directory,
        "SizeOnDisk": str(size),
        "buildid": str(build_id),
        "AutoUpdateBehavior": "0",
    }
    return ('"AppState"\n{\n' + "".join(f"\t{_quoted(key)}\t\t{_quoted(value)}\n"
                                       for key, value in values.items()) + "}\n").encode("utf-8")


def _manifest_update(original, marker, size, build_id, installed_directory):
    if marker not in (None, MARKER_CONTENT):
        raise ValueError("An unrelated file occupies the Risk2Mac install marker path")
    if original is None:
        return _manifest_contents(size, build_id, installed_directory), MARKER_CONTENT
    state = parse_keyvalues(original.decode("utf-8-sig")).get("appstate")
    if not isinstance(state, dict) or state.get("appid") != APP_ID or state.get("installdir") != installed_directory:
        raise ValueError("Unexpected existing Risk of Rain 2 app manifest")
    requested = str(build_id)
    installed = state.get("buildid", "")
    flags = state.get("stateflags", "")
    owned = marker == MARKER_CONTENT and state.get("installeddepots", {}) == {}
    pending = (isinstance(flags, str) and flags.isascii() and flags.isdecimal()
               and (int(flags) & ~(0x100 | 0x200 | 0x400)) == 6)
    target = state.get("targetbuildid", "0")
    if installed != requested:
        # A previous native installation has no Steam depot. Advance only our
        # own clean metadata after the caller has verified the newer app bundle.
        if (owned and (flags == "4" or pending) and target in ("0", installed, requested)
                and isinstance(installed, str) and installed.isascii() and installed.isdecimal()
                and 0 < int(installed) < int(requested)):
            return _manifest_contents(size, build_id, installed_directory), marker
        raise ValueError("The installed Risk of Rain 2 Steam manifest refers to a different build")
    if flags == "4":
        return original, marker
    # Steam can mark our own manifest as needing a download after refreshing
    # appinfo. Repair that metadata only if no Steam depot owns the install.
    if owned and pending and target in ("0", requested):
        return _manifest_contents(size, build_id, installed_directory), marker
    raise ValueError("Risk of Rain 2 has a pending Steam installation or update. Complete it or choose its existing library.")


def _metadata(path, limit=VDF_LIMIT):
    if path.is_symlink() or path.parent.resolve(strict=True) != path.parent:
        raise ValueError(f"Refusing to edit redirected Steam metadata: {path}")
    if not path.exists():
        return None
    if not path.is_file():
        raise ValueError(f"Expected a regular Steam metadata file: {path}")
    return read_small(path, limit)


def _replace_metadata(path, data):
    if data is None:
        path.unlink()
        return
    pending = None
    try:
        with tempfile.NamedTemporaryFile(prefix=".risk2mac-steam-", dir=path.parent, delete=False) as file:
            pending = Path(file.name)
            if path.exists():
                pending.chmod(stat.S_IMODE(path.stat().st_mode))
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(pending, path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def _save_registration(root, original, proposed, cache):
    changed = [path for path in proposed if proposed[path] != original[path]]
    if not changed:
        return None
    limits = {path: MAX_CACHE_BYTES if path == cache else VDF_LIMIT for path in changed}
    if steam_is_open() or any(_metadata(path, limits[path]) != original[path] for path in changed):
        raise ValueError("Steam metadata changed during registration. Quit Steam and retry.")
    applied = []
    backup = root / ".risk2mac-steam-backup"
    try:
        for path in changed:
            if steam_is_open() or _metadata(path, limits[path]) != original[path]:
                raise ValueError("Steam metadata changed during registration. Quit Steam and retry.")
            if original[path] is not None:
                backup.mkdir(mode=0o700, exist_ok=True)
                if backup.is_symlink() or not backup.is_dir():
                    raise ValueError("The Steam registration backup directory is redirected")
                digest = hashlib.sha256(original[path]).hexdigest()
                location = path.parents[1].name if path.name == "shortcuts.vdf" else path.parent.name
                copy = backup / f"{location}-{path.name}.{digest}.bak"
                if copy.is_symlink():
                    raise ValueError("An existing Steam metadata backup is redirected")
                if not copy.exists():
                    with copy.open("xb") as stream:
                        copy.chmod(0o600)
                        stream.write(original[path])
                        stream.flush()
                        os.fsync(stream.fileno())
            _replace_metadata(path, proposed[path])
            applied.append(path)
    except BaseException as error:
        incomplete = []
        for path in reversed(applied):
            # Steam may have started again. Restore only bytes we still own.
            try:
                current = _metadata(path, limits[path])
                if current == proposed[path]:
                    _replace_metadata(path, original[path])
                elif current != original[path]:
                    incomplete.append(path.name)
            except (OSError, ValueError):
                incomplete.append(path.name)
        if incomplete:
            raise ValueError(f"Steam changed metadata during rollback ({', '.join(incomplete)}). Backups: {backup}.") from error
        raise
    return backup if backup.is_dir() else None


def register_install(root, app, expected_arch=None):
    """Register a supported Risk2Mac app under the actual Steam library entry."""
    import fcntl

    root = root.expanduser().resolve(strict=True)
    app = app.expanduser().absolute()
    if len(app.parents) < 4 or app != install_destination(root, app.parents[3]) or not app.is_dir():
        raise ValueError("Choose the Risk2Mac app inside a registered Steam library")
    if any(char in str(app) for char in '"\r\n'):
        raise ValueError("Steam registration requires a path without quotes or newlines")
    library = app.parents[3]
    recipe = _steam_recipe()
    build_id = recipe["build_id"]
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if steam_is_open():
            raise ValueError("Quit Steam before registering the native Risk of Rain 2 library entry")
        registered = libraries(root)
        if any(other != library and (has_game or (other / "steamapps" / APP_MANIFEST).exists())
               for other, has_game in registered.items()):
            raise ValueError("Risk of Rain 2 is already registered in another Steam library")
        architectures = _application_architectures(app, recipe, expected_arch)
        cache = cache_path(root / "appcache")
        if not cache.is_file():
            raise ValueError(REFRESH_HINT)
        library_settings = root / "steamapps/libraryfolders.vdf"
        compatible_settings = root / "config/libraryfolders.vdf"
        manifest = library / "steamapps" / APP_MANIFEST
        marker = app.parent / INSTALL_MARKER
        original = {path: _metadata(path) for path in (library_settings, manifest, marker)}
        if original[library_settings] is None:
            raise ValueError("Open Steam at least once so its library list exists")
        if compatible_settings.parent.is_dir():
            compatible = _metadata(compatible_settings)
            if compatible is not None:
                original[compatible_settings] = compatible
        original[cache] = _metadata(cache, MAX_CACHE_BYTES)
        if original[cache] is None:
            raise ValueError(REFRESH_HINT)
        size = sum(path.stat().st_size for path in app.rglob("*") if not path.is_symlink() and path.is_file())
        updated_manifest, updated_marker = _manifest_update(original[manifest], original[marker], size, build_id, app.parent.name)
        proposed = {library_settings: _library_update(original[library_settings], library, size)}
        if compatible_settings in original:
            proposed[compatible_settings] = _library_update(original[compatible_settings], library, size)
        proposed.update({marker: updated_marker, manifest: updated_manifest,
                         cache: patch_cache(original[cache], build_id, "arm64" in architectures)})
        legacy = _legacy_shortcuts(root, registered)
        for path, before, after, _ in legacy:
            original[path] = before
            proposed[path] = after
        backup = _save_registration(root, original, proposed, cache)
    finally:
        os.close(fd)
    message = "Registered Risk of Rain 2 as an installed Steam game."
    removed = sum(count for _, _, _, count in legacy)
    if removed:
        message += f" Removed legacy Risk2Mac shortcut records: {removed}."
    return message + (f" Metadata backups: {backup}." if backup else "")


def parse_shortcuts(data):
    """Index existing records and their exact byte spans."""
    if not data.startswith(SHORTCUT_HEADER):
        raise ValueError("Unrecognized Steam shortcuts file")
    offset = len(SHORTCUT_HEADER)
    spans = {}

    def read_string():
        nonlocal offset
        end = data.index(0, offset)
        value = data[offset:end]
        offset = end + 1
        return value

    def read_fields(depth):
        nonlocal offset
        result = {}
        if depth > 8:
            raise ValueError("Steam shortcuts file is nested too deeply")
        while offset < len(data):
            start = offset
            kind = data[offset]
            offset += 1
            if kind == 8:
                return result
            name = read_string().lower()
            if name in result:
                raise ValueError("Duplicate key in Steam shortcuts")
            if kind == 0:
                result[name] = read_fields(depth + 1)
                if depth == 0:
                    spans[name] = start, offset
            elif kind == 1:
                result[name] = read_string()
            elif kind in (2, 3, 4, 6, 7):
                size = 8 if kind == 7 else 4
                if offset + size > len(data):
                    raise ValueError("Truncated Steam shortcuts record")
                result[name] = struct.unpack_from("<I" if size == 4 else "<Q", data, offset)[0]
                offset += size
            else:
                raise ValueError(f"Unsupported Steam shortcut field type {kind}")
        raise ValueError("Incomplete Steam shortcuts record")

    records = read_fields(0)
    if data[offset:] != b"\x08" or any(not key.isdigit() or not isinstance(fields, dict) for key, fields in records.items()):
        raise ValueError("Unexpected Steam shortcuts file format")
    return records, offset - 1, spans


def _strip_legacy_shortcuts(data, targets):
    title = SHORTCUT_NAME.encode("utf-8")
    if title not in data or not any(target in data for target in targets):
        return data, 0
    records, _, spans = parse_shortcuts(data)
    removed = 0
    for key in reversed(records):
        fields = records[key]
        executable = fields.get(b"exe")
        if fields.get(b"appname") == title and isinstance(executable, bytes) and executable.strip(b'"') in targets:
            start, end = spans[key]
            data = data[:start] + data[end:]
            removed += 1
    return data, removed


def _legacy_shortcuts(root, registered):
    userdata = root / "userdata"
    if not userdata.is_dir() or userdata.is_symlink():
        return []
    targets = set()
    for library in registered:
        expected = library / "steamapps/common" / GAME_DIR / APP_BUNDLE
        apps = {expected}
        try:
            apps.add(install_destination(root, library))
        except ValueError:
            # A different library may now have an unsupported manifest. Its
            # old standard bundle path remains eligible for migration.
            pass
        for app in apps:
            targets.update({os.fsencode(app), os.fsencode(app / "Contents/MacOS" / GAME_DIR)})
    changes = []
    for account in sorted(userdata.iterdir()):
        if (not account.name.isascii() or not account.name.isdecimal() or not 0 < int(account.name) < 2**32
                or not account.is_dir() or account.is_symlink()):
            continue
        path = account / "config/shortcuts.vdf"
        if not path.is_file() or path.is_symlink() or path.parent.is_symlink():
            continue
        before = _metadata(path)
        if before is None:
            continue
        after, removed = _strip_legacy_shortcuts(before, targets)
        if removed:
            changes.append((path, before, after, removed))
    return changes


def with_shortcut(data, app):
    records, insertion, _ = parse_shortcuts(data)
    title = SHORTCUT_NAME.encode("utf-8")
    # Steam's app bundle target retains native architecture selection on macOS.
    executable = f'"{app}"'.encode("utf-8")
    other_targets = (executable.strip(b'"'), os.fsencode(app / "Contents/MacOS/Risk of Rain 2"))
    if any(isinstance(fields.get(b"exe"), bytes) and fields[b"exe"].strip(b'"') in other_targets for fields in records.values()):
        return data
    app_id = zlib.crc32(executable + title) | 0x80000000
    if any(fields.get(b"appid") == app_id for fields in records.values()):
        raise ValueError("Steam already has a different shortcut with this local identifier")
    index = str(max((int(key) for key in records), default=-1) + 1).encode("ascii")

    def string(key, value):
        return b"\x01" + key + b"\0" + value + b"\0"

    def integer(key, value):
        return b"\x02" + key + b"\0" + struct.pack("<I", value)

    icon_path = app / "Contents/Resources/RiskOfRain2.icns"
    entry = b"".join((
        b"\x00" + index + b"\0",
        integer(b"appid", app_id),
        string(b"AppName", title),
        string(b"Exe", executable),
        string(b"StartDir", f'"{app.parent}"'.encode("utf-8")),
        string(b"icon", os.fsencode(icon_path) if icon_path.is_file() else b""),
        string(b"ShortcutPath", b""),
        string(b"LaunchOptions", b""),
        integer(b"IsHidden", 0),
        integer(b"AllowDesktopConfig", 1),
        integer(b"AllowOverlay", 1),
        integer(b"OpenVR", 0),
        integer(b"Devkit", 0),
        string(b"DevkitGameID", b""),
        integer(b"DevkitOverrideAppID", 0),
        integer(b"LastPlayTime", 0),
        string(b"FlatpakAppID", b""),
        b"\x00tags\0\x08\x08",
    ))
    return data[:insertion] + entry + data[insertion:]


def steam_is_open():
    result = subprocess.run(["/usr/bin/pgrep", "-u", str(os.getuid()), "-x", "steam_osx"], stdout=subprocess.DEVNULL)
    if result.returncode not in (0, 1):
        raise ValueError("Could not confirm that Steam is closed")
    return result.returncode == 0


def shortcut_file(root):
    accounts = read_keyvalues(root / "config/loginusers.vdf").get("users", {})
    if not isinstance(accounts, dict):
        raise ValueError("Invalid Steam account metadata")
    candidates = [(int(key) - STEAM_ID_BASE, user) for key, user in accounts.items()
                  if key.isdecimal() and 0 < int(key) - STEAM_ID_BASE < 2**32 and isinstance(user, dict)]
    recent = [account for account, user in candidates if user.get("mostrecent") == "1"]
    if not recent and len(candidates) == 1:
        recent = [candidates[0][0]]
    if len(recent) != 1:
        raise ValueError("Could not choose the most recent local Steam account")
    config = root / "userdata" / str(recent[0]) / "config"
    target = config / "shortcuts.vdf"
    if not config.is_dir() or config.resolve() != config or target.is_symlink():
        raise ValueError("Steam's local shortcuts directory is unavailable")
    return target


def register_shortcut(root, app):
    import fcntl

    app = app.expanduser().absolute()
    if len(app.parents) < 4 or app != install_destination(root, app.parents[3]) or not app.is_dir():
        raise ValueError("Select the Risk2Mac app inside a registered Steam library")
    if any(char in str(app) for char in '"\r\n'):
        raise ValueError("Steam shortcuts require a path without quotes or newlines")
    with (app / "Contents/Info.plist").open("rb") as file:
        info = plistlib.load(file)
    if (info.get("CFBundleIdentifier") != "com.Hopoo-Games--LLC.Risk-of-Rain-2"
            or not (app / "Contents/Plugins/libRisk2MacSteamBridge.dylib").is_file()):
        raise ValueError("Choose a Risk2Mac build with Steam integration")
    if steam_is_open():
        raise ValueError("Quit Steam before registering the shortcut automatically")
    destination = shortcut_file(root)
    lock_path = destination.with_name(".risk2mac-shortcuts.lock")
    fd = os.open(lock_path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return save_shortcut(destination, app)


def save_shortcut(destination, app):
    original = read_small(destination) if destination.exists() else None
    data = original if original is not None else SHORTCUT_HEADER + b"\x08\x08"
    updated = with_shortcut(data, app)
    if updated == data:
        return "Steam shortcut was already registered."
    backup = None
    with tempfile.NamedTemporaryFile(prefix=".risk2mac-shortcuts-", dir=destination.parent, delete=False) as stage:
        proposed = Path(stage.name)
        stage.write(updated)
    try:
        if steam_is_open() or destination.is_symlink() or (read_small(destination) if destination.exists() else None) != original:
            raise ValueError("Steam shortcuts changed during registration. Quit Steam and retry.")
        if original is not None:
            with tempfile.NamedTemporaryFile(prefix="shortcuts.risk2mac-", suffix=".vdf.bak", dir=destination.parent, delete=False) as copy:
                backup = Path(copy.name)
                copy.write(original)
        os.replace(proposed, destination)
    finally:
        proposed.unlink(missing_ok=True)
    return "Steam shortcut registered." + (f" Previous shortcuts backed up at {backup}." if backup else "")


def print_shortcut_instructions(app):
    print("In Steam, choose Games → Add a Non-Steam Game → Browse, and select:", flush=True)
    print(str(app), flush=True)
    print(f'In the shortcut properties, name it "{SHORTCUT_NAME}" to identify the macOS port.', flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--register-install", metavar="APP", type=Path)
    action.add_argument("--register-shortcut", metavar="APP", type=Path)
    action.add_argument("--list-libraries", action="store_true")
    parser.add_argument("--expected-arch", choices=sorted(ARCHITECTURES))
    args = parser.parse_args()
    if args.expected_arch and not args.register_install:
        parser.error("--expected-arch requires --register-install")
    try:
        root = steam_root()
        if args.list_libraries:
            print(json.dumps([str(path) for path in libraries(root)]))
        elif args.register_install:
            print(register_install(root, args.register_install, args.expected_arch))
            print(PLAY_INSTALL_HINT)
        else:
            print(register_shortcut(root, args.register_shortcut))
            print(PLAY_SHORTCUT_HINT)
    except (OSError, ValueError, plistlib.InvalidFileException) as error:
        if args.register_shortcut:
            print_shortcut_instructions(args.register_shortcut)
        parser.exit(1, f"Risk2Mac Steam: {error}\n")
