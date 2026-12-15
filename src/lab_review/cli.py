import asyncio
import argparse
import json

from .batch import batch
from .intake import JSONLSource, MemorySubmissions, import_submissions


def main() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    importer = commands.add_parser("import")
    importer.add_argument("file")
    worker = commands.add_parser("batch")
    worker.add_argument("file")
    worker.add_argument("submission_ids", nargs="+")
    worker.add_argument("--analyzer", default="length")
    worker.add_argument("--timeout", type=float, default=5)
    worker.add_argument("--concurrency", type=int, default=3)
    worker.add_argument("--queue-limit", type=int, default=6)
    args = parser.parse_args()
    if args.command == "batch":
        print(json.dumps(asyncio.run(batch(args)), ensure_ascii=False))
        return
    with JSONLSource(args.file) as source:
        report = import_submissions(source, MemorySubmissions())
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
