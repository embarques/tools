from __future__ import annotations

from pg2mongo.contract import checked

from typing import Any, Dict

from pg2mongo.utils import to_utc


@checked("user")
def build_user_doc(row: Dict[str, Any]) -> Dict[str, Any]:
    """
    Map a Postgres auth_user + user_profile row into the MongoDB user document.

    Expected row keys from SQL:
      id, username, full_name, time_created,
      register_key, temp_key, branch_id
    """
    branch_id = row.get("branch_id") or 0
    branch = None
    if branch_id:
        branch = {
            "_id": int(branch_id),
            "name": row.get("branch_name") or "",
        }

    doc: Dict[str, Any] = {
        "_id": row["id"],
        "email": row.get("email") or "",
        "name": row.get("full_name") or row.get("username") or "",
        "active": bool(row.get("is_active", True)),
        "branch": branch,
        "createdAt": to_utc(row.get("time_created")),
        "updatedAt": to_utc(row.get("time_created")),
    }

    # Firebase identity and role are managed by the API, not legacy auth_user.
    if row.get("uid"):
        doc["uid"] = row["uid"]

    # If later you uncomment RegistrationKey fields in the Go model,
    # you can also add:
    #
    # reg_key = row.get("register_key") or ""
    # temp_key = row.get("temp_key") or ""
    # if reg_key:
    #     doc["registrationKey"] = reg_key
    # if temp_key:
    #     doc["registrationTempKey"] = temp_key

    return doc
