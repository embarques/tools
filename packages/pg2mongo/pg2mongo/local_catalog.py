"""Local Rust/engine adapter retaining the catalog importers' response contract."""
from dataclasses import dataclass, field
import json
import subprocess
from pg2mongo.employee_import import operations_arguments, operations_environment

@dataclass
class LocalCatalog:
    settings: object = field(repr=False)
    company_id: str
    observed: dict = field(default_factory=dict, repr=False)
    resource = ""

    @classmethod
    def from_settings(cls, settings, company_id):
        return cls(settings, company_id)

    def request(self, method, item_id=None, payload=None):
        request = {"resource": self.resource, "method": method,
                   "id": item_id or (payload or {}).get("id", 0), "payload": payload}
        if method == "PUT":
            request["expected"] = self.observed.get(item_id)
        args = operations_arguments(self.settings) + ["db", "catalog-request", "--company", self.company_id]
        try:
            result = subprocess.run(args, env=operations_environment(self.settings),
                                    input=json.dumps(request, allow_nan=False), capture_output=True,
                                    text=True, check=False, timeout=330)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError("Local catalog migration failed or timed out; inspect the target before retrying") from exc
        if result.returncode:
            uri = self.settings.mongo.build_uri()
            message = result.stderr.strip().replace(uri, "[redacted Mongo URI]")
            if self.settings.mongo.password:
                message = message.replace(self.settings.mongo.password, "[redacted]")
            raise ValueError(message or "Local catalog operation failed")
        try:
            response = json.loads(result.stdout)
            status, body = response["status"], response["payload"]
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError("Local catalog engine returned an invalid result") from exc
        if method == "GET":
            self.observed[item_id] = body.get("data") if isinstance(body, dict) else None
        return status, body
