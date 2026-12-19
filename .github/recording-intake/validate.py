"""Checks a recording zip a player uploaded (the mod's 匯出錄製檔, RecordingExport) without extracting it.

Usage: python3 -I validate.py <zip>

Reads the zip in memory only (zipfile), never writes any of it to disk, never runs anything in it.
Prints one line of JSON: the summary when it passes (exit 0), or {"ok": false, "errors": [...]} when it
does not (exit 1). Reasons are in Chinese, for the player's issue.

Checked (docs/specs/2026-12-19-recording-intake.md):
- zip at most 5 MB; every member at most 20 MB, all members together at most 50 MB once extracted (the
  sizes in the zip's directory are checked first, and the reading itself is capped too, so a lying header
  cannot get past);
- only info.json and missing/<name>.json with <name> one of ASPECTS; no other path, no "..", no absolute
  path, no backslash, no duplicate name;
- every file UTF-8 JSON; a recording file an object with an "entries" array whose every item has a string
  "key"; info.json's "format" is 1.

Summary: {"ok": true, "sha256", "zip_bytes", "mod_version", "minecraft_version", "exported_at",
"include_chat", "files": {name: entry count}}.

Standard library only. Also imported by intake.yml's step (validate(bytes) -> (ok, result)).
"""
import hashlib
import io
import json
import sys
import re
import zipfile

MAX_ZIP = 5 * 1024 * 1024
MAX_TOTAL = 50 * 1024 * 1024
MAX_MEMBER = 20 * 1024 * 1024
ASPECTS = ("tooltips", "holograms", "scoreboard", "title", "actionbar", "bossbar",
           "guiname", "tab", "hovertext", "chat", "vocab")
ALLOWED = {"info.json"} | {"missing/%s.json" % a for a in ASPECTS}
# info.json's strings end up in the private repo's issue, which the collaborator's Claude reads: only short,
# plain version/time strings pass; anything else becomes null.
SAFE_TEXT = re.compile(r"[0-9A-Za-z.+_:-]{1,40}")


def _shown(name):
    """A zip member's name as it may appear in a public comment: capped, inside backticks, no backticks or @."""
    name = name.replace("`", "'").replace("@", "＠")
    return "`%s`" % (name if len(name) <= 80 else name[:80] + "…")


def _read_capped(zf, info, limit):
    """The member's bytes, or None when it turns out larger than `limit` (whatever its header said)."""
    out = bytearray()
    with zf.open(info) as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            out += chunk
            if len(out) > limit:
                return None
    return bytes(out)


def validate(data):
    """(True, summary) or (False, {"ok": False, "errors": [...]}) for the zip's bytes."""
    errors = []

    def fail(msg):
        errors.append(msg)
        return False, {"ok": False, "errors": errors}

    if len(data) > MAX_ZIP:
        return fail("zip 檔超過 5 MB（%d bytes）" % len(data))
    sha = hashlib.sha256(data).hexdigest()
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
        infos = zf.infolist()
    except (zipfile.BadZipFile, ValueError, OSError) as e:
        return fail("不是有效的 zip 檔（%s）" % type(e).__name__)

    seen = set()
    declared = 0
    for i in infos:
        name = i.filename
        if name in seen:
            errors.append("檔名重複：%s" % _shown(name))
        seen.add(name)
        if name.startswith(("/", "\\")) or "\\" in name or ".." in name.split("/") or ":" in name:
            errors.append("不允許的路徑：%s" % _shown(name))
        elif i.is_dir():
            errors.append("不允許資料夾項目：%s" % _shown(name))
        elif name not in ALLOWED:
            errors.append("不認得的檔案：%s（只能有 info.json 和 missing/<名稱>.json）" % _shown(name))
        if i.file_size > MAX_MEMBER:
            errors.append("單檔超過 20 MB：%s" % _shown(name))
        declared += i.file_size
    if declared > MAX_TOTAL:
        errors.append("解壓後總大小超過 50 MB")
    if "info.json" not in seen:
        errors.append("缺少 info.json")
    if errors:
        return False, {"ok": False, "errors": errors}

    files = {}
    info = None
    total = 0
    for i in infos:
        try:
            raw = _read_capped(zf, i, MAX_MEMBER)
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError, EOFError) as e:
            errors.append("讀不出 %s（%s）" % (i.filename, type(e).__name__))
            continue
        if raw is None:
            errors.append("單檔超過 20 MB：%s" % i.filename)
            continue
        total += len(raw)
        if total > MAX_TOTAL:
            errors.append("解壓後總大小超過 50 MB")
            break
        try:
            doc = json.loads(raw.decode("utf-8"))
        except UnicodeDecodeError:
            errors.append("%s 不是 UTF-8" % i.filename)
            continue
        except ValueError as e:
            errors.append("%s 的 JSON 壞掉（第 %s 行）" % (i.filename, getattr(e, "lineno", "?")))
            continue
        if i.filename == "info.json":
            if not isinstance(doc, dict):
                errors.append("info.json 不是物件")
            elif doc.get("format") != 1:
                errors.append("info.json 的 format 不是 1")
            else:
                info = doc
            continue
        name = i.filename[len("missing/"):]
        if not isinstance(doc, dict) or not isinstance(doc.get("entries"), list):
            errors.append("%s 不是有 entries 陣列的物件" % i.filename)
            continue
        bad = [n for n, e in enumerate(doc["entries"])
               if not isinstance(e, dict) or not isinstance(e.get("key"), str)]
        if bad:
            errors.append("%s 有 %d 條沒有字串 key（第一條在第 %d 個）" % (i.filename, len(bad), bad[0]))
            continue
        files[name] = len(doc["entries"])
    if errors:
        return False, {"ok": False, "errors": errors}

    def text(v):
        return v if isinstance(v, str) and SAFE_TEXT.fullmatch(v) else None

    return True, {
        "ok": True,
        "sha256": sha,
        "zip_bytes": len(data),
        "mod_version": text(info.get("mod_version")),
        "minecraft_version": text(info.get("minecraft_version")),
        "exported_at": text(info.get("exported_at")),
        "include_chat": info.get("include_chat") if isinstance(info.get("include_chat"), bool) else None,
        "files": files,
    }


def main(argv):
    if len(argv) != 2:
        print("Usage: validate.py <zip>", file=sys.stderr)
        return 2
    with open(argv[1], "rb") as f:
        data = f.read(MAX_ZIP + 1)
    ok, result = validate(data)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
