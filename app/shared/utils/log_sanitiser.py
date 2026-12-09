import json
from typing import Any, Dict, Sequence


def create_audit_json(
    event: Dict[str, Any],
    scrub_fields: Sequence[str],
) -> str:
    """
    Scrubs specified sensitive free-text fields from the event payload
    and computes `<field>_length` for safe CloudWatch audit logging.
    """
    if isinstance(scrub_fields, str):
        raise TypeError("scrub_fields must be a sequence of field names, not a string.")

    scrub_set = set(scrub_fields)
    audit_event = {k: v for k, v in event.items() if k not in scrub_set}
    for field in scrub_fields:
        if field in event:
            val = event.get(field)
            audit_event[f"{field}_length"] = len(str(val)) if val is not None else 0
    return json.dumps(audit_event)
