"""Restore allowlisted research evidence from the locally verified 8H backup."""
from pathlib import Path
from zipfile import ZipFile
from hashlib import file_digest, sha256
import argparse
import csv
import io

ROOT=Path(__file__).resolve().parent.parent
FOLDERS=(
    "G7_6/outputs/probe/",
    "G7_7/outputs/official/",
    "G7_7/outputs/sge_notice_lookup/",
    "G7_7/outputs/live/",
    "G7_7/outputs/targeted_checks/",
    "G7_7/outputs/sge_legacy_dates/",
    "G7_validation/inputs/archives/",
)
FILES={
    "G7_6/outputs/final/overlap_all.csv",
    "G7_validation/vendor/cde/central_bank.csv",
    "G7_validation/outputs/final_audit/native_errors.csv",
    "G7_validation/outputs/final_audit/g56_native.db",
}


def digest_file(path):
    with path.open("rb") as stream:
        return file_digest(stream,"sha256").hexdigest()


def restore(archive):
    expected=archive.with_suffix(".zip.sha256").read_text(encoding="ascii").split()[0]
    if digest_file(archive)!=expected:
        raise ValueError("backup SHA-256 does not match its sidecar")
    count=0
    with ZipFile(archive) as main:
        records=csv.DictReader(io.StringIO(main.read("Metadata/FILE_MANIFEST.csv").decode("utf-8-sig")))
        for item in records:
            member=item["archive"]
            if not member.startswith("Workspace/"):
                continue
            relative=member.removeprefix("Workspace/")
            if relative not in FILES and not relative.startswith(FOLDERS):
                continue
            path=(ROOT/"engine"/relative).resolve()
            if not path.is_relative_to(ROOT) or ".git" in path.relative_to(ROOT).parts:
                raise ValueError(f"invalid restore target: {relative}")
            payload=main.read(member)
            if sha256(payload).hexdigest()!=item["sha256"]:
                raise ValueError(f"damaged member: {relative}")
            if path.exists() and digest_file(path)!=item["sha256"]:
                raise FileExistsError(path)
            if not path.exists():
                path.parent.mkdir(parents=True,exist_ok=True)
                with path.open("xb") as stream:
                    stream.write(payload)
            count+=1
    if not count:
        raise ValueError("no matching evidence in this backup")
    print("Verified local evidence files:",count)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backup",type=Path,required=True)
    restore(parser.parse_args().backup)
