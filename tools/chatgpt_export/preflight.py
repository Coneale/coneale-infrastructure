"""Inspect a private ChatGPT export ZIP in place and print aggregate counts."""

import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import zipfile

import ijson

GIB = 1024**3
MAX_MEMBERS = 100_000
CONVERSATION_PART = re.compile(r"conversations(?:[-_]\d+)?\.json")


class ExportError(ValueError):
    """A sanitized preflight error suitable for displaying to the owner."""


@dataclass
class Summary:
    archive_sha256: str
    member_count: int
    expanded_bytes: int
    conversation_files: int
    conversations: int = 0
    duplicate_conversation_ids: int = 0
    conversations_missing_id: int = 0
    conversations_missing_mapping: int = 0
    messages: int = 0
    branch_points: int = 0


def _conversation_members(archive, max_expanded_bytes):
    members = archive.infolist()
    if len(members) > MAX_MEMBERS:
        raise ExportError("Archive exceeds the permitted member count.")
    names = set()
    conversations = []
    expanded_bytes = 0
    for member in members:
        name = member.orig_filename
        relative = name.removesuffix("/")
        parts = relative.split("/")
        if (
            not relative or "\\" in name or "\x00" in name or ":" in name
            or any(part in {"", ".", ".."} for part in parts)
        ):
            raise ExportError("Archive contains an unsafe member path.")
        normalized = relative.casefold()
        if normalized in names:
            raise ExportError("Archive contains duplicate member paths.")
        names.add(normalized)
        file_type = stat.S_IFMT(member.external_attr >> 16)
        if file_type not in {0, stat.S_IFREG, stat.S_IFDIR} or member.flag_bits & 1:
            raise ExportError("Archive contains unsupported member types.")
        expanded_bytes += member.file_size
        if expanded_bytes > max_expanded_bytes:
            raise ExportError("Archive exceeds the expanded byte limit.")
        if not member.is_dir() and CONVERSATION_PART.fullmatch(parts[-1]):
            conversations.append(member)
    if not conversations:
        raise ExportError("No supported conversation JSON file was found.")
    return sorted(conversations, key=lambda entry: entry.filename), len(members), expanded_bytes


def _inspect_conversations(stream, summary, identifiers):
    events = iter(ijson.parse(stream))
    first = next(events, None)
    if first is None or first[:2] != ("", "start_array"):
        raise ExportError("Conversation JSON must contain a top-level array.")

    conversation_id = None
    has_mapping = False
    children_count = 0
    for prefix, event, value in events:
        if prefix == "item":
            if event == "map_key":
                continue
            if event == "start_map":
                conversation_id = None
                has_mapping = False
                continue
            if event != "end_map":
                raise ExportError("Conversation array contains a non-object entry.")
            summary.conversations += 1
            summary.conversations_missing_mapping += not has_mapping
            if conversation_id is None:
                summary.conversations_missing_id += 1
            else:
                cursor = identifiers.execute(
                    "INSERT OR IGNORE INTO seen(id) VALUES (?)", (conversation_id,)
                )
                summary.duplicate_conversation_ids += cursor.rowcount == 0
        elif prefix in {"item.id", "item.conversation_id"} and event == "string" and value:
            if prefix == "item.conversation_id" or conversation_id is None:
                conversation_id = hashlib.sha256(value.encode("utf-8")).digest()
        elif prefix == "item.mapping" and event == "start_map":
            has_mapping = True
        elif prefix.startswith("item.mapping."):
            field = prefix.removeprefix("item.mapping.").split(".")[1:]
            if field == ["message"] and event == "start_map":
                summary.messages += 1
            elif field == ["children"] and event == "start_array":
                children_count = 0
            elif field == ["children", "item"] and event == "string":
                children_count += 1
                summary.branch_points += children_count == 2


def inspect_export(source, *, max_expanded_bytes=32 * GIB):
    """Read the original ZIP without extracting, storing, or returning chat content."""
    source_path = Path(source)
    if not source_path.is_file():
        raise ExportError("Pass a regular ZIP file.")
    with source_path.open("rb") as raw:
        before = os.fstat(raw.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > max_expanded_bytes:
            raise ExportError("Pass a regular ZIP within the configured byte limit.")
        archive_sha256 = hashlib.file_digest(raw, "sha256").hexdigest()
        raw.seek(0)
        with zipfile.ZipFile(raw) as archive:
            parts, member_count, expanded_bytes = _conversation_members(archive, max_expanded_bytes)
            summary = Summary(archive_sha256, member_count, expanded_bytes, len(parts))
            # SQLite can spill large identifier sets to a private temporary file.
            # Only fixed-size hashes of conversation identifiers enter that store.
            identifiers = sqlite3.connect("")
            try:
                identifiers.execute("CREATE TABLE seen(id BLOB PRIMARY KEY) WITHOUT ROWID")
                for part in parts:
                    with archive.open(part) as stream:
                        _inspect_conversations(stream, summary, identifiers)
            finally:
                identifiers.close()
        after = os.fstat(raw.fileno())
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ExportError("Archive changed during preflight. Run again on a stable copy.")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--max-expanded-gib", type=int, default=32)
    args = parser.parse_args()
    if not 1 <= args.max_expanded_gib <= 256:
        parser.error("--max-expanded-gib must be between 1 and 256")
    try:
        summary = inspect_export(args.source, max_expanded_bytes=args.max_expanded_gib * GIB)
    except ExportError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (ijson.JSONError, OSError, ValueError, zipfile.BadZipFile, NotImplementedError, RuntimeError):
        print("Could not read the ZIP or its conversation JSON. Check the local source format.", file=sys.stderr)
        return 2
    print(json.dumps(asdict(summary), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
