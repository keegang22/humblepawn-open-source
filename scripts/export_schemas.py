"""Write canonical UTF-8 JSON with LF line endings on every platform."""

import json

from chess_coach.api.app import app
from chess_coach.config import ROOT
from chess_coach.contracts import DOMAIN_CONTRACTS
from chess_coach.contracts.evidence_graph import EvidenceGraphSnapshot


def export() -> None:
    output = ROOT / "schemas"
    output.mkdir(exist_ok=True)
    schemas = {model.__name__: model.model_json_schema() for model in DOMAIN_CONTRACTS}
    schemas["EvidenceGraphSnapshot"] = EvidenceGraphSnapshot.model_json_schema()
    schemas["openapi"] = app.openapi()
    for name, schema in schemas.items():
        (output / f"{name}.json").write_text(
            json.dumps(schema, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
            encoding="utf8",
            newline="\n",
        )
    print(f"Exported {len(DOMAIN_CONTRACTS)} domain contracts, EvidenceGraphSnapshot and OpenAPI {app.openapi_version}")


if __name__ == "__main__":
    export()
