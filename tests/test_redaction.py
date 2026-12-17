import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from digest_redact import clean, redact
import history
import dsh_export


class RedactionTests(unittest.TestCase):
    def test_token_plan_and_modern_keys_across_both_exports(self):
        values=['tp-'+'a1'*24,'sk-proj-'+'b2_'*15]
        text='中段 /project/source.py:103，2026-11-13\n'+'\n'.join(values)
        for exported in [history.scrub(text),dsh_export.redact(text)]:
            for value in values:self.assertNotIn(value,exported)
            self.assertIn('/project/source.py:103',exported);self.assertIn('2026-11-13',exported)

    def test_task_paths_and_variable_names_are_not_keys(self):
        text='task-candidate-rejection-feedback.py api_key=OPENAI_COMPAT_API_KEY timestamp=1794551234567'
        self.assertEqual(redact(text)[0],text)

    def test_assignments_bearer_and_nested_messages(self):
        value='c9'*24
        messages=[{'role':'user','content':'api_key="'+value+'"\nBearer '+value}]
        sanitized=clean(messages)
        self.assertNotIn(value,sanitized[0]['content']);self.assertIn('Bearer ***',sanitized[0]['content'])
        self.assertEqual(clean(sanitized),sanitized)
