"""CLI for encrypted, resumable ChatGPT export import into Coneale memory."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from control_plane.chatgpt_import import (
    ChatGPTImportError,
    delete_chatgpt_import,
    import_chatgpt_export_zip,
    list_chatgpt_import_jobs,
    load_or_create_archive_key,
    reindex_chatgpt_import,
)
from control_plane.storage import SQLiteStore


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    imp = sub.add_parser("import", help="Import or resume an encrypted ChatGPT export ZIP")
    imp.add_argument("--source", required=True, type=Path)
    imp.add_argument("--db", type=Path, default=None)
    imp.add_argument("--key-file", required=True, type=Path)
    imp.add_argument("--visibility", choices=["restricted", "client_private", "owner_shared"], default="restricted")
    imp.add_argument("--project", default="")
    imp.add_argument("--awarespan-private", action="store_true")
    imp.add_argument("--job-id", default=None)

    reidx = sub.add_parser("reindex", help="Reindex encrypted ChatGPT archive records")
    reidx.add_argument("--db", type=Path, default=None)
    reidx.add_argument("--key-file", required=True, type=Path)
    reidx.add_argument("--archive-sha256", default=None)
    reidx.add_argument("--visibility", choices=["restricted", "client_private", "owner_shared"], default=None)
    reidx.add_argument("--project", default=None)

    dele = sub.add_parser("delete", help="Delete encrypted ChatGPT archive records and search index entries")
    dele.add_argument("--db", type=Path, default=None)
    dele.add_argument("--archive-sha256", default=None)
    dele.add_argument("--job-id", default=None)

    st = sub.add_parser("status", help="List ChatGPT import jobs")
    st.add_argument("--db", type=Path, default=None)

    args = parser.parse_args()
    store = SQLiteStore(str(args.db) if getattr(args, "db", None) else None)
    try:
        if args.command == "import":
            key = load_or_create_archive_key(args.key_file)
            res = import_chatgpt_export_zip(
                store,
                args.source,
                key=key,
                visibility=args.visibility,
                project=args.project,
                awarespan_namespace=args.awarespan_private,
                job_id=args.job_id,
            )
            print(json.dumps(res, sort_keys=True))
            return 0
        if args.command == "reindex":
            key = load_or_create_archive_key(args.key_file)
            res = reindex_chatgpt_import(
                store,
                key=key,
                archive_sha256=args.archive_sha256,
                visibility=args.visibility,
                project=args.project,
            )
            print(json.dumps(res, sort_keys=True))
            return 0
        if args.command == "delete":
            res = delete_chatgpt_import(store, archive_sha256=args.archive_sha256, job_id=args.job_id)
            print(json.dumps(res, sort_keys=True))
            return 0
        if args.command == "status":
            print(json.dumps({"jobs": list_chatgpt_import_jobs(store)}, sort_keys=True))
            return 0
    except (ChatGPTImportError, PermissionError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
