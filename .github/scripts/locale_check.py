"""Check UTF-8 locale catalogs for malformed JSON and likely encoding damage."""

import json
from pathlib import Path
import re


def unique_object(pairs):
    """Reject duplicate keys before the JSON decoder can overwrite them."""
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"Duplicate key {key!a}")
        obj[key] = value
    return obj


def check_text(text, field, *, question=False):
    """Allow sentence punctuation in questions, but never inside a word."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError(f"{field}: expected a nonempty string")
    if "\ufffd" in text:
        raise ValueError(f"{field}: U+FFFD replacement character")
    if re.search(r"[\u0080-\u009f]", text):
        raise ValueError(f"{field}: C1 control character")
    if re.search(r"[\ud800-\udfff]", text):
        raise ValueError(f"{field}: unpaired surrogate")

    plain = re.sub(r"https?://\S+", "", text)
    if "?" in plain and (not question or re.search(r"\?\?|\w\?\w", plain)):
        raise ValueError(f"{field}: possible character replacement with '?'")

    if text.isascii():
        return
    for codec in ("latin1", "cp1252", "cp1251"):
        # Reverse a wrong single-byte decode locally. Unrelated characters
        # and invalid bytes must break runs rather than join distant bytes.
        raw = text.encode(codec, errors="replace")
        decoded = raw.decode("utf-8", errors="surrogateescape")
        for run in re.findall(r"[^\x00-\x7f\udc80-\udcff]+", decoded):
            # A single recovered character can come from two Cyrillic
            # letters (Гё, Вё, Чё). Check the original pair: the decoded
            # code point alone cannot distinguish Гё from damage like Г©.
            if codec == "cp1251" and len(run) == 1 and ord(run) < 0x800:
                pair = run.encode("utf-8").decode(codec)
                if re.fullmatch(r"[\u0400-\u04ff]{2}", pair):
                    continue
            raise ValueError(f"{field}: likely UTF-8 decoded as {codec} (mojibake)")


def read_catalog(path, english):
    """Validate one catalog, returning its messages for punctuation checks."""
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
    messages = data.get("messages") if isinstance(data, dict) else None
    if not isinstance(messages, dict) or not messages:
        raise ValueError("expected a nonempty messages object")

    for field in sorted(data.keys() - {"messages", "aliases"}):
        check_text(field, "field name")
        check_text(data[field], ascii(field))
    aliases = data.get("aliases", [])
    if not isinstance(aliases, list):
        raise ValueError("expected aliases to be a list")
    for alias in aliases:
        check_text(alias, "aliases")

    for key, value in messages.items():
        check_text(key, ascii(key))
        question = english is None or "?" in english.get(key, "")
        check_text(value, ascii(key), question=question)
    return messages


def escape(value):
    """Keep annotation data on one line and escape literal percent sequences."""
    return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def main():
    """Report one error per broken catalog as a GitHub Actions annotation."""
    root = Path("locales")
    source = root / "en.json"
    english = None
    failed = False
    translations = sorted(path for path in root.glob("*.json") if path != source)
    for path in [source, *translations]:
        try:
            if path == source:
                english = read_catalog(path, None)
            else:
                read_catalog(path, english)
        except (OSError, ValueError) as error:
            failed = True
            name = escape(path.as_posix()).replace(":", "%3A").replace(",", "%2C")
            print(f"::error file={name}::Invalid locale: {escape(str(error))}")
    if not failed:
        print(f"Validated {1 + len(translations)} locale catalogs.")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
