"""The engines' place on the rail, without a rail: which engine is on, what a builder is told, whose file is whose.
Whole runs with engines are in Chiron Constellation's tests."""
import hashlib
import json
import runpy
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parents[1]/'skills/horus/scripts/engines.py'
MADE = runpy.run_path(str(HERE))


class Rail(MADE['Engines']):
    """Only what the engines ask of Run."""

    def __init__(self, folder, **settings):
        self.root = self.directory = self.store = folder
        self.settings, self.packets = dict(mechanical=True, engines=None) | settings, dict(Fee=())
        self.lock, self.reading, self.local, self.notes = threading.RLock(), threading.Lock(), threading.local(), []
        self.state, self.asked = dict(owned={}, case_lists={}), []
        self.answers, self.done = {}, []
        self.queue = type('Queue', (), dict(finish=lambda queue, job: self.done.append(job)))()
        self.note, self.save, self.produced_by = self.notes.append, lambda: None, lambda reply: None

    def touched(self, scope):
        name = scope.partition(':')[2]
        return {name}, {name}

    def need(self, fine, why):
        if not fine:
            raise ValueError(why)

    def file_sha(self, path):
        return hashlib.sha256(Path(path).read_bytes()).hexdigest() if Path(path).exists() else None

    def hold_bytes(self, path):
        (self.store/self.file_sha(path)).write_bytes(Path(path).read_bytes())

    def text(self, body):
        (self.store/'holes.json').write_text(body)
        return str(self.store/'holes.json')

    def spec_file(self):
        return 'spec'

    def program(self, operator, scope, job, **more):
        self.asked.append((operator, more.get('emit'), more.get('picks')))
        self.told = more
        said = self.answers[operator]
        for path in said.get('files', ()):
            self.state['owned'][path] = dict(sha=self.file_sha(path), scope=scope, operator=operator)
        return said


class Engines(unittest.TestCase):
    def rail(self, *present, spots=(), **settings):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        for home in present:
            path = folder/MADE['HOMES'][home]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('')
        rail = Rail(folder, **settings)
        (folder/'found').write_text(json.dumps(dict(features=dict(Fee=dict(language='any')), spots=list(spots), stops=[])))
        (folder/'fee').write_text('from the rows')
        rail.answers = {'legis.holes': dict(value=str(folder/'found')),
                        'codegen.emit': dict(value=dict(state='written', open=[]), files=[str(folder/'fee')])}
        return rail

    CODE = dict(job='Build', scope='card:Fee', operator='megistus.lower_code')

    def test_an_engine_is_on_only_when_it_is_there_and_not_left_out(self):
        self.assertTrue(self.rail('codegen').engine_on('any', 'codegen'))
        self.assertFalse(self.rail().engine_on('any', 'codegen'))
        self.assertFalse(self.rail('codegen', engines=['other']).engine_on('any', 'codegen'))
        self.assertFalse(self.rail('codegen', mechanical=False).engine_on('any', 'codegen'))

    def test_an_emitter_that_is_left_out_is_named_to_the_ones_that_work(self):
        for settings, without in ((dict(engines=['any']), ['other']), ({}, None)):
            rail = self.rail('codegen', 'english', **settings)
            (rail.root/'codegen/emit').mkdir()
            for name in ('__init__', 'any', 'other'):
                (rail.root/f'codegen/emit/{name}.py').write_text('')
            rail.nobody_needed(self.CODE)
            self.assertEqual(rail.told.get('without'), without)

    def test_a_feature_written_whole_needs_no_builder_and_is_the_engines(self):
        rail = self.rail('codegen', 'english')
        self.assertTrue(rail.nobody_needed(self.CODE))
        self.assertEqual(rail.done, ['featuregen/card:Fee'])
        path, = rail.engine_wrote(self.CODE)['files']
        self.assertEqual(rail.state['owned'][path]['engine'], 'codegen')
        Path(path).write_text('changed by a healer')
        rail.engine_bytes()
        self.assertEqual(Path(path).read_text(), 'from the rows')

    def test_a_builder_is_told_its_spots_and_its_picks_go_back_once(self):
        rail = self.rail('codegen', 'english')
        rail.answers['codegen.emit']['value']['open'] = [dict(spot='Fee/a', asks='pick')]
        self.assertFalse(rail.nobody_needed(self.CODE))
        self.assertEqual(rail.engine_frame(self.CODE)['spots'], [dict(spot='Fee/a', asks='pick')])
        self.assertNotIn('spots', rail.engine_frame(dict(self.CODE, operator='horus.flash', job='Healing')))
        rail.picked(self.CODE, dict(picks=dict(a=None)))
        self.assertEqual([p for o, _, p in rail.asked if o == 'codegen.emit'], [{}, dict(a=None)])

    def test_an_engine_that_fails_with_the_picks_leaves_its_files_to_healing(self):
        rail = self.rail('codegen', 'english')
        rail.answers['codegen.emit']['value']['open'] = [dict(spot='Fee/a', asks='pick')]
        rail.nobody_needed(self.CODE)
        rail.answers['codegen.emit'] = dict(value=None, error='stopped')
        rail.picked(self.CODE, dict(picks=dict(a=None)))
        self.assertTrue((rail.root/'fee').exists())
        self.assertNotIn('engine', rail.state['owned'][str(rail.root/'fee')])
        self.assertEqual(rail.engine_frame(self.CODE), {})

    def test_an_engine_that_fails_leaves_nothing_behind(self):
        rail = self.rail('codegen', 'english')
        rail.answers['codegen.emit'] = dict(value=None, error='stopped', files=[str(rail.root/'fee')])
        self.assertFalse(rail.nobody_needed(self.CODE))
        self.assertFalse((rail.root/'fee').exists())
        rail.nobody_needed(self.CODE)
        self.assertEqual([o for o, _, _ in rail.asked].count('codegen.emit'), 1, 'it is asked once')
        self.assertEqual((rail.engine_frame(self.CODE), rail.engine_wrote(self.CODE)), ({}, {}))

    def test_without_engines_nothing_is_asked_and_nothing_is_kept(self):
        for rail in (self.rail(), self.rail('codegen', 'english', 'oraclecompiler', mechanical=False)):
            rail.rows_first('card:Fee')
            self.assertFalse(rail.nobody_needed(self.CODE))
            rail.compile_feature('card:Fee')
            self.assertEqual((rail.asked, sorted(rail.state)), ([], ['case_lists', 'owned']))

    def test_a_red_test_opens_an_engines_files_to_healing_and_a_finding_does_not(self):
        rail = self.rail('codegen')
        made = rail.root/'fee.py'
        made.write_text('x = 1\n')
        rail.state['owned'][str(made)] = dict(sha=rail.file_sha(made), scope='card:Fee', operator='codegen.emit', engine='codegen')
        rail.state['filled'] = {'card:Fee': dict(files={str(made): rail.file_sha(made)}, open=[], picks={})}
        rail.open_to_healing('card:Fee', [dict(test='finding x', status='seen')])
        self.assertEqual(rail.state['owned'][str(made)]['engine'], 'codegen')
        rail.open_to_healing('card:Fee', [dict(test='T.test_01', status='red')])
        self.assertNotIn('engine', rail.state['owned'][str(made)])
        self.assertTrue(made.exists())
        self.assertIsNone(rail.state['filled']['card:Fee'])
        self.assertIn('T.test_01', rail.notes[-1])
        self.assertFalse(rail.emit(dict(job='Build', scope='card:Fee')))
        self.assertEqual(rail.asked, [])


if __name__ == '__main__':
    unittest.main()
