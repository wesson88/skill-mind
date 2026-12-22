"""Behavioral regressions for source-backed synthesis, not LLM wording."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from skillmind import distillation as d


SOURCE = '# Policy\n\nReject unpaid orders.\n\n# Exception\n\nRefunds are exempt.\n'


def payload():
    spans = d.parse_source_spans(SOURCE)
    return {
        'source_spans': spans,
        'source_units': [
            {'id': 'u0001', 'kind': 'constraint', 'statement': '未付款订单不得受理', 'span_ids': [spans[0]['id'], spans[1]['id']]},
            {'id': 'u0002', 'kind': 'exception', 'statement': '退款业务例外', 'span_ids': [spans[2]['id'], spans[3]['id']]},
        ],
        'ignored_spans': [],
        'sections': [{'id': 's1', 'title': '受理边界', 'items': [
            {'id': 'k1', 'text': '受理前检查付款状态；未付款拒绝受理，退款业务不适用这一限制。', 'source_ids': ['u0001', 'u0002']},
        ]}],
        'uncovered': [],
    }


class DistillationContractTests(unittest.TestCase):
    def test_source_spans_preserve_frontmatter_fences_and_last_line(self):
        text = '---\nname: sample\ndescription: check before work\n---\n\n# Code\n\n```py\na = `x`\n\nb = 2\n```\n\nFinal exception'
        spans = d.parse_source_spans(text)
        combined = '\n'.join(x['text'] for x in spans)
        for line in text.splitlines():
            if line.strip(): self.assertIn(line, combined)
        code = [x for x in spans if '```py' in x['text']]
        self.assertEqual(len(code), 1)
        self.assertIn('b = 2\n```', code[0]['text'])
        self.assertEqual(spans[-1]['text'], 'Final exception')
        self.assertEqual(len({x['id'] for x in spans}), len(spans))

    def test_cross_chapter_synthesis_is_valid(self):
        self.assertEqual(d.validate_distillation(payload()), [])

    def test_dangling_references_and_duplicate_ids_rejected(self):
        p = payload()
        p['sections'][0]['items'][0]['source_ids'].append('invented')
        self.assertTrue(d.validate_distillation(p))
        p = payload(); p['source_units'][1]['id'] = 'u0001'
        self.assertTrue(d.validate_distillation(p))

    def test_non_procedural_knowledge_not_forced_into_condition_slots(self):
        p = payload(); p['source_units'][0]['kind'] = 'principle'
        self.assertEqual(d.validate_distillation(p), [])

    def test_undeclared_missing_content_is_rejected(self):
        p = payload(); p['sections'][0]['items'][0]['source_ids'] = ['u0001']
        self.assertTrue(d.validate_distillation(p))
        p['uncovered'] = [{'source_id': 'u0002', 'reason': '尚未纳入正文'}]
        self.assertEqual(d.validate_distillation(p), [])

    def test_invalid_kinds_and_ignored_meaningless_reasons_rejected(self):
        p = payload(); p['source_units'][0]['kind'] = 'anything'
        self.assertTrue(d.validate_distillation(p))

    def test_malformed_model_values_report_validation_errors(self):
        p = payload(); p['source_units'][0]['kind'] = ['principle']
        self.assertTrue(d.validate_distillation(p))
        p = payload(); p['source_units'][1]['span_ids'] = [p['source_spans'][2]['id']]
        p['ignored_spans'] = [{'span_id': p['source_spans'][3]['id'], 'reason': ''}]
        self.assertTrue(d.validate_distillation(p))


class PipelineTests(unittest.TestCase):
    def test_semantic_policy_version_does_not_invalidate_legacy_document_identity(self):
        from skillmind import config
        self.assertEqual(config.CURRENT_PROMPT_VERSION, 'extract_v11')
        self.assertEqual(d.CURRENT_PROMPT_VERSION, 'extract_v14')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.raw = self.root / 'SKILL.md'; self.raw.write_text(SOURCE, encoding='utf-8')
        self.info = {'source_hash': hashlib.sha256(self.raw.read_bytes()).hexdigest(), 'doc_type': 'skill', 'source_path': 'SKILL.md'}
        self.cfg = {'llm': {'model': 'test/one'}}
        self.cache_patch = patch.object(d, 'EXTRACT_CACHE_DIR', self.root / 'cache')
        self.cache_patch.start(); self.addCleanup(self.cache_patch.stop)
        self.save_patch = patch.object(d, 'save_draft')
        self.save_patch.start(); self.addCleanup(self.save_patch.stop)

    def responses(self, uncovered=False):
        p = payload()
        inv = {'units': [{k: v for k, v in x.items() if k != 'id'} for x in p['source_units']], 'ignored_spans': []}
        syn = {'meta': {'name': '受理规则', 'intent': '检查受理边界'}, 'sections': p['sections'], 'uncovered': [], 'excluded': []}
        if uncovered:
            syn['sections'][0]['items'][0]['source_ids'] = ['u0001']
            syn['uncovered'] = [{'source_id': 'u0002', 'reason': '尚未提炼'}]
        return [inv, syn]

    def test_success_keeps_evidence_and_does_not_repeat_legacy_fields(self):
        with patch.object(d, '_call_json', side_effect=self.responses()) as call:
            drafts = d.distill_skill(str(self.raw), self.info, self.cfg)
        self.assertEqual(call.call_count, 2)
        self.assertTrue(drafts[0]['extract_complete'])
        self.assertEqual(drafts[0]['schema_version'], d.SCHEMA_VERSION)
        self.assertEqual(drafts[0]['distillation']['source_units'][1]['kind'], 'exception')
        self.assertFalse(drafts[0].get('key_concepts'))
        self.assertTrue(d.has_reusable_distillation_cache(self.info['source_hash'], self.cfg))
        changed = {'llm': {'model': 'test/two'}}
        self.assertFalse(d.has_reusable_distillation_cache(self.info['source_hash'], changed))

    def test_declared_uncovered_result_never_reuses_success_cache(self):
        with patch.object(d, '_call_json', side_effect=self.responses(uncovered=True)):
            drafts = d.distill_skill(str(self.raw), self.info, self.cfg)
        self.assertFalse(drafts[0]['extract_complete'])
        self.assertFalse(d.has_reusable_distillation_cache(self.info['source_hash'], self.cfg))

    def test_model_local_item_labels_are_replaced_without_losing_content(self):
        inv, syn = self.responses()
        syn['sections'].append({'id': 's1', 'title': '例外判断', 'items': [
            {'id': 'k1', 'text': '退款业务属于例外。', 'source_ids': ['u0002']},
        ]})
        with patch.object(d, '_call_json', side_effect=[inv, syn]):
            drafts = d.distill_skill(str(self.raw), self.info, self.cfg)
        sections = drafts[0]['distillation']['sections']
        self.assertEqual(len({s['id'] for s in sections}), len(sections))
        items = [x for s in sections for x in s['items']]
        self.assertEqual(len({x['id'] for x in items}), len(items))
        self.assertEqual(items[-1]['text'], '退款业务属于例外。')
        self.assertEqual(items[-1]['source_ids'], ['u0002'])

    def test_failure_never_becomes_heuristic_success(self):
        with patch.object(d, '_call_json', side_effect=RuntimeError('truncated response')):
            with self.assertRaises(RuntimeError): d.distill_skill(str(self.raw), self.info, self.cfg)
        self.assertFalse(d.has_reusable_distillation_cache(self.info['source_hash'], self.cfg))

    def test_force_ignores_previously_successful_cache(self):
        with patch.object(d, '_call_json', side_effect=self.responses()):
            d.distill_skill(str(self.raw), self.info, self.cfg)
        with patch.object(d, '_call_json', side_effect=RuntimeError('fresh call required')):
            with self.assertRaises(RuntimeError): d.distill_skill(str(self.raw), self.info, self.cfg, force=True)

    def test_closed_json_with_length_finish_is_not_success(self):
        response = SimpleNamespace(choices=[SimpleNamespace(finish_reason='length', message=SimpleNamespace(content='{"units": [], "ignored_spans": []}'))])
        cfg = {'llm': {'model': 'test/one', 'max_retries': 0}}
        with patch('litellm.completion', return_value=response), patch.object(d, 'resolve_llm_credentials', return_value={'model': 'test/one', 'api_key': 'local-test-key'}):
            with self.assertRaises(d.DistillationError): d._call_json('system', 'input', cfg, 'inventory')

    def test_empty_or_array_response_is_not_a_semantic_object(self):
        response = SimpleNamespace(choices=[SimpleNamespace(finish_reason='stop', message=SimpleNamespace(content='[]'))])
        cfg = {'llm': {'model': 'test/one', 'max_retries': 0}}
        with patch('litellm.completion', return_value=response), patch.object(d, 'resolve_llm_credentials', return_value={'model': 'test/one', 'api_key': 'local-test-key'}), patch.object(d, '_LAST_REQUEST_AT', 0):
            with self.assertRaises(d.DistillationError): d._call_json('system', 'input', cfg, 'inventory')

    def test_missing_disposition_triggers_single_repair_and_succeeds(self):
        inv, good_syn = self.responses()
        broken_syn = {
            'meta': dict(good_syn['meta']),
            'sections': [{'id': 's1', 'title': '受理边界', 'items': [
                {'id': 'k1', 'text': '退款业务不适用此限制。', 'source_ids': ['u0002']},
            ]}],
            'uncovered': [],
            'excluded': [],
        }
        with patch.object(d, '_call_json', side_effect=[inv, broken_syn, good_syn]) as call:
            drafts = d.distill_skill(str(self.raw), self.info, self.cfg)
        self.assertEqual(call.call_count, 3)
        self.assertEqual(call.call_args_list[2].args[3], 'synthesis-repair')
        repair_prompt = call.call_args_list[2].args[1]
        self.assertIn('"missing_unit_ids": ["u0001"]', repair_prompt)
        self.assertIn('未付款订单不得受理', repair_prompt)
        self.assertTrue(drafts[0]['extract_complete'])
        self.assertTrue(d.has_reusable_distillation_cache(self.info['source_hash'], self.cfg))

    def test_missing_disposition_repair_capped_at_two_attempts_then_auto_uncovered(self):
        inv, good_syn = self.responses()
        broken_syn = {
            'meta': dict(good_syn['meta']),
            'sections': [{'id': 's1', 'title': '受理边界', 'items': [
                {'id': 'k1', 'text': '退款业务不适用此限制。', 'source_ids': ['u0002']},
            ]}],
            'uncovered': [],
            'excluded': [],
        }
        still_broken_1 = json.loads(json.dumps(broken_syn))
        still_broken_2 = json.loads(json.dumps(broken_syn))
        with patch.object(d, '_call_json', side_effect=[inv, broken_syn, still_broken_1, still_broken_2]) as call:
            drafts = d.distill_skill(str(self.raw), self.info, self.cfg)
        self.assertEqual(call.call_count, 4)
        self.assertEqual(call.call_args_list[2].args[3], 'synthesis-repair')
        self.assertEqual(call.call_args_list[3].args[3], 'synthesis-repair')
        draft = drafts[0]
        uncovered = draft['distillation']['uncovered']
        self.assertEqual([row['source_id'] for row in uncovered], ['u0001'])
        self.assertIn('missing_disposition', uncovered[0]['reason'])
        self.assertIn('定点修复', uncovered[0]['reason'])
        self.assertFalse(draft['extract_complete'])
        self.assertEqual(d.validate_distillation(draft['distillation'], schema_version=draft['schema_version']), [])
        # Existing body content is preserved; the omitted unit is not invented into prose.
        self.assertEqual(draft['distillation']['sections'][0]['items'][0]['source_ids'], ['u0002'])
        self.assertFalse(d.has_reusable_distillation_cache(self.info['source_hash'], self.cfg))

    def test_auto_uncovered_does_not_mask_other_contract_errors(self):
        inv, good_syn = self.responses()
        broken_syn = {
            'meta': dict(good_syn['meta']),
            'sections': [{'id': 's1', 'title': '受理边界', 'items': [
                {'id': 'k1', 'text': '退款业务不适用此限制。', 'source_ids': ['u0002', 'u9999']},
            ]}],
            'uncovered': [],
            'excluded': [],
        }
        with patch.object(d, '_call_json', side_effect=[inv, broken_syn, json.loads(json.dumps(broken_syn)), json.loads(json.dumps(broken_syn))]) as call:
            with self.assertRaises(d.DistillationError) as ctx:
                d.distill_skill(str(self.raw), self.info, self.cfg)
        self.assertEqual(call.call_count, 4)
        self.assertEqual(ctx.exception.stage, 'synthesis-validate')
        self.assertIn('u9999', str(ctx.exception))

    def test_auto_uncovered_keeps_model_declared_uncovered_rows(self):
        spans = d.parse_source_spans(SOURCE)
        units = payload()['source_units']
        result = {'meta': {'name': 'n', 'intent': 'i'},
                  'sections': [{'title': 't', 'items': [{'text': '退款业务例外', 'source_ids': ['u0002']}]}],
                  'excluded': [], 'uncovered': []}
        payload_ = d._build_synthesis_payload(spans, units, [], result)
        errors = d.validate_distillation(payload_, schema_version=d.SCHEMA_VERSION)
        patched, new_payload, new_errors, _ = d._auto_uncover_missing_dispositions(spans, units, [], result, payload_, errors, [])
        self.assertEqual(new_errors, [])
        self.assertEqual([r['source_id'] for r in patched['uncovered']], ['u0001'])
        self.assertEqual(result['uncovered'], [])  # input not mutated
        # Malformed uncovered is not repaired by the fallback.
        bad = dict(result, uncovered='none')
        bad_payload = d._build_synthesis_payload(spans, units, [], bad)
        bad_errors = d.validate_distillation(bad_payload, schema_version=d.SCHEMA_VERSION)
        _, _, kept, _ = d._auto_uncover_missing_dispositions(spans, units, [], bad, bad_payload, bad_errors, [])
        self.assertEqual(kept, bad_errors)

    def test_merged_batch_result_missing_disposition_auto_uncovered(self):
        # Multi-batch merge validates globally without another repair round; the same fallback applies.
        spans = d.parse_source_spans(SOURCE)
        units = payload()['source_units']
        merged = {'meta': {'name': '合并', 'intent': '合并意图'}, 'sections': [
            {'id': 's1', 'title': '受理', 'items': [{'id': 'k1', 'text': '未付款订单不得受理。', 'source_ids': ['u0001']}]},
            {'id': 's2', 'title': '例外', 'items': [{'id': 'k2', 'text': '退款说明。', 'source_ids': ['u0001']}]}],
            'excluded': [], 'uncovered': []}
        merged_payload = d._build_synthesis_payload(spans, units, [], merged)
        errors = d.validate_distillation(merged_payload, schema_version=d.SCHEMA_VERSION)
        self.assertTrue(any(e.startswith('source units without a synthesis disposition:') for e in errors))
        patched, _, new_errors, _ = d._auto_uncover_missing_dispositions(spans, units, [], merged, merged_payload, errors, [])
        self.assertEqual(new_errors, [])
        self.assertEqual([r['source_id'] for r in patched['uncovered']], ['u0002'])

    def test_inventory_prompts_keep_operational_invocation_switches_as_units(self):
        for prompt in (d._INVENTORY_TASK, d._INVENTORY_REPAIR_TASK):
            self.assertIn('disable-model-invocation', prompt)
            self.assertIn('user-invocable', prompt)
        self.assertIn('不得放入 ignored_spans', d._INVENTORY_REPAIR_TASK)

    def test_non_repairable_contract_error_skips_repair(self):
        inv, good_syn = self.responses()
        overlapping_syn = {
            'meta': dict(good_syn['meta']),
            'sections': good_syn['sections'],
            'uncovered': [{'source_id': 'u0002', 'reason': '同时被正文引用又标 uncovered'}],
            'excluded': [],
        }
        with patch.object(d, '_call_json', side_effect=[inv, overlapping_syn]) as call:
            with self.assertRaises(d.DistillationError) as ctx:
                d.distill_skill(str(self.raw), self.info, self.cfg)
        self.assertEqual(call.call_count, 2)
        self.assertEqual(ctx.exception.stage, 'synthesis-validate')

    def test_repair_invalid_excluded_still_rejected(self):
        inv, good_syn = self.responses()
        broken_syn = {
            'meta': dict(good_syn['meta']),
            'sections': [{'id': 's1', 'title': '受理边界', 'items': [
                {'id': 'k1', 'text': '退款业务不适用此限制。', 'source_ids': ['u0002']},
            ]}],
            'uncovered': [],
            'excluded': [],
        }
        bad_excluded_repair = {
            'meta': dict(good_syn['meta']),
            'sections': broken_syn['sections'],
            'uncovered': [],
            'excluded': [{'source_id': 'u0001', 'reason_code': 'not_attribution', 'span_ids': ['p0001'], 'source_quote': 'Policy', 'reason': '试图绕过'}],
        }
        with patch.object(d, '_call_json', side_effect=[inv, broken_syn, bad_excluded_repair]) as call:
            with self.assertRaises(d.DistillationError) as ctx:
                d.distill_skill(str(self.raw), self.info, self.cfg)
        self.assertEqual(call.call_count, 3)
        self.assertEqual(ctx.exception.stage, 'synthesis-validate')
        self.assertFalse(d.has_reusable_distillation_cache(self.info['source_hash'], self.cfg))

    def test_unknown_source_reference_triggers_single_repair_and_succeeds(self):
        inv, good_syn = self.responses()
        bad_ref_syn = {
            'meta': dict(good_syn['meta']),
            'sections': [{'id': 's1', 'title': '受理边界', 'items': [
                {'id': 'k1', 'text': '受理规则与例外。', 'source_ids': ['u0001', 'u0002', 'u9999']},
            ]}],
            'uncovered': [],
            'excluded': [],
        }
        with patch.object(d, '_call_json', side_effect=[inv, bad_ref_syn, good_syn]) as call:
            drafts = d.distill_skill(str(self.raw), self.info, self.cfg)
        self.assertEqual(call.call_count, 3)
        self.assertEqual(call.call_args_list[2].args[3], 'synthesis-repair')
        self.assertIn('"unknown_source_ids": ["u9999"]', call.call_args_list[2].args[1])
        self.assertTrue(drafts[0]['extract_complete'])

    def test_invalid_uncovered_in_first_repair_recovers_on_second_repair(self):
        inv, good_syn = self.responses()
        broken_syn = {
            'meta': dict(good_syn['meta']),
            'sections': [{'id': 's1', 'title': '受理边界', 'items': [
                {'id': 'k1', 'text': '退款业务不适用此限制。', 'source_ids': ['u0002']},
            ]}],
            'uncovered': [],
            'excluded': [],
        }
        bad_uncovered_repair = {
            'meta': dict(good_syn['meta']),
            'sections': json.loads(json.dumps(broken_syn['sections'])),
            'uncovered': [{'id': 'u0001', 'reason': '误把 source_id 写成了 id'}],
            'excluded': [],
        }
        fixed_uncovered_repair = {
            'meta': dict(good_syn['meta']),
            'sections': json.loads(json.dumps(broken_syn['sections'])),
            'uncovered': [{'source_id': 'u0001', 'reason': '暂未纳入正文'}],
            'excluded': [],
        }
        with patch.object(d, '_call_json', side_effect=[inv, broken_syn, bad_uncovered_repair, fixed_uncovered_repair]) as call:
            drafts = d.distill_skill(str(self.raw), self.info, self.cfg)
        self.assertEqual(call.call_count, 4)
        self.assertEqual(call.call_args_list[2].args[3], 'synthesis-repair')
        self.assertEqual(call.call_args_list[3].args[3], 'synthesis-repair')
        second_prompt = call.call_args_list[3].args[1]
        self.assertIn('"code": "invalid_uncovered"', second_prompt)
        self.assertIn('"path": "uncovered[0]"', second_prompt)
        self.assertIn('"keys": ["id", "reason"]', second_prompt)
        self.assertIn('"missing_source_id"', second_prompt)
        self.assertFalse(drafts[0]['extract_complete'])

    def test_invalid_uncovered_failure_exposes_exact_path_and_problems(self):
        inv, good_syn = self.responses()
        bad_uncovered = {
            'meta': dict(good_syn['meta']),
            'sections': [{'id': 's1', 'title': '受理边界', 'items': [
                {'id': 'k1', 'text': '退款业务不适用此限制。', 'source_ids': ['u0002']},
            ]}],
            'uncovered': [{'unit_id': 'u0001', 'reason': ''}],
            'excluded': [],
        }
        with patch.object(d, '_call_json', side_effect=[
            inv,
            json.loads(json.dumps(bad_uncovered)),
            json.loads(json.dumps(bad_uncovered)),
            json.loads(json.dumps(bad_uncovered)),
        ]) as call:
            with self.assertRaises(d.DistillationError) as ctx:
                d.distill_skill(str(self.raw), self.info, self.cfg)
        self.assertEqual(call.call_count, 4)
        errs = ctx.exception.validation_errors or []
        inv_err = [e for e in errs if e.get('code') == 'invalid_uncovered']
        self.assertEqual(len(inv_err), 1)
        self.assertEqual(inv_err[0]['path'], 'uncovered[0]')
        self.assertEqual(inv_err[0]['keys'], ['reason', 'unit_id'])
        self.assertEqual(inv_err[0]['problems'], ['missing_source_id', 'empty_reason'])

    def test_call_json_uses_json_mode_and_falls_back_when_unsupported(self):
        ok_resp = SimpleNamespace(
            model='test/one',
            choices=[SimpleNamespace(finish_reason='stop', message=SimpleNamespace(content='{"ok": true}'))],
        )
        cfg = {'llm': {'model': 'test/one', 'max_retries': 0}}
        with patch('litellm.completion', return_value=ok_resp) as comp, \
             patch.object(d, 'resolve_llm_credentials', return_value={'model': 'test/one', 'api_key': 'local-test-key'}), \
             patch.object(d, '_LAST_REQUEST_AT', 0):
            res = d._call_json('sys', 'usr', cfg, 'synthesis')
        self.assertEqual(res, {'ok': True})
        self.assertEqual(comp.call_args.kwargs.get('response_format'), {'type': 'json_object'})

        # Fallback when provider rejects response_format
        with patch('litellm.completion', side_effect=[ValueError('response_format not supported'), ok_resp]) as comp, \
             patch.object(d, 'resolve_llm_credentials', return_value={'model': 'test/one', 'api_key': 'local-test-key'}), \
             patch.object(d, '_LAST_REQUEST_AT', 0):
            res = d._call_json('sys', 'usr', cfg, 'synthesis')
        self.assertEqual(res, {'ok': True})
        self.assertEqual(comp.call_count, 2)
        self.assertNotIn('response_format', comp.call_args_list[1].kwargs)

        # Explicitly disabled via config
        cfg_off = {'llm': {'model': 'test/one', 'max_retries': 0, 'json_mode': False}}
        with patch('litellm.completion', return_value=ok_resp) as comp, \
             patch.object(d, 'resolve_llm_credentials', return_value={'model': 'test/one', 'api_key': 'local-test-key'}), \
             patch.object(d, '_LAST_REQUEST_AT', 0):
            d._call_json('sys', 'usr', cfg_off, 'synthesis')
        self.assertNotIn('response_format', comp.call_args.kwargs)

    def test_synthesis_repair_input_is_slimmed_to_relevant_spans_only(self):
        inv, good_syn = self.responses()
        broken_syn = {
            'meta': dict(good_syn['meta']),
            'sections': [{'id': 's1', 'title': '受理边界', 'items': [
                {'id': 'k1', 'text': '退款业务不适用此限制。', 'source_ids': ['u0002']},
            ]}],
            'uncovered': [],
            'excluded': [],
        }
        with patch.object(d, '_call_json', side_effect=[inv, broken_syn, good_syn]) as call:
            d.distill_skill(str(self.raw), self.info, self.cfg)
        repair_prompt = call.call_args_list[2].args[1]
        self.assertIn('"valid_unit_ids": ["u0001", "u0002"]', repair_prompt)
        self.assertIn('"relevant_source_spans"', repair_prompt)
        self.assertNotIn('"source_spans"', repair_prompt)
        self.assertNotIn('Refunds are exempt', repair_prompt)
        self.assertIn('Reject unpaid orders', repair_prompt)

    def test_inventory_missing_span_triggers_single_repair_and_succeeds(self):
        inv, good_syn = self.responses()
        broken_inv = {'units': [inv['units'][0]], 'ignored_spans': []}
        with patch.object(d, '_call_json', side_effect=[broken_inv, inv, good_syn]) as call:
            drafts = d.distill_skill(str(self.raw), self.info, self.cfg)
        self.assertEqual(call.call_count, 3)
        self.assertEqual(call.call_args_list[1].args[3], 'inventory-repair')
        self.assertIn('"missing_span_ids"', call.call_args_list[1].args[1])
        self.assertTrue(drafts[0]['extract_complete'])

    def test_inventory_repair_capped_at_one_attempt(self):
        inv, _ = self.responses()
        broken_inv = {'units': [inv['units'][0]], 'ignored_spans': []}
        with patch.object(d, '_call_json', side_effect=[broken_inv, json.loads(json.dumps(broken_inv))]) as call:
            with self.assertRaises(d.DistillationError) as ctx:
                d.distill_skill(str(self.raw), self.info, self.cfg)
        self.assertEqual(call.call_count, 2)
        self.assertEqual(ctx.exception.stage, 'inventory-validate')
        self.assertTrue(any(e.get('code') == 'inventory_disposition' for e in (ctx.exception.validation_errors or [])))

    def test_invalid_excluded_and_meta_expose_structured_diagnostics(self):
        inv, good_syn = self.responses()
        bad_exc = {
            'meta': dict(good_syn['meta']),
            'sections': [{'id': 's1', 'title': '受理边界', 'items': [
                {'id': 'k1', 'text': '退款业务不适用此限制。', 'source_ids': ['u0002']},
            ]}],
            'uncovered': [],
            'excluded': [{'source_id': 'u0001', 'reason_code': 'wrong', 'span_ids': ['p0001'], 'source_quote': 'NOT_FOUND', 'reason': ''}],
        }
        with patch.object(d, '_call_json', side_effect=[inv, bad_exc]):
            with self.assertRaises(d.DistillationError) as ctx:
                d.distill_skill(str(self.raw), self.info, self.cfg)
        exc_errs = [e for e in (ctx.exception.validation_errors or []) if e.get('code') == 'invalid_excluded']
        self.assertEqual(len(exc_errs), 1)
        self.assertEqual(exc_errs[0]['path'], 'excluded[0]')
        self.assertIn('invalid_reason_code', exc_errs[0]['problems'])
        self.assertIn('empty_reason', exc_errs[0]['problems'])
        self.assertIn('quote_not_in_spans', exc_errs[0]['problems'])

        bad_meta_syn = dict(good_syn, meta={'name': '只有名字'})
        with patch.object(d, '_call_json', side_effect=[inv, bad_meta_syn]):
            with self.assertRaises(d.DistillationError) as ctx2:
                d.distill_skill(str(self.raw), self.info, self.cfg)
        meta_errs = [e for e in (ctx2.exception.validation_errors or []) if e.get('code') == 'invalid_meta']
        self.assertEqual(meta_errs[0]['problems'], ['empty_intent'])
        self.assertEqual(meta_errs[0]['keys'], ['name'])

    def test_detect_model_drift(self):
        from skillmind.diagnostics import detect_model_drift
        self.assertTrue(detect_model_drift('deepseek/deepseek-chat', 'deepseek-flash'))
        self.assertFalse(detect_model_drift('deepseek/deepseek-chat', 'deepseek-chat'))
        self.assertFalse(detect_model_drift('openai/gpt-4o', 'gpt-4o-2024-08-06'))
        self.assertFalse(detect_model_drift('deepseek/deepseek-chat', None))

    def test_inventory_missing_ignored_spans_key_defaults_empty_when_all_spans_covered(self):
        inv, good_syn = self.responses()
        inv_without_ignored = {'units': inv['units']}
        with patch.object(d, '_call_json', side_effect=[inv_without_ignored, good_syn]) as call:
            drafts = d.distill_skill(str(self.raw), self.info, self.cfg)
        self.assertEqual(call.call_count, 2)
        self.assertEqual(drafts[0]['distillation']['ignored_spans'], [])
        self.assertTrue(drafts[0]['extract_complete'])

    def test_inventory_invalid_shape_triggers_single_repair_and_succeeds(self):
        inv, good_syn = self.responses()
        bad_shape = {'units': inv['units'], 'ignored_spans': 'none'}
        with patch.object(d, '_call_json', side_effect=[bad_shape, inv, good_syn]) as call:
            drafts = d.distill_skill(str(self.raw), self.info, self.cfg)
        self.assertEqual(call.call_count, 3)
        self.assertEqual(call.call_args_list[1].args[3], 'inventory-repair')
        self.assertIn('"invalid_shape": true', call.call_args_list[1].args[1])
        self.assertTrue(drafts[0]['extract_complete'])

    def test_disallowed_purpose_exclusion_triggers_synthesis_repair_and_succeeds(self):
        inv, good_syn = self.responses()
        inv['units'][0]['kind'] = 'purpose'
        spans = d.parse_source_spans(SOURCE)
        bad_excl_syn = {
            'meta': dict(good_syn['meta']),
            'sections': [{'id': 's1', 'title': '受理边界', 'items': [
                {'id': 'k1', 'text': '退款业务不适用此限制。', 'source_ids': ['u0002']},
            ]}],
            'uncovered': [],
            'excluded': [{
                'source_id': 'u0001',
                'reason_code': 'attribution',
                'span_ids': [spans[0]['id']],
                'source_quote': spans[0]['text'],
                'reason': '误把用途当署名排除',
            }],
        }
        with patch.object(d, '_call_json', side_effect=[inv, bad_excl_syn, good_syn]) as call:
            drafts = d.distill_skill(str(self.raw), self.info, self.cfg)
        self.assertEqual(call.call_count, 3)
        self.assertEqual(call.call_args_list[2].args[3], 'synthesis-repair')
        self.assertIn('"code": "disallowed_exclusion"', call.call_args_list[2].args[1])
        self.assertIn('"purpose_unit_excluded"', call.call_args_list[2].args[1])
        self.assertTrue(drafts[0]['extract_complete'])

    def test_disallowed_exclusion_still_fails_after_repair_cap(self):
        inv, good_syn = self.responses()
        inv['units'][0]['statement'] = 'Use when checking unpaid orders'
        spans = d.parse_source_spans(SOURCE)
        bad_excl_syn = {
            'meta': dict(good_syn['meta']),
            'sections': [{'id': 's1', 'title': '受理边界', 'items': [
                {'id': 'k1', 'text': '退款业务不适用此限制。', 'source_ids': ['u0002']},
            ]}],
            'uncovered': [],
            'excluded': [{
                'source_id': 'u0001',
                'reason_code': 'attribution',
                'span_ids': [spans[0]['id']],
                'source_quote': spans[0]['text'],
                'reason': '误排触发描述',
            }],
        }
        with patch.object(d, '_call_json', side_effect=[
            inv,
            json.loads(json.dumps(bad_excl_syn)),
            json.loads(json.dumps(bad_excl_syn)),
            json.loads(json.dumps(bad_excl_syn)),
        ]) as call:
            with self.assertRaises(d.DistillationError) as ctx:
                d.distill_skill(str(self.raw), self.info, self.cfg)
        self.assertEqual(call.call_count, 4)
        self.assertEqual(ctx.exception.stage, 'synthesis-validate')
        errs = ctx.exception.validation_errors or []
        self.assertTrue(any(e.get('code') == 'disallowed_exclusion' and 'trigger_or_description_excluded' in e.get('problems', []) for e in errs))

    def test_length_finish_reason_surfaces_and_does_not_retry_same_input(self):
        response = SimpleNamespace(choices=[SimpleNamespace(finish_reason='length', message=SimpleNamespace(content='{"meta":'))])
        cfg = {'llm': {'model': 'test/one', 'max_retries': 2}}
        with patch('litellm.completion', return_value=response) as comp, \
             patch.object(d, 'resolve_llm_credentials', return_value={'model': 'test/one', 'api_key': 'local-test-key'}), \
             patch.object(d, '_LAST_REQUEST_AT', 0):
            with self.assertRaises(d.DistillationError) as ctx:
                d._call_json('system', 'input', cfg, 'synthesis')
        self.assertEqual(comp.call_count, 1)
        self.assertEqual(ctx.exception.finish_reason, 'length')
        self.assertIn('finish_reason=length', str(ctx.exception))

    def test_batched_synthesis_splits_by_threshold_merges_and_summarizes_global_meta(self):
        inv, _ = self.responses()
        cfg = {'llm': {'model': 'test/one', 'max_retries': 0, 'synthesis_batch_units': 1}}
        syn_b1 = {
            'meta': {'name': '局部1', 'intent': '前半用途', 'trigger_keywords': ['订单']},
            'sections': [{'id': 's1', 'title': '受理前置', 'items': [
                {'id': 'k1', 'text': '未付款订单不得受理。', 'source_ids': ['u0001']},
            ]}],
            'uncovered': [], 'excluded': [],
        }
        syn_b2 = {
            'meta': {'name': '局部2', 'intent': '后半用途', 'trigger_keywords': ['退款']},
            'sections': [{'id': 's1', 'title': '例外边界', 'items': [
                {'id': 'k1', 'text': '退款业务不受未付款限制。', 'source_ids': ['u0002']},
            ]}],
            'uncovered': [], 'excluded': [],
        }
        meta_merged = {'meta': {'name': '订单与退款受理边界', 'intent': '完整覆盖订单受理与退款例外', 'trigger_keywords': ['订单', '退款']}}
        with patch.object(d, '_call_json', side_effect=[inv, syn_b1, syn_b2, meta_merged]) as call:
            drafts = d.distill_skill(str(self.raw), self.info, cfg)
        self.assertEqual(call.call_count, 4)
        self.assertEqual([c.args[3] for c in call.call_args_list], ['inventory-1', 'synthesis-1', 'synthesis-2', 'synthesis-meta'])
        self.assertIn('严禁将未分到本批的其他单元', call.call_args_list[1].args[1])
        self.assertIn('严禁将未分到本批的其他单元', call.call_args_list[2].args[1])
        dist = drafts[0]['distillation']
        self.assertEqual([s['id'] for s in dist['sections']], ['s0001', 's0002'])
        self.assertEqual([s['items'][0]['id'] for s in dist['sections']], ['k0001', 'k0002'])
        self.assertEqual(drafts[0]['meta']['name'], '订单与退款受理边界')
        self.assertTrue(drafts[0]['extract_complete'])

    def test_length_truncation_halves_batch_and_merges_without_retrying(self):
        inv, _ = self.responses()
        length_err = d.DistillationError('synthesis did not finish completely (finish_reason=length)', stage='synthesis', category='response', finish_reason='length')
        syn_left = {
            'meta': {'name': '左半', 'intent': '前半', 'trigger_keywords': ['订单']},
            'sections': [{'id': 's1', 'title': '受理前置', 'items': [
                {'id': 'k1', 'text': '未付款订单不得受理。', 'source_ids': ['u0001']},
            ]}],
            'uncovered': [], 'excluded': [],
        }
        syn_right = {
            'meta': {'name': '右半', 'intent': '后半', 'trigger_keywords': ['退款']},
            'sections': [{'id': 's1', 'title': '例外边界', 'items': [
                {'id': 'k1', 'text': '退款业务不受未付款限制。', 'source_ids': ['u0002']},
            ]}],
            'uncovered': [], 'excluded': [],
        }
        meta_merged = {'meta': {'name': '全局合并技能', 'intent': '覆盖全部规则与例外', 'trigger_keywords': ['订单', '退款']}}
        with patch.object(d, '_call_json', side_effect=[inv, length_err, syn_left, syn_right, meta_merged]) as call:
            drafts = d.distill_skill(str(self.raw), self.info, self.cfg)
        self.assertEqual([c.args[3] for c in call.call_args_list], ['inventory-1', 'synthesis', 'synthesisa', 'synthesisb', 'synthesis-meta'])
        self.assertTrue(drafts[0]['extract_complete'])
        self.assertEqual(drafts[0]['meta']['name'], '全局合并技能')

    def test_length_truncation_on_single_unit_fails_explicitly_without_recursion(self):
        inv, _ = self.responses()
        inv['units'] = [inv['units'][0]]
        used = set(inv['units'][0]['span_ids'])
        inv['ignored_spans'] = [{'span_id': s['id'], 'reason': '仅测试单要点'} for s in d.parse_source_spans(SOURCE) if s['id'] not in used]
        length_err = d.DistillationError('synthesis did not finish completely (finish_reason=length)', stage='synthesis', category='response', finish_reason='length')
        with patch.object(d, '_call_json', side_effect=[inv, length_err]) as call:
            with self.assertRaises(d.DistillationError) as ctx:
                d.distill_skill(str(self.raw), self.info, self.cfg)
        self.assertEqual(call.call_count, 2)
        self.assertIn('finish_reason=length', str(ctx.exception))
        self.assertIn('cannot split further', str(ctx.exception))

    def test_batched_synthesis_invalid_threshold_rejected(self):
        cfg = {'llm': {'model': 'test/one', 'synthesis_batch_units': 0}}
        with self.assertRaises(d.DistillationError) as ctx:
            d.distill_skill(str(self.raw), self.info, cfg)
        self.assertEqual(ctx.exception.stage, 'configuration-validate')


if __name__ == '__main__': unittest.main()
