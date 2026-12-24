import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from bson import ObjectId

from pg2mongo import collections as cols
from pg2mongo.employee_import import import_employees, preview_report, read_extract, verify_result
from pg2mongo.employee_mapping import map_employee_rows, resolve_company

COMPANY = "64d5c0b0d1eab2aaf30b1819"


def source(**overrides):
    return {
        "id": 6, "name": " BRONELY ", "title": "supervisor", "department": "driver",
        "branch_id": 1, "phone": None, "region": None, "country": "US",
        "date_hire": None, **overrides,
    }


def mapping(legacy=6, target=412):
    return {"_id": {"companyId": COMPANY, "sourceSystem": "tenares",
                     "legacyEmployeeId": legacy}, "emsysEmployeeId": target}


def tenant(mappings=(), employees=()):
    collections = {
        cols.LEGACY_EMPLOYEE_MAPPINGS: list(mappings),
        cols.EMPLOYEES: [{"_id": i} for i in employees],
        cols.BRANCHES: [{"_id": 1, "code": "NY", "name": "New York"},
                        {"_id": 2, "code": "RD", "name": "RD"}],
        cols.EMPLOYEE_TITLES: [{"name": "supervisor", "active": True}],
        cols.EMPLOYEE_DEPARTMENTS: [{"name": "driver", "active": True}],
    }
    db = MagicMock()

    class Rows(list):
        def limit(self, limit):
            return self[:limit]

    def collection(name):
        coll = MagicMock()
        def find(query, *args):
            records = collections[name]
            if "_id.companyId" in query:
                return [r for r in records if r["_id"]["companyId"] == query["_id.companyId"]
                        and r["_id"]["sourceSystem"] == query["_id.sourceSystem"]]
            if "_id" in query:
                return [r for r in records if r["_id"] in query["_id"]["$in"]]
            return records
        coll.find.side_effect = lambda *args: Rows(find(*args))
        return coll

    db.__getitem__.side_effect = collection
    return db, collections


def freeze(tmp_path, rows):
    file = tmp_path / "employees.json"
    file.write_text(json.dumps({"success": True, "totalCount": len(rows), "data": rows}))
    return file


def test_preview_reports_catalog_branch_phone_and_duplicate_ids():
    db, _ = tenant()
    report = preview_report(db, COMPANY, [
        source(id=6, name="PUPY"),
        source(id=7, name="PUPY", title="missing", phone="???", branch_id=2),
        source(id=6), source(id=8, name=" ", branch_id=99),
    ])
    assert report["duplicateNames"] == {"PUPY": 2}
    assert report["catalogActions"]["title"]["missing"] == {"status": "wouldCreate", "targetName": "missing"}
    assert report["branches"]["99"]["resolved"] is False
    assert report["counts"]["reconcile"] == 4
    assert "duplicate source ID" in report["rows"][0]["errors"]
    assert "phone normalization failed" in report["rows"][1]["errors"]
    assert "name is required" in report["rows"][3]["errors"]


def test_preview_existing_never_revalidates_edited_employee():
    db, _ = tenant([mapping()], [412])
    result = preview_report(db, COMPANY, [source(title="retired catalog")])
    assert result["rows"][0]["status"] == "existing"
    assert result["rows"][0]["emsysEmployeeId"] == 412


def test_missing_mapped_employee_blocks_preview():
    db, _ = tenant([mapping()])
    report = preview_report(db, COMPANY, [source()])
    assert report["errors"]
    assert report["counts"]["reconcile"] == 1


def test_incomplete_extract_fails(tmp_path):
    input_file = freeze(tmp_path, [source()])
    input_file.write_text(json.dumps({"success": True, "totalCount": 187, "data": [source()]}))
    with pytest.raises(ValueError, match="totalCount"):
        read_extract(input_file)


def test_mapping_never_falls_back_to_numeric_employee_id():
    db, _ = tenant([mapping()], [412, 7])
    assert map_employee_rows(db, COMPANY, [{"employee_id": 6, "helper1_id": 0}],
                             ("employee_id", "helper1_id")) == [{"employee_id": 412, "helper1_id": 0}]
    with pytest.raises(ValueError, match="unresolved"):
        map_employee_rows(db, COMPANY, [{"employee_id": 7}], ("employee_id",))
    with pytest.raises(ValueError, match="unresolved"):
        map_employee_rows(db, str(ObjectId()), [{"employee_id": 6}], ("employee_id",))


def test_mapping_missing_target_or_duplicate_target_stops():
    db, _ = tenant([mapping()])
    with pytest.raises(ValueError, match="missing target"):
        map_employee_rows(db, COMPANY, [{"driver_id": 6}], ("driver_id",))
    db, _ = tenant([mapping(), mapping(8)], [412])
    with pytest.raises(ValueError, match="conflicting"):
        map_employee_rows(db, COMPANY, [{"driver_id": 6}], ("driver_id",))


def test_preview_apply_and_rerun_use_same_frozen_extract(tmp_path, monkeypatch):
    db, data = tenant()
    file = freeze(tmp_path, [source()])
    report = tmp_path / "report.json"
    settings = SimpleNamespace(transfer=SimpleNamespace(employee_reconciled_existing=False))
    calls = []

    def run(_settings, company, path, *, apply):
        assert Path(path).read_bytes() == file.read_bytes()
        calls.append(apply)
        if apply and not data[cols.LEGACY_EMPLOYEE_MAPPINGS]:
            data[cols.LEGACY_EMPLOYEE_MAPPINGS].append(mapping())
            data[cols.EMPLOYEES].append({"_id": 412, "name": "Original"})
            status = "created"
        else:
            status = "existing" if data[cols.LEGACY_EMPLOYEE_MAPPINGS] else "wouldCreate"
        row = {"legacyEmployeeId": 6, "status": status}
        if status != "wouldCreate":
            row["emsysEmployeeId"] = 412
        return 0, {"companyId": company, "sourceSystem": "tenares", "rows": [row]}, ""

    monkeypatch.setattr("pg2mongo.employee_import.run_operations", run)
    preview = import_employees(db, settings, COMPANY, file, report, dry_run=True)
    assert calls == [False]
    assert preview["counts"] == {"wouldCreate": 1}
    assert not data[cols.EMPLOYEES]
    applied = import_employees(db, settings, COMPANY, file, report, dry_run=False)
    assert calls == [False, False, True]
    assert applied["rows"] == [{"legacyEmployeeId": 6, "status": "created", "emsysEmployeeId": 412}]
    assert report.stat().st_mode & 0o077 == 0
    data[cols.EMPLOYEES][0]["name"] = "Portal edit"
    rerun = import_employees(db, settings, COMPANY, file, report, dry_run=False)
    assert rerun["counts"] == {"existing": 1}
    assert data[cols.EMPLOYEES] == [{"_id": 412, "name": "Portal edit"}]


def test_unmapped_target_requires_reconciliation_before_api(tmp_path, monkeypatch):
    db, _ = tenant(employees=[6])
    settings = SimpleNamespace(transfer=SimpleNamespace(employee_reconciled_existing=False))
    cli = MagicMock()
    monkeypatch.setattr("pg2mongo.employee_import.run_operations", cli)
    with pytest.raises(ValueError, match="reconciliation"):
        import_employees(db, settings, COMPANY, freeze(tmp_path, [source()]),
                         tmp_path / "report.json", dry_run=False)
    cli.assert_not_called()


def test_verify_result_rejects_wrong_id():
    db, _ = tenant([mapping()], [412])
    with pytest.raises(ValueError, match="durable mapping"):
        verify_result(db, COMPANY, [source()], {
            "companyId": COMPANY, "sourceSystem": "tenares",
            "rows": [{"legacyEmployeeId": 6, "status": "existing", "emsysEmployeeId": 6}],
        }, apply=True)


def test_registry_company_must_match_configured_db():
    client = MagicMock()
    client["clientdb"]["companies"].find_one.return_value = {"dbName": "another_tenant"}
    settings = SimpleNamespace(mongo=SimpleNamespace(company_id=COMPANY, db="tenares", registry_db="clientdb"))
    with pytest.raises(ValueError, match="does not resolve"):
        resolve_company(client, settings)


def test_preview_reuses_catalog_casing_and_preserves_missing_source_meaning():
    db, records = tenant()
    records[cols.EMPLOYEE_TITLES] = [{"name": "Employee", "active": True}]
    records[cols.EMPLOYEE_DEPARTMENTS] = [{"name": "Office", "active": True}]
    report = preview_report(db, COMPANY, [source(title="employee", department="office"),
                                         source(id=7, title="manager", department="driver")])
    assert report["counts"]["wouldCreate"] == 2
    assert report["catalogActions"]["title"]["employee"]["targetName"] == "Employee"
    assert report["catalogActions"]["department"]["office"]["targetName"] == "Office"
    assert report["catalogActions"]["title"]["manager"] == {"status": "wouldCreate", "targetName": "manager"}
    assert report["catalogActions"]["department"]["driver"] == {"status": "wouldCreate", "targetName": "driver"}


def test_inactive_and_ambiguous_catalogs_still_block_import():
    db, records = tenant()
    records[cols.EMPLOYEE_TITLES] = [{"name": "Supervisor", "active": False}]
    report = preview_report(db, COMPANY, [source()])
    assert report["counts"]["reconcile"] == 1
    assert "inactive" in report["rows"][0]["errors"][0]
    records[cols.EMPLOYEE_TITLES] = [{"name": "Supervisor", "active": True}, {"name": "supervisor", "active": True}]
    report = preview_report(db, COMPANY, [source()])
    assert report["errors"]
    assert report["counts"]["reconcile"] == 1
