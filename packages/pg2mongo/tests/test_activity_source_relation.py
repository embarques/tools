"""Verify the real source relation and schema are used without connecting to PostgreSQL."""
from unittest.mock import MagicMock

from pg2mongo.user_activity_export import export_user_activities


def test_count_and_export_use_singular_table_and_configured_schema(tmp_path):
    pg = MagicMock()
    count, rows = MagicMock(), MagicMock()
    pg.cursor.side_effect = [count, rows]
    count.__enter__.return_value.fetchone.side_effect = [{"TimeZone": "UTC"}, {"count": 0}]
    rows.__enter__.return_value.__iter__.return_value = iter([])
    manifest = export_user_activities(pg, tmp_path / "activity", source_database="legacy",
                                      source_schema='tenant"schema')
    count_query = count.__enter__.return_value.execute.call_args.args[0].as_string()
    export_query = rows.__enter__.return_value.execute.call_args.args[0].as_string()
    expected = '"tenant""schema"."user_activity"'
    assert expected in count_query and expected in export_query
    assert '"tenant""schema"."auth_user"' in export_query
    assert manifest["scope"]["schema"] == 'tenant"schema'
    assert manifest["scope"]["table"] == "user_activity"
    assert manifest["sourceCount"] == 0
    assert manifest["batches"] == []
    assert pg.execute.call_args_list[0].args == ("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY",)
