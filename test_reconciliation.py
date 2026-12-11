"""Offline tests. All records, credentials and HTTP results are synthetic."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import bellhaven_daily_sync as d
import bellhaven_executor as e

PARENT='PARENT1'
CEDAR='CEDAR1'
ABOUT='In 2025 we welcomed Harborview Care Group; in 2026 select communities joined from Cedar Trail.'

def account(aid, name, **kw):
    a=dict.fromkeys(d.REQUIRED_FIELDS,'')
    a.update(account_id=aid,name=name,status='Active',lifetime_revenue=0,outstanding_ar=0,created_by_candidate=False,updated_at='2026-01-01T00:00:00Z')
    a.update(kw)
    return a

def fixture(chow=False):
    parent=account(PARENT,'Bellhaven Senior Living (Parent Account)')
    cedar=account(CEDAR,'Cedar Trail Communities (Parent Account)')
    old=account('FACILITY1','Old Facility' if not chow else 'Bellhaven Example',parent_id=CEDAR if chow else PARENT,parent_name=cedar['name'] if chow else parent['name'],billing_street='123 Main St',billing_city='Example',billing_state='OH',billing_zip='12345',care_type='Assisted Living',phone='(555) 123-4567',lifetime_revenue=100 if chow else 0,outstanding_ar=10 if chow else 0)
    fac=dict(facility_slug='bellhaven-example',name='Bellhaven Example',street='123 Main St',city='Example',state='OH',zip='12345',care_offerings=['Assisted Living'],administrator='Example Reviewer',phone='(555) 123-4567',raw_address='123 Main St, Example, OH 12345',facility_url=d.BASE_URL+'/communities/bellhaven-example',discovery_source='Directory',homepage_only=False,scraped_at='2026-01-01T00:00:00Z')
    return [parent,cedar,old],[fac],[],ABOUT

class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.db=Path(self.tmp.name)/'ledger.sqlite3'; d.initialize_ledger(self.db)

    def snapshot(self,chow=False):
        a,f,c,t=fixture(chow)
        return d.build_snapshot(accounts=a,facilities=f,contacts=c,about_text=t)

    def register(self,chow=False):
        snapshot=self.snapshot(chow)
        self.assertEqual(len(snapshot['proposals']),1)
        p=snapshot['proposals'][0]; d.register_proposals([p],self.db)
        return snapshot,p

    def test_repeat_registration_preserves_rejection(self):
        s,p=self.register(); pid=p['proposal_id']
        d.record_decision(pid,'REJECTED','Test reviewer','Synthetic rejection',self.db)
        self.assertEqual(d.register_proposals(self.snapshot()['proposals'],self.db)['inserted'],0)
        self.assertEqual(d.load_proposal(pid,self.db)['decision_status'],'REJECTED')

    def test_no_authorization(self):
        s,p=self.register()
        with patch.object(d,'build_snapshot') as fetch:
            with self.assertRaises(PermissionError): e.execute_reviewed(p['proposal_id'],'test',self.db)
            fetch.assert_not_called()

    def test_no_approval(self):
        s,p=self.register()
        with patch.object(d,'build_snapshot') as fetch:
            with self.assertRaises(PermissionError): e.execute_reviewed(p['proposal_id'],'test',self.db,authorized=True)
            fetch.assert_not_called()

    def test_changed_source_blocked(self):
        s,p=self.register(); pid=p['proposal_id']; d.record_decision(pid,'APPROVED','Tester','Test',self.db)
        changed=copy.deepcopy(s); changed['proposals'][0]['reason']='changed'
        with patch.object(d,'build_snapshot',return_value=changed),patch.object(e,'write_live_account') as write:
            with self.assertRaises(RuntimeError): e.execute_reviewed(pid,'test',self.db,authorized=True)
            write.assert_not_called()
        self.assertEqual(d.load_proposal(pid,self.db)['execution_status'],'NOT_EXECUTED')

    def run_simulated(self,chow=False,fail=False):
        s,p=self.register(chow); pid=p['proposal_id']; d.record_decision(pid,'APPROVED','Tester','Synthetic approval',self.db)
        crm={a['account_id']:copy.deepcopy(a) for a in s['accounts']}
        calls=[]
        def read(aid): return copy.deepcopy(crm[aid])
        def write(method,aid,payload):
            calls.append((method,aid,copy.deepcopy(payload)))
            if fail: raise TimeoutError('Synthetic timeout')
            if method=='POST':
                aid='NEWFACILITY'; crm[aid]=account(aid,payload['name'],**{k:v for k,v in payload.items() if k!='name'},parent_name=crm[PARENT]['name'],created_by_candidate=True); return 201,copy.deepcopy(crm[aid])
            crm[aid].update(payload)
            if 'parent_id' in payload: crm[aid]['parent_name']=crm[payload['parent_id']]['name']
            return 200,copy.deepcopy(crm[aid])
        with patch.object(d,'build_snapshot',return_value=s),patch.object(e,'read_live_account',side_effect=read),patch.object(e,'write_live_account',side_effect=write):
            r=e.execute_reviewed(pid,'test-only-token',self.db,authorized=True)
            if not fail:
                with self.assertRaises(PermissionError): e.execute_reviewed(pid,'test-only-token',self.db,authorized=True)
        return r,crm,calls,pid

    def test_approved_patch(self):
        r,crm,calls,pid=self.run_simulated()
        self.assertEqual(r['status'],'SUCCEEDED'); self.assertEqual(len(calls),1)
        self.assertEqual(crm['FACILITY1']['name'],'Bellhaven Example')
        self.assertEqual(d.get_operation_log(pid,self.db).iloc[0]['operation_status'],'VERIFIED')

    def test_chow_preserves_finances(self):
        r,crm,calls,pid=self.run_simulated(chow=True)
        self.assertEqual(r['status'],'SUCCEEDED'); self.assertEqual([c[0] for c in calls],['POST','PATCH'])
        self.assertEqual(crm['FACILITY1']['parent_id'],CEDAR)
        self.assertEqual(d.financial_values(crm['FACILITY1']),(100,10))
        self.assertEqual(crm['FACILITY1']['chow_current_account'],'NEWFACILITY')
        self.assertEqual(d.financial_values(crm['NEWFACILITY']),(0,0))

    def test_uncertain_write_no_retry(self):
        r,crm,calls,pid=self.run_simulated(fail=True)
        self.assertEqual(r['status'],'UNCERTAIN'); self.assertEqual(len(calls),1)
        with self.assertRaises(RuntimeError): e.execute_reviewed(pid,'test',self.db,authorized=True)

    def test_financial_field_blocked(self):
        with self.assertRaises(ValueError): e.validate_write_payload('PATCH',{'outstanding_ar':0})

    def test_get_only_session(self):
        with d.ReadOnlySession() as session:
            with self.assertRaises(PermissionError): session.post(d.API_BASE+'/accounts',json={})

if __name__=='__main__': unittest.main()
