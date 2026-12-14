import argparse
import json

from .intake import JSONLSource, MemorySubmissions, import_submissions


def main() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    importer = commands.add_parser("import")
    importer.add_argument("file")
    args = parser.parse_args()
    with JSONLSource(args.file) as source:
        report = import_submissions(source, MemorySubmissions())
    print(json.dumps(report, ensure_ascii=False))
