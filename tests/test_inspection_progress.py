import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from web_backend.store import ScanStore


class InspectionProgressTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = ScanStore(self.root / 'db.sqlite', 'test')
        self.store.create_run('run', 'test.pdf', self.root / 'test.pdf', self.root)
        self.store.update_run('run', status='processing')
        clock = patch('web_backend.store.time')
        self.tick = clock.start().monotonic
        self.addCleanup(clock.stop)
        self.tick.return_value = 100

    def progress(self):
        return self.store.get_progress('run')['inspection']

    def refine(self, key, event='refinement_started', status=None):
        self.store.update_refinement('run', {
            'type': event, 'page_index': 1, 'candidate_key': key,
            'bbox': [0, 0, 10, 10], 'status': status,
        })

    def crop(self, key):
        return self.store.upsert_refined_record('run', {
            'page_index': 1, 'candidate_key': key, 'page_width': 100, 'page_height': 100,
            'final_bbox_full_image': [0, 0, 10, 10], 'status': 'finished',
            'refined_crop_path_absolute': str(self.root / f'{key}.png'),
            'page_image': str(self.root / 'page.png'),
        })

    def queue(self, record_id, digest='hash'):
        row = self.store.prepare_extraction(record_id, digest, 'model')
        version = row['crop_version']
        self.assertTrue(self.store.set_extraction_status(record_id, version, 'processing'))
        return record_id, version, digest

    def finish(self, job, status='completed'):
        self.assertTrue(self.store.apply_extraction(*job, {}, {}, status))

    def test_unknown_and_empty_plans_and_existing_rows_have_no_estimate(self):
        self.assertIsNone(self.progress())
        self.store.prepare_inspection('run', [])
        self.assertEqual(self.progress()['total'], 0)
        self.assertIsNone(self.progress()['estimated_seconds'])
        self.finish(self.queue(self.crop('saved')), 'needs_review')
        self.store.prepare_inspection('run', [(1, 'saved'), (1, 'new')])
        self.assertEqual(self.progress(), {
            'total': 2, 'completed': 1, 'failed': 0, 'estimated_seconds': None, 'sample_size': 0,
        })

    def test_first_row_and_each_subsequent_group_of_ten(self):
        self.store.prepare_inspection('run', [(1, str(i)) for i in range(1, 24)])
        self.tick.return_value = 200
        self.refine('1')
        self.tick.return_value = 203
        first = self.queue(self.crop('1'))
        self.assertEqual(self.progress(), {
            'total': 23, 'completed': 0, 'failed': 0, 'estimated_seconds': None, 'sample_size': 0,
        })
        self.tick.return_value = 205
        self.finish(first, 'needs_review')
        self.assertEqual(self.progress()['estimated_seconds'], 22 * 5)

        # The next ten take 20 seconds altogether, the following ten take 30.
        for n, elapsed in enumerate([1] * 9 + [11] + [3] * 10, 2):
            with self.subTest(completed=n):
                job = self.queue(self.crop(str(n)))
                self.tick.return_value += elapsed
                self.finish(job)
                progress = self.progress()
                self.assertEqual(progress['completed'], n)
                self.assertEqual(progress['sample_size'], 1 if n < 11 else 10)
                seconds = 5 if n < 11 else 2 if n < 21 else 3
                self.assertEqual(progress['estimated_seconds'], (23 - n) * seconds)

    def test_only_first_valid_result_for_a_planned_point_counts(self):
        self.store.prepare_inspection('run', [(1, 'A'), (1, 'A'), (2, 'A')])
        manual = self.store.create_manual_record('run', {
            'page_index': 1, 'candidate_key': 'custom', 'page_width': 100, 'page_height': 100,
            'bbox': [0, 0, 10, 10], 'crop_path': self.root / 'm.png',
            'source_page_path': self.root / 'page.png',
        })
        self.finish(self.queue(manual))
        self.refine('A')
        record = self.crop('A')
        old = self.queue(record)
        current = self.queue(record, 'new')
        self.assertFalse(self.store.apply_extraction(*old, {}, {}, 'completed'))
        self.assertFalse(self.store.apply_extraction(record, current[1], 'hash', {}, {}, 'completed'))
        self.assertEqual(self.progress()['completed'], 0)
        self.tick.return_value += 4
        self.finish(current)
        self.store.save_user_crop(record, [0, 0, 20, 20], self.root / 'edited.png')
        self.tick.return_value += 9
        self.finish(self.queue(record, 'edited'))
        self.assertEqual(self.progress(), {
            'total': 2, 'completed': 1, 'failed': 0, 'estimated_seconds': 4, 'sample_size': 1,
        })

    def test_failures_reduce_remaining_work_and_resume_starts_a_new_sample(self):
        plan = [(1, key) for key in 'ABCD']
        self.store.prepare_inspection('run', plan)
        self.refine('A')
        first = self.queue(self.crop('A'))
        self.tick.return_value += 5
        self.finish(first)
        record, version, _ = self.queue(self.crop('B'))
        self.assertTrue(self.store.set_extraction_status(record, version, 'failed'))
        self.refine('C', 'refinement_finished', 'error')
        self.assertEqual(self.progress(), {
            'total': 4, 'completed': 1, 'failed': 2, 'estimated_seconds': 5, 'sample_size': 1,
        })
        self.store.update_run('run', status='partial_failed')
        self.assertIsNone(self.progress()['estimated_seconds'])
        self.assertTrue(self.store.resume_run('run'))
        self.store.update_run('run', status='processing')
        self.store.prepare_inspection('run', plan)
        self.assertEqual(self.progress(), {
            'total': 4, 'completed': 1, 'failed': 0, 'estimated_seconds': None, 'sample_size': 0,
        })
        self.tick.return_value += 86400
        retry = self.queue(record)
        self.tick.return_value += 3
        self.finish(retry)
        self.assertEqual(self.progress()['estimated_seconds'], 2 * 3)

    def test_cancellation_hides_estimate_and_blocks_late_completion(self):
        self.store.prepare_inspection('run', [(1, 'A'), (1, 'B')])
        self.refine('A')
        first = self.queue(self.crop('A'))
        self.tick.return_value += 7
        self.finish(first)
        last = self.queue(self.crop('B'))
        self.assertEqual(self.progress()['estimated_seconds'], 7)
        self.store.request_cancellation('run')
        self.assertIsNone(self.progress()['estimated_seconds'])
        self.store.finish_cancellation('run')
        self.assertFalse(self.store.apply_extraction(*last, {}, {}, 'completed'))
        self.assertEqual(self.progress()['completed'], 1)
        self.assertIsNone(self.progress()['estimated_seconds'])

    def test_page_summaries_track_plan_resume_deletion_manual_and_zero_fai_pages(self):
        self.store.update_run('run', total_pages=4, current_page=2, status='processing')
        self.store.prepare_inspection('run', [(2, 'A'), (2, 'B'), (2, 'C'), (4, 'D')])
        # Simulate resumed Stage 2 reporting only 1 remaining candidate on page 2.
        self.store.save_stage2_progress('run', {
            'page_index': 2, 'module_index': 0, 'module_total': 1,
            'module_bbox_full_image': [0, 0, 100, 100], 'module_width': 100, 'module_height': 100,
            'page_width': 100, 'page_height': 100,
            'valid_cluster_count': 3,
            'valid_clusters': [{'recovery_key': 'A'}, {'recovery_key': 'B'}, {'recovery_key': 'C'}],
        })
        self.store.save_stage2_progress('run', {
            'page_index': 2, 'module_index': 0, 'module_total': 1,
            'module_bbox_full_image': [0, 0, 100, 100], 'module_width': 100, 'module_height': 100,
            'page_width': 100, 'page_height': 100,
            'valid_cluster_count': 1,
            'valid_clusters': [{'recovery_key': 'C'}],
        })
        # Crop A and B on page 2: A finishes extraction, B is still processing, plus 1 manual row.
        rec_a = self.store.upsert_refined_record('run', {
            'page_index': 2, 'candidate_key': 'A', 'page_width': 100, 'page_height': 100,
            'final_bbox_full_image': [0, 0, 10, 10], 'status': 'finished',
            'refined_crop_path_absolute': str(self.root / 'a.png'),
            'page_image': str(self.root / 'page2.png'),
        })
        rec_b = self.store.upsert_refined_record('run', {
            'page_index': 2, 'candidate_key': 'B', 'page_width': 100, 'page_height': 100,
            'final_bbox_full_image': [0, 0, 10, 10], 'status': 'finished',
            'refined_crop_path_absolute': str(self.root / 'b.png'),
            'page_image': str(self.root / 'page2.png'),
        })
        manual_dir = self.root / 'manual_crops'
        manual_dir.mkdir(exist_ok=True)
        manual_id = self.store.create_manual_record('run', {
            'page_index': 2, 'candidate_key': 'manual_1', 'page_width': 100, 'page_height': 100,
            'bbox': [0, 0, 10, 10], 'crop_path': manual_dir / 'm1.png',
            'source_page_path': self.root / 'page2.png',
        })
        self.finish(self.queue(rec_a), 'completed')
        self.queue(rec_b)  # processing, not yet written to table
        self.finish(self.queue(manual_id), 'completed')

        progress = self.store.get_progress('run')
        # Stage 2 merge guard keeps full count of 3 despite resumed subset of 1.
        p2_stage2 = next(p for p in progress['pages'] if p['page_index'] == 2)['stage2_modules']['0']
        self.assertEqual(p2_stage2['valid_cluster_count'], 3)

        summaries = progress['page_summaries']
        # Page 1: 0-FAI page already passed (current_page=2 > 1).
        self.assertEqual(summaries['1'], {'fai_total': 0, 'refined_count': 0, 'failed_count': 0, 'page_completed': True})
        # Page 2: 3 planned, 1 extracted (B still processing, manual row excluded).
        self.assertEqual(summaries['2'], {'fai_total': 3, 'refined_count': 1, 'failed_count': 0, 'page_completed': False})
        # Page 3: 0-FAI page not reached yet.
        self.assertEqual(summaries['3'], {'fai_total': 0, 'refined_count': 0, 'failed_count': 0, 'page_completed': False})
        # Page 4: unreached page already shows planned fai_total=1.
        self.assertEqual(summaries['4'], {'fai_total': 1, 'refined_count': 0, 'failed_count': 0, 'page_completed': False})

        # Delete record B and fail C -> page 2 becomes completed with 1/2 refined and 1 failed.
        self.store.delete_record('run', rec_b)
        self.store.update_refinement('run', {
            'type': 'refinement_finished', 'page_index': 2, 'candidate_key': 'C',
            'bbox': [0, 0, 10, 10], 'status': 'error',
        })
        summaries_after = self.store.get_progress('run')['page_summaries']
        self.assertEqual(summaries_after['2'], {'fai_total': 2, 'refined_count': 1, 'failed_count': 1, 'page_completed': True})

    def test_page_summaries_legacy_fallback_without_inspection_plan(self):
        self.store.update_run('run', total_pages=2, current_page=2, status='completed')
        self.store.save_stage2_progress('run', {
            'page_index': 2, 'module_index': 0, 'module_total': 1,
            'module_bbox_full_image': [0, 0, 100, 100], 'module_width': 100, 'module_height': 100,
            'page_width': 100, 'page_height': 100,
            'valid_cluster_count': 1,
            'valid_clusters': [{'recovery_key': 'X'}],
        })
        for key in ('X', 'Y'):
            rec_id = self.store.upsert_refined_record('run', {
                'page_index': 2, 'candidate_key': key, 'page_width': 100, 'page_height': 100,
                'final_bbox_full_image': [0, 0, 10, 10], 'status': 'finished',
                'refined_crop_path_absolute': str(self.root / f'{key}.png'),
                'page_image': str(self.root / 'page2.png'),
            })
            self.finish(self.queue(rec_id), 'completed')
        summaries = self.store.get_progress('run')['page_summaries']
        self.assertEqual(summaries['1'], {'fai_total': 0, 'refined_count': 0, 'failed_count': 0, 'page_completed': True})
        # Never reports fai_total < refined_count even if stage2_modules had shrunken count 1.
        self.assertEqual(summaries['2'], {'fai_total': 2, 'refined_count': 2, 'failed_count': 0, 'page_completed': True})


if __name__ == '__main__':
    unittest.main()
