"""A's observed behavior, not the preset assertion, defines B's comparison."""
import asyncio
from copy import deepcopy

import httpx
import pytest

from tvv.consistency.checks import compare
from tvv.consistency.report import render
from tvv.consistency.runner import execute_pair
from web.tests.test_interface import response, transport
from web.tests.test_interface_pair import A, B, pair_spec


@pytest.mark.parametrize('b_text', ['A answer', 'different answer', 'OK'])
def test_normal_wording_is_evidence_not_a_protocol_difference(b_text, tmp_path):
    def fixture(text):
        return httpx.MockTransport(lambda r: httpx.Response(200, json=response('openai', text)))
    report = asyncio.run(execute_pair(pair_spec(['openai__basic_chat']), A, B, ('', ''), tmp_path, (fixture('A answer'), fixture(b_text))))
    case = report['cases'][0]
    assert case['platform_a']['capture_status'] == 'complete'
    assert case['platform_a']['reference_usable']
    assert case['comparison']['status'] == 'consistent' and not case['comparison']['differences']
    assert case['comparison']['basis'] == 'platform_a'
    html = render(tmp_path, {'id': 'fixture', 'object': A, 'target_b': B})
    assert 'A answer' in html and '准入结论' not in html


@pytest.mark.parametrize('b_rejects,expected', [(True, 'consistent'), (False, 'different')])
def test_a_rejection_is_a_comparable_behavior(b_rejects, expected, tmp_path):
    reject = httpx.MockTransport(lambda r: httpx.Response(400, json={'error': {'type': 'unsupported_feature', 'code': '1210', 'message': 'not supported'}}))
    report = asyncio.run(execute_pair(pair_spec(), A, B, ('', ''), tmp_path, (reject, reject if b_rejects else transport('openai'))))
    case = report['cases'][0]
    assert case['platform_a']['capture_status'] == 'complete'
    assert case['comparison']['status'] == expected
    if b_rejects:
        assert '均拒绝' in case['comparison']['reason']


@pytest.mark.parametrize('b_text,expected', [('not-json-A', 'consistent'), ('not-json-B', 'consistent'), ('{"ok":true}', 'different')])
def test_invalid_json_compares_parseability_only(b_text, expected, tmp_path):
    def fixture(text):
        return httpx.MockTransport(lambda r: httpx.Response(200, json=response('openai', text)))
    report = asyncio.run(execute_pair(pair_spec(['openai__param_json_object']), A, B, ('', ''), tmp_path, (fixture('not-json-A'), fixture(b_text))))
    assert report['counts'] == {expected: 1}


def test_auxiliary_valid_flags_do_not_override_matching_observations():
    a = {'signature': 'same', 'evidence_complete': True, 'verdict': 'fail', 'checks': [],
         'facts': {'x': {'observed': {'value': 'same'}, 'valid': False}}}
    b = deepcopy(a)
    b['verdict'] = 'pass'
    b['facts']['x']['valid'] = True
    assert compare(b, a)['status'] == 'consistent'


@pytest.mark.parametrize('status', [401, 403, 429, 500])
def test_operational_failures_still_cannot_establish_a_baseline(status, tmp_path):
    err = httpx.MockTransport(lambda r: httpx.Response(status, json={'error': {'message': 'unavailable'}}))
    report = asyncio.run(execute_pair(pair_spec(), A, B, ('', ''), tmp_path, (err, err)))
    assert report['counts'] == {'inconclusive': 1}
