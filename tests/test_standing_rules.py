"""Run with PATRONS pointing to the verified dependency directory."""
import hashlib
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from stub_host import Stub                                            # noqa: E402
from legis_host import Hold                                           # noqa: E402

TEXTS = {'all.md': 'alpha\n', 'code.md': 'beta\n'}


class StandingRules(Stub):
    def given(self):
        files = {}
        for name, text in TEXTS.items():
            path = Path(self.temp.name)/name
            path.write_text(text)
            files[name] = dict(path=str(path), sha256=hashlib.sha256(text.encode()).hexdigest())
        return dict(files=files, default=['all.md'],
                    operators={'megistus.lower_code': ['all.md', 'code.md']})

    def seen(self, given):
        frames = {}

        def look(op, f, r):
            if f['phase'] == 'execute':
                text = Path(f['standing_rules']).read_text() if 'standing_rules' in f else ''
                frames[f['ticket']] = (op, f['address'], text)
        self.fault = look
        self.start(standing_rules=given)
        self.assertEqual(self.attempt(), '')
        return frames

    def test_each_frame_holds_its_rules_and_its_node_records_their_keys(self):
        frames = self.seen(self.given())
        nodes = [json.loads(p.read_text()) for p in (self.host.nodes.root/'objects').iterdir()]
        for op, address, text in frames.values():
            want = 'alpha\n\nbeta\n' if op == 'megistus.lower_code' else 'alpha\n'
            self.assertEqual(text, want, op)
            node = next(n for n in nodes if n.get('sg') == 'node'
                        and n['step'].startswith(f'e1/{address}#'))
            store = self.host.keys['Store'](self.host.directory/'standing-rules')
            keys = [k for k in node['in'] if k.startswith('host:')]
            self.assertEqual('\n'.join(store.get(k) for k in keys), text, op)

    def test_no_rules_changes_nothing(self):
        self.assertEqual({t for _, _, t in self.seen(None).values()}, {''})

    def test_missing_or_altered_file_stops_the_start(self):
        given = self.given()
        Path(given['files']['code.md']['path']).write_text('other')
        with self.assertRaisesRegex(Hold, 'missing or changed standing rules: code.md'):
            self.start(standing_rules=given)
        Path(given['files']['code.md']['path']).unlink()
        with self.assertRaisesRegex(Hold, 'missing or changed standing rules: code.md'):
            self.start(standing_rules=given)
