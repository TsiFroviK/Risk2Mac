"""Add Risk2Mac's native launch target to Steam's local application cache.

The v41 and v42 cache layouts follow MaciPEAK's steam_appinfo.py.

Copyright (c) 2026 MaciPEAK contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

import hashlib
import struct
import zlib


APP_ID = 632360
TITLE = "Risk of Rain 2"
LAUNCH = TITLE + ".app"
DESCRIPTION = "Risk2Mac"
RECEIPT = "Risk2Mac/local-v1"
MONOLITHIC_HEADER = b")DV\x07\x01\x00\x00\x00"
SHARDED_MAGIC = b"*DV\x07"
MAX_CACHE_BYTES = 512 * 1024 * 1024
REFRESH_HINT = "Open the owned Risk of Rain 2 library page in Steam, then quit Steam and retry."


def shard_index():
    # Steam distributes app IDs by the low byte of MurmurHash3 fmix32.
    value = APP_ID
    value = ((value ^ (value >> 16)) * 0x85ebca6b) & 0xFFFFFFFF
    value = ((value ^ (value >> 13)) * 0xc2b2ae35) & 0xFFFFFFFF
    return (value ^ (value >> 16)) & 255


def cache_path(appcache):
    shards = appcache / "appinfo"
    if shards.is_dir():
        name = f"appinfo_{shard_index():02x}.vdf"
        return next((path for path in shards.iterdir() if path.name.casefold() == name), shards / name)
    return appcache / "appinfo.vdf"


def _uint(data, offset):
    return struct.unpack_from("<I", data, offset)[0]


def _key_table(data, count):
    keys = data.split(b"\0")
    if keys.pop() or len(keys) != count or len(set(keys)) != count:
        raise ValueError("Invalid Steam appinfo key table")
    return keys


def _encode_keys(keys):
    return b"".join(key + b"\0" for key in keys)


def patch_cache(data, build_id, apple_silicon):
    """Change only Risk of Rain 2's complete cached record and needed indexes."""
    try:
        if data.startswith(SHARDED_MAGIC):
            return _patch_shard(data, str(build_id), apple_silicon)
        if data.startswith(MONOLITHIC_HEADER):
            return _patch_monolithic(data, str(build_id), apple_silicon)
    except (IndexError, KeyError, struct.error) as error:
        raise ValueError("Unsupported or truncated Steam appinfo structure") from error
    raise ValueError("Unsupported Steam appinfo cache format (expected v41 or v42)")


def _patch_monolithic(data, build_id, apple_silicon):
    table_at = struct.unpack_from("<Q", data, 8)[0]
    if not 20 <= table_at <= len(data) - 4:
        raise ValueError("Invalid Steam appinfo key table position")
    keys = _key_table(data[table_at + 4:], _uint(data, table_at))
    cursor = 16
    target = None
    while cursor <= table_at - 4 and _uint(data, cursor):
        app_id, size = struct.unpack_from("<II", data, cursor)
        end = cursor + 8 + size
        if size < 61 or end > table_at - 4:
            raise ValueError("Invalid Steam appinfo record length")
        if app_id == APP_ID:
            if target is not None:
                raise ValueError("Duplicate Risk of Rain 2 appinfo record")
            target = cursor, end
        cursor = end
    if cursor + 4 != table_at:
        raise ValueError("Invalid Steam appinfo terminator")
    if target is None:
        raise ValueError(REFRESH_HINT)
    cursor, end = target
    start = cursor + 68
    raw = data[start:end]
    if hashlib.sha1(raw).digest() != data[start - 20:start]:
        raise ValueError("Risk of Rain 2's cached record is incomplete. " + REFRESH_HINT)
    updated = _patch_record(raw, keys, build_id, apple_silicon)
    if updated == raw:
        return data
    delta = len(updated) - len(raw)
    output = bytearray(data[:start])
    struct.pack_into("<Q", output, 8, table_at + delta)
    struct.pack_into("<I", output, cursor + 4, end - (cursor + 8) + delta)
    output[start - 20:start] = hashlib.sha1(updated).digest()
    output.extend(updated)
    output.extend(data[end:table_at])
    output.extend(struct.pack("<I", len(keys)))
    output.extend(_encode_keys(keys))
    return bytes(output)


def _patch_shard(data, build_id, apple_silicon):
    fields = list(struct.unpack_from("<11I", data))
    _, universe, shard, count, napps, index_size, nkeys, key_size, data_size, index_crc, header_crc = fields
    key_at = 44 + index_size
    data_at = key_at + key_size
    if (universe != 1 or shard != shard_index() or shard >= count or data_at + data_size != len(data)
            or zlib.crc32(data[:40]) != header_crc or zlib.crc32(data[44:data_at]) != index_crc):
        raise ValueError("Invalid Steam appinfo shard header or checksum")
    entries = bytearray(data[44:key_at])
    keys = _key_table(data[key_at:data_at], nkeys)
    index = []
    pos = 0
    for _ in range(napps):
        app_id, offset, size, summary_size = struct.unpack_from("<4I", entries, pos)
        if size < 21 or offset + size > data_size:
            raise ValueError("Invalid Steam appinfo shard record")
        index.append((app_id, offset, size, pos))
        pos += 16 + summary_size
    if pos != index_size:
        raise ValueError("Invalid Steam appinfo shard index")
    ordered = sorted(index, key=lambda row: row[1])
    if any(left[1] + left[2] > right[1] for left, right in zip(ordered, ordered[1:])):
        raise ValueError("Overlapping Steam appinfo shard records")
    match = [row for row in index if row[0] == APP_ID]
    if not match:
        raise ValueError(REFRESH_HINT)
    if len(match) != 1:
        raise ValueError("Duplicate Risk of Rain 2 appinfo record")
    _, old_offset, old_size, record_pos = match[0]
    entry_at = data_at + old_offset
    end = entry_at + old_size
    raw = data[entry_at + 20:end]
    if hashlib.sha1(raw).digest() != data[entry_at:entry_at + 20]:
        raise ValueError("Invalid Risk of Rain 2 appinfo shard record checksum")
    updated = _patch_record(raw, keys, build_id, apple_silicon)
    if updated == raw:
        return data
    delta = len(updated) - len(raw)
    for _, offset, _, pos in index:
        if offset > old_offset:
            struct.pack_into("<I", entries, pos + 4, offset + delta)
    struct.pack_into("<I", entries, record_pos + 8, old_size + delta)
    key_blob = _encode_keys(keys)
    fields[6:10] = [len(keys), len(key_blob), data_size + delta, zlib.crc32(entries + key_blob)]
    fields[10] = zlib.crc32(struct.pack("<10I", *fields[:10]))
    return (struct.pack("<11I", *fields) + entries + key_blob + data[data_at:entry_at]
            + hashlib.sha1(updated).digest() + updated + data[end:])


def _decode_record(raw, keys):
    # Decode just the target record, retaining the original scalar bytes.
    pos = 0

    def read_object(depth):
        nonlocal pos
        if depth > 64:
            raise ValueError("Steam appinfo record is nested too deeply")
        entries = {}
        while pos < len(raw) and raw[pos] != 8:
            kind = raw[pos]
            name = keys[_uint(raw, pos + 1)].decode("utf-8")
            if name in entries:
                raise ValueError("Duplicate field in Risk of Rain 2 appinfo")
            pos += 5
            if kind == 0:
                value = read_object(depth + 1)
            else:
                if kind == 1:
                    stop = raw.index(b"\0", pos) + 1
                elif kind in (2, 3, 4, 6, 7, 10):
                    stop = pos + (8 if kind in (7, 10) else 4)
                else:
                    raise ValueError(f"Unsupported Steam appinfo field type {kind}")
                if stop > len(raw):
                    raise ValueError("Truncated Steam appinfo scalar")
                value, pos = raw[pos:stop], stop
            entries[name] = kind, value
        if pos >= len(raw):
            raise ValueError("Truncated Steam appinfo object")
        pos += 1
        return entries

    tree = read_object(0)
    if pos != len(raw):
        raise ValueError("Unexpected data after Risk of Rain 2 appinfo record")
    return tree


def _object(tree, key):
    kind, value = tree[key]
    if kind != 0:
        raise ValueError(f"Unexpected Steam appinfo object type for {key}")
    return value


def _string(value):
    return 1, value.encode("utf-8") + b"\0"


def _labels(tree, name):
    kind, value = tree.get(name, _string(""))
    if kind != 1:
        raise ValueError(f"Unexpected Steam appinfo platform field type for {name}")
    return value[:-1].decode("ascii").split(",") if value != b"\0" else []


def _patch_record(raw, keys, build_id, apple_silicon):
    tree = _decode_record(raw, keys)
    info = _object(tree, "appinfo")
    common = _object(info, "common")
    config = _object(info, "config")
    depots = _object(info, "depots")
    public = _object(_object(depots, "branches"), "public")
    kind, value = public["buildid"]
    if kind == 2:
        current_build = str(_uint(value, 0))
    elif kind == 1 and value[:-1].isdigit():
        current_build = value[:-1].decode("ascii")
    else:
        raise ValueError("Unrecognized Steam public build ID")
    if current_build != build_id:
        raise ValueError(f"Steam lists Risk of Rain 2 build {current_build}. This builder supports {build_id}.")
    if common.get("name") != _string(TITLE) or config.get("installdir") != _string(TITLE):
        raise ValueError("Unexpected Risk of Rain 2 identity or install directory in Steam appinfo")
    choices = _object(config, "launch")
    oses = _labels(common, "oslist")
    extended = _labels(common, "osextended")

    own = []
    for key in choices:
        choice = _object(choices, key)
        kind, receipt = choice.get("name", _string(""))
        if kind == 1 and receipt in (_string(RECEIPT)[1], _string(RECEIPT + "/silicon")[1]):
            if choice.get("executable") != _string(LAUNCH):
                raise ValueError("Risk2Mac's cached Steam launch target was changed outside the builder")
            own.append((key, receipt == _string(RECEIPT + "/silicon")[1]))
        elif "config" in choice and "macos" in _labels(_object(choice, "config"), "oslist"):
            raise ValueError("Steam already lists a different native Risk of Rain 2 launch target")
    if len(own) > 1:
        raise ValueError("Multiple Risk2Mac launch entries in the Steam cache")
    if own:
        key, preserve_silicon = own[0]
    else:
        # Reuse an existing key index when possible. A small or trimmed cache
        # may not already have another numeric launch key.
        available = sorted(int(key) for key in keys if key.isdigit() and len(key) < 4
                           and key == str(int(key)).encode() and key.decode() not in choices)
        key = str(available[0]) if available else str(max((int(k) for k in choices if k.isdecimal()), default=-1) + 1)
        preserve_silicon = "macosapplesilicon" in extended

    if "macos" not in oses:
        oses.append("macos")
    if "macos64" not in extended:
        extended.append("macos64")
    if apple_silicon and "macosapplesilicon" not in extended:
        extended.append("macosapplesilicon")
    if not apple_silicon and not preserve_silicon:
        extended = [name for name in extended if name != "macosapplesilicon"]
    common["oslist"] = _string(",".join(oses))
    common["osextended"] = _string(",".join(extended))
    choices[key] = (0, {
        "executable": _string(LAUNCH),
        "type": _string("default"),
        "config": (0, {"oslist": _string("macos")}),
        "description": _string(DESCRIPTION),
        "name": _string(RECEIPT + ("/silicon" if preserve_silicon else "")),
    })

    indexes = {key: i for i, key in enumerate(keys)}

    def encode(entries):
        result = bytearray()
        for name, (kind, value) in entries.items():
            key = name.encode("utf-8")
            if key not in indexes:
                indexes[key] = len(keys)
                keys.append(key)
            result.extend(struct.pack("<BI", kind, indexes[key]))
            result.extend(encode(value) if kind == 0 else value)
        result.append(8)
        return result

    return bytes(encode(tree))
