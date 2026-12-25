import json
from unittest.mock import MagicMock

from bson import ObjectId
import pytest

from pg2mongo import user_activity_import as activities

COMPANY='0123456789abcdef01234567'


def fixture(tmp_path):
    path=tmp_path/'batch.json'
    path.write_text(json.dumps([{'id':1,'description':'Status changed','created_by_id':0,
                                'origin':'Barcode_Status','time_created':'2026-11-01T00:00:00+00:00'}]))
    return activities.ActivityBatch.read(path)


def test_entityless_history_imports_and_replays_without_inventing_a_link(monkeypatch,tmp_path):
    batch=fixture(tmp_path);db=MagicMock();db['activity_log'].find_one.return_value=None
    identities={};target=ObjectId()
    monkeypatch.setattr(activities,'existing_activities',lambda *a:dict(identities))
    def run(settings,company,raw,*,apply):
        existing=len(identities)
        if apply:identities[1]=target
        return 0,{'companyId':company,'apply':apply,'rows':1,'existing':existing,
                  'inserted':int(apply and not existing),'missingDescription':0,
                  'missingEntityId':1,'unresolvedActor':0}
    monkeypatch.setattr(activities,'run_activity_operations',run)
    for index in range(2):
        report=activities.import_user_activities(db,None,COMPANY,[batch],{},tmp_path/'report.json',
                                                dry_run=False,approve_anomalies=False)
        assert not report['requiresAnomalyApproval']
        assert report['informationalFindings']['missingEntityId']==1
        assert report['counts']['verified']==1
        assert report['counts']['inserted']==(1 if index==0 else 0)
        assert report['sameSnapshotReplay']==(index==1)
        assert identities=={1:target}


@pytest.mark.parametrize('field',['unresolvedActor','missingDescription'])
def test_genuine_actor_or_description_findings_still_block_before_apply(monkeypatch,tmp_path,field):
    batch=fixture(tmp_path);db=MagicMock();db['activity_log'].find_one.return_value=None
    monkeypatch.setattr(activities,'existing_activities',lambda *a:{})
    writes=[]
    def run(settings,company,raw,*,apply):
        if apply:writes.append(True)
        report={'companyId':company,'apply':apply,'rows':1,'existing':0,'inserted':0,
                'missingDescription':0,'missingEntityId':1,'unresolvedActor':0}
        report[field]=1
        return 0,report
    monkeypatch.setattr(activities,'run_activity_operations',run)
    with pytest.raises(ValueError,match='Review missing descriptions or unresolved'):
        activities.import_user_activities(db,None,COMPANY,[batch],{},tmp_path/'report.json',
                                         dry_run=False,approve_anomalies=False)
    assert writes==[]
