"""Run deterministic tests without a broker or a live account database."""
import argparse
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent


def run(folder, *modules):
    return subprocess.run([sys.executable,"-X","utf8","-m","unittest",*modules],
                          cwd=ROOT/folder,check=False).returncode


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--with-artifacts",action="store_true")
    args=parser.parse_args()
    checks=[
        ("G7_validation/inputs/Gold_Stage8G_Hotfix","test_core","test_integration","test_hotfix"),
        ("G7_6","test_quote_shadow"),
        ("G7_validation","test_replay","test_original_f"),
    ]
    if args.with_artifacts:
        checks.extend((("G7_7","test_availability"),("G7_8","test_first_week")))
    for check in checks:
        status=run(*check)
        if status:
            raise SystemExit(status)
