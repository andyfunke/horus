"""Black-box delivery checks using the actual host and TestGen runner."""
from pathlib import Path
from unittest.mock import patch
from stub_host import Stub, manifest, legis_host


class Release(Stub):
    def blocked(self, reason):
        message = self.attempt()
        self.assertIn('false-battery', message)
        self.assertIn(reason, message)
        self.assertFalse(self.host.complete)
        self.assertFalse(self.executed(op='horus.deliver'))
        self.assertFalse(self.executed(op='horus.partial'))
        self.assertIsNone(self.host.state['partial']['shipped'])

    def test_stale_testgen(self):
        def change(op, f, reply):
            if f.get('operator')=='horus.deliver' and f['phase']=='select':
                path = self.host.born_files('card:a')[0][0]
                Path(path).write_text('changed')
        self.fault = change
        self.start(manifest(['a'], []))
        with patch.object(legis_host.FALSE_BATTERY, 'run') as runner:
            self.blocked('TestGen file changed')
            runner.assert_not_called()

    def test_no_prior_pass(self):
        self.start(manifest(['a'], []))
        (self.workspace/'report.json').write_text('{"verdict":"PASS"}')
        with patch.dict('os.environ', FALSE_BATTERY_HOME=str(self.workspace)):
            self.blocked('frozen.sha256')

    def test_failed_suite(self):
        self.start(manifest(['a'], []))
        with patch.object(legis_host.FALSE_BATTERY,'run',return_value={'verdict':'FAIL'}):
            self.blocked('did not pass')

    def test_edited_during_run(self):
        self.start(manifest(['a'], []))
        def change():
            path = self.host.born_files('ROOT')[0][0]
            Path(path).write_text('changed')
            return {'verdict':'PASS','run':'fixture'}
        with patch.object(legis_host.FALSE_BATTERY,'run',side_effect=change):
            self.blocked('TestGen file changed')

    def test_full_legacy_path(self):
        self.start(manifest(['a'], []))
        self.assertEqual(self.attempt(), '')
        gate, = self.host.state['false_battery'].values()
        bundle = self.host.read(gate['reference'])
        self.assertEqual(gate['verdict'],'PASS')
        self.assertEqual(len(bundle['report']['rows']),47)
        subject = self.host.read(bundle['subject'])
        self.assertEqual(set(subject['proofs']),{'card:a','ROOT'})
        self.assertTrue(self.executed(op='horus.deliver'))

    def test_root_writer_cannot_issue_approval(self):
        self.start(manifest(['a'], []))
        def inject(op, frame, reply):
            if frame.get('operator')=='horus.deliver' and frame['phase']=='select':
                self.host.state['born']['ROOT']['archimedes'] = None
                reply['false_battery'] = {'verdict':'PASS'}
        self.fault = inject
        with patch.object(legis_host.FALSE_BATTERY,'run') as runner:
            self.blocked('missing Archimedes')
            runner.assert_not_called()

    def test_host_snapshot_drift(self):
        snapshot = ['before']
        self.start(manifest(['a'], []), snapshot=lambda frame:snapshot[0])
        def change():
            snapshot[0]='after'
            return {'verdict':'PASS','run':'fixture'}
        with patch.object(legis_host.FALSE_BATTERY,'run',side_effect=change):
            self.blocked('candidate changed during battery')

    def test_resume_rejects_pre_gate_identity(self):
        self.start(manifest(['a'], []))
        del self.host.state['identity']['false_battery']
        self.host.save()
        with self.assertRaisesRegex(legis_host.Hold,'changed session identity'):
            self.start(manifest(['a'], []),workspace=self.workspace,resume=True)
