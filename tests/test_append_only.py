"""Tests for append-only adding: copies and added models go into the
free space on a plate, and nothing already placed moves.

Plan and findings: openscad/accessslice_append_only/PLAN.md. Before
this, every add or copy re-arranged the whole plate, and what no longer
fitted - usually the parts placed first - went onto new plates.

"Nothing moved" is checked in plate-local millimetres (measured from
the plate's corner): a new plate can change the plate grid's column
count, which moves every saved coordinate without moving anything on
its plate.
"""

import os
import shutil
import sys
import unittest

import support
import geometry
import newjob
import prusa_format
from prusa_project import PrusaProjectSession
from slicer_project import ProjectError, ProjectSession
from test_object_ops import COREONE, _no_overlap


def _local_all(session):
    """{name: (plate id, local x, local y)} for every saved object."""
    out = {}
    for o in session.objects():
        pid = session.plate_of_object(o["id"])
        origin = session.plate_origin(pid)
        out[o["name"]] = (pid, round(o["x"] - origin[0], 3),
                          round(o["y"] - origin[1], 3))
    return out


def _rect(cx, cy, w, d):
    return (cx - w / 2, cy - d / 2, cx + w / 2, cy + d / 2)


def _apart(a, b, gap):
    return (a[2] + gap <= b[0] + 1e-6 or b[2] + gap <= a[0] + 1e-6
            or a[3] + gap <= b[1] + 1e-6 or b[3] + gap <= a[1] + 1e-6)


class FindFreeSpotsTests(unittest.TestCase):
    """geometry.find_free_spots on its own."""

    def test_an_empty_plate_fills_from_the_front_left(self):
        self.assertEqual(geometry.find_free_spots([], [(20, 10)], 180, 180),
                         [(15.0, 10.0)])

    def test_a_new_part_goes_into_a_gap_between_two(self):
        # Two parts with exactly room for a 10 mm part and 10 mm of air
        # either side.
        occupied = [(5, 5, 25, 22), (55, 5, 75, 22)]
        self.assertEqual(
            geometry.find_free_spots(occupied, [(10, 10)], 180, 180),
            [(40.0, 10.0)])

    def test_a_gap_one_millimetre_too_small_is_skipped(self):
        occupied = [(5, 5, 25, 22), (54, 5, 75, 22)]
        spot = geometry.find_free_spots(occupied, [(10, 10)], 180, 180)[0]
        self.assertNotEqual(spot, (40.0, 10.0))
        self.assertTrue(_apart(_rect(*spot, 10, 10), occupied[1], 10))

    def test_no_room_is_none_and_the_rest_still_place(self):
        occupied = [(5, 5, 175, 120)]
        spots = geometry.find_free_spots(occupied, [(200, 10), (40, 20)],
                                         180, 180)
        self.assertIsNone(spots[0])
        self.assertEqual(spots[1], (25.0, 140.0))

    def test_new_parts_keep_clear_of_each_other(self):
        sizes = [(30, 30)] * 12
        spots = geometry.find_free_spots([], sizes, 180, 180)
        rects = [_rect(*s, 30, 30) for s in spots if s]
        self.assertEqual(len(rects), 12)
        for i in range(len(rects)):
            for j in range(i + 1, len(rects)):
                self.assertTrue(_apart(rects[i], rects[j], 10))

    def test_parts_already_overlapping_or_off_the_plate_are_avoided(self):
        occupied = [(-20, -20, 40, 40), (30, 30, 60, 60)]
        spot = geometry.find_free_spots(occupied, [(20, 20)], 180, 180)[0]
        r = _rect(*spot, 20, 20)
        self.assertTrue(all(_apart(r, o, 10) for o in occupied))
        self.assertTrue(r[0] >= 5 and r[1] >= 5)

    def test_the_blocked_front_left_corner_is_avoided(self):
        spot = geometry.find_free_spots([], [(20, 20)], 180, 180,
                                        keepout=(30, 30))[0]
        self.assertTrue(_apart(_rect(*spot, 20, 20), (0, 0, 30, 30), 5))

    def test_the_edge_margin_gives_way_for_a_part_that_needs_it(self):
        # Plate-wide parts are tried against the plate edges, as
        # arrange_rects does (the A1 mini report, 2026-11-14).
        self.assertEqual(geometry.find_free_spots([], [(176, 50)], 180, 180),
                         [(88.0, 25.0)])


class BambuAppendOnlyTests(unittest.TestCase):

    def setUp(self):
        self.sandbox = support.make_sandbox()
        self.addCleanup(shutil.rmtree, self.sandbox, ignore_errors=True)
        self.path = support.copy_test_project(self.sandbox)
        self.s = ProjectSession(self.path)

    def _copies(self, count, keep=True):
        self.s.stage_copy("2", count, keep_existing=keep)
        return self.s.pending[-1]

    def test_a_copy_leaves_the_original_where_it_is(self):
        before = _local_all(self.s)
        change = self._copies(1)
        self.assertTrue(change["keep_existing"])
        self.assertEqual(change["new"], "1 more, in the free space on plate 1")
        self.assertFalse([c for c in self.s.pending if c["kind"] == "move"],
                         "nothing already on the plate is staged to move")
        self.s.save()
        after = _local_all(self.s)
        self.assertEqual(after["blind-Benchy.stl"],
                         before["blind-Benchy.stl"])
        self.assertEqual(after["blind-Benchy.stl (copy 1)"][0], "1")
        self.assertTrue(_no_overlap(self.s))

    def test_copies_that_partly_fit_spill_only_themselves(self):
        before = _local_all(self.s)
        change = self._copies(20)
        on_plate = sum(1 for k, _x, _y in change["placements"] if k == "1")
        self.assertTrue(0 < on_plate < 20, on_plate)
        self.assertIn(f"20 more: {on_plate} on plate 1 and {20 - on_plate} "
                      "on 1 new plate", change["new"])
        self.s.save()
        after = _local_all(self.s)
        self.assertEqual(after["blind-Benchy.stl"],
                         before["blind-Benchy.stl"])
        self.assertEqual(sum(1 for p, _x, _y in after.values() if p == "1"),
                         on_plate + 1)
        self.assertGreater(len(self.s.plates()), 1)
        self.assertTrue(_no_overlap(self.s))
        self.assertTrue(self.s.plate_grid()["reliable"])

    def test_what_spills_starts_a_new_plate_front_left(self):
        # Centred, a spilled part splits the new plate's free space and
        # the next part added there no longer fits beside it.
        change = self._copies(20)
        w, d = change["sizes"][0]
        spilled = [(x, y) for k, x, y in change["placements"]
                   if isinstance(k, tuple)]
        self.assertEqual(spilled[0], (5 + w / 2, 5 + d / 2))

    def test_two_changes_staged_before_saving_do_not_overlap(self):
        # One copy round per object at a time, so copy two objects.
        self._copies(1)
        self.s.save()
        other = self.s.objects()[1]["id"]
        self._copies(3)
        self.s.stage_copy(other, 3, keep_existing=True)
        self.s.save()
        self.assertEqual(len(self.s.objects()), 8)
        self.assertTrue(_no_overlap(self.s))

    def test_nothing_moves_when_a_new_plate_changes_the_grid(self):
        # Four plates, then a fifth: the grid goes from 2 to 3 columns,
        # which changes every saved coordinate but no plate-local one.
        self._copies(3)
        self.s.save()
        for i, o in enumerate(self.s.objects()[1:]):
            self.s.stage_new_plate(o["id"])
        self.s.save()
        self.assertEqual(len(self.s.plates()), 4)
        self.assertEqual(self.s.plate_grid()["cols"], 2)
        before = _local_all(self.s)
        self.s.stage_copy("2", 20, keep_existing=True)
        self.s.save()
        self.assertGreaterEqual(len(self.s.plates()), 5)
        self.assertEqual(self.s.plate_grid()["cols"], 3)
        after = _local_all(self.s)
        for name, where in before.items():
            self.assertEqual(after[name], where, name)
        self.assertTrue(_no_overlap(self.s))

    def test_staged_removals_and_plate_moves_free_their_space(self):
        self._copies(20)
        self.s.save()
        # Plate 1 is full: one more copy has to go to a new plate.
        probe = self._copies(1)
        self.assertIsInstance(probe["placements"][0][0], tuple)
        self.s.discard_pending(len(self.s.pending) - 1)
        on_one = [o for o in self.s.objects()
                  if self.s.plate_of_object(o["id"]) == "1"]
        self.s.stage_remove(on_one[3]["id"])
        self.s.stage_new_plate(on_one[5]["id"])
        change = self._copies(2)
        self.assertEqual([k for k, _x, _y in change["placements"]],
                         ["1", "1"], "the two freed spots are used")
        self.s.save()
        self.assertTrue(_no_overlap(self.s))

    def test_a_staged_move_is_where_the_object_counts(self):
        # Moved into the front-left corner: the first copy must not go
        # there.
        self.s.stage_move("2", 30, 45)
        change = self._copies(1)
        _k, cx, cy = change["placements"][0]
        w, d = change["sizes"][0]
        bw, bd = self.s._footprint("2")[0]
        self.assertTrue(_apart(_rect(cx, cy, w, d),
                               _rect(30, 45, bw, bd), 10 - 1e-6))
        self.s.save()
        self.assertTrue(_no_overlap(self.s))

    def test_discarding_one_staged_copy_leaves_the_others_placed(self):
        self._copies(1)
        self.s.save()
        other = self.s.objects()[1]["id"]
        self._copies(2)
        self.s.stage_copy(other, 2, keep_existing=True)
        kept = self.s.pending[-1]
        self.s.discard_pending(0)
        self.s.save()
        after = _local_all(self.s)
        self.assertEqual(len(after), 4)
        ox, oy = kept["offset"]
        for name, (_k, cx, cy) in zip(kept["names"], kept["placements"]):
            pid, x, y = after[name]
            self.assertEqual(pid, "1")
            self.assertAlmostEqual(x + ox, cx, places=3)
            self.assertAlmostEqual(y + oy, cy, places=3)
        self.assertTrue(_no_overlap(self.s))

    def test_with_the_option_off_results_are_as_before(self):
        other = ProjectSession(support.copy_test_project(
            self.sandbox, name="other.3mf"))
        self.s.stage_copy("2", 5)
        other.stage_copy("2", 5, keep_existing=False)
        strip = lambda p: [{k: v for k, v in c.items()
                            if k not in ("keep_existing",)} for c in p]
        self.assertEqual(strip(self.s.pending), strip(other.pending))
        self.assertTrue(any(c["kind"] == "move" for c in self.s.pending),
                        "the old behaviour re-arranges the original")

    def test_added_model_goes_into_the_free_space(self):
        merged = support.copy_test_project(self.sandbox, name="merged.3mf")
        newjob.mark_objects(merged)
        support.add_duplicate_object(merged)
        script = support.make_fake_merge(self.sandbox)
        model = self.sandbox / "second-model.stl"
        model.write_bytes(b"solid fake")
        original = newjob.build_merge_command
        newjob.build_merge_command = (
            lambda exe, donor, models, out:
            [sys.executable, str(script), str(merged), out, "success"])
        self.addCleanup(setattr, newjob, "build_merge_command", original)
        before = _local_all(self.s)
        self.s.stage_add_model(str(model), "fake.exe", keep_existing=True)
        self.s.stage_add_model(str(model), "fake.exe", keep_existing=True)
        self.assertEqual([c["kind"] for c in self.s.pending],
                         ["add_model", "add_model"])
        self.s.save()
        after = _local_all(self.s)
        self.assertEqual(after["blind-Benchy.stl"],
                         before["blind-Benchy.stl"])
        self.assertEqual(len(self.s.objects()), 3)
        self.assertTrue(_no_overlap(self.s))


class PrusaAppendOnlyTests(unittest.TestCase):

    def setUp(self):
        self.sandbox = support.make_sandbox()
        self.addCleanup(shutil.rmtree, self.sandbox, ignore_errors=True)
        self.path = self.sandbox / "core-one.3mf"
        shutil.copy2(COREONE, self.path)
        self.s = PrusaProjectSession(self.path)

    def test_a_copy_goes_into_the_free_space_on_the_bed(self):
        oid = self.s.objects()[0]["id"]
        before = _local_all(self.s)
        self.s.stage_copy(oid, 2, keep_existing=True)
        self.s.save()
        after = _local_all(self.s)
        name = self.s.objects()[0]["name"]
        self.assertEqual(after[name], before[name])
        self.assertEqual(len(self.s.objects()), 3)
        self.assertTrue(_no_overlap(self.s))

    def test_no_room_on_the_single_bed_is_refused_and_nothing_staged(self):
        oid = self.s.objects()[0]["id"]
        self.s.stage_scale(oid, "400")
        self.s.save()
        with self.assertRaises(ProjectError) as ctx:
            self.s.stage_copy(oid, 1, keep_existing=True)
        text = str(ctx.exception)
        self.assertIn("single bed", text)
        self.assertIn("Nothing was staged", text)
        self.assertEqual(self.s.pending, [])
        self.assertEqual(len(prusa_format.object_entries(self.s.ms_xml)), 1)


if __name__ == "__main__":
    unittest.main()
