"""Synthetic archive tests: privacy, live-file races, mapping and loss prevention."""
import json
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
import zipfile

from sync import Sync, GENERATED, atomic_write, transcript, cell
from redaction import sanitize


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name).resolve()
        self.roots = [self.home / 'code/tav/a', self.home / 'code/tav/b']
        self.projects = [{'label': x, 'folder': str(p), 'codex_project_id': x,
                          'claude_project_id': 'claude-' + x}
                         for x, p in zip(('a', 'b'), self.roots)]
        for p in self.roots:
            p.mkdir(parents=True)
        self.catalog = self.home / 'code/projects.json'
        self.catalog.write_text(json.dumps({'app_project_map': self.projects}))
        self.state = self.home / 'state'
        self.state.mkdir()
        self.inbox = self.home / 'inbox'
        self.inbox.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def sync(self):
        return Sync(self.home, self.catalog, self.state, export_inbox=self.inbox)

    def message(self, text, stamp='2026-11-27T10:00:00Z'):
        return {'role': 'user', 'text': text, 'timestamp': stamp}

    def jsonl(self, rows, name='source.jsonl'):
        p = self.home / name
        p.write_text(''.join(json.dumps(r) + '\n' for r in rows))
        return p

    def codex_row(self, text, channel='final', role='assistant'):
        return {'type': 'response_item', 'payload': {'type': 'message',
            'role': role, 'channel': channel, 'content': [{'type': 'output_text', 'text': text}]}}

    def published(self, source='codex', count=1):
        s = self.sync()
        s.ingest(source, 'one', self.projects[0], [self.message('old') for _ in range(count)], updated='2026-11-27T00:00:00Z')
        s.publish()
        return s

    def test_codex_visible_messages_only(self):
        rows = [self.codex_row('visible'), self.codex_row('hidden', 'analysis'),
                self.codex_row('tool', role='tool'), self.codex_row('update', 'commentary')]
        self.assertEqual([m['text'] for m in transcript(self.jsonl(rows), 'codex')[0]], ['visible', 'update'])

    def test_claude_omits_thinking_tools_meta_sidechains(self):
        rows = [{'type': 'assistant', 'message': {'content': [
            {'type': 'thinking', 'thinking': 'private'}, {'type': 'tool_use', 'name': 'shell'},
            {'type': 'text', 'text': 'answer'}]}},
            {'type': 'user', 'isMeta': True, 'message': {'content': 'meta'}},
            {'type': 'assistant', 'isSidechain': True, 'message': {'content': 'child'}}]
        self.assertEqual([m['text'] for m in transcript(self.jsonl(rows), 'claude-code')[0]], ['answer'])

    def test_partial_tail_and_complete_corruption(self):
        p = self.jsonl([self.codex_row('complete')])
        with p.open('a') as f:
            f.write('{"unfinished":')
        self.assertEqual(len(transcript(p, 'codex')[0]), 1)
        with p.open('a') as f:
            f.write('\n')
        with self.assertRaises(ValueError):
            transcript(p, 'codex')

    def test_redaction(self):
        samples = ['sk-ant-' + 'A' * 40, 'API_TOKEN=' + 'z' * 40,
                   'test@example.com', '(214) 555-0199', '2145550199',
                   '123-45-6789', '1HGCM82633A004352', '87654321',
                   'Authorization: Bearer abcde' * 2]
        for sample in samples:
            with self.subTest(kind=sample[:3]):
                self.assertNotEqual(sanitize(sample)[0], sample)
        unchanged = 'Snapshot 2026-11-27 commit ' + 'a1b2c3d4' * 5
        self.assertEqual(sanitize(unchanged)[0], unchanged)

    def test_incremental_update_and_missing_source_preservation(self):
        p = self.jsonl([self.codex_row('first')])
        s = self.sync()
        s.local_file('codex', 'one', self.projects[0], p)
        s.publish()
        s = self.sync()
        s.seed()
        s.local_file('codex', 'one', self.projects[0], p)
        self.assertEqual(s.stats['unchanged_conversations'], 1)
        with p.open('a') as f:
            f.write(json.dumps(self.codex_row('new')) + '\n')
        s.local_file('codex', 'one', self.projects[0], p)
        self.assertEqual(s.docs[('codex', 'one')]['messages'], 2)
        p.unlink()
        s.local_file('codex', 'one', self.projects[0], p)
        self.assertEqual(s.docs[('codex', 'one')]['messages'], 2)
        self.assertEqual(s.warnings[-1]['code'], 'source_unavailable_prior_copy_retained')

    def test_shorter_source_never_replaces_prior(self):
        s = self.published(count=2)
        original = s.docs[('codex', 'one')]['body']
        self.assertFalse(s.ingest('codex', 'one', self.projects[0], [self.message('short')]))
        self.assertEqual(s.docs[('codex', 'one')]['body'], original)

    def test_refresh_preserves_native_link_archive_state_and_created_date(self):
        s = self.sync()
        s.ingest('claude-cowork', 'one', self.projects[0], [self.message('first')],
                 created='2020-01-01', native_link='https://claude.ai/cowork/example', archived=True)
        s.ingest('claude-cowork', 'one', self.projects[0], [self.message('first'), self.message('second')])
        d = s.docs[('claude-cowork', 'one')]
        self.assertEqual(d['created'], '2020-01-01')
        self.assertEqual(d['native_link'], 'https://claude.ai/cowork/example')
        self.assertTrue(d['archived'])
        self.assertIn('https://claude.ai/cowork/example', d['body'])

    def test_project_move_and_archive_state(self):
        self.published()
        s = self.sync()
        s.seed()
        s.ingest('codex', 'one', self.projects[1], [self.message('moved')], archived=True)
        s.publish()
        self.assertFalse((self.roots[0] / 'Conversations/codex--one.md').exists())
        self.assertTrue((self.roots[1] / 'Conversations/codex--one.md').is_file())
        self.assertIn('Archived conversations', (self.roots[1] / 'CONVERSATIONS.md').read_text())
        self.assertEqual(json.loads((self.roots[0] / 'Conversations/manifest.json').read_text())['conversation_count'], 0)

    def test_unknown_workspace_cwd_not_guessed(self):
        s = self.sync()
        self.assertIsNone(s.match_folder(str(self.home / 'code/unknown')))
        self.assertEqual(s.match_folder(str(self.roots[1] / 'nested'))['label'], 'b')

    def test_explicit_codex_mapping_and_title_override(self):
        db = self.home / '.codex'
        db.mkdir()
        p = self.jsonl([self.codex_row('hello')])
        with closing(sqlite3.connect(db / '.codex-global-state.sqlite')) as c, c:
            c.execute('CREATE TABLE settings(scope TEXT,key TEXT,value TEXT)')
            c.execute('INSERT INTO settings VALUES (?,?,?)', ('global', 'thread-project-assignments', json.dumps({'one': {'projectId': 'b'}})))
        with closing(sqlite3.connect(db / 'state_5.sqlite')) as c, c:
            c.execute('CREATE TABLE threads(id TEXT,rollout_path TEXT,created_at INT,updated_at INT,cwd TEXT,title TEXT,name TEXT,archived INT,agent_path TEXT,source TEXT)')
            c.execute('INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?,?)', ('one', str(p), 1, 2, str(self.roots[0]), 'old title', 'visible name', 1, None, 'exec'))
            c.execute('INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?,?)', ('child', str(p), 1, 2, str(self.roots[0]), 'child', None, 0, '/root/child', 'cli'))
        s = self.sync()
        s.codex()
        d = s.docs[('codex', 'one')]
        self.assertEqual((d['project'], d['title'], d['archived']), ('b', 'visible name', True))
        self.assertNotIn(('codex', 'child'), s.docs)

    def export(self, sid='one', stamp='2026-11-28T00:00:00Z'):
        return {'uuid': sid, 'name': 'cloud update', 'updated_at': stamp,
                'chat_messages': [{'sender': 'human', 'text': 'new cloud message'}]}

    def test_cloud_known_update_unknown_not_guessed(self):
        self.published('claude-chat')
        (self.inbox / 'conversations.json').write_text(json.dumps([self.export(), self.export('unknown')]))
        s = self.sync()
        s.seed()
        s.cloud_exports()
        self.assertIn('new cloud message', s.docs[('claude-chat', 'one')]['body'])
        self.assertNotIn(('claude-chat', 'unknown'), s.docs)
        self.assertEqual(s.previous['unmapped_cloud_conversations'], 1)

    def test_older_cloud_export_preserves_newer_copy(self):
        self.published('claude-chat')
        (self.inbox / 'conversations.json').write_text(json.dumps([self.export(stamp='2020-01-01')]))
        s = self.sync()
        s.seed()
        s.cloud_exports()
        self.assertIn('old', s.docs[('claude-chat', 'one')]['body'])

    def test_new_cloud_mapping_reimports_unchanged_export(self):
        self.published('claude-chat')
        (self.inbox / 'conversations.json').write_text(json.dumps([self.export(), self.export('new')]))
        s = self.sync()
        s.seed()
        s.cloud_exports()
        s.publish()
        mappings = json.loads((self.state / 'cloud-project-map.json').read_text())
        mappings['new'] = 'claude-b'
        (self.state / 'cloud-project-map.json').write_text(json.dumps(mappings))
        s = self.sync()
        s.seed()
        s.cloud_exports()
        self.assertEqual(s.docs[('claude-chat', 'new')]['project'], 'b')

    def test_cloud_tool_only_content_never_uses_flat_aggregate(self):
        self.published('claude-chat')
        row = self.export()
        row['chat_messages'] = [{'sender': 'assistant', 'text': 'do not copy this tool aggregate',
                                'content': [{'type': 'tool_result', 'text': 'tool data'}]}]
        (self.inbox / 'conversations.json').write_text(json.dumps([row]))
        s = self.sync()
        s.seed()
        s.cloud_exports()
        self.assertNotIn('aggregate', s.docs[('claude-chat', 'one')]['body'])

    def test_unavailable_providers_keep_baseline(self):
        self.published()
        s = self.sync()
        s.collect()
        self.assertIn(('codex', 'one'), s.docs)
        self.assertEqual(s.scanned['codex'], 'unavailable')
        self.assertEqual(s.scanned['claude-code'], 'unavailable')
        self.assertEqual(s.scanned['claude-cowork'], 'unavailable')

    def test_export_zip_not_extracted(self):
        self.published('claude-chat')
        with zipfile.ZipFile(self.inbox / 'export.zip', 'w') as z:
            z.writestr('../../conversations.json', json.dumps([self.export()]))
            z.writestr('../../do-not-write.txt', 'never extract')
        s = self.sync()
        s.seed()
        s.cloud_exports()
        self.assertIn('new cloud message', s.docs[('claude-chat', 'one')]['body'])
        self.assertFalse((self.home / 'do-not-write.txt').exists())

    def test_user_owned_index_refused_before_publication(self):
        (self.roots[1] / 'CONVERSATIONS.md').write_text('user note')
        s = self.sync()
        s.ingest('codex', 'one', self.projects[0], [self.message('hello')])
        with self.assertRaises(ValueError):
            s.publish()
        self.assertFalse((self.roots[0] / 'Conversations').exists())
        self.assertEqual((self.roots[1] / 'CONVERSATIONS.md').read_text(), 'user note')

    def test_unindexed_user_owned_transcript_refused_before_publication(self):
        archive = self.roots[1] / 'Conversations'
        archive.mkdir()
        (archive / 'codex--one.md').write_text('user note')
        s = self.sync()
        s.ingest('codex', 'two', self.projects[0], [self.message('hello')])
        s.ingest('codex', 'one', self.projects[1], [self.message('collision')])
        with self.assertRaises(ValueError):
            s.publish()
        self.assertFalse((self.roots[0] / 'Conversations').exists())

    def test_symlink_output_and_archive_refused(self):
        target = self.home / 'target'
        target.write_text('keep')
        link = self.home / 'link'
        link.symlink_to(target)
        with self.assertRaises(ValueError):
            atomic_write(link, 'replace')
        self.assertEqual(target.read_text(), 'keep')
        (self.roots[0] / 'Conversations').symlink_to(self.state)
        with self.assertRaises(ValueError):
            self.sync().seed()

    def test_git_exclusion_required(self):
        root = self.roots[0]
        subprocess.run(['git', 'init', '-q', str(root)], check=True)
        s = self.sync()
        with self.assertRaises(ValueError):
            s.publish()
        (root / '.git/info/exclude').write_text('/Conversations/\n/CONVERSATIONS.md\n')
        s.publish()
        self.assertTrue((root / 'CONVERSATIONS.md').exists())

    def test_private_atomic_files_and_escaped_index(self):
        s = self.sync()
        s.ingest('codex', 'one', self.projects[0], [self.message('API_TOKEN=' + 'x' * 40)], title='[title]|extra')
        result = s.publish()
        p = self.roots[0] / 'Conversations/codex--one.md'
        self.assertEqual(p.stat().st_mode & 0o777, 0o600)
        self.assertNotIn('x' * 40, p.read_text())
        self.assertIn('\\[title\\]\\|extra', (self.roots[0] / 'CONVERSATIONS.md').read_text())
        self.assertEqual(result['conversations'], 1)
        self.assertIn('not_live', result['cloud_mode'])
        self.assertFalse(list(p.parent.glob('.sync-*')))


if __name__ == '__main__':
    unittest.main(verbosity=2)
