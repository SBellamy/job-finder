from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from job_finder.ats.workable import fetch_workable_jobs
from job_finder.collector import build_job_record, resolve_sources
from job_finder.config import load_search_profile
from job_finder.models import SourceConfig, DiscoverySettings, stable_source_id
from job_finder.profile import SearchProfile, compensation, restricted_states
from job_finder.api import get_digest, list_jobs, export_jobs
from job_finder.storage import LocalJsonRepository

SOURCE = SourceConfig('Example','workable','example')
PROFILE = SearchProfile.from_dict({'salary_floor_usd':100000,'salary_target_usd':140000,'preferred_seniority':['mid','senior'],'remote_states':['NY','MA']})

def make_job(number='one', **raw):
    return build_job_record(SOURCE,{'source_job_id':number,'title':'Senior DevOps Engineer','location_text':'Remote, United States','description_text':'AWS Terraform Ansible Linux cloud infrastructure','apply_url':f'https://example.com/{number}',**raw},None,search_profile=PROFILE)


class WorkableContractTests(unittest.TestCase):
    def test_documented_flat_fields_produce_remote_us_job_and_publication_date(self):
        raw={'title':'DevOps Engineer','shortcode':'ABC','country':'United States','city':'Orlando','state':'Florida','telecommuting':True,'published_on':'2026-11-20','created_at':'2025-01-01','url':'https://apply.workable.com/j/ABC','experience':'Mid-Senior level','description':'AWS Terraform Linux'}
        with patch('job_finder.ats.workable.fetch_json',return_value=({'jobs':[raw]},'{}')):
            payload,rows=fetch_workable_jobs(SOURCE)
        record=build_job_record(SOURCE,rows[0],None,search_profile=PROFILE)
        self.assertTrue(record.is_remote and record.is_eligible)
        self.assertEqual(record.us_location_confidence,'confirmed')
        self.assertIn('Florida',record.location_text)
        self.assertEqual(record.posted_date,'2026-11-20')
        self.assertFalse(record.metadata['fit']['hard_rejected'])
        self.assertFalse(payload['_snapshot_complete'])

    def test_declared_workplace_overrides_telecommuting_and_nested_schema_works(self):
        for workplace in ['on_site','hybrid']:
            raw={'title':'DevOps Engineer','shortcode':'ABC','location':{'country':'United States','city':'Boston','region':'Massachusetts','telecommuting':True,'workplace_type':workplace},'published':'2026-11-20'}
            with patch('job_finder.ats.workable.fetch_json',return_value=({'jobs':[raw]},'{}')):
                _,rows=fetch_workable_jobs(SOURCE)
            record=build_job_record(SOURCE,rows[0],None)
            self.assertFalse(record.is_remote)
            self.assertIn('Massachusetts',record.location_text)

    def test_missing_country_is_not_invented_from_a_remote_flag(self):
        with patch('job_finder.ats.workable.fetch_json',return_value=({'jobs':[{'title':'DevOps','shortcode':'ABC','telecommuting':True}]},'{}')):
            _,rows=fetch_workable_jobs(SOURCE)
        record=build_job_record(SOURCE,rows[0],None)
        self.assertTrue(record.is_remote)
        self.assertNotEqual(record.us_location_confidence,'confirmed')


class CompensationTests(unittest.TestCase):
    def test_structured_annual_salary_ignores_bonus_and_equity(self):
        pay=compensation({'compensation':{'summaryComponents':[
            {'compensationType':'Salary','interval':'1 YEAR','currencyCode':'USD','minValue':105000,'maxValue':150000},
            {'compensationType':'Bonus','interval':'1 YEAR','currencyCode':'USD','minValue':20000,'maxValue':50000},
            {'compensationType':'EquityPercentage','minValue':0.5,'maxValue':2},
        ]}},'')
        self.assertEqual((pay['minimum'],pay['maximum']),(105000,150000))

    def test_tiers_and_lever_range_support_partial_bounds(self):
        pay=compensation({'compensation':{'compensationTiers':[{'components':[{'compensationType':'Salary','interval':'1 YEAR','currencyCode':'USD','minValue':90000,'maxValue':110000}]},{'components':[{'compensationType':'Salary','interval':'1 YEAR','currencyCode':'USD','minValue':130000,'maxValue':160000}]}]}},'')
        self.assertEqual((pay['minimum'],pay['maximum']),(90000,160000))
        pay=compensation({'salary_range':{'currency':'USD','interval':'per-year','min':90000}},'')
        self.assertIsNone(pay['maximum'])

    def test_description_ranges_and_exact_salary(self):
        for text,expected in [
            ('Annual base salary: $105,000–$145,000.',(105000,145000)),
            ('The base pay range is USD 105k to 145k per year.',(105000,145000)),
            ('Salary: $95,000 annually.',(95000,95000)),
            ('Annual salary starts at $95,000.',(95000,None)),
            ('Annual base salary is up to $145,000.',(None,145000)),
        ]:
            with self.subTest(text=text):
                pay=compensation({},text)
                self.assertIsNotNone(pay)
                self.assertEqual((pay['minimum'],pay['maximum']),expected)

    def test_hourly_foreign_and_non_salary_money_are_not_annual_usd(self):
        for text in ['Salary $90 per hour. Annual reviews.', 'Annual learning stipend: $5,000.', 'Annual software budget of $95,000.', 'Annual salary C$95,000–C$120,000.', 'Raise $100,000 of annual revenue.']:
            with self.subTest(text=text):self.assertIsNone(compensation({},text))
        self.assertIsNone(compensation({'salary_range':{'currency':'EUR','interval':'year','min':90000,'max':110000}},''))

    def test_foreign_salary_paragraph_does_not_contaminate_us_range(self):
        text = "USA roles: annual base salary is $155,000 USD to $215,000 USD. Canada roles: annual base salary is $140,000 CAD to $200,000 CAD."
        pay = compensation({}, text)
        self.assertEqual((pay['minimum'], pay['maximum']), (155000, 215000))
        self.assertIsNone(compensation({}, 'Annual salary range: $140,000 to $200,000 CAD.'))

    def test_bonus_after_salary_does_not_expand_the_base_range(self):
        pay=compensation({},'Annual base salary $80,000–$95,000. You also receive $30,000 annual bonus.')
        self.assertEqual((pay['minimum'],pay['maximum']),(80000,95000))


class PersonalFitTests(unittest.TestCase):
    def test_floor_uses_known_ceiling_and_keeps_unknown_or_overlapping_ranges(self):
        low=make_job('low',description_text='AWS Terraform Linux. Annual base salary $80,000–$95,000.')
        self.assertTrue(low.metadata['fit']['hard_rejected'])
        self.assertLess(low.score,30)
        overlap=make_job('overlap',description_text='AWS Terraform Linux. Annual salary $90,000–$150,000.')
        unknown=make_job('unknown')
        minimum_only=make_job('minimum',description_text='AWS Terraform Linux. Annual salary starts at $90,000.')
        for record in [overlap,unknown,minimum_only]:self.assertFalse(record.metadata['fit']['hard_rejected'])
        self.assertIn('annual USD salary not disclosed or unclear',unknown.score_reasons)

    def test_target_is_a_preference_and_seniority_uses_title_not_team_mentions(self):
        senior=make_job(description_text='AWS Terraform Linux. Work with Staff engineers. Annual salary $145,000–$165,000.')
        staff=make_job('staff',title='Senior Staff DevOps Engineer',description_text='AWS Terraform Linux. Annual salary $145,000–$165,000.')
        self.assertEqual(senior.metadata['fit']['seniority'],'senior')
        self.assertIn('reported salary meets target',senior.score_reasons)
        self.assertLess(staff.score,30)
        self.assertIn('seniority outside preferred range',staff.score_reasons)

    def test_personal_bonuses_cannot_rescue_off_target_titles(self):
        for title in ['Senior Data Engineer','Senior Software Engineer']:
            row=make_job(title=title,description_text='AWS Terraform Linux. Annual salary $145,000–$165,000.')
            self.assertLess(row.score,30)

    def test_multi_level_opening_keeps_a_matching_lower_level(self):
        for title, level in [
            ('SRE, Infrastructure Platforms — AMER (Intermediate to Senior Staff)', 'mid'),
            ('Senior/Staff Platform Engineer', 'senior'),
        ]:
            with self.subTest(title=title):
                job = make_job(title=title)
                self.assertEqual(job.metadata['fit']['seniority'], level)
                self.assertGreaterEqual(job.score, 30)
        self.assertLess(make_job(title='Senior Staff SRE').score, 30)

    def test_explicit_state_restrictions_and_office_locations_are_distinct(self):
        self.assertEqual(restricted_states('Candidates must reside in New York or Massachusetts.'),['MA','NY'])
        self.assertEqual(restricted_states('You must reside in West Virginia.'),['WV'])
        self.assertEqual(restricted_states('You must reside in Washington, D.C.'),['DC'])
        allowed=make_job(description_text='AWS Terraform Linux. Candidates must reside in NY or MA.')
        rejected=make_job('out',description_text='AWS Terraform Linux. Candidates must reside in Texas.')
        ordinary=make_job('ordinary',location_text='Orlando, Florida; United States',remote_type='remote')
        self.assertFalse(allowed.metadata['fit']['hard_rejected'])
        self.assertTrue(rejected.metadata['fit']['hard_rejected'])
        self.assertFalse(ordinary.metadata['fit']['hard_rejected'])

    def test_hard_rejection_applies_before_feed_export_pagination_but_history_survives(self):
        with tempfile.TemporaryDirectory() as d:
            repo=LocalJsonRepository(f'{d}/jobs.json',f'{d}/runs.json')
            bad=make_job('bad',description_text='AWS Terraform. Annual salary $80,000–$95,000.');repo.upsert_job(bad)
            repo.upsert_job(make_job('good'))
            query={'min_score':'0','eligible_only':'true','limit':'1'}
            self.assertEqual(list_jobs(repo,query)['items'][0]['job_id'],make_job('good').job_id)
            self.assertEqual(json.loads(export_jobs(repo,{**query,'format':'json'})['body'])['count'],1)
            repo.update_job(bad.job_id,status='saved',notes='keep review')
            self.assertEqual(list_jobs(repo,{'status':'saved','eligible_only':'false'})['items'][0]['notes'],'keep review')

    def test_no_profile_preserves_baseline_and_clearing_profile_clears_fit(self):
        row=make_job()
        from job_finder.scoring import score_job
        score_job(row,SOURCE,search_profile=SearchProfile())
        self.assertEqual(row.metadata['fit'],{})
        with patch.dict(os.environ,{'JOB_SEARCH_PROFILE_JSON':'{}'}):self.assertFalse(load_search_profile().configured)
        with self.assertRaises(ValueError):SearchProfile.from_dict({'salary_floor_usd':-1})
        with self.assertRaises(ValueError):SearchProfile.from_dict({'salary_floor_usd':100000,'salary_target_usd':90000})


class SourceRotationTests(unittest.TestCase):
    def test_old_boards_rotate_even_when_quality_and_discovery_keep_favoring_others(self):
        with tempfile.TemporaryDirectory() as d:
            repo=LocalJsonRepository(f'{d}/jobs.json',f'{d}/runs.json')
            for i in range(12):repo.upsert_source(SourceConfig(f'Employer{i}','greenhouse',f'board{i}'))
            raw=repo._read_json(repo.sources_path)
            for i,row in enumerate(raw):
                row['status']='active';row['last_checked_at']=f'2026-10-{i+1:02d}T00:00:00+00:00'
            raw[-1]['last_high_score_jobs']=1000
            repo._write_json(repo.sources_path,raw)
            visited=set()
            for i in range(4):
                discoveries=[SourceConfig('New','greenhouse',f'new{i}')]
                with patch('job_finder.collector.discover_sources',return_value=discoveries),patch('job_finder.collector._has_fitting_job',return_value=True):
                    chosen=resolve_sources([],DiscoverySettings(max_sources_per_run=4,max_low_value_rechecks_per_run=0),repo)
                visited.update(source.identifier for source in chosen)
                for source in chosen:repo.record_source_result(source,was_success=True)
            self.assertTrue({f'board{i}' for i in range(12)}<=visited)

    def test_explicit_and_rediscovered_boards_honor_stored_block_and_disable(self):
        with tempfile.TemporaryDirectory() as d:
            repo=LocalJsonRepository(f'{d}/jobs.json',f'{d}/runs.json')
            repo.upsert_source(SOURCE)
            repo.update_source_control(stable_source_id('workable','example'),blocked=True)
            self.assertEqual(resolve_sources([SOURCE],DiscoverySettings(),repo),[])
            with patch('job_finder.collector.discover_sources',return_value=[SOURCE]):
                self.assertEqual(resolve_sources([],DiscoverySettings(),repo),[])


            repo.update_source_control(stable_source_id('workable','example'),blocked=False)
            raw=repo._read_json(repo.sources_path);raw[0]['enabled']=False;repo._write_json(repo.sources_path,raw)
            self.assertEqual(resolve_sources([SOURCE],DiscoverySettings(),repo),[])
            with patch('job_finder.collector.discover_sources',return_value=[SOURCE]):
                self.assertEqual(resolve_sources([],DiscoverySettings(),repo),[])
            self.assertFalse(repo.get_source_record(stable_source_id('workable','example')).enabled)


class EmptyDigestTests(unittest.TestCase):
    def test_no_matches_explains_funnel_without_broadening_window(self):
        with tempfile.TemporaryDirectory() as d:
            repo=LocalJsonRepository(f'{d}/jobs.json',f'{d}/runs.json')
            repo.upsert_job(make_job('not-us',location_text='Remote, Canada'))
            row=make_job('older');row.first_seen_at=(datetime.now(UTC)-timedelta(hours=30)).isoformat();repo.upsert_job(row)
            digest=get_digest(repo,{'hours':'24'})
            self.assertEqual(digest['count'],0)
            self.assertEqual(digest['diagnostics']['reason'],'no_remote_us')
            self.assertEqual(digest['diagnostics']['postings_checked'],1)
            self.assertEqual(get_digest(repo,{'hours':'72'})['count'],1)


if __name__=='__main__':unittest.main()
