"""Import a locally verified per-file decision for an existing legacy answer."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from data_kratos.contracts.errors import KratosError  # noqa: E402
from data_kratos.storage.api import Store, record_legacy_file_review  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", required=True, type=Path, help="Existing local directory containing kratos.db")
    parser.add_argument("--receipt", required=True, type=Path, help="JSON receipt from manual verification")
    args = parser.parse_args()
    if not (args.data_dir / "kratos.db").is_file():
        parser.error("the data directory must contain an existing kratos.db")
    try:
        receipt = json.loads(args.receipt.read_text(encoding="utf-8-sig"))
        print(record_legacy_file_review(Store(args.data_dir), receipt))
    except (KratosError, OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
