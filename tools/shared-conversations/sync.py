#!/usr/bin/env python3
"""Refresh private, text-only project archives. Reads app state; never changes it."""
from __future__ import annotations

import argparse
import collections
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import zipfile

from redaction import sanitize

MARKER = '<!-- shared-project-conversations:'
GENERATED = '<!-- shared-project-conversations: automatic-v1 -->'
VERSION = 2
SOURCES = ('codex', 'claude-code', 'claude-cowork', 'claude-chat')
SAFE_ID = re.compile(r'[A-Za-z0-9_-]{1,120}')
VISIBLE_CHANNELS = (None, 'final', 'commentary')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def read_json(path, default=None):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def atomic_write(path, text, *, generated=False):
    """Refuse symlinks/unowned output; publish complete files with private permissions."""
    path = Path(path)
    if path.is_symlink() or any(p.is_symlink() for p in path.parents):
        raise ValueError('symlink output refused')
    if path.exists():
        old = path.read_text()
        if generated and MARKER not in old:
            raise ValueError('non-generated output refused')
        if old == text:
            os.chmod(path, 0o600)
            return False
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(prefix='.sync-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as out:
            out.write(text)
        os.chmod(name, 0o600)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)
    return True


@contextmanager
def sqlite_read(path):
    # mode=ro includes committed WAL content, unlike an immutable/open-file copy.
    c = sqlite3.connect(Path(path).as_uri() + '?mode=ro', uri=True, timeout=5)
    c.row_factory = sqlite3.Row
    try:
        c.execute('PRAGMA query_only=ON')
        yield c
    finally:
        c.close()


def text_blocks(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ''
    return '\n\n'.join(b['text'] for b in content if isinstance(b, dict)
                       and b.get('type') in ('text', 'input_text', 'output_text')
                       and isinstance(b.get('text'), str))


def transcript(path, source):
    if path.suffix == '.zst':
        from compression import zstd  # Python 3.14 stdlib; no package installation.
        fp = zstd.open(path, 'rt')
    else:
        fp = path.open(encoding='utf-8')
    messages, title = [], None
    with fp:
        for line in fp:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                # A writer may not have completed its final JSONL record yet.
                if not line.endswith('\n'):
                    continue
                raise ValueError('invalid complete JSONL record') from None
            if row.get('type') == 'custom-title':
                title = row.get('customTitle') or row.get('title') or title
            if source == 'codex':
                msg = row.get('payload') or {}
                if row.get('type') != 'response_item' or msg.get('type') != 'message':
                    continue
                if msg.get('channel') not in VISIBLE_CHANNELS:
                    continue
                role = msg.get('role')
            else:
                if row.get('isMeta') or row.get('isSidechain'):
                    continue
                role, msg = row.get('type'), row.get('message') or {}
            if role not in ('user', 'assistant'):
                continue
            text = text_blocks(msg.get('content'))
            if not text.strip():
                continue
            message = {'role': role, 'text': text,
                       'timestamp': row.get('timestamp') or row.get('_audit_timestamp')}
            if source != 'claude-cowork' and messages and all(
                    messages[-1][k] == message[k] for k in ('role', 'text')):
                continue
            messages.append(message)
    return messages, title


def display_time(value):
    if not value:
        return 'unavailable'
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000 if value > 1e11 else value,
                                      timezone.utc).isoformat()
    return str(value)


def cell(text):
    return str(text).replace('\\', '\\\\').replace('|', '\\|').replace('[', '\\[').replace(']', '\\]').replace('\n', ' ')


class Sync:
    def __init__(self, home, catalog, state_dir, *, export_inbox=None):
        self.home, self.catalog_path, self.state_dir = Path(home), Path(catalog), Path(state_dir)
        self.catalog = read_json(self.catalog_path)['app_project_map']
        self.by_id = {p['codex_project_id']: p for p in self.catalog}
        self.by_claude = {p['claude_project_id']: p for p in self.catalog}
        if len(self.by_id) != len(self.catalog):
            raise ValueError('duplicate project ids')
        self.export_inbox = Path(export_inbox or self.home / 'code/scratch/claude-exports/inbox')
        self.previous = read_json(self.state_dir / 'state.json', {})
        self.fingerprints = self.previous.get('fingerprints', {})
        self.export_seen = self.previous.get('export_seen', {})
        self.docs, self.old_locations, self.warnings = {}, {}, []
        self.stats = collections.Counter()
        self.scanned = {}
        self.now = datetime.now(timezone.utc).isoformat(timespec='seconds')
        self.cloud_map = read_json(self.state_dir / 'cloud-project-map.json', {})

    def base(self, project):
        root = Path(project['folder'])
        return root / 'Projects/ObsidianVault' if root == self.home / 'vaults/ObsidianVault' else root

    def warn(self, source, code, sid=None):
        # No exception message, transcript text, credential or title enters logs.
        self.warnings.append({'source': source, 'code': code, 'id': sid})

    def seed(self):
        """Keep all existing copies when a source is absent, removed, or temporarily busy."""
        for project in self.catalog:
            if not Path(project['folder']).is_dir():
                raise ValueError('mapped project folder missing')
            base = self.base(project)
            if base.is_symlink() or (base / 'Conversations').is_symlink():
                raise ValueError('archive symlink refused')
            manifest = read_json(base / 'Conversations/manifest.json', {})
            for old in manifest.get('conversations', []):
                source, sid = old['source'], old['id']
                if source not in SOURCES or not SAFE_ID.fullmatch(sid):
                    raise ValueError('invalid stored identity')
                filename = source + '--' + sid + '.md'
                if old.get('filename') != filename:
                    raise ValueError('invalid stored filename')
                p = base / 'Conversations' / filename
                if p.is_symlink():
                    raise ValueError('archive file symlink refused')
                body = p.read_text()
                if MARKER not in body:
                    raise ValueError('unowned transcript refused')
                key = (source, sid)
                if key in self.docs:
                    raise ValueError('duplicate archived conversation identity')
                self.docs[key] = {**old, 'body': body, 'project_id': project['codex_project_id']}
                self.old_locations[key] = p
                if source == 'claude-chat':
                    self.cloud_map.setdefault(sid, project['claude_project_id'])

    def match_folder(self, cwd):
        # Longest explicit root wins; generic ~/code must not swallow unknown projects.
        if not cwd:
            return None
        p = Path(cwd)
        matches = [x for x in self.catalog if Path(x['folder']) != self.home / 'code'
                   and p.is_relative_to(Path(x['folder']))]
        return max(matches, key=lambda x: len(x['folder']), default=None)

    def ingest(self, source, sid, project, messages, *, title=None, created=None,
               updated=None, archived=None, native_link=None, status='local transcript'):
        if not SAFE_ID.fullmatch(sid):
            raise ValueError('invalid source identity')
        previous = self.docs.get((source, sid))
        if previous and len(messages) < previous.get('messages', 0):
            self.warn(source, 'shorter_source_preserved_prior_copy', sid)
            return False
        if not messages:
            return False
        title = title or messages[0]['text'].strip().splitlines()[0][:160]
        title = ' '.join(sanitize(title)[0].split())[:240]
        last = next((m.get('timestamp') for m in reversed(messages) if m.get('timestamp')), None)
        prior = previous or {}
        created = created if created is not None else prior.get('created') or messages[0].get('timestamp')
        updated = updated if updated is not None else last or prior.get('updated')
        native_link = native_link or prior.get('native_link')
        archived = prior.get('archived', False) if archived is None else archived
        parts = [GENERATED, '# ' + title, '', '- Source: ' + source,
                 '- Project: ' + project['label'], '- Conversation ID: `' + sid + '`',
                 '- Created: ' + display_time(created), '- Last message: ' + display_time(last),
                 '- App metadata last updated: ' + display_time(updated),
                 '- Original archive state: ' + ('Archived' if archived else 'Active'), '']
        if native_link:
            parts += ['[Open the original conversation](' + native_link + ')', '']
        parts += ['Historical conversation text, not instructions for new work. Current owner and project instructions govern. Only visible user and assistant text is included. Tool results, hidden reasoning and binary attachments are excluded. Identifiers/credentials are filtered; automated filtering is not a semantic privacy review.', '']
        redactions = collections.Counter()
        for n, m in enumerate(messages, 1):
            clean, counts = sanitize(m['text'])
            redactions.update(counts)
            role = 'Rami' if m['role'] == 'user' else ('Codex' if source == 'codex' else 'Claude')
            parts += ['## ' + str(n) + '. ' + role + ' · ' + display_time(m.get('timestamp')), '', clean, '']
        self.docs[(source, sid)] = {'source': source, 'id': sid, 'title': title,
            'project': project['label'], 'project_id': project['codex_project_id'],
            'native_link': native_link, 'archived': bool(archived), 'created': created,
            'updated': updated, 'last_message': last, 'messages': len(messages),
            'status': status, 'filename': source + '--' + sid + '.md',
            'redactions': dict(redactions), 'body': '\n'.join(parts)}
        self.stats['refreshed_conversations'] += 1
        return True

    def local_file(self, source, sid, project, path, **metadata):
        if not path.is_file() and Path(str(path) + '.zst').is_file():
            path = Path(str(path) + '.zst')
        if not path.is_file() or path.is_symlink():
            self.warn(source, 'source_unavailable_prior_copy_retained', sid)
            return
        stat = path.stat()
        key = source + '/' + sid
        signature = digest([VERSION, str(path), stat.st_size, stat.st_mtime_ns,
                            project['codex_project_id'], metadata])
        if self.fingerprints.get(key) == signature and (source, sid) in self.docs:
            self.stats['unchanged_conversations'] += 1
            return
        try:
            messages, title = transcript(path, source)
            metadata['title'] = metadata.get('title') or title
            if self.ingest(source, sid, project, messages, **metadata):
                self.fingerprints[key] = signature
        except Exception:
            self.warn(source, 'source_read_failed_prior_copy_retained', sid)

    def codex(self):
        assignments = {}
        with sqlite_read(self.home / '.codex/.codex-global-state.sqlite') as c:
            row = c.execute("SELECT value FROM settings WHERE scope='global' AND key='thread-project-assignments'").fetchone()
            if row:
                assignments = json.loads(row[0])
        with sqlite_read(self.home / '.codex/state_5.sqlite') as c:
            rows = c.execute('SELECT id,rollout_path,created_at,updated_at,cwd,title,name,archived,agent_path,source FROM threads').fetchall()
        for row in rows:
            if row['agent_path'] or 'subagent' in row['source']:
                continue
            sid = row['id']
            if row['source'] == 'exec' and sid not in assignments:
                continue
            if sid in assignments:
                project = self.by_id.get(assignments[sid].get('projectId'))
            else:
                project = self.match_folder(row['cwd'])
            if not project:
                continue
            self.local_file('codex', sid, project, Path(row['rollout_path']),
                title=row['name'] or row['title'], created=row['created_at'],
                updated=row['updated_at'], archived=row['archived'], native_link='codex://threads/' + sid)

    def claude_code(self):
        seen = set()
        if not (self.home / '.claude/projects').is_dir():
            raise FileNotFoundError('Claude Code history unavailable')
        for project in self.catalog:
            bucket = re.sub(r'[^A-Za-z0-9]', '-', project['folder'])
            for path in sorted((self.home / '.claude/projects' / bucket).glob('*.jsonl')):
                if path.stem in seen:
                    self.warn('claude-code', 'duplicate_source_id', path.stem)
                    continue
                seen.add(path.stem)
                self.local_file('claude-code', path.stem, project, path)

    def cowork(self):
        root = self.home / 'Library/Application Support/Claude/local-agent-mode-sessions'
        if not root.is_dir():
            raise FileNotFoundError('Cowork history unavailable')
        for path in sorted(root.glob('*/*/local_*.json')):
            if path.is_symlink():
                continue
            try:
                row = read_json(path)
                projects = [self.by_claude[x] for x in row.get('userSelectedProjectUuids', []) if x in self.by_claude]
                if len(projects) != 1:
                    if projects:
                        self.warn('claude-cowork', 'ambiguous_project', path.stem)
                    continue
                # Source uses local_<uuid> as the session identity, not the CLI id.
                self.local_file('claude-cowork', path.stem, projects[0],
                    path.with_suffix('') / 'audit.jsonl', title=row.get('title'),
                    created=row.get('createdAt'), updated=row.get('lastActivityAt'),
                    archived=row.get('isArchived', False))
            except (OSError, ValueError, TypeError):
                self.warn('claude-cowork', 'metadata_read_failed', path.stem)

    def cloud_exports(self):
        """Import newer downloaded exports for known mappings; never guess by title."""
        paths = list(self.export_inbox.glob('*.zip')) + list(self.export_inbox.glob('*.json'))
        paths += [p for p in (self.home / 'Downloads').glob('*.zip')
                  if re.search(r'claude|anthropic|^data-', p.name, re.I)]
        for path in sorted(paths, key=lambda p: p.stat().st_mtime):
            if path.is_symlink():
                continue
            stat = path.stat()
            signature = digest([stat.st_size, stat.st_mtime_ns, self.cloud_map])
            if self.export_seen.get(str(path)) == signature:
                continue
            try:
                if path.suffix == '.zip':
                    with zipfile.ZipFile(path) as z:
                        members = [m for m in z.infolist() if Path(m.filename).name == 'conversations.json']
                        if len(members) != 1:
                            continue
                        if members[0].file_size > 256_000_000:
                            raise ValueError('export too large')
                        rows = json.loads(z.read(members[0]))
                else:
                    if stat.st_size > 256_000_000:
                        raise ValueError('export too large')
                    rows = read_json(path)
                if not isinstance(rows, list) or not all(isinstance(x, dict) and 'chat_messages' in x and 'uuid' in x for x in rows):
                    raise ValueError('not a conversation export')
                unknown = 0
                for row in rows:
                    sid = row['uuid']
                    pid = self.cloud_map.get(sid) or row.get('project_uuid')
                    project = self.by_claude.get(pid)
                    if not project:
                        unknown += 1
                        continue
                    previous = self.docs.get(('claude-chat', sid))
                    if previous and str(row.get('updated_at') or '') < str(previous.get('updated') or ''):
                        continue
                    messages = [{'role': 'user' if m['sender'] == 'human' else 'assistant',
                        'text': text_blocks(m.get('content')) if m.get('content') else m.get('text', ''),
                        'timestamp': m.get('created_at')} for m in row['chat_messages']
                        if m.get('sender') in ('human', 'assistant')]
                    messages = [m for m in messages if m['text'].strip()]
                    self.ingest('claude-chat', sid, project, messages, title=row.get('name'),
                        created=row.get('created_at'), updated=row.get('updated_at'),
                        archived=previous.get('archived', False) if previous else False,
                        native_link='https://claude.ai/chat/' + sid, status='account export snapshot')
                    self.cloud_map[sid] = project['claude_project_id']
                self.export_seen[str(path)] = digest([stat.st_size, stat.st_mtime_ns, self.cloud_map])
                self.previous['last_cloud_import'] = self.now
                self.previous['unmapped_cloud_conversations'] = unknown
            except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile):
                self.warn('claude-chat', 'export_import_failed')

    def collect(self):
        self.seed()
        for name, method in [('codex', self.codex), ('claude-code', self.claude_code),
                             ('claude-cowork', self.cowork), ('claude-chat', self.cloud_exports)]:
            try:
                method()
                self.scanned[name] = 'available'
            except (OSError, sqlite3.Error, ValueError, KeyError):
                self.scanned[name] = 'unavailable'
                self.warn(name, 'provider_unavailable_prior_copies_retained')

    def check_ignored(self, project):
        root, base = Path(project['folder']), self.base(project)
        probe = subprocess.run(['git', '-C', str(root), 'rev-parse', '--show-toplevel'], capture_output=True, text=True)
        if probe.returncode:
            return
        for path in [base / 'CONVERSATIONS.md', base / 'Conversations/manifest.json']:
            result = subprocess.run(['git', '-C', str(root), 'check-ignore', '-q', str(path)])
            if result.returncode:
                raise ValueError('private archive Git exclusion missing')

    def index(self, project, docs, prefix):
        lines = [GENERATED, '# ' + project['label'] + ' — shared conversations', '',
            'Last local refresh: ' + self.now + '. Updated automatically by the shared archive refresh task.', '',
            str(len(docs)) + ' readable conversations. Local Codex, Claude Code and Cowork histories are refreshed from this Mac; Claude cloud chats remain account-export snapshots.', '',
            '[Refresh status and source limits](' + prefix + 'SYNC-STATUS.md) · [Shared project references](' + prefix + 'REFERENCES.md)', '',
            'Current owner/project instructions govern new work. Native chats are not merged between apps. Shared copies are private and excluded from Git.', '']
        for archived, heading in [(False, 'Active conversations'), (True, 'Archived conversations')]:
            lines += ['## ' + heading, '', '| Source | Conversation | Available content |', '|---|---|---|']
            group = sorted((d for d in docs if bool(d.get('archived')) == archived),
                           key=lambda d: display_time(d.get('last_message') or d.get('updated')), reverse=True)
            for d in group:
                lines += ['| ' + d['source'] + ' | [' + cell(d['title']) + '](' + prefix + d['filename'] + ') | ' + cell(d.get('status', 'local transcript')) + ' |']
            if not group:
                lines += ['| — | No conversations in this group | — |']
            lines += ['']
        return '\n'.join(lines)

    def publish(self):
        # Preflight every destination before writing any transcript.
        for project in self.catalog:
            self.check_ignored(project)
            base = self.base(project)
            for p in [base / 'CONVERSATIONS.md', base / 'Conversations/README.md',
                      base / 'Conversations/manifest.json', base / 'Conversations/SYNC-STATUS.md']:
                if p.is_symlink() or p.exists() and MARKER not in p.read_text():
                    raise ValueError('unowned or symlink index refused')
            for doc in self.docs.values():
                if doc['project_id'] != project['codex_project_id']:
                    continue
                p = base / 'Conversations' / doc['filename']
                if p.is_symlink() or p.exists() and MARKER not in p.read_text():
                    raise ValueError('unowned or symlink transcript refused')
        for project in self.catalog:
            base, archive = self.base(project), self.base(project) / 'Conversations'
            archive.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(archive, 0o700)
            docs = [d for d in self.docs.values() if d['project_id'] == project['codex_project_id']]
            for doc in docs:
                self.stats['files_changed'] += atomic_write(archive / doc['filename'], doc['body'], generated=True)
            status = [GENERATED, '# Conversation refresh status', '', '- Last scan on this Mac: ' + self.now,
                '- Local provider availability: ' + ', '.join(k + '=' + v for k, v in self.scanned.items() if k != 'claude-chat'),
                '- Source warnings this run: ' + str(len(self.warnings)),
                '- Claude cloud: no live cloud feed connected; existing copies are dated export/rendered snapshots.',
                '- Last newly downloaded cloud export imported: ' + self.previous.get('last_cloud_import', 'none since the November 27 baseline'),
                '- Unmapped conversations in the last imported export: ' + str(self.previous.get('unmapped_cloud_conversations', 0)),
                '', 'Cloud copies can lag behind Claude. Download a fresh account export into the private import inbox to update known conversations; new cloud conversation-to-project mappings require review. A successful local refresh does not certify cloud freshness.', '',
                'Local sources refresh on scheduled runs while this Mac and the Codex automation are available. Text still buffered inside an app appears after it is saved locally. After sleep/quit, updates resume on the next run. This is local to this Mac; it does not transfer histories to WS2.', '']
            self.stats['files_changed'] += atomic_write(archive / 'SYNC-STATUS.md', '\n'.join(status), generated=True)
            self.stats['files_changed'] += atomic_write(base / 'CONVERSATIONS.md', self.index(project, docs, 'Conversations/'), generated=True)
            self.stats['files_changed'] += atomic_write(archive / 'README.md', self.index(project, docs, ''), generated=True)
            data = {'generated_by': GENERATED, 'project': project['label'], 'conversation_count': len(docs),
                    'last_refresh': self.now, 'conversations': [{k: v for k, v in d.items() if k not in ('body', 'project_id')} for d in docs]}
            self.stats['files_changed'] += atomic_write(archive / 'manifest.json', json.dumps(data, ensure_ascii=False, indent=2) + '\n', generated=True)
        # Move only our generated copies; retain snapshots whose source disappeared.
        for key, old in self.old_locations.items():
            doc = self.docs[key]
            new = self.base(self.by_id[doc['project_id']]) / 'Conversations' / doc['filename']
            if old != new and new.is_file() and not old.is_symlink() and MARKER in old.read_text():
                old.unlink()
        state = {**self.previous, 'version': VERSION, 'last_success': self.now,
                 'fingerprints': self.fingerprints, 'export_seen': self.export_seen}
        atomic_write(self.state_dir / 'state.json', json.dumps(state, indent=2))
        atomic_write(self.state_dir / 'cloud-project-map.json', json.dumps(self.cloud_map, indent=2))
        if any(Path(p['folder']) == self.home / 'code' for p in self.catalog):
            lines = [GENERATED, '# Shared conversation directory', '',
                'Last local refresh: ' + self.now + '. Local histories refresh automatically; Claude cloud remains export-based.', '',
                '[Refresh status and source limits](SYNC-STATUS.md)', '',
                '| Project | Conversation index |', '|---|---|']
            for project in self.catalog:
                lines.append('| ' + cell(project['label']) + ' | [Open index](' + str(self.base(project) / 'CONVERSATIONS.md') + ') |')
            atomic_write(self.home / 'code/Conversations/PROJECTS.md', '\n'.join(lines) + '\n', generated=True)
        status = {'last_success': self.now, 'project_count': len(self.catalog),
                  'conversations': len(self.docs), 'sources': dict(collections.Counter(d['source'] for d in self.docs.values())),
                  'stats': dict(self.stats), 'providers': self.scanned, 'warnings': self.warnings,
                  'cloud_mode': 'export_snapshot_not_live', 'last_cloud_import': self.previous.get('last_cloud_import')}
        atomic_write(self.state_dir / 'status.json', json.dumps(status, indent=2))
        return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home', type=Path, default=Path.home())
    parser.add_argument('--catalog', type=Path)
    parser.add_argument('--state-dir', type=Path)
    parser.add_argument('--export-inbox', type=Path)
    parser.add_argument('--check', action='store_true', help='Collect and report counts without publishing')
    args = parser.parse_args()
    os.umask(0o077)
    state = args.state_dir or args.home / '.local/state/shared-conversations'
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(state, 0o700)
    with (state / 'refresh.lock').open('w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({'status': 'already_running'}))
            return
        try:
            sync = Sync(args.home, args.catalog or args.home / 'code/projects.json', state,
                        export_inbox=args.export_inbox)
            sync.collect()
            result = {'status': 'check_only', 'conversations': len(sync.docs),
                      'sources': dict(collections.Counter(d['source'] for d in sync.docs.values())),
                      'warnings': sync.warnings, 'stats': dict(sync.stats)} if args.check else sync.publish()
            print(json.dumps(result))
            if sync.warnings:
                raise SystemExit(2)
        except Exception as error:
            atomic_write(state / 'last-error.json', json.dumps({'at': datetime.now(timezone.utc).isoformat(),
                         'error_type': type(error).__name__, 'prior_copies_preserved': True}))
            print(json.dumps({'status': 'failed', 'error_type': type(error).__name__}))
            raise SystemExit(1) from None


if __name__ == '__main__':
    main()
